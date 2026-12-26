"""One guarded login attempt from a fresh official launcher receipt."""

import argparse
import io
import json
import sys
import time
from pathlib import Path


def controls(image):
    from PIL import ImageChops, ImageFilter

    if abs(image.width / image.height - 16 / 9) > 0.01:
        raise ValueError("unsupported_aspect")
    gray = image.convert("L").resize((1280, 720))
    edge = ImageChops.subtract(gray, gray.filter(ImageFilter.GaussianBlur(2)))
    mask = edge.point(lambda value: 255 if value > 25 else 0)
    gear = gray.crop((1230, 10, 1260, 48)).point(lambda value: 255 if value > 240 else 0)
    return gear, mask.crop((595, 607, 685, 636)), mask.crop((1226, 205, 1262, 247))


def classify(reference, image):
    from PIL import ImageChops, ImageFilter

    def matches(a, b):
        def covered(x, y):
            area = x.histogram()[255]
            overlap = ImageChops.darker(x, y.filter(ImageFilter.MaxFilter(3)))
            return area >= 50 and overlap.histogram()[255] >= area * 0.78

        return covered(a, b) and covered(b, a)

    gear, enter, account = map(matches, reference, controls(image))
    if not gear or not enter:
        return "unknown"
    return "ready" if account else "waiting"


def login(ui, report, allow_foreground, *, clock=time.monotonic, sleep=time.sleep):
    def observe(seconds):
        end = clock() + seconds
        previous = None
        while clock() < end:
            state = ui.observe()
            report["controls"] = state
            report["observations"] = report.get("observations", 0) + 1
            if clock() >= end:
                return "unknown"
            if state == previous == "ready":
                return state
            if state == previous == "waiting" and not report["borrowed"]:
                end = min(end, clock() + 30)
            previous = state
            sleep(0.5)
        return previous if previous == "waiting" else "unknown"

    try:
        state = observe(120)
        if state == "waiting" and allow_foreground and ui.observe() == "waiting":
            report["borrowed"] = True
            ui.focus_game()
            state = observe(6)
        if state != "ready":
            return "login_not_ready"
        ui.click_once()
        for _ in range(2 if report["borrowed"] else 6):
            sleep(0.75)
            report["after_click"] = ui.observe()
            if report["after_click"] == "unknown":
                return "verify_hud"
        return "check_login"
    finally:
        if report["borrowed"]:
            ui.restore()
        report["restored"] = ui.original_active()


def background_click(client, mouse, target, point, check, sleep=time.sleep):
    if any(mouse.GetAsyncKeyState(key) < 0 for key in (1, 2, 4)):
        raise ValueError("mouse_busy")
    original = mouse.GetCursorPos()
    try:
        mouse.SetCursorPos(point)
        sleep(0.05)
        check()
        if mouse.GetCursorPos() != point:
            raise ValueError("cursor_moved")
        try:
            client.mouse_down(mode="background", **target)
            sleep(0.14)
        finally:
            client.mouse_up(mode="background", **target)
    finally:
        if mouse.GetCursorPos() == point:
            mouse.SetCursorPos(original)


class Desktop:
    def __init__(self, folder, server):
        import ctypes

        import win32api
        import win32gui
        import win32process
        from ok_use.bridge import live_server
        from ok_use.client import connect
        from PIL import Image

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from mcp_cli import input_permissions

        ctypes.windll.user32.SetProcessDPIAware()
        self.mouse = win32api
        self.gui = win32gui
        self.owner = lambda h: win32process.GetWindowThreadProcessId(h)[1]
        self.folder = folder
        receipt = json.loads((folder / "result.json").read_bytes())
        self.hwnd, self.pid = receipt["hwnd"], receipt["pid"]
        if receipt["restored"] is not True or receipt["background"] is not True:
            raise ValueError("launch_unconfirmed")
        if (folder / "login.attempt").exists() or not live_server():
            raise ValueError("check_previous_attempt_or_service")
        self.client = connect(local=False, timeout=6)

        def verify():
            check = input_permissions(server, "HTGame.exe")
            if (not check["ready"] or check["target_pid"] != self.pid
                    or self.client.get_status()["pid"] != server):
                raise ValueError("unconfirmed_identity")

        self.verify = verify
        verify()
        self.original = win32gui.GetForegroundWindow()
        if not self.original or self.owner(self.original) == self.pid:
            raise ValueError("expected_background")
        self.original_pid = self.owner(self.original)
        self.borrowed = False
        self.last_frame = None
        with Image.open("ok_templates/21.png") as image:
            self.reference = controls(image)

    def original_active(self):
        return (self.gui.GetForegroundWindow() == self.original
                and self.owner(self.original) == self.original_pid)

    def check(self):
        g = self.gui
        if (self.owner(self.hwnd) != self.pid or g.GetClassName(self.hwnd) != "UnrealWindow"
                or not g.IsWindowEnabled(self.hwnd) or not g.IsWindowVisible(self.hwnd)
                or g.IsIconic(self.hwnd)):
            raise ValueError("game_unavailable")
        current = g.GetForegroundWindow()
        if not current or (self.borrowed and current != self.hwnd):
            raise ValueError("foreground_changed")
        if not self.borrowed:
            if self.owner(current) == self.pid:
                raise ValueError("unexpected_foreground")
            self.original, self.original_pid = current, self.owner(current)

    def observe(self):
        from PIL import Image

        self.check()
        shot = self.client.screenshot(window=self.hwnd, max_size=1280)
        if shot.get("popups") or shot["window"]["hwnd"] != self.hwnd:
            raise ValueError("check_dialog")
        with Image.open(io.BytesIO(shot["image"])) as image:
            self.size = image.size
            self.real_size = tuple(shot["real_size"])
            state = classify(self.reference, image)
            self.last_frame = image.crop((0, 0, image.width, int(image.height * 0.95)))
        self.check()
        return state

    def focus_game(self):
        self.verify()
        self.check()
        self.borrowed = True
        self.client.window_action(window=self.hwnd, action="focus")
        self.check()

    def restore(self):
        if (self.gui.GetForegroundWindow() == self.hwnd and self.owner(self.hwnd) == self.pid
                and self.owner(self.original) == self.original_pid):
            self.client.window_action(window=self.original, action="focus")

    def click_once(self):
        self.verify()
        self.check()
        if self.gui.GetClientRect(self.hwnd)[2:] != self.real_size:
            raise ValueError("window_resized")
        x, y = 0.499, 0.865
        target = {"window": self.hwnd, "x": round(self.size[0] * x), "y": round(self.size[1] * y)}
        (self.folder / "login.attempt").touch(exist_ok=False)
        if self.borrowed:
            self.client.click(mode="foreground", keep_focus=True, **target)
        else:
            width, height = self.real_size
            point = self.gui.ClientToScreen(self.hwnd, (round(width * x), round(height * y)))
            background_click(self.client, self.mouse, target, point, self.check)


def main():
    import pywintypes

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("folder", type=Path)
    parser.add_argument("server", type=int)
    parser.add_argument("--allow-foreground", action="store_true")
    args = parser.parse_args()
    report = {"phase": "login", "submitted": False, "borrowed": False, "restored": False}
    try:
        ui = Desktop(args.folder, args.server)
        report["pid"] = ui.pid
        try:
            report["next"] = login(ui, report, args.allow_foreground)
        finally:
            if ui.last_frame is not None:
                ui.last_frame.save(args.folder / "login.png")
    except ValueError as exc:
        report.update(error=str(exc) if type(exc) is ValueError else type(exc).__name__,
                      next="inspect_window")
    except (OSError, RuntimeError, ImportError, KeyError, TypeError, pywintypes.error) as exc:
        report.update(error=type(exc).__name__, next="inspect_window")
    report["attempted"] = (args.folder / "login.attempt").exists()
    print(json.dumps(report))
    return 0 if report["restored"] and report["next"] == "verify_hud" else 2


if __name__ == "__main__":
    raise SystemExit(main())
