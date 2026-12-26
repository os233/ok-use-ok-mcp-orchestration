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


def expected(name, original, current):
    """Only the two observed initialization changes are eligible for rollback."""
    before = json.loads(original)
    after = json.loads(current)
    if name == "devices.json":
        if before.get("selected_exe") != ["HTGame.exe"]:
            return False
        wanted = {**before, "selected_exe": ""}
    else:
        wanted = {**DEFAULTS, **before}
        if wanted == before:
            return False
    # Preserve type distinctions such as 0 vs False and 1 vs 1.0.
    return json.dumps(wanted, sort_keys=True) == json.dumps(after, sort_keys=True)


def seal(root, directory, guard):
    """Pin the startup bytes. Later edits, even to other keys, invalidate restoration."""
    for name, entry in guard["files"].items():
        path = root / "configs" / name
        original = plain_file(directory / guard["folder"] / name)
        current = plain_file(path)
        if digest(original) == entry["before"] and expected(name, original, current):
            entry["temporary"] = digest(current)


def restore_one(path, backup, entry):
    original = plain_file(backup)
    current = plain_file(path)
    if digest(original) != entry["before"]:
        return "invalid_backup"
    if original == current:
        return "unchanged"
    if digest(current) != entry.get("temporary") or not expected(path.name, original, current):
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
