"""Protect local settings for a single, owned ok-nte MCP process."""

import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path

FILES = ("devices.json", "TracklessRealmTask.json")
DEFAULTS = {
    "中行线预设队伍": 3, "上行线补给": "保持现状", "中行线补给": "保持现状",
    "下行线补给": "保持现状", "终点站羽毛预算": 0, "终点站沿用已有编队": False,
    "终点站每路补打次数": 1,
}
ROTATION_DEFAULTS = {f"预设队伍{i}战斗轴": "未绑定" for i in range(1, 7)}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def plain_file(path):
    if path.resolve() != path.absolute() or path.stat().st_nlink != 1 or not path.is_file():
        raise ValueError("unsafe config path")
    return path.read_bytes()


def snapshot(root, directory):
    """Back up existing files only. Missing files are never deleted on exit."""
    if directory.resolve() != directory.absolute():
        raise ValueError("unsafe backup path")
    folder = directory / (".config-" + uuid.uuid4().hex)
    sources = {}
    for name in FILES:
        path = root / "configs" / name
        if not path.exists():
            continue
        data = plain_file(path)
        if not isinstance(json.loads(data), dict):
            raise ValueError("invalid config")
        sources[name] = data
    if not sources:
        return None
    folder.mkdir(mode=0o700)
    files = {}
    for name, data in sources.items():
        (folder / name).write_bytes(data)
        files[name] = {"before": digest(data)}
    return {"folder": folder.name, "files": files}


def game_window(pid):
    """Only pin the unique visible client of the verified HTGame process."""
    if not pid or os.name != "nt":
        return None
    import pywintypes
    import win32gui
    import win32process

    matches = []

    def inspect(hwnd, _):
        try:
            if (win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                    and win32gui.GetClassName(hwnd) == "UnrealWindow"
                    and win32gui.IsWindowVisible(hwnd)):
                matches.append(hwnd)
        except pywintypes.error:
            return

    win32gui.EnumWindows(inspect, None)
    return matches[0] if len(matches) == 1 else None


def capture_version(original, hwnd):
    """Predict the device manager's exact Windows serialization before capture."""
    before = json.loads(original)
    old = before.get("selected_hwnd")
    if (type(hwnd) is not int or hwnd <= 0 or type(old) is not int or old <= 0 or old == hwnd
            or before.get("preferred") != f"pc_{old}"
            or before.get("selected_exe") != ["HTGame.exe"]):
        return None
    desired = {**before, "selected_hwnd": hwnd, "preferred": f"pc_{hwnd}"}
    return json.dumps(desired, ensure_ascii=False, indent=4).replace("\n", "\r\n").encode()


def expected(name, original, current):
    """Only the two observed initialization changes are eligible for rollback."""
    before = json.loads(original)
    after = json.loads(current)
    if name == "devices.json":
        if before.get("selected_exe") != ["HTGame.exe"]:
            return False
        wanted = {**before, "selected_exe": ""}
    elif name == "TracklessRealmTask.json":
        if not isinstance(after, dict) or not (after.keys() - before.keys()):
            return False
        wanted = {**DEFAULTS, **before}
        if (after.keys() - before.keys()) & ROTATION_DEFAULTS.keys():
            wanted = {**ROTATION_DEFAULTS, **wanted}
    else:
        return False
    # Preserve type distinctions such as 0 vs False and 1 vs 1.0.
    return json.dumps(wanted, sort_keys=True) == json.dumps(after, sort_keys=True)


def seal(root, directory, guard, *, target_pid=None):
    """Pin the startup bytes. Later edits, even to other keys, invalidate restoration."""
    for name, entry in guard["files"].items():
        path = root / "configs" / name
        original = plain_file(directory / guard["folder"] / name)
        current = plain_file(path)
        if digest(original) != entry["before"]:
            continue
        if name == "devices.json" and target_pid:
            hwnd = game_window(target_pid)
            capture = capture_version(original, hwnd)
            if capture and (current in (original, capture) or expected(name, original, current)):
                entry["capture_hwnd"] = hwnd
        if expected(name, original, current):
            entry["temporary"] = digest(current)


def restore_one(path, backup, entry):
    original = plain_file(backup)
    current = plain_file(path)
    if digest(original) != entry["before"]:
        return "invalid_backup"
    if original == current:
        return "unchanged"
    captured = (path.name == "devices.json"
                and current == capture_version(original, entry.get("capture_hwnd")))
    if not captured and (digest(current) != entry.get("temporary")
                         or not expected(path.name, original, current)):
        return "conflict"
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(original)
        if plain_file(path) != current:
            return "conflict"
        os.replace(tmp, path)
        return "restored" if plain_file(path) == original else "verify_failed"
    finally:
        tmp.unlink(missing_ok=True)


def backup_folder(directory, guard):
    if (not isinstance(guard, dict) or not re.fullmatch(r"\.config-[a-f0-9]{32}", guard["folder"])
            or not guard["files"] or not set(guard["files"]).issubset(FILES)):
        raise ValueError("invalid config receipt")
    return directory / guard["folder"]


def check_access(directory, guard):
    folder = backup_folder(directory, guard)
    for name in guard["files"]:
        plain_file(folder / name)


def restore(root, directory, guard):
    folder = backup_folder(directory, guard)
    results = {}
    for name, entry in guard["files"].items():
        backup = folder / name
        try:
            state = restore_one(root / "configs" / name, backup, entry)
            if state in ("unchanged", "restored"):
                backup.unlink()
        except (OSError, ValueError, KeyError, TypeError):
            state = "unverified"
        results[name] = state
    if all(state in ("unchanged", "restored") for state in results.values()):
        folder.rmdir()
    return results
