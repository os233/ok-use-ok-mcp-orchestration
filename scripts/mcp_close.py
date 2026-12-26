"""Re-enter only the owned close operation through the authorized ok-use desktop."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def elevated(pid):
    if os.name != "nt":
        return False
    try:
        import pywintypes
        import win32api
        import win32security
    except ImportError:
        return None
    try:
        process = win32api.OpenProcess(0x1000, False, pid)
        token = win32security.OpenProcessToken(process, 8)
        return bool(win32security.GetTokenInformation(token, 20))
    except (OSError, pywintypes.error):
        return None


def handoff(root, args, digest):
    desktop = Path.home() / "AppData/Roaming/uv/tools/ok-use/Scripts/python.exe"
    unavailable = dict(closed=False, submitted=False, reason="matching_launcher_unavailable",
                       next="use_authorized_elevated_launcher")
    if (not desktop.is_file() or os.environ.get("MCP_CONNECTION")
            or Path(sys.executable).resolve() != (root / ".venv/Scripts/python.exe").resolve()):
        return unavailable
    uncertain = dict(closed=None, submitted=False, reason="close_unconfirmed", next="guide")
    try:
        result = subprocess.run(
            [str(desktop), "-I", "-B", str(Path(__file__).resolve()),
             str(args.expected_pid), args.expected_latest, digest],
            cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=75,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return unavailable
    except subprocess.TimeoutExpired:
        return uncertain
    if result.returncode == 3:
        return unavailable
    if result.returncode:
        return uncertain
    try:
        response = json.loads(result.stdout)
    except ValueError:
        return uncertain
    if not isinstance(response, dict) or response.get("submitted") is not False:
        return uncertain
    if response.get("closed") is True:
        if response.get("pid") != args.expected_pid or response.get("closer_elevated") is not True:
            return uncertain
    elif response.get("closed") is not False:
        return uncertain
    return dict(response, via="ok-use", caller_elevated=False)


def desktop_close(pid, latest, digest):
    from ok_use.bridge import live_server
    from ok_use.client import connect

    interpreter = Path.cwd() / ".venv/Scripts/python.exe"
    if (not pid.isdecimal() or not re.fullmatch(r"\.|[a-zA-Z0-9_-]+", latest)
            or not re.fullmatch("[0-9a-f]{64}", digest) or not interpreter.is_file()):
        return 3
    server = live_server()
    if not server or not server.get("elevated"):
        return 3
    client = connect(local=False, timeout=65)
    status = client.get_status()
    if status.get("admin_mode") != "full" or status.get("elevated") is not True:
        return 3
    command = [str(interpreter), "-I", "-B", str(Path(__file__).with_name("mcp_cli.py")),
               "--project", ".", "close", "--expected-pid", pid, "--expected-latest", latest,
               "--close-receipt", digest]
    reply = client.run_command(command=subprocess.list2cmdline(command), shell="none",
                               cwd=str(Path.cwd()), timeout=55)
    if reply.get("exit_code") not in (0, 2):
        return 1
    print(json.dumps(json.loads(reply["stdout"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(desktop_close(*sys.argv[1:]))
