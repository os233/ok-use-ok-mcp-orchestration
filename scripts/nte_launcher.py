"""Prepare one user-authorized background launch. The caller clicks via ok-use."""

import argparse
import json
import os
import time
from pathlib import Path

from mcp_cli import input_permissions


def verify(sender, exe, pid):
    check = input_permissions(sender, exe)
    if not check["ready"] or check["target_pid"] != pid:
        raise RuntimeError("unconfirmed permissions or process identity")


def protect(gui, hwnd, matches, wait):
    """Temporarily disable only the new, still-hidden game window."""
    if not matches() or gui.IsWindowVisible(hwnd) or not gui.IsWindowEnabled(hwnd):
        raise RuntimeError("missed hidden window or window unavailable")
    try:
        gui.EnableWindow(hwnd, False)
        if gui.IsWindowEnabled(hwnd):
            raise RuntimeError("could not guard window")
        wait()
    finally:
        if matches() and not gui.IsWindowEnabled(hwnd):
            gui.EnableWindow(hwnd, True)
    if not matches() or not gui.IsWindowEnabled(hwnd):
        raise RuntimeError("window restoration unconfirmed")


def watch(args):
    import psutil
    import win32gui as gui
    import win32process

    def games():
        return [p for p in psutil.process_iter(["name"])
                if (p.info["name"] or "").lower() == "htgame.exe"]

    def owner(hwnd):
        return win32process.GetWindowThreadProcessId(hwnd)[1]

    launcher = args.launcher_hwnd
    verify(args.ok_use_pid, "NTEGame.exe", owner(launcher))
    if (games() or not gui.IsWindowVisible(launcher) or gui.IsIconic(launcher)
            or gui.GetClassName(launcher) != "Qt51517QWindowOwnDC"):
        raise RuntimeError("game already running or launcher not ready")
    args.output.mkdir()
    (args.output / "ready.json").write_text(json.dumps({"launcher_hwnd": launcher}))
    deadline = time.monotonic() + 90
    while not (found := games()):
        if time.monotonic() >= deadline:
            raise TimeoutError("no game process")
        time.sleep(0.1)
    if len(found) != 1:
        raise RuntimeError("ambiguous game process")
    process = found[0]
    verify(os.getpid(), "HTGame.exe", process.pid)
    verify(args.ok_use_pid, "HTGame.exe", process.pid)

    def matches():
        return (gui.IsWindow(hwnd) and owner(hwnd) == process.pid
                and gui.GetClassName(hwnd) == "UnrealWindow")

    def wait_visible():
        limit = time.monotonic() + 15
        while matches() and not gui.IsWindowVisible(hwnd):
            if time.monotonic() >= limit:
                raise TimeoutError("window never shown")
            time.sleep(0.01)
        settle = time.monotonic() + 8
        while matches() and not gui.IsWindowEnabled(hwnd) and time.monotonic() < settle:
            time.sleep(0.02)

    deadline = time.monotonic() + 150
    while process.is_running() and time.monotonic() < deadline:
        hwnd = 0
        while (hwnd := gui.FindWindowEx(0, hwnd, "UnrealWindow", None)):
            if matches() and (gui.GetWindowLong(hwnd, -20) & 0x40000
                              or gui.GetClientRect(hwnd)[2] >= 640):
                protect(gui, hwnd, matches, wait_visible)
                return {"pid": process.pid, "hwnd": hwnd, "restored": True,
                        "background": gui.GetForegroundWindow() != hwnd}
        time.sleep(0.005)
    raise TimeoutError("game window not found")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher-hwnd", type=int, required=True)
    parser.add_argument("--ok-use-pid", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    result = watch(options)
    (options.output / "result.json").write_text(json.dumps(result))
    print(json.dumps(result))
