"""Offline regression tests. No game, input, service or desktop session required."""

import contextlib
import csv
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location(
    "mcp_cli", Path(__file__).resolve().parents[1] / "scripts/mcp_cli.py"
)
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
focus = cli._sibling("mcp_focus")
guard = cli.config_guard


class LoginTests(unittest.TestCase):
    def run_login(self, states, allowed=False):
        helper = cli._sibling("nte_login")
        ui = self.ui = Mock()
        self.result = {"borrowed": False, "restored": False}
        elapsed = [0]
        ui.observe.side_effect = lambda: states.pop(0) if len(states) > 1 else states[0]
        ui.original_active.return_value = True

        def advance(delay):
            elapsed[0] += delay

        return helper.login(ui, self.result, allowed, clock=lambda: elapsed[0],
                            sleep=advance)

    def test_background_waits_for_stable_controls_and_does_not_retry(self):
        for frame in ("waiting", "unknown"):
            self.assertEqual(self.run_login(["ready", frame]), "login_not_ready")
            self.ui.click_once.assert_not_called()
            self.ui.focus_game.assert_not_called()
        self.assertEqual(self.run_login(["waiting", "ready", "ready", "unknown"], True),
                         "verify_hud")
        self.ui.click_once.assert_called_once()
        self.ui.focus_game.assert_not_called()
        self.assertEqual(self.run_login(["ready"]), "check_login")
        self.ui.click_once.assert_called_once()

    def test_permission_does_not_allow_blind_focus_or_click(self):
        self.assertEqual(self.run_login(["unknown"], True), "login_not_ready")
        self.ui.focus_game.assert_not_called()
        self.assertEqual(self.run_login(["waiting"], True), "login_not_ready")
        self.ui.focus_game.assert_called_once()
        self.ui.click_once.assert_not_called()
        self.ui.restore.assert_called_once()
        self.assertTrue(self.result["restored"])

    def test_restore_even_on_click_error(self):
        helper = cli._sibling("nte_login")
        ui = Mock()
        ui.observe.side_effect = lambda: "ready" if ui.focus_game.called else "waiting"
        ui.click_once.side_effect = TimeoutError
        ui.original_active.return_value = False
        report = {"borrowed": False}
        with self.assertRaises(TimeoutError):
            helper.login(ui, report, True, clock=iter(range(300)).__next__, sleep=lambda _: None)
        ui.restore.assert_called_once()
        self.assertFalse(report["restored"])

    def test_user_switch_takes_priority_over_restoring_previous_window(self):
        desktop_class = cli._sibling("nte_login").Desktop
        desktop = desktop_class.__new__(desktop_class)
        desktop.hwnd, desktop.pid, desktop.original, desktop.original_pid = 10, 11, 20, 21
        desktop.client = Mock()
        desktop.gui = Mock()
        desktop.owner = lambda hwnd: hwnd + 1
        desktop.gui.GetForegroundWindow.return_value = 30
        desktop.restore()
        desktop.client.window_action.assert_not_called()
        desktop.gui.GetForegroundWindow.return_value = 10
        desktop.restore()
        desktop.client.window_action.assert_called_once_with(window=20, action="focus")

    def test_background_click_holds_only_on_target_and_restores_cursor(self):
        helper = cli._sibling("nte_login")
        target = {"window": 77, "x": 640, "y": 621}
        point, original = (900, 950), (10, 20)
        for fails in (True, False):
            mouse, client = Mock(), Mock()
            mouse.GetAsyncKeyState.return_value = 0
            mouse.GetCursorPos.side_effect = [original, point, point]
            client.mouse_down.side_effect = TimeoutError if fails else None
            ctx = self.assertRaises(TimeoutError) if fails else contextlib.nullcontext()
            with ctx:
                helper.background_click(client, mouse, target, point, Mock(), sleep=Mock())
            client.mouse_down.assert_called_once_with(mode="background", **target)
            client.mouse_up.assert_called_once_with(mode="background", **target)
            self.assertEqual(mouse.SetCursorPos.call_args.args, (original,))

    def test_background_click_yields_to_user_movement(self):
        mouse, client = Mock(), Mock()
        mouse.GetAsyncKeyState.return_value = 0
        mouse.GetCursorPos.side_effect = [(10, 20), (77, 88), (77, 88)]
        with self.assertRaises(ValueError):
            cli._sibling("nte_login").background_click(client, mouse, {}, (20, 30), Mock(), Mock())
        client.mouse_down.assert_not_called()
        mouse.SetCursorPos.assert_called_once_with((20, 30))

    def test_login_uses_highlights_for_gear_and_requires_account_control(self):
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest("Pillow required for image classification")
        helper = cli._sibling("nte_login")
        night = Image.new("L", (1280, 720))
        for x, y in [(1235, 18), (620, 612), (1230, 214)]:
            ImageDraw.Draw(night).rectangle((x, y, x + 16, y + 18), fill=255)
        day = night.copy()
        day.paste(230, (1230, 10, 1260, 48))
        ImageDraw.Draw(day).rectangle((1235, 18, 1251, 36), fill=255)
        reference = helper.controls(night)
        self.assertEqual(helper.classify(reference, day), "ready")
        day.paste(130, (1226, 205, 1262, 247))
        self.assertEqual(helper.classify(reference, day), "waiting")
        day.paste(0, (595, 607, 685, 636))
        self.assertEqual(helper.classify(reference, day), "unknown")


class LauncherGuardTests(unittest.TestCase):
    def test_restore_on_timeout_and_never_disable_visible_window(self):
        with patch.dict(sys.modules, mcp_cli=cli):
            launcher = cli._sibling("nte_launcher")
        gui = Mock()
        gui.IsWindowVisible.return_value = False
        gui.IsWindowEnabled.return_value = True

        def enable(hwnd, enabled):
            gui.IsWindowEnabled.return_value = enabled

        def timeout():
            self.assertFalse(gui.IsWindowEnabled(1))
            raise TimeoutError("client")

        gui.EnableWindow.side_effect = enable
        with self.assertRaises(TimeoutError):
            launcher.protect(gui, 1, lambda: True, timeout)
        self.assertTrue(gui.IsWindowEnabled(1))
        gui.EnableWindow.reset_mock()
        gui.IsWindowVisible.return_value = True
        with self.assertRaises(RuntimeError):
            launcher.protect(gui, 1, lambda: True, timeout)
        gui.EnableWindow.assert_not_called()


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


class LocalCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.logs = self.root / "logs/mcp"
        self.logs.mkdir(parents=True)

    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = cli.main(["--project", str(self.root), *args])
        return rc, json.loads(out.getvalue())


class TestFocus(LocalCase):
    def round(self, name="round1", interrupted=False, game=False):
        d = self.root / name
        d.mkdir()
        save(d / "stats.json", dict(run_id=name, elapsed=5, plugin=dict(
            opened=True, back=True, home=True,
            focus=dict(finished=True, samples=5, game_samples=0))))
        save(d / "receipt.txt", dict(run_id=name, status="succeeded"))
        events = [dict(kind="start", ms=10, game=False)]
        if game or interrupted:
            events.append(dict(kind="foreground", ms=11, game=game, initial=False))
        events.append(dict(kind="end", ms=20))
        (d / "focus.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        save(d / "posts.json", [dict(ms=11, msg=6, state=1, success=True),
                                dict(ms=14, msg=256), dict(ms=16, msg=6, state=0)])
        save(d / "result.json", dict(sent=2, chars=2, down=2, up=2, exact=True, wrong=0,
                                     job=None if interrupted else 0, skipped=int(interrupted),
                                     focus_skips=int(interrupted)))
        save(d / "timing.json", dict(sent=[[9, 0.01], [15, 0.02]],
                                     received=[[10, 0.011], [16, 0.021]],
                                     events=[["submit", 8], ["job_return", 21]]))
        return d

    def test_offline_report_separates_event_only_from_other_window(self):
        self.round(game=True)
        self.round("round2", interrupted=True)
        with patch.object(cli, "load_mcpx", side_effect=AssertionError):
            rc, report = self.call("focus-report", ".", "--csv", "results.csv")
        self.assertEqual(rc, 0)
        self.assertEqual(report["total"]["game_foreground_rate"], 0.5)
        self.assertEqual(report["total"]["event_only_rounds"], 1)
        self.assertEqual(report["rows"][0]["game_ms"], "1")
        self.assertEqual(report["total"]["other_window_rounds"], 1)
        self.assertEqual(report["total"]["posted"], 2)
        self.assertEqual(report["complete_typing"]["rounds"], 1)
        self.assertEqual(report["complete_typing"]["task_sent"], 1)
        self.assertEqual(report["complete_typing"]["missing"], 0)
        self.assertEqual(report["interrupted_skips"], 1)
        with (self.root / "results.csv").open(encoding="utf-8-sig") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 2)
        self.assertEqual(self.call("focus-report", ".", "--csv", "results.csv")[0], 2)

    def test_duplicate_mismatched_and_incomplete_records(self):
        self.round()
        other = self.round("round2")
        save(other / "receipt.txt", dict(run_id="round1", status="succeeded"))
        rc, report = self.call("focus-report", ".")
        self.assertEqual((rc, report["invalid"]), (2, [2]))
        save(other / "stats.json", json.loads((self.root / "round1/stats.json").read_bytes()))
        self.assertEqual(self.call("focus-report", ".")[1]["error"], "focus_report_failed")
        (other / "focus.jsonl").write_text("", encoding="utf-8")
        self.assertEqual(self.call("focus-report", ".")[1]["total"]["rounds"], 1)

    def test_missing_char_is_not_filtered_from_complete_runs(self):
        d = self.round()
        data = json.loads((d / "result.json").read_bytes())
        save(d / "result.json", {**data, "chars": 1, "exact": False})
        data = json.loads((d / "timing.json").read_bytes())
        save(d / "timing.json", {**data, "received": data["received"][:1]})
        stats = focus.report(d)["complete_typing"]
        self.assertEqual((stats["rounds"], stats["missing"], stats["mismatched_rounds"]), (1, 1, 1))

    def test_sample_without_event_and_unknown_post_result(self):
        folder = self.round()
        stats = json.loads((folder / "stats.json").read_bytes())
        stats["plugin"]["focus"]["game_samples"] = 1
        save(folder / "stats.json", stats)
        save(folder / "posts.json", [dict(ms=12, msg=6, state=1, success=None)])
        report = focus.report(folder)
        self.assertEqual(report["total"]["game_foreground_rounds"], 1)
        self.assertEqual(report["total"]["event_only_rounds"], 0)
        self.assertEqual(report["rows"][0]["post_unknown"], 1)
        self.assertEqual(report["total"]["posted"], 0)
        self.assertEqual(report["rows"][0]["foreground_evidence"], "sample_only")
        self.assertEqual(report["total"]["foreground_evidence"]["sample_only"], 1)

    def test_focus_sources_are_disjoint_and_unknown_is_not_background(self):
        for name, event, samples, hits in (
            ("both", True, 5, 2), ("events", True, 5, 0), ("samples", False, 5, 1),
            ("neither", False, 5, 0), ("empty", False, 0, 0),
        ):
            folder = self.round(name, game=event)
            stats = json.loads((folder / "stats.json").read_bytes())
            stats["plugin"]["focus"].update(samples=samples, game_samples=hits)
            save(folder / "stats.json", stats)
        report = focus.report(self.root)
        rows = {row["run_id"]: row for row in report["rows"]}
        self.assertIsNone(rows["empty"]["game_foreground"])
        self.assertEqual(rows["neither"]["foreground_evidence"], "none")
        self.assertEqual(rows["both"]["foreground_evidence"], "event_and_sample")
        self.assertEqual(report["total"]["game_foreground_rate"], 3 / 4)
        self.assertEqual(report["total"]["foreground_evidence"], {
            "event_and_sample": 1, "event_only": 1, "sample_only": 1, "none": 1, "unknown": 1,
        })

    def test_invalid_sample_counters_are_not_foreground_evidence(self):
        folder = self.round()
        data = json.loads((folder / "stats.json").read_bytes())
        for count in (True, 1.5, 6, -1):
            data["plugin"]["focus"]["game_samples"] = count
            save(folder / "stats.json", data)
            self.assertEqual(focus.report(folder)["invalid"], [1])

    def test_monitor_delegates_and_unwinds_on_exception(self):
        d = self.logs / "abc"
        d.mkdir()
        save(d / "status.json", dict(run_id="abc", state="failed"))
        original = Mock(side_effect=[True, False])
        interaction = SimpleNamespace(hwnd=11, post=original)
        task = SimpleNamespace(executor=SimpleNamespace(
            interaction=interaction, current_job=SimpleNamespace(owner="mcp:abc")))

        def observe(hwnd, stop, ready, events, metrics):
            events.append(dict(kind="start", ms=100, game=False))
            ready.set()
            stop.wait(3)
            events.append(dict(kind="end", ms=130))

        with (patch.dict(sys.modules, win32api=SimpleNamespace(GetTickCount=lambda: 110)),
              patch.object(focus, "_observe", observe),
              self.assertRaisesRegex(RuntimeError, "test failure"),
              focus.monitor(task, self.logs)):
            self.assertTrue(interaction.post(256, 10, 15))
            self.assertFalse(interaction.post(6, 1, 0, hwnd=11))
            raise RuntimeError("test failure")
        self.assertIs(interaction.post, original)
        self.assertEqual(original.call_count, 2)
        original.assert_called_with(6, 1, 0, hwnd=11)
        row = focus.report(self.logs)["rows"][0]
        self.assertEqual((row["post_failed"], row["activations"]), (1, 1))
        self.assertIsNone(row["typing_complete"])
        self.assertNotIn("256", (d / "focus/posts.json").read_text())


class TestConfig(LocalCase):
    def setUp(self):
        super().setUp()
        self.token = self.enterContext(
            patch.object(cli.close_helper, "elevated", return_value=False)
        )
        self.device = self.root / "configs/devices.json"
        self.device.parent.mkdir()
        self.original = b'{"selected_exe":["HTGame.exe"],"other":1}\r\n'
        self.device.write_bytes(self.original)
        self.trackless = self.device.with_name("TracklessRealmTask.json")
        self.trackless.write_bytes(b'{"team":3}')
        self.temp = dict(selected_exe="", other=1)

    def start(self):
        marker = self.root / "src/interaction/NTEInteraction.py"
        marker.parent.mkdir(parents=True)
        marker.touch()
        child = Mock(pid=20)
        child.poll.return_value = None

        def launch(*args, **kwargs):
            save(self.device, self.temp)
            save(self.trackless, dict(guard.DEFAULTS, team=3))
            return child

        with (patch.dict("os.environ", {"MCP_CONNECTION": ""}),
              patch.object(cli, "service_probe", side_effect=[
                  {"state": "offline"}, {"state": "idle", "pid": 20, "process_start_time": 3.5}]),
              patch.object(cli.subprocess, "Popen", side_effect=launch)):
            return self.call("start", "--no-game-input")

    def close(self, pid=20, replaced=False, *extra):
        client = Mock(connection={"pid": pid, "process_start_time": 3.5})
        self.client = client
        client.call.return_value = dict(pid=pid, state="exiting")
        with (patch.object(cli, "load_mcpx", return_value=client),
              patch.object(cli, "checked_runs", return_value=dict(
                  latest_run=None, active_runs=[], unknown_runs=[])),
              patch.object(cli, "is_pid_alive", return_value=replaced),
              patch.object(cli, "recorded_process_alive", return_value=False)):
            return self.call("close", "--expected-pid", str(pid), "--expected-latest", ".", *extra)

    def test_close_reenters_once_after_releasing_lock(self):
        self.token.return_value = True
        self.start()
        self.token.side_effect = [False, True, True, True]

        def handoff(root, args, digest):
            self.client.call.assert_not_called()
            rc, data = self.close(20, False, "--close-receipt", digest)
            self.assertEqual(rc, 0)
            return data

        with patch.object(cli.close_helper, "handoff", side_effect=handoff) as bridge:
            rc, data = self.close()
        self.assertEqual(rc, 0)
        bridge.assert_called_once()
        self.client.call.assert_called_once()
        self.assertTrue(data["launcher_elevated"] and data["closer_elevated"])
        self.assertEqual(self.device.read_bytes(), self.original)

    def test_changed_receipt_cannot_close_and_no_recursive_handoff(self):
        self.token.return_value = True
        self.start()
        receipt = self.logs / ".started.json"
        digest = guard.digest(receipt.read_bytes())
        self.token.side_effect = [False, True]
        with patch.object(cli.close_helper, "handoff", side_effect=AssertionError):
            rc, data = self.close(20, False, "--close-receipt", digest)
            self.assertEqual((rc, data["reason"]), (2, "close_handoff_mismatch"))
            self.client.call.assert_not_called()
            receipt.write_bytes(receipt.read_bytes() + b" ")
            rc, data = self.close(20, False, "--close-receipt", digest)
            self.assertEqual((rc, data["reason"]), (2, "close_receipt_changed"))
            self.client.call.assert_not_called()

    def test_unknown_permissions_or_unreadable_backup_never_exit(self):
        self.start()
        self.token.side_effect = [False, None, True, False, False, False]
        with (patch.object(cli.close_helper, "handoff", side_effect=AssertionError),
              patch.object(guard, "check_access", side_effect=PermissionError)):
            for reason in ("close_permission_unconfirmed", "use_standard_launcher",
                           "config_backup_inaccessible"):
                rc, data = self.close()
                self.assertEqual((rc, data["reason"]), (2, reason))
                self.client.call.assert_not_called()

    def test_bridge_response_uncertain_never_retries(self):
        self.token.return_value = True
        self.start()
        self.token.side_effect = [False, True]
        with (patch.object(Path, "is_file", return_value=True),
              patch.object(sys, "executable", str(self.root / ".venv/Scripts/python.exe")),
              patch.dict("os.environ", {"MCP_CONNECTION": ""}),
              patch.object(cli.subprocess, "run", return_value=Mock(
                  returncode=0, stdout=b'{"closed":true,"submitted":false,"pid":99}')) as run):
            rc, data = self.close()
        self.assertEqual((rc, data["reason"]), (2, "close_unconfirmed"))
        self.assertIsNone(data["closed"])
        run.assert_called_once()
        self.client.call.assert_not_called()

    def test_no_override_or_missing_desktop_fallback(self):
        self.token.return_value = True
        self.start()
        self.token.side_effect = [False, True, False, True]
        with patch.object(cli.subprocess, "run", side_effect=AssertionError):
            for override in ("other.json", ""):
                with (patch.dict("os.environ", {"MCP_CONNECTION": override}),
                      patch.object(Path, "home", return_value=self.root)):
                    rc, data = self.close()
                    self.assertEqual((rc, data["reason"]), (2, "matching_launcher_unavailable"))
                    self.client.call.assert_not_called()

    def test_desktop_without_full_grant_cannot_request_close(self):
        client = Mock()
        client.get_status.return_value = {"admin_mode": "prompt", "elevated": True}
        bridge = Mock()
        bridge.live_server.return_value = {"elevated": True}
        api = Mock()
        api.connect.return_value = client
        with (patch.dict(sys.modules, {"ok_use.bridge": bridge, "ok_use.client": api}),
              patch.object(Path, "is_file", return_value=True)):
            self.assertEqual(cli.close_helper.desktop_close("20", ".", "a" * 64), 3)
        client.run_command.assert_not_called()

    def test_owned_exit_restores_exact_bytes_and_removes_backups(self):
        self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.close(21)[1]["reason"], "owner_mismatch")
        self.assertNotEqual(self.device.read_bytes(), self.original)
        rc, data = self.close()
        self.assertEqual(rc, 0)
        self.assertTrue(data["closed"])
        self.assertEqual(set(data["configs"].values()), {"restored"})
        self.assertEqual(self.device.read_bytes(), self.original)
        self.assertEqual(self.trackless.read_bytes(), b'{"team":3}')
        self.assertFalse(list(self.logs.glob(".config-*")))

    def test_trackless_startup_defaults_with_bound_presets(self):
        name = self.trackless.name
        before = {f"预设队伍{i}战斗轴": f"team{i}" for i in (2, 3, 4)}
        before["中行线预设队伍"] = 5
        after = {**guard.DEFAULTS, **before,
                 **{f"预设队伍{i}战斗轴": "未绑定" for i in (1, 5, 6)}}
        save(self.trackless, before)
        original = self.trackless.read_bytes()
        for edits in ({"预设队伍1战斗轴": "changed"}, {"预设队伍2战斗轴": "未绑定"},
                      {"终点站羽毛预算": False}, {"预设队伍7战斗轴": "未绑定"}):
            self.assertFalse(guard.expected(name, original, json.dumps({**after, **edits})))
        self.assertFalse(guard.expected(name, original, json.dumps(
            {k: v for k, v in after.items() if k != "预设队伍6战斗轴"})))
        for late in (False, True):
            state = guard.snapshot(self.root, self.logs)
            save(self.trackless, after)
            guard.seal(self.root, self.logs, state)
            if late:
                save(self.trackless, {**after, "预设队伍6战斗轴": "custom"})
            current = self.trackless.read_bytes()
            result = guard.restore(self.root, self.logs, state)
            self.assertEqual(result[name], "conflict" if late else "restored")
            self.assertEqual(self.trackless.read_bytes(), current if late else original)

    def test_user_edit_kept_even_if_other_config_safe(self):
        self.start()
        edit = {**self.temp, "other": 99}
        save(self.device, edit)
        rc, data = self.close()
        self.assertEqual(rc, 2)
        self.assertTrue(data["closed"])
        self.assertEqual(data["configs"]["devices.json"], "conflict")
        self.assertEqual(json.loads(self.device.read_bytes()), edit)
        self.assertEqual(self.trackless.read_bytes(), b'{"team":3}')
        self.assertEqual(next(self.logs.glob(".config-*/devices.json")).read_bytes(), self.original)

    def test_reused_pid_preserves_configs(self):
        self.start()
        rc, data = self.close(replaced=True)
        self.assertEqual((rc, data["error"]), (2, "config_owner_changed"))
        self.assertEqual(json.loads(self.device.read_bytes()), self.temp)
        self.assertEqual(next(self.logs.glob(".config-*/devices.json")).read_bytes(), self.original)

    def test_cold_window_restore_only_matches_pinned_capture(self):
        original = {"preferred": "pc_10", "selected_hwnd": 10,
                    "selected_exe": ["HTGame.exe"], "other": 1}
        captured = {**original, "preferred": "pc_20", "selected_hwnd": 20}
        for hwnd, edit, expected in (
            (20, {}, "restored"),
            (None, {}, "conflict"),
            (21, {}, "conflict"),
            (20, {"preferred": "pc_10"}, "conflict"),
            (20, {"other": True}, "conflict"),
        ):
            with self.subTest(hwnd=hwnd, edit=edit):
                save(self.device, original)
                previous = self.device.read_bytes()
                state = guard.snapshot(self.root, self.logs)
                save(self.device, {**original, "selected_exe": ""})
                with patch.object(guard, "game_window", return_value=hwnd):
                    guard.seal(self.root, self.logs, state, target_pid=42)
                current = json.dumps({**captured, **edit}, indent=4).replace("\n", "\r\n").encode()
                self.device.write_bytes(current)
                self.assertEqual(guard.restore(self.root, self.logs, state)["devices.json"], expected)
                self.assertEqual(self.device.read_bytes(), previous if not edit and hwnd == 20 else current)

    def test_last_moment_edit_prevents_replace(self):
        self.start()
        read = guard.plain_file
        reads = 0

        def update(path):
            nonlocal reads
            if path == self.device:
                reads += 1
                if reads == 2:
                    save(path, dict(other=33))
            return read(path)

        with patch.object(guard, "plain_file", side_effect=update):
            rc, data = self.close()
        self.assertEqual((rc, data["configs"]["devices.json"]), (2, "conflict"))
        self.assertEqual(json.loads(self.device.read_bytes()), {"other": 33})
        self.assertEqual(len(list(self.device.parent.iterdir())), 2)

    def test_deleted_or_tampered_file_never_replaced(self):
        self.start()
        next(self.logs.glob(".config-*/devices.json")).write_bytes(b"bad backup")
        self.trackless.unlink()
        rc, data = self.close()
        self.assertEqual(rc, 2)
        self.assertFalse(self.trackless.exists())
        self.assertEqual(data["configs"]["devices.json"], "invalid_backup")
        self.assertEqual(json.loads(self.device.read_bytes()), self.temp)

    def test_unexpected_change_at_start_and_late_defaults_are_not_owned(self):
        state = guard.snapshot(self.root, self.logs)
        save(self.device, {**self.temp, "other": True})
        guard.seal(self.root, self.logs, state)
        save(self.trackless, dict(guard.DEFAULTS, team=3))
        self.assertEqual(set(guard.restore(self.root, self.logs, state).values()), {"conflict"})

    def test_invalid_config_blocks_start_without_launch(self):
        self.device.write_bytes(b"{")
        rc, data = self.start()
        self.assertEqual((rc, data["error"]), (2, "config_backup_failed"))
        self.assertEqual(self.device.read_bytes(), b"{")
        self.assertFalse(list(self.logs.glob(".config-*")))
