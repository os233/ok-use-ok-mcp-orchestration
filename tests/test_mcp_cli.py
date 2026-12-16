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

    def tearDown(self):
        os.chdir(self._orig_cwd)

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
            "process_start_time": 100,
            "pid_alive": True,
            "url": "http://127.0.0.1:8765/mcp",
        }
        client.tools.return_value = ["get_run_status"]
        self.enterContext(patch.object(mcp_cli, "load_mcpx", return_value=client))
        return directory, client, ["--project", str(root)]

    def test_done_does_not_hide_another_run(self):
        """A finished target cannot release a window owned by another run."""
        directory, client, args = self._project()
        (directory / "busy").mkdir()
        (directory / "busy" / "status.json").write_text('{"state":"running"}')
        client.call.side_effect = lambda tool, p: {
            **p,
            "state": "succeeded" if p["run_id"] == "done" else "stopping",
        }
        rc, out = self._run_cli(args + ["assert-idle", "--check-mcp", "--run-id", "done"])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out)["active_runs"], [{"run_id": "busy", "status": "stopping"}])

    def test_all_submissions_blocked_when_busy(self):
        """The generic tool call must not bypass the same check as the shortcuts."""
        directory, client, args = self._project()
        (directory / "busy").mkdir()
        (directory / "busy" / "status.json").write_text('{"state":"queued"}')
        client.call.return_value = {"run_id": "busy", "state": "running"}
        (directory / "probe.py").write_text("pass")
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
        path.write_text('{"created_at":99,"state":"running"}')
        self.assertEqual(self._run_cli(args + ["assert-idle"])[0], 2)
        rc, out = self._run_cli(args + ["assert-idle", "--check-mcp"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["historical_runs"][0]["run_id"], "old")
        client.call.assert_not_called()
        path.write_text('{"created_at":100,"state":"running"}')
        client.call.return_value = {"run_id": "other", "state": "succeeded"}
        self.assertEqual(self._run_cli(args + ["assert-idle", "--check-mcp"])[0], 2)

    def test_invalid_records_and_missing_target_block(self):
        """Unreadable records must not appear idle."""
        directory, _, args = self._project()
        self.assertEqual(self._run_cli(args + ["assert-idle", "--run-id", "missing"])[0], 2)
        (directory / "bad").mkdir()
        for content in ["{", "[]", '{"state":"unexpected"}']:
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


if __name__ == "__main__":
    unittest.main()
