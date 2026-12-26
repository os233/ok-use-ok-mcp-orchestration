"""Unit tests for scripts/mcp_cli.py (runs with unittest or pytest)."""

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

CLI_PATH = Path(__file__).resolve().parents[1] / "scripts" / "mcp_cli.py"
spec = importlib.util.spec_from_file_location("mcp_cli", CLI_PATH)
mcp_cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp_cli)


class TestMcpCli(unittest.TestCase):
    def setUp(self):
        self._orig_cwd = os.getcwd()
        self.enterContext(patch.object(mcp_cli.close_helper, "elevated", return_value=False))

    def tearDown(self):
        os.chdir(self._orig_cwd)

    def test_close_only_owned_idle_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "logs/mcp"
            directory.mkdir(parents=True)
            receipt = directory / ".started.json"
            args = mcp_cli.build_parser().parse_args(
                ["close", "--expected-pid", "17", "--expected-latest", "demo"]
            )
            self.assertFalse(mcp_cli.close_owned(root, args)["closed"])
            client = Mock(connection={"pid": 17, "process_start_time": 4.5})
            client.call.return_value = {"state": "exiting", "pid": 17}
            records = {"latest_run": {"run_id": "demo"}, "active_runs": [], "unknown_runs": []}
            with patch.object(mcp_cli, "load_mcpx", return_value=client), \
                    patch.object(mcp_cli, "checked_runs", return_value=records), \
                    patch.object(mcp_cli, "is_pid_alive", return_value=False):
                for pid, stamp in [(18, 4.5), (17, 3.5)]:
                    receipt.write_text(json.dumps({"pid": pid, "start": stamp}))
                    self.assertFalse(mcp_cli.close_owned(root, args)["closed"])
                receipt.write_text(json.dumps({"pid": 17, "start": 4.5}))
                for key, value in [("active_runs", [1]), ("unknown_runs", [1]),
                                   ("latest_run", {"run_id": "other"})]:
                    with patch.dict(records, {key: value}):
                        self.assertFalse(mcp_cli.close_owned(root, args)["closed"])
                client.call.assert_not_called()
                self.assertTrue(mcp_cli.close_owned(root, args)["closed"])
                client.call.assert_called_once()

    def test_target_permission_gates_online_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "logs/mcp").mkdir(parents=True)
            client = Mock(connection={"pid": 10, "pid_alive": True, "url": "http://localhost"})
            client.tools.return_value = ["get_run_status"]
            for ready in (True, False):
                with patch.object(mcp_cli, "load_mcpx", return_value=client), \
                        patch.object(mcp_cli, "input_permissions", return_value={"ready": ready}):
                    rc, out = self._run_cli(["--project", tmp, "preflight", "--check-mcp",
                                             "--target-exe", "Game.exe"])
                    self.assertEqual(rc, 0 if ready else 2)
                    self.assertEqual(json.loads(out)["ready_for_baseline"], ready)

    def test_audit_distinguishes_script_evidence_and_capture_stalls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "logs/mcp"
            for name in ("one", "two", "three", "unknown"):
                d = root / name
                d.mkdir(parents=True)
                digest = {"one": "a", "two": "A", "three": "b"}.get(name)
                (d / "status.json").write_text(json.dumps({
                    "state": "succeeded", "run_id": name,
                    "source_sha256": digest * 64 if digest else "private",
                }))
                (d / "run.log").write_text(
                    "23:59:59.000 WARNING Native WGC GPU readback stalled for 60 ms private\n"
                    "00:00:00.050 WARNING Native WGC GPU readback stalled for 10 ms\n"
                )
            for names, same in [(("one", "two"), True), (("one", "three"), False),
                                (("one", "unknown"), None), (("one",), None),
                                (("one", "three", "unknown"), False)]:
                rc, out = self._run_cli(["--project", tmp, "audit", *names])
                self.assertEqual(rc, 2)
                self.assertNotIn("private", out)
                self.assertNotIn("a" * 64, out)
                data = json.loads(out)
                self.assertIs(data["same_source"], same)
                row = data["runs"][0]
                self.assertEqual(row["state"], "succeeded")
                self.assertEqual(row["counts"]["capture_stall"], 2)
                self.assertEqual(row["alert_windows"]["capture_stall"],
                                 ["23:59:59.000", "00:00:00.050"])

    def test_recover_and_audit_expose_only_action_evidence(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(mcp_cli, "load_mcpx") as connect:
            d = Path(tmp, "logs/mcp", "attempt")
            d.mkdir(parents=True)
            log = d / "run.log"
            args = ["--project", tmp]
            for state in ("failed", "cancelled", "running", "succeeded"):
                (d / "status.json").write_text(json.dumps(dict(run_id=d.name, state=state)))
                log.write_text(
                    "10:00:00.123 INFO Task:REAL12 supply button=790 reserved=private\n"
                    "10:00:01.045 INFO Task:REAL12 after action=private\n"
                    "10:00:02.100 INFO Task:REAL12 supply button=860 reserved=private\n"
                    "10:00:03.300 INFO Task:REAL12 X sent=False\n"
                    "10:00:04.555 INFO Task:REAL12 X sent=True\n"
                )
                _, raw = self._run_cli(args + ["recover", "--run-id", d.name])
                report = json.loads(raw)
                evidence = report["action_evidence"]
                self.assertEqual(evidence, {"requested": 2, "observed": 1, "key_sent": 1})
                self.assertEqual(report["next"], "verify_online" if state == "running"
                                 else "verify_effects")
                self.assertNotIn("private", raw)
                row = json.loads(self._run_cli(args + ["audit", d.name])[1])["runs"][0]
                self.assertEqual(row["action_evidence"], evidence)
                self.assertFalse(report["submitted"])
            log.write_text("10:00:04.555 INFO Task:MCP_EFFECT=requested\n")
            self.assertEqual(mcp_cli.audit_record(d)["action_evidence"], {"requested": 1})
            log.unlink()
            self.assertIsNone(mcp_cli.audit_record(d)["action_evidence"])
            connect.assert_not_called()

    def test_audit_terminal_error_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "status.json").write_text(json.dumps({
                "state": "succeeded", "phase": "running", "run_id": d.name,
            }))
            (d / "run.log").write_text("12:00:01.012 ERROR private\n12:01:02.345 ERROR private")
            row = mcp_cli.audit_record(d)
            self.assertTrue(row["terminal"] and row["succeeded_with_errors"])
            self.assertEqual(row["last_phase"], "running")
            self.assertEqual((row["first_error"], row["last_error"]),
                             ("12:00:01.012", "12:01:02.345"))
            self.assertNotIn("private", json.dumps(row))

    def test_concurrent_start_rejected_by_project_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = mcp_cli.build_parser().parse_args(["start"])
            root = Path(tmp)
            original = mcp_cli.start_service

            def contender(*_):
                return original(root, args)

            with patch.object(mcp_cli, "launch_once", side_effect=contender) as launch:
                result = original(root, args)
            self.assertEqual(result["error"], "startup_lock_unavailable")
            launch.assert_called_once()

    def test_foreign_service_never_claimed(self):
        child = Mock(pid=12)
        child.poll.return_value = None
        other = {"state": "idle", "idle": True, "pid": 13}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_CONNECTION": ""}),
            patch.object(mcp_cli, "service_probe", side_effect=[{"state": "offline"}, other]),
            patch.object(mcp_cli, "belongs_to_launcher", return_value=False),
            patch.object(mcp_cli.subprocess, "Popen", return_value=child),
        ):
            rc, out = self._run_cli(["--project", tmp, "start"])
            self.assertEqual(rc, 2)
            self.assertEqual(json.loads(out)["error"], "instance_changed")
            self.assertFalse(json.loads(out)["started"])
            child.terminate.assert_not_called()

    def test_start_blocks_underprivileged_nte_launcher_before_popen(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_CONNECTION": ""}),
            patch.object(mcp_cli.sys, "platform", "win32"),
            patch.object(mcp_cli, "service_probe", return_value={"state": "offline"}),
            patch.object(mcp_cli, "input_permissions", return_value={
                "target_pid": 123, "target_elevated": True, "service_elevated": False,
                "ready": False,
            }) as inspect,
            patch.object(mcp_cli.subprocess, "Popen", side_effect=AssertionError("wrong token")),
        ):
            marker = Path(tmp) / "src/interaction/NTEInteraction.py"
            marker.parent.mkdir(parents=True)
            marker.touch()
            rc, out = self._run_cli(["--project", tmp, "start"])
            data = json.loads(out)
            self.assertEqual(rc, 2)
            self.assertFalse(data["started"] or data["submitted"])
            self.assertEqual(data["next"], "use_authorized_elevated_launcher")
            inspect.assert_called_once_with(os.getpid(), "HTGame.exe")
            self.assertFalse((Path(tmp) / "logs/mcp/.startup.pid").exists())

    def test_start_plan_is_read_only_and_requires_one_known_target(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_CONNECTION": ""}),
            patch.object(mcp_cli, "service_probe", return_value={"state": "offline"}),
            patch.object(mcp_cli.subprocess, "Popen") as spawn,
        ):
            args = ["--project", tmp, "start", "--check-only", "--target-exe", "Game.exe"]
            for perm in (
                {"ready": False, "reason": "token_unavailable"},
                {"ready": False, "reason": "target_not_unique", "matches": 0},
                {"ready": False, "reason": "target_not_unique", "matches": 2},
                {"ready": True, "target_pid": 51, "target_elevated": False,
                 "service_elevated": False},
            ):
                with patch.object(mcp_cli, "input_permissions", return_value=perm):
                    rc, out = self._run_cli(args)
                    result = json.loads(out)
                    self.assertEqual(rc, 0 if perm["ready"] else 2)
                    expected_next = "start_here" if perm["ready"] else "verify_window"
                    self.assertEqual(result["next"], expected_next)
                    self.assertFalse(result["started"] or result["submitted"])
            spawn.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_nte_launcher_plan_can_explicitly_start_without_game_input(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(mcp_cli.config_guard, "snapshot", side_effect=AssertionError),
            patch.dict(os.environ, {"MCP_CONNECTION": ""}),
            patch.object(mcp_cli.sys, "platform", "win32"),
            patch.object(mcp_cli, "service_probe", return_value={"state": "offline"}),
            patch.object(mcp_cli, "input_permissions", side_effect=AssertionError),
            patch.object(mcp_cli.subprocess, "Popen", side_effect=AssertionError),
        ):
            marker = Path(tmp) / "src/interaction/NTEInteraction.py"
            marker.parent.mkdir(parents=True)
            marker.touch()
            rc, out = self._run_cli(["--project", tmp, "start", "--check-only", "--no-game-input"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["next"], "start_here")

    def test_start_verifies_child_permissions_and_keeps_receipt_if_target_changes(self):
        child = Mock(pid=44)
        child.poll.return_value = None
        ready = {"state": "idle", "idle": True, "pid": 45, "process_start_time": 4.5,
                 "submitted": False}
        before = {"ready": True, "target_pid": 123, "target_elevated": True,
                  "service_elevated": True}
        for after, error in (
            (before, None), ({**before, "target_pid": 456}, "target_pid_changed"),
            ({**before, "service_elevated": False, "ready": False}, "input_permissions_failed"),
        ):
            with (
                self.subTest(after=after), tempfile.TemporaryDirectory() as tmp,
                patch.dict(os.environ, {"MCP_CONNECTION": ""}),
                patch.object(mcp_cli, "service_probe", side_effect=[{"state": "offline"}, ready]),
                patch.object(mcp_cli, "belongs_to_launcher", return_value=True),
                patch.object(mcp_cli, "input_permissions", side_effect=[before, after]) as check,
                patch.object(mcp_cli.subprocess, "Popen", return_value=child) as spawn,
            ):
                rc, out = self._run_cli(["--project", tmp, "start", "--target-exe", "Game.exe"])
                result = json.loads(out)
                self.assertEqual(rc, 2 if error else 0)
                self.assertEqual(result.get("error"), error)
                self.assertTrue(result["started"])
                self.assertFalse(result["submitted"])
                self.assertEqual([c.args[0] for c in check.call_args_list], [os.getpid(), 45])
                self.assertEqual(result["input_permissions"], after)
                receipt = Path(tmp) / "logs/mcp/.started.json"
                self.assertEqual(json.loads(receipt.read_bytes())["pid"], 45)
                spawn.assert_called_once()

    def test_start_existing_mismatch_is_not_replaced(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(mcp_cli, "service_probe", return_value={
                "state": "idle", "idle": True, "pid": 52, "submitted": False,
            }),
            patch.object(mcp_cli, "input_permissions", return_value={"ready": False}) as check,
            patch.object(mcp_cli.subprocess, "Popen") as spawn,
        ):
            rc, out = self._run_cli(["--project", tmp, "start", "--target-exe", "Game.exe"])
            self.assertEqual(rc, 2)
            self.assertFalse(json.loads(out)["started"])
            check.assert_called_once_with(52, "Game.exe")
            spawn.assert_not_called()

    def test_start_only_once(self):
        offline = {"state": "offline"}
        ready = {"state": "idle", "idle": True, "pid": 45, "submitted": False}
        child = Mock(pid=44)
        child.poll.return_value = None
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_CONNECTION": ""}),
            patch.object(mcp_cli, "service_probe", side_effect=[offline, ready, ready]),
            patch.object(mcp_cli, "belongs_to_launcher", return_value=True),
            patch.object(mcp_cli.subprocess, "Popen", return_value=child) as launch,
        ):
            for first in (True, False):
                rc, out = self._run_cli(["--project", tmp, "start"])
                data = json.loads(out)
                self.assertEqual(rc, 0)
                self.assertEqual(data["pid"], 45)
                self.assertIs(data["started"], first)
                self.assertFalse(data["submitted"])
            launch.assert_called_once()
            self.assertEqual(launch.call_args.kwargs["cwd"], Path(tmp).resolve())

    def test_no_launch_if_uncertain(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(mcp_cli.subprocess, "Popen") as spawn,
        ):
            for state in ("busy", "unconfirmed", "unavailable"):
                probe = {"state": state, "idle": False, "submitted": False}
                with patch.object(mcp_cli, "service_probe", return_value=probe):
                    rc, out = self._run_cli(["--project", tmp, "start"])
                    self.assertNotEqual(rc, 0)
                    self.assertFalse(json.loads(out)["started"])
            spawn.assert_not_called()

    def test_start_failure_and_exit(self):
        child = Mock(pid=42)
        child.poll.return_value = 7
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_CONNECTION": ""}),
            patch.object(mcp_cli, "service_probe", return_value={"state": "offline"}),
            patch.object(
                mcp_cli.subprocess, "Popen", side_effect=[PermissionError("secret"), child]
            ),
        ):
            for reason in ("launch_failed", "process_exited"):
                rc, out = self._run_cli(["--project", tmp, "start"])
                self.assertEqual(rc, 2)
                self.assertEqual(json.loads(out)["error"], reason)
                self.assertNotIn("secret", out)

    def test_pid_reuse_requires_proof_of_later_creation(self):
        psutil = Mock(Error=RuntimeError)
        process = psutil.Process.return_value
        with (
            patch.dict("sys.modules", {"psutil": psutil}),
            patch.object(mcp_cli, "is_pid_alive", return_value=True),
        ):
            process.create_time.return_value = 300
            self.assertFalse(mcp_cli.recorded_process_alive(42, 100))
            for stamp in (None, 0, "100", 300, 301):
                self.assertTrue(mcp_cli.recorded_process_alive(42, stamp))
            process.create_time.side_effect = PermissionError()
            self.assertTrue(mcp_cli.recorded_process_alive(42, 100))

    def test_timeout_blocks_another_launch(self):
        child = Mock(pid=42)
        child.poll.return_value = None
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_CONNECTION": ""}),
            patch.object(mcp_cli, "service_probe", return_value={"state": "offline"}),
            patch.object(mcp_cli, "is_pid_alive", return_value=True),
            patch.object(mcp_cli.time, "monotonic", side_effect=[0, 60]),
            patch.object(mcp_cli.subprocess, "Popen", return_value=child) as launch,
        ):
            for reason in ("startup_timeout", "startup_pending"):
                rc, out = self._run_cli(["--project", tmp, "start"])
                self.assertEqual(rc, 2)
                self.assertEqual(json.loads(out)["error"], reason)
            launch.assert_called_once()
            child.terminate.assert_not_called()

    def test_guide_flags_only_requested_log_without_releasing_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "logs/mcp/abc"
            run.mkdir(parents=True)
            log = run / "run.log"
            log.write_text("private PostMessage failed for message 0x100: (5, denied)\n")
            client = Mock(connection={"pid": 7})
            client.tools.return_value = ["get_run_status"]
            client.call.return_value = {"run_id": "abc", "state": "running"}
            with patch.object(mcp_cli, "load_mcpx", return_value=client):
                rc, out = self._run_cli(["--project", tmp, "guide", "--run-id", "abc"])
            self.assertEqual(rc, 3)
            self.assertFalse(json.loads(out)["idle"])
            self.assertEqual(json.loads(out)["log_alerts"], ["input_access_denied"])
            self.assertNotIn("private", out)
            client.call.assert_called_once_with("get_run_status", {"run_id": "abc"})
            log.write_bytes(b"PostMessage failed (5," + b"x" * 65536
                            + b"Selected capture method is not supported")
            self.assertEqual(mcp_cli.log_alerts(log), ["capture_unsupported"])
            self.assertEqual(mcp_cli.log_alerts(run / "missing"), None)
            with patch.object(Path, "open", side_effect=PermissionError):
                self.assertIsNone(mcp_cli.log_alerts(log))

    def test_doctor_does_not_contact_or_start_service(self):
        with (
            patch.object(mcp_cli, "load_mcpx") as connect,
            patch.object(mcp_cli, "start_service") as start,
            patch("importlib.util.find_spec", side_effect=lambda name: name != "psutil"),
        ):
            rc, out = self._run_cli(["doctor", "online"])
            self.assertEqual((rc, json.loads(out)["missing"]), (0, []))
            rc, out = self._run_cli(["doctor", "start"])
            self.assertEqual((rc, json.loads(out)["missing"]), (2, ["psutil"]))
            self.assertTrue(json.loads(out)["hints"])
            connect.assert_not_called()
            start.assert_not_called()

    def test_doctor_reports_wrong_interpreter(self):
        for mode, package in (("online", "ok-script"), ("desktop", "ok-use")):
            with patch("importlib.util.find_spec", return_value=None):
                rc, out = self._run_cli(["doctor", mode])
            self.assertEqual(rc, 2)
            self.assertEqual(json.loads(out)["missing"], [package])
            self.assertTrue(json.loads(out)["hints"])

    def test_desktop_does_not_require_host(self):
        with patch("importlib.util.find_spec", side_effect=lambda name: name == "ok_use"):
            rc, out = self._run_cli(["doctor", "desktop"])
        self.assertEqual((rc, json.loads(out)["missing"]), (0, []))

    def test_guide_separates_unverified_records_and_current_tasks(self):
        runs = dict(active_runs=[{"run_id": "old"}], historical_runs=[], unknown_runs=[],
                    latest_run={"run_id": "old", "status": "running"})
        offline = mcp_cli.guidance({"mcp_error": "no_live_instance"}, runs, None, False)
        self.assertEqual(offline["active_ids"], [])
        self.assertEqual(offline["unverified_ids"], ["old"])
        self.assertFalse(offline["idle"])
        live = {"mcp_reachable": True, "connection": {"pid": 7}}
        busy = mcp_cli.guidance(live, runs, None, False)
        self.assertEqual(busy["active_ids"], ["old"])
        self.assertEqual(busy["unverified_ids"], [])
        self.assertEqual(busy["next"], "wait")
        runs.update(active_runs=[], requested_status="succeeded")
        done = mcp_cli.guidance(live, runs, "one", True)
        self.assertEqual(done["next"], "verify_result")
        self.assertEqual(done["run_id"], "one")
        self.assertEqual(done["latest_record"]["run_id"], "old")
        self.assertFalse(done["submitted"])

    def test_recover_search_does_not_claim_or_resubmit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(mcp_cli, "load_mcpx") as connect:
            def save(rid, created, status):
                directory = Path(tmp, "logs/mcp", rid)
                directory.mkdir(parents=True)
                data = dict(run_id=rid, state=status, phase="running", created_at=created,
                            operation="run_task", result="private", error="private")
                (directory / "status.json").write_text(json.dumps(data))

            save("base", 10, "succeeded")
            save("second", 12, "running")
            save("first", 11, "succeeded")
            args = ["--project", tmp, "recover"]
            rc, raw = self._run_cli(args + ["--after", "base"])
            result = json.loads(raw)
            self.assertEqual(rc, 0)
            self.assertEqual([r["run_id"] for r in result["candidates"]], ["first", "second"])
            self.assertIsNone(result["run_id"])
            self.assertFalse(result["submitted"])
            self.assertNotIn("private", raw)
            self.assertNotIn("idle", result)
            rc, raw = self._run_cli(args + ["--run-id", "first"])
            self.assertEqual(json.loads(raw)["next"], "review_result")
            rc, raw = self._run_cli(args + ["--run-id", "second"])
            self.assertEqual(json.loads(raw)["next"], "verify_online")
            self.assertEqual(self._run_cli(args + ["--after", "missing"])[0], 2)
            self.assertEqual(self._run_cli(args + ["--after", "second"])[0], 2)
            save("tie", 12, "failed")
            rc, raw = self._run_cli(args + ["--run-id", "tie"])
            self.assertEqual(json.loads(raw)["next"], "inspect_failure")
            with patch.object(Path, "iterdir", side_effect=OSError("private")):
                rc, raw = self._run_cli(args + ["--after", "base"])
                self.assertEqual(rc, 2)
                self.assertNotIn("private", raw)
            self.assertEqual(self._run_cli(args + ["--after", "second"])[0], 2)
            self.assertEqual(self._run_cli(args + ["--run-id", "missing"])[0], 2)
            save("invalid", 13, "private")
            rc, raw = self._run_cli(args + ["--run-id", "invalid"])
            self.assertEqual(rc, 2)
            self.assertNotIn("private", raw)
            connect.assert_not_called()

    def test_guide_no_submission(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "logs/mcp").mkdir(parents=True)
            for status, code, action in [
                ("running", 3, "wait"), ("succeeded", 0, "verify_result"),
                ("failed", 4, "inspect_failure"), ("bad", 2, "inspect_records"),
            ]:
                client = Mock(connection={"pid": 7, "token": "hidden"})
                client.tools.return_value = ["get_run_status"]
                client.call.return_value = {"run_id": "abc", "state": status}
                with patch.object(mcp_cli, "load_mcpx", return_value=client):
                    rc, out = self._run_cli(["--project", tmp, "guide", "--run-id", "abc"])
                self.assertEqual(rc, code)
                self.assertEqual(json.loads(out)["next"], action)
                self.assertNotIn("hidden", out)
                client.call.assert_called_once_with("get_run_status", {"run_id": "abc"})

    def test_guide_waits_for_startup_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "logs/mcp").mkdir(parents=True)
            client = Mock(connection={"pid": 7})
            client.tools.return_value = ["get_run_status"]
            with (
                patch.object(
                    mcp_cli, "load_mcpx", side_effect=[SystemExit("no_live_instance"), client]
                ),
                patch.object(mcp_cli.time, "sleep"),
            ):
                rc, out = self._run_cli(["--project", tmp, "guide", "--wait-ready", "15"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["next"], "verify_window")
            client.call.assert_not_called()

    def _run_cli(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = mcp_cli.main(argv)
        return rc, buf.getvalue()

    def test_safe_url_strips_tokens_and_userinfo(self):
        self.assertEqual(
            mcp_cli.safe_url("http://user:secret@127.0.0.1:8765/mcp?token=abc#frag"),
            "http://127.0.0.1:8765/mcp",
        )
        self.assertEqual(
            mcp_cli.safe_url("http://127.0.0.1:8766/sse?auth=xyz"),
            "http://127.0.0.1:8766/sse",
        )
        self.assertEqual(mcp_cli.safe_url(""), "<missing>")
        self.assertEqual(mcp_cli.safe_url(None), "<missing>")

    def test_extract_run_id_handles_direct_and_wrapped_payload(self):
        self.assertEqual(mcp_cli.extract_run_id({"run_id": "r-1"}), "r-1")
        wrapped = {"text": json.dumps({"run_id": "r-2", "status": "queued"})}
        self.assertEqual(mcp_cli.extract_run_id(wrapped), "r-2")
        self.assertIsNone(mcp_cli.extract_run_id({"text": "not json"}))

    def test_screenshot_summary_adds_provenance_and_sanitizes_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shot_file = tmp_path / "logs" / "mcp" / "observations" / "frame.png"
            raw = {
                "text": json.dumps(
                    {
                        "path": str(shot_file),
                        "width": 1920,
                        "height": 1080,
                        "cached": False,
                        "base64": "SHOULD_NOT_LEAK",
                    }
                )
            }
            summary = mcp_cli.screenshot_summary(raw, root=str(tmp_path))
            self.assertEqual(
                summary,
                {
                    "path": "logs/mcp/observations/frame.png",
                    "width": 1920,
                    "height": 1080,
                    "cached": False,
                    "provenance": "ok-script-mcp",
                },
            )
            self.assertNotIn("base64", summary)

    def test_filter_tasks_json_array_and_blocks(self):
        arr = {"text": json.dumps([{"id": "AnomalyTask"}, {"id": "DailyTask"}])}
        out = mcp_cli.filter_tasks(arr, "anomaly")
        self.assertEqual(json.loads(out["text"]), [{"id": "AnomalyTask"}])

        blocks = {"text": '{"id": "Alpha"}\n{"id": "Beta"}'}
        out2 = mcp_cli.filter_tasks(blocks, "beta")
        self.assertIn("Beta", out2["text"])
        self.assertNotIn("Alpha", out2["text"])

    def test_preflight_and_assert_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mcp_dir = tmp_path / "logs" / "mcp"
            mcp_dir.mkdir(parents=True)
            (mcp_dir / "connection.json").write_text(
                json.dumps(
                    {"pid": os.getpid(), "url": "http://127.0.0.1:8765/mcp?token=TOP_SECRET"}
                ),
                encoding="utf-8",
            )
            (tmp_path / "uv.lock").write_text(
                'name = "ok-script"\nversion = "3.0.18"\n', encoding="utf-8"
            )

            rc, out = self._run_cli(["--project", str(tmp_path), "preflight"])
            self.assertEqual(rc, 0)
            self.assertNotIn("TOP_SECRET", out)
            data = json.loads(out)
            self.assertTrue(data["connection"]["pid_alive"])
            self.assertEqual(data["connection"]["url"], "http://127.0.0.1:8765/mcp")
            self.assertEqual(data["ok_script"]["version"], "3.0.18")
            self.assertTrue(data["ready_for_baseline"])

            run_dir = mcp_dir / "run_001"
            run_dir.mkdir()
            (run_dir / "status.json").write_text(
                json.dumps({"run_id": "run_001", "status": "running"}),
                encoding="utf-8",
            )

            rc_busy, busy_out = self._run_cli(["--project", str(tmp_path), "assert-idle"])
            self.assertEqual(rc_busy, 2)
            busy_data = json.loads(busy_out)
            self.assertFalse(busy_data["idle"])
            self.assertEqual(busy_data["active_runs"], [{"run_id": "run_001", "status": "running"}])

            (run_dir / "status.json").write_text(
                json.dumps({"run_id": "run_001", "status": "succeeded"}),
                encoding="utf-8",
            )
            rc_idle, idle_out = self._run_cli(["--project", str(tmp_path), "assert-idle"])
            self.assertEqual(rc_idle, 0)
            self.assertTrue(json.loads(idle_out)["idle"])

    def test_wait_with_stall_detection_exits_early(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir = tmp_path / "logs" / "mcp" / "run_stuck"
            run_dir.mkdir(parents=True)
            (run_dir / "run.log").write_text("line1\nline2 stuck here\n", encoding="utf-8")

            class FakeMcp:
                def call(self, tool, args):
                    assert tool == "get_run_status"
                    return {"status": "running", "run_id": "run_stuck"}

            clock = [0.0]

            def fake_monotonic():
                return clock[0]

            def fake_sleep(sec):
                clock[0] += sec

            res = mcp_cli.wait_with_stall_detection(
                FakeMcp(),
                str(tmp_path),
                "run_stuck",
                timeout=600,
                stall_timeout=30,
                poll_interval=10,
                sleep_fn=fake_sleep,
                monotonic_fn=fake_monotonic,
            )
            self.assertTrue(res["stalled"])
            self.assertFalse(res["timed_out"])
            self.assertEqual(res["status"], "running")
            self.assertNotIn("line2 stuck here", json.dumps(res))
            self.assertEqual(clock[0], 30)

    def test_audit_does_not_turn_runtime_or_permission_failures_into_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "logs/mcp/run_one"
            d.mkdir(parents=True)
            (d / "run.log").write_text("PostMessage failed (5, secret)\n")
            for state, expected in (("running", "verify_online"),
                                    ("succeeded", "verify_input_permissions")):
                record = {"run_id": d.name, "state": state, "created_at": 3, "finished_at": 7}
                (d / "status.json").write_text(json.dumps(record))
                row = mcp_cli.audit_record(d)
                self.assertEqual(row["next"], expected)
                self.assertEqual(row["counts"]["input_access_denied"], 1)
            (d / "status.json").write_text('{"run_id":"other","state":"succeeded"}')
            self.assertEqual(mcp_cli.audit_record(d)["next"], "inspect_records")
            self.assertEqual(self._run_cli(["--project", tmp, "audit", d.name])[0], 2)

    def test_audit_scans_early_errors_without_exposing_log_or_claiming_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "logs/mcp/demo"
            d.mkdir(parents=True)
            status = {"run_id": "demo", "state": "failed", "phase": "preparing"}
            (d / "status.json").write_text(json.dumps(status))
            (d / "run.log").write_text(
                "Selected capture method is not supported SECRET\n" + "x" * 70000
            )
            with patch.object(mcp_cli, "load_mcpx", side_effect=AssertionError):
                rc, out = self._run_cli(["--project", tmp, "audit", "demo"])
            self.assertEqual(rc, 2)
            self.assertNotIn("SECRET", out)
            data = json.loads(out)
            self.assertFalse(data["submitted"])
            self.assertNotIn("idle", data)
            self.assertEqual(data["runs"][0]["next"], "verify_preparing_and_idle")
            status["phase"] = "running"
            (d / "status.json").write_text(json.dumps(status))
            self.assertEqual(mcp_cli.audit_record(d)["next"], "inspect_failure")

    def test_retro_init_generates_sanitized_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mcp_dir = tmp_path / "logs" / "mcp"
            run_dir = mcp_dir / "run_999"
            run_dir.mkdir(parents=True)
            (mcp_dir / "connection.json").write_text(
                json.dumps({"pid": os.getpid(), "url": "http://127.0.0.1:8765/mcp?token=LEAK_ME"}),
                encoding="utf-8",
            )
            (run_dir / "status.json").write_text(
                json.dumps({"run_id": "run_999", "status": "succeeded"}),
                encoding="utf-8",
            )
            (run_dir / "run.log").write_text(
                "开始执行战斗流程\nleft_click Labels.claim_icon\n",
                encoding="utf-8",
            )

            rc, out = self._run_cli(
                [
                    "--project",
                    str(tmp_path),
                    "retro-init",
                    "--topic",
                    "anomaly-claim",
                    "--run-id",
                    "run_999",
                ]
            )
            self.assertEqual(rc, 0)
            info = json.loads(out)
            retro_file = tmp_path / info["path"]
            self.assertTrue(retro_file.is_file())
            content = retro_file.read_text(encoding="utf-8")
            self.assertNotIn("LEAK_ME", content)
            self.assertIn("run_999", content)
            self.assertIn("succeeded", content)
            self.assertNotIn("left_click Labels.claim_icon", content)
            self.assertIn("logs/mcp/run_999/run.log", content)

    def _project(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        directory = root / "logs" / "mcp"
        directory.mkdir(parents=True)
        client = Mock()
        client.connection = {
            "pid": 41,
            "process_start_time": 100,
            "pid_alive": True,
            "url": "http://127.0.0.1:8765/mcp",
        }
        client.tools.return_value = ["get_run_status"]
        self.enterContext(patch.object(mcp_cli, "load_mcpx", return_value=client))
        return directory, client, ["--project", str(root)]

    def _nte_project(self):
        directory, client, args = self._project()
        root = directory.parents[1]
        marker = root / "src/interaction/NTEInteraction.py"
        marker.parent.mkdir(parents=True)
        marker.touch()
        (root / "entry.py").write_text("pass")
        frame = directory / "frame.png"
        frame.write_bytes(b"frame")
        client.call.side_effect = lambda tool, *a, **kw: (
            {"path": str(frame), "cached": False, "width": 1920, "height": 1080}
            if tool == "screenshot" else {"run_id": "new", "state": "queued"}
        )
        self.enterContext(patch.object(mcp_cli.sys, "platform", "win32"))
        return client, args

    def test_nte_submission_denies_input_before_capture(self):
        client, args = self._nte_project()
        denied = {"target_pid": 11, "service_elevated": False, "target_elevated": True,
                  "ready": False}
        for command in (["run-task", "entry.py", "--force"], ["run-code", "entry.py"],
                        ["call", "run_task"], ["call", "run_code"]):
            with self.subTest(command=command), patch.object(
                mcp_cli, "input_permissions", return_value=denied
            ) as check:
                rc, out = self._run_cli(args + command)
                self.assertEqual(rc, 2)
                self.assertFalse(json.loads(out)["submitted"])
                self.assertEqual(json.loads(out)["input_permissions"], denied)
                check.assert_called_once_with(41, "HTGame.exe")
                client.call.assert_not_called()

    def test_explicit_input_target_is_checked_outside_nte(self):
        directory, client, args = self._project()
        (directory / "probe.py").write_text("pass")
        with patch.object(mcp_cli, "input_permissions", return_value={
            "ready": False, "reason": "target_not_unique", "matches": 0,
        }) as check:
            rc, out = self._run_cli(args + [
                "run-code", "logs/mcp/probe.py", "--target-exe", "Game.exe",
            ])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["reason"], "input_permissions_failed")
        check.assert_called_once_with(41, "Game.exe")
        client.call.assert_not_called()

    def test_nte_submission_rechecks_target_after_capture(self):
        client, args = self._nte_project()
        ready = {"ready": True, "target_pid": 11}
        for after in (
            {"ready": False, "reason": "token_unavailable"},
            {"ready": False, "reason": "target_not_unique", "matches": 2},
            {"ready": True, "target_pid": 12},
            ready,
        ):
            with self.subTest(after=after), patch.object(
                mcp_cli, "input_permissions", side_effect=[ready, after]
            ):
                client.call.reset_mock()
                rc, out = self._run_cli(args + ["run-task", "entry.py"])
                self.assertEqual(rc, 0 if after == ready else 2)
                calls = [c.args[0] for c in client.call.call_args_list]
                if after == ready:
                    self.assertEqual(calls, ["screenshot", "run_task"])
                else:
                    self.assertFalse(json.loads(out)["submitted"])
                    self.assertEqual(calls, ["screenshot"])

    def test_nte_observation_and_launcher_do_not_require_game_permissions(self):
        client, args = self._nte_project()
        with patch.object(mcp_cli, "input_permissions", side_effect=AssertionError):
            for command in (["warmup"], ["shot"], ["run-code", "entry.py", "--no-game-input"],
                            ["run-task", "entry.py", "--no-game-input"]):
                with self.subTest(command=command):
                    rc, _ = self._run_cli(args + command)
                    self.assertEqual(rc, 0)
        self.assertEqual([c.args[0] for c in client.call.call_args_list],
                         ["screenshot"] * 3 + ["run_code", "screenshot", "run_task"])

    def test_done_does_not_hide_another_run(self):
        """A finished target cannot release a window owned by another run."""
        directory, client, args = self._project()
        (directory / "busy").mkdir()
        (directory / "busy" / "status.json").write_text('{"run_id":"busy","state":"running"}')
        client.call.side_effect = lambda tool, p: {
            **p,
            "state": "succeeded" if p["run_id"] == "done" else "stopping",
        }
        rc, out = self._run_cli(args + ["assert-idle", "--check-mcp", "--run-id", "done"])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["active_runs"], [{"run_id": "busy", "status": "stopping"}])

    def test_guarded_submission_checks_actual_client_and_latest_record(self):
        """A stale handoff must not submit to a replacement service or after a new job."""
        directory, client, args = self._project()
        client.connection["pid"] = 41
        (directory.parents[1] / "task.py").write_text("pass")
        (directory / "probe.py").write_text("pass")
        (directory / "done").mkdir()
        (directory / "done" / "status.json").write_text('{"run_id":"done","state":"succeeded"}')
        for command in (["run-task", "task.py"], ["run-code", "logs/mcp/probe.py"]):
            for flags in (
                ["--expected-pid", "42", "--expected-latest", "done"],
                ["--expected-pid", "41", "--expected-latest", "."],
                ["--expected-pid", "41"],
                ["--expected-latest", "done"],
            ):
                with self.subTest(command=command, flags=flags):
                    rc, out = self._run_cli(args + command + flags)
                    self.assertEqual(rc, 2)
                    self.assertFalse(json.loads(out)["submitted"])
                    client.call.assert_not_called()
        client.call.side_effect = [
            {"path": str(directory / "probe.py"), "cached": False, "width": 12, "height": 8},
            {"run_id": "new", "state": "queued"},
        ]
        rc, _ = self._run_cli(args + [
            "run-task", "task.py", "--expected-pid", "41", "--expected-latest", "done"
        ])
        self.assertEqual(rc, 0)
        calls = [c.args[0] for c in client.call.call_args_list]
        self.assertEqual(calls, ["screenshot", "run_task"])

    @patch.object(mcp_cli.time, "sleep")
    def test_warmup_recovers_without_task(self, sleep):
        directory, client, args = self._project()
        path = directory / "frame.png"
        path.write_bytes(b"frame")
        client.connection["pid"] = 41
        client.call.side_effect = [
            mcp_cli.McpError("tool_error"),
            dict(path=str(path), cached=False, width=1920, height=1080),
        ]
        rc, out = self._run_cli(args + ["warmup"])
        report = json.loads(out)
        self.assertEqual(rc, 0)
        self.assertTrue(report["capture_ready"])
        self.assertFalse(report["submitted"])
        self.assertEqual(report["attempts"], 2)
        sleep.assert_called_once_with(0.5)

    @patch.object(mcp_cli.time, "sleep")
    def test_invalid_capture_blocks_submission(self, sleep):
        directory, client, args = self._project()
        path = directory / "task.py"
        path.write_text("pass")
        frame = dict(path=str(path), cached=False, width=1920, height=1080)
        for change in (dict(cached=True), dict(width=0), dict(path=""), dict(cached=None)):
            client.call.reset_mock()
            client.call.return_value = dict(frame, **change)
            rc, out = self._run_cli(args + ["run-task", str(path)])
            self.assertEqual(rc, 2)
            self.assertFalse(json.loads(out)["submitted"])
            self.assertEqual([c.args[0] for c in client.call.call_args_list], ["screenshot"] * 3)

    def test_handoff_changes_during_capture(self):
        directory, client, args = self._project()
        path = directory / "task.py"
        path.write_text("pass")
        client.connection["pid"] = 41

        def capture(*args, **kwargs):
            (directory / "new").mkdir()
            (directory / "new/status.json").write_text('{"run_id":"new","state":"succeeded"}')
            return dict(path=str(path), cached=False, width=1920, height=1080)

        client.call.side_effect = capture
        rc, out = self._run_cli(args + [
            "run-task", str(path), "--expected-pid", "41", "--expected-latest", ".",
        ])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["reason"], "handoff_mismatch")
        client.call.assert_called_once()

    def test_all_submissions_blocked_when_busy(self):
        """The generic tool call must not bypass the same check as the shortcuts."""
        directory, client, args = self._project()
        (directory / "busy").mkdir()
        (directory / "busy" / "status.json").write_text('{"run_id":"busy","state":"queued"}')
        client.call.return_value = {"run_id": "busy", "state": "running"}
        (directory / "probe.py").write_text("pass")
        (directory.parents[1] / "task.py").write_text("pass")
        for cmd in [["call", name] for name in ("run_code", "run_task", "reload_tasks")] + [
            ["run-task", "task.py", "--force"],
            ["run-code", "logs/mcp/probe.py"],
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self._run_cli(args + cmd)[0], 2)
        self.assertEqual({c.args[0] for c in client.call.call_args_list}, {"get_run_status"})

    def test_only_verified_older_records_are_historical(self):
        """Local evidence alone cannot retire an interrupted run."""
        directory, client, args = self._project()
        (directory / "old").mkdir()
        path = directory / "old" / "status.json"
        path.write_text('{"run_id":"old","created_at":99,"state":"running"}')
        self.assertEqual(self._run_cli(args + ["assert-idle"])[0], 2)
        rc, out = self._run_cli(args + ["assert-idle", "--check-mcp"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["historical_runs"][0]["run_id"], "old")
        client.call.assert_not_called()
        path.write_text('{"run_id":"old","created_at":100,"state":"running"}')
        client.call.return_value = {"run_id": "other", "state": "succeeded"}
        self.assertEqual(self._run_cli(args + ["assert-idle", "--check-mcp"])[0], 2)

    def test_invalid_records_and_missing_target_block(self):
        """Unreadable records must not appear idle."""
        directory, _, args = self._project()
        self.assertEqual(self._run_cli(args + ["assert-idle", "--run-id", "missing"])[0], 2)
        (directory / "bad").mkdir()
        for content in [
            "{",
            "[]",
            '{"run_id":"bad","state":"unexpected"}',
            '{"state":"succeeded"}',
        ]:
            (directory / "bad" / "status.json").write_text(content)
            self.assertEqual(self._run_cli(args + ["assert-idle"])[0], 2)

    def test_unreachable_preflight_fails_closed(self):
        """A live PID cannot substitute for a working service."""
        directory, client, args = self._project()
        (directory / "connection.json").write_text(
            json.dumps({"pid": os.getpid(), "url": "http://127.0.0.1:8765/mcp"})
        )
        client.tools.side_effect = RuntimeError("PRIVATE")
        rc, out = self._run_cli(args + ["preflight", "--check-mcp"])
        self.assertEqual(rc, 2)
        self.assertFalse(json.loads(out)["ready_for_baseline"])
        self.assertNotIn("PRIVATE", out)

    def test_wait_exit_codes_and_private_results(self):
        """A failed task or a timeout must not satisfy a shell success check."""
        _, client, args = self._project()
        for state, code in [("succeeded", 0), ("failed", 4), ("cancelled", 4)]:
            client.call.return_value = {"state": state, "run_id": "one", "result": "PRIVATE"}
            rc, out = self._run_cli(args + ["wait", "one"])
            self.assertEqual(rc, code)
            self.assertNotIn("PRIVATE", out)
        with patch.object(
            mcp_cli,
            "wait_with_stall_detection",
            return_value={"stalled": False, "timed_out": True, "status": "running"},
        ):
            self.assertEqual(self._run_cli(args + ["wait", "one"])[0], 3)

    def test_phase_progress_and_timeout(self):
        """A phase transition resets the stall deadline but not the overall budget."""
        directory, client, _ = self._project()
        ticks = [0]
        client.call.side_effect = lambda tool, p: {
            **p,
            "state": "running",
            "phase": "loading" if ticks[0] < 4 else "running",
        }
        result = mcp_cli.wait_with_stall_detection(
            client,
            directory.parents[1],
            "one",
            timeout=9,
            stall_timeout=6,
            poll_interval=4,
            sleep_fn=lambda seconds: ticks.append(ticks.pop() + seconds),
            monotonic_fn=lambda: ticks[0],
        )
        self.assertTrue(result["timed_out"])
        self.assertEqual(ticks, [9])

    def test_direct_task_list_is_filtered(self):
        """Direct arrays and singleton results must honor grep."""
        row = {"task_id": "Alpha"}
        self.assertEqual(mcp_cli.filter_tasks([row, {"task_id": "Beta"}], "alpha"), [row])
        self.assertEqual(mcp_cli.filter_tasks(row, "beta"), [])

    def test_live_server_discovery_and_override_checks(self):
        server_module = Mock()
        self.enterContext(patch.dict("sys.modules", {"ok.core.mcp_server": server_module}))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = {"url": "http://127.0.0.1:8521/mcp", "token": "PRIVATE", "pid": 42}
            with patch.object(server_module, "discover_mcp_servers", return_value=[]) as disc:
                with self.assertRaisesRegex(SystemExit, "no_live_instance"):
                    mcp_cli.live_server(root, artifact_dir="custom/mcp")
                disc.assert_called_once_with(root, artifact_directory="custom/mcp")

            with patch.object(
                server_module, "discover_mcp_servers", return_value=[server, server]
            ):
                with self.assertRaisesRegex(SystemExit, "ambiguous_instances"):
                    mcp_cli.live_server(root)

            other = {**server, "project_directory": str(root.parent)}
            with patch.object(server_module, "discover_mcp_servers", return_value=[other]):
                with self.assertRaisesRegex(SystemExit, "project_mismatch"):
                    mcp_cli.live_server(root)

            valid = {**server, "project_directory": str(root)}
            override = root / "override.json"
            override.write_text("{bad", encoding="utf-8")
            with (
                patch.dict(os.environ, {"MCP_CONNECTION": "override.json"}),
                patch.object(server_module, "discover_mcp_servers", return_value=[valid]),
            ):
                with self.assertRaisesRegex(SystemExit, "invalid_connection_override"):
                    mcp_cli.live_server(root)

            override.write_text(json.dumps({**valid, "token": "WRONG"}), encoding="utf-8")
            with (
                patch.dict(os.environ, {"MCP_CONNECTION": "override.json"}),
                patch.object(server_module, "discover_mcp_servers", return_value=[valid]),
            ):
                with self.assertRaisesRegex(SystemExit, "connection_mismatch"):
                    mcp_cli.live_server(root)


class TestStandaloneTransport(unittest.TestCase):
    """Exercise real CLI dispatch without a project helper, network or desktop."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "logs/mcp").mkdir(parents=True)
        self.server = {"url": "http://127.0.0.1:8521/mcp", "token": "PRIVATE", "pid": 42}
        self.enterContext(patch.object(mcp_cli, "live_server", return_value=self.server))
        self.http = self.enterContext(patch("http.client.HTTPConnection"))
        self.conn = self.http.return_value
        self.requests = []
        self.conn.request.side_effect = self.request
        self.conn.getresponse.side_effect = self.response
        self.result = {"structuredContent": {"result": [{"task_id": "A"}, {"task_id": "B"}]}}
        self.failure = None

    def request(self, method, path, body=None, headers=None):
        self.assertEqual(path, "/mcp")
        self.assertEqual(headers["Authorization"], "Bearer PRIVATE")
        self.requests.append((method, json.loads(body) if body else {}, headers.copy()))

    def response(self):
        method, message, _ = self.requests[-1]
        response = Mock(status=200)
        response.getheader.side_effect = lambda key, default=None: {
            "mcp-session-id": "session",
            "content-type": "application/json",
        }.get(key.lower(), default)
        if method == "DELETE" or "id" not in message:
            response.status = 202
            response.read.return_value = b""
            return response
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if message["method"] == "initialize":
            reply["result"] = {"protocolVersion": "2025-06-18"}
        elif message["method"] == "tools/list":
            reply["result"] = {"tools": [{"name": "get_run_status"}]}
        elif self.failure:
            raise self.failure
        else:
            reply["result"] = self.result
        response.read.return_value = json.dumps(reply).encode()
        return response

    def invoke(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = mcp_cli.main(["--project", str(self.root), *args])
        self.assertNotIn("PRIVATE", out.getvalue())
        return rc, json.loads(out.getvalue())

    def test_preflight_without_project_helper(self):
        rc, result = self.invoke("preflight", "--check-mcp")
        self.assertTrue(result["ready_for_baseline"], result)
        self.assertEqual(rc, 0)
        self.assertEqual(self.http.call_args.args[:2], ("127.0.0.1", 8521))
        self.assertEqual(
            [m.get("method") for _, m, _ in self.requests[:-1]],
            ["initialize", "notifications/initialized", "tools/list"],
        )
        for _, _, headers in self.requests[1:]:
            normalized = {k.lower(): v for k, v in headers.items()}
            self.assertEqual(normalized["mcp-session-id"], "session")
            self.assertEqual(normalized["mcp-protocol-version"], "2025-06-18")
        self.assertEqual(self.requests[-1][0], "DELETE")

    def test_structured_list_and_legacy_text_blocks(self):
        for result in (
            self.result,
            {"content": [{"type": "text", "text": json.dumps({"task_id": i})} for i in ("A", "B")]},
        ):
            with self.subTest(result=result):
                self.result = result
                self.assertEqual(self.invoke("tasks", "--grep", "B"), (0, [{"task_id": "B"}]))

    def test_sse_ignores_notifications_and_matches_request_id(self):
        """Older servers may send progress before the actual reply."""
        stream = io.BytesIO(
            b": heartbeat\n\nid: 1\ndata: \n\n"
            b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
            b'data: {"jsonrpc":"2.0","id":2,\n'
            b'data: "result":{"content":[{"type":"text","text":"[]"}]}}\n\n'
        )
        stream.status = 200
        stream.getheader = lambda *args: "text/event-stream; charset=utf-8"

        def respond():
            if self.requests[-1][1].get("method") == "tools/call":
                return stream
            return self.response()

        self.conn.getresponse.side_effect = respond
        self.assertEqual(self.invoke("tasks"), (0, []))

    def test_redirect_cannot_forward_credentials(self):
        """No follow-up request may carry the token to a redirected location."""
        self.conn.getresponse.side_effect = None
        self.conn.getresponse.return_value = Mock(status=307)
        rc, report = self.invoke("preflight", "--check-mcp")
        self.assertEqual(rc, 2)
        self.assertEqual(report["mcp_error"], "http_307")
        self.assertEqual(len(self.requests), 1)

    def test_bad_response_id_cannot_confirm_idle(self):
        def respond():
            response = self.response()
            if self.requests[-1][1].get("method") == "tools/list":
                response.read.return_value = (
                    b'{"jsonrpc":"2.0","id":99,"result":{"tools":[{"name":"get_run_status"}]}}'
                )
            return response

        self.conn.getresponse.side_effect = respond
        rc, report = self.invoke("assert-idle", "--check-mcp")
        self.assertEqual(rc, 2)
        self.assertFalse(report["idle"])
        self.assertEqual(report["mcp_error"], "unexpected_rpc_response")

    def test_error_response_never_exposes_tool_output(self):
        self.result = {"isError": True, "content": [{"type": "text", "text": "PRIVATE"}]}
        with self.assertRaises(RuntimeError) as error:
            self.invoke("shot")
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertEqual(self.requests[-1][0], "DELETE")

    def test_disconnected_submission_is_not_replayed(self):
        self.failure = ConnectionResetError()
        with self.assertRaises((OSError, RuntimeError)):
            self.invoke("call", "reload_tasks", "{}")
        calls = [m for _, m, _ in self.requests if m.get("method") == "tools/call"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["params"], {"name": "reload_tasks", "arguments": {}})

    def test_pinned_connection_file_change_rejected(self):
        conn_file = self.root / "logs" / "mcp" / "connection.json"
        conn_file.write_text(json.dumps(self.server), encoding="utf-8")
        pinned = {**self.server, "connection_file": str(conn_file)}
        with patch.object(mcp_cli, "live_server", return_value=pinned):
            conn_file.write_text(json.dumps({**self.server, "token": "OTHER"}), encoding="utf-8")
            rc, report = self.invoke("preflight", "--check-mcp")
        self.assertEqual(rc, 2)
        self.assertEqual(report["mcp_error"], "connection_changed")
        self.assertEqual(self.requests, [])

    def test_wait_budget_and_args_file_prevalidation(self):
        ticks = [0.0]

        def slow_status(tool, p, **kw):
            self.assertEqual(tool, "get_run_status")
            self.assertLessEqual(kw.get("timeout", 0), 5.0)
            ticks[0] += 6.0
            raise TimeoutError("request_timeout")

        fake_client = Mock()
        fake_client.call.side_effect = slow_status
        res = mcp_cli.wait_with_stall_detection(
            fake_client,
            self.root,
            "run_1",
            timeout=5,
            stall_timeout=0,
            poll_interval=2,
            sleep_fn=lambda s: ticks.__setitem__(0, ticks[0] + s),
            monotonic_fn=lambda: ticks[0],
        )
        self.assertTrue(res["timed_out"])
        self.assertEqual(fake_client.call.call_count, 1)

        args_file = self.root / "payload.json"
        args_file.write_text('{"run_id":"r-1"}', encoding="utf-8-sig")
        with patch.object(mcp_cli, "load_mcpx") as mock_load:
            for bad_cmd in (
                ["call", "get_run_status", "{bad"],
                ["call", "get_run_status", "[]"],
                ["call", "get_run_status", "{}", "--args-file", "payload.json"],
                ["run-task", "missing.py"],
                ["run-code", "missing.py"],
            ):
                with self.subTest(bad_cmd=bad_cmd):
                    with contextlib.redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit) as ctx:
                            mcp_cli.main(["--project", str(self.root)] + bad_cmd)
                    self.assertEqual(ctx.exception.code, 2)
            mock_load.assert_not_called()

        self.result = {"structuredContent": {"run_id": "r-1", "state": "succeeded"}}
        rc, out = self.invoke("call", "get_run_status", "--args-file", "payload.json")
        self.assertEqual(rc, 0)
        self.assertEqual(out["run_id"], "r-1")

        self.result = {"structuredContent": {"run_id": "other", "state": "succeeded"}}
        with self.assertRaisesRegex(SystemExit, "mismatched run_id"):
            mcp_cli.main(
                ["--project", str(self.root), "call", "get_run_status", '{"run_id":"r-1"}']
            )

        long_topic = "anomaly\nclaim-" + ("x" * 100)
        rc2, out2 = self.invoke("retro-init", "--topic", long_topic)
        self.assertEqual(rc2, 0)
        retro_path = self.root / out2["path"]
        self.assertLessEqual(len(retro_path.stem), 80)
        self.assertNotIn("\n", retro_path.read_text(encoding="utf-8").splitlines()[0])


if __name__ == "__main__":
    unittest.main()
