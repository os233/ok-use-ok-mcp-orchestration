"""Opt-in Win32 observations and offline reports. Never send input or change focus."""

import csv
import json
import math
import re
import statistics
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


def _save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream)


def _read(path):
    return json.loads(path.read_bytes())


def _observe(hwnd, stop, ready, events, metrics):
    import ctypes as ct
    from ctypes import wintypes as wt

    import pywintypes
    import win32api
    import win32gui
    import win32process

    user = ct.WinDLL("user32", use_last_error=True)
    callback = ct.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG,
                             wt.DWORD, wt.DWORD)
    user.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, callback,
                                     wt.DWORD, wt.DWORD, wt.DWORD]
    user.SetWinEventHook.restype = wt.HANDLE
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    initial = win32gui.GetForegroundWindow()

    def game(window):
        return bool(window and win32process.GetWindowThreadProcessId(window)[1] == pid)

    @callback
    def changed(hook, event, window, obj, child, thread, ms):
        try:
            events.append(dict(kind="foreground", ms=win32api.GetTickCount(), event_ms=ms,
                               game=game(window), initial=window == initial))
        except (OSError, pywintypes.error):
            metrics["unresolved"] += 1

    hook = user.SetWinEventHook(3, 3, None, changed, 0, 0, 0)
    if not hook:
        raise ct.WinError(ct.get_last_error())
    try:
        events.append(dict(kind="start", ms=win32api.GetTickCount(), game=game(initial)))
        if not initial:
            raise RuntimeError("missing initial foreground")
        while not stop.is_set():
            win32gui.PumpWaitingMessages()
            current = win32gui.GetForegroundWindow()
            metrics["samples"] += 1
            metrics["game_samples"] += int(game(current))
            ready.set()
            stop.wait(0.01)
        win32gui.PumpWaitingMessages()
        events.append(dict(kind="end", ms=win32api.GetTickCount()))
    finally:
        user.UnhookWinEvent(wt.HANDLE(hook))


@contextmanager
def monitor(task, artifact_dir="logs/mcp"):
    """Wrap only the task body. The original PostMessage method handles every call."""
    import win32api

    executor = task.executor
    owner = executor.current_job.owner
    if not re.fullmatch(r"mcp:[a-zA-Z0-9_-]+", owner):
        raise ValueError("missing MCP owner")
    directory = Path(artifact_dir) / owner[4:]
    if _read(directory / "status.json")["run_id"] != owner[4:]:
        raise ValueError("wrong MCP record")
    directory = directory / "focus"
    directory.mkdir()
    interaction = executor.interaction
    hwnd = interaction.hwnd
    post = interaction.post
    posts, events = [], []
    metrics = dict(samples=0, game_samples=0, unresolved=0)
    stop, ready = threading.Event(), threading.Event()

    def traced(message, wParam=0, lParam=0, hwnd=None):
        if message != 6:
            return post(message, wParam, lParam, hwnd=hwnd)
        item = dict(ms=win32api.GetTickCount(), msg=6, state=wParam & 0xFFFF, success=False)
        posts.append(item)
        result = post(message, wParam, lParam, hwnd=hwnd)
        item["success"] = result if type(result) is bool else None
        return result

    worker = threading.Thread(target=_observe, args=(hwnd, stop, ready, events, metrics),
                              daemon=True)
    worker.start()
    try:
        if not ready.wait(3) or not worker.is_alive() or events[0]["game"]:
            raise RuntimeError("background observation unavailable")
        with patch.object(interaction, "post", traced):
            yield
    finally:
        stop.set()
        worker.join(3)
        metrics["finished"] = (not worker.is_alive() and bool(events)
                               and events[-1]["kind"] == "end" and not metrics["unresolved"])
        _save(directory / "posts.json", posts)
        with (directory / "focus.jsonl").open("x", encoding="utf-8") as stream:
            for event in events:
                print(json.dumps(event), file=stream)
        _save(directory / "metrics.json", metrics)


def _timing(folder, start, end):
    result = _read(folder / "result.json")
    timing = _read(folder / "timing.json")
    sent, received = timing["sent"], timing["received"]
    if (len(sent) != result["sent"] or len(received) != result["chars"]
            or type(result["exact"]) is not bool or not sent):
        raise ValueError("inconsistent typing counters")
    active = [i for i, (ms, _) in enumerate(sent) if start <= ms <= end]
    gaps = [(received[j][1] - received[i][1]) * 1000 for i, j in zip(active, active[1:])
            if j < len(received)]
    events = {event[0]: event[1] for event in timing["events"]}
    complete = (result["job"] == 0 and events["submit"] <= start
                and events.get("job_return", -1) >= end and bool(active))
    matched = (result["exact"] and not result["wrong"]
               and result["down"] == result["up"] == len(sent) == len(received))
    return dict(typing_complete=complete, matched=matched, sent=len(sent), received=len(received),
                editor_lost_ms=events["killfocus"] - start if "killfocus" in events else None,
                missing=max(0, len(sent) - len(received)), extra=max(0, len(received) - len(sent)),
                task_sent=len(active), skipped=result["skipped"], focus_skips=result["focus_skips"],
                editor_lost_focus="killfocus" in events,
                max_gap_ms=round(max(gaps), 2) if gaps else None)


def _foreground_evidence(events, hits, samples):
    if events:
        return "event_and_sample" if hits else "event_only"
    if hits:
        return "sample_only"
    return "none" if samples else "unknown"


def _round(folder):
    if (folder / "stats.json").is_file():
        stats = _read(folder / "stats.json")
        run_id = stats["run_id"]
        plugin = stats["plugin"]
        metrics = plugin["focus"]
        elapsed = stats["elapsed"]
        returned = (all(plugin[k] is True for k in ("opened", "back", "home"))
                    if {"opened", "back", "home"} <= plugin.keys() else None)
        state = "unknown"
        receipt = folder / "receipt.txt"
        if receipt.exists():
            text = receipt.read_text(encoding="utf-8-sig").strip()
            while text:
                record, index = json.JSONDecoder().raw_decode(text)
                if record["run_id"] != run_id:
                    raise ValueError("receipt mismatch")
                state = record.get("status", "unknown")
                text = text[index:].strip()
    else:
        record = _read(folder / "status.json")
        run_id = record["run_id"]
        if run_id != folder.name:
            raise ValueError("run mismatch")
        state = record.get("state", record.get("status"))
        elapsed = None
        if record.get("finished_at") and record.get("created_at"):
            elapsed = round(record["finished_at"] - record["created_at"], 3)
        returned = None
        folder = folder / "focus"
        metrics = _read(folder / "metrics.json")

    if not re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_-]*", run_id):
        raise ValueError("invalid run ID")
    if state not in ("succeeded", "failed", "cancelled", "unknown"):
        raise ValueError("nonterminal or invalid record")
    if elapsed is not None and (not math.isfinite(elapsed) or elapsed < 0):
        raise ValueError("invalid duration")
    events = [json.loads(line) for line in (folder / "focus.jsonl").read_bytes().splitlines()]
    if (metrics["finished"] is not True or not events or events[0]["kind"] != "start"
            or events[-1]["kind"] != "end" or events[0]["game"] is not False):
        raise ValueError("incomplete observation")
    start, end = events[0]["ms"], events[-1]["ms"]
    if (end < start or type(metrics["samples"]) is not int
            or type(metrics["game_samples"]) is not int
            or not 0 <= metrics["game_samples"] <= metrics["samples"]):
        raise ValueError("invalid time range")
    switches = [e for e in events if e["kind"] == "foreground"]
    if any(type(e["game"]) is not bool for e in switches):
        raise ValueError("unresolved foreground")
    game_events = sum(e["game"] for e in switches)
    if metrics.get("game_events", game_events) != game_events:
        raise ValueError("missing foreground events")
    other = sum(not e["game"] and not e.get("initial") for e in switches)
    game_times = [(e.get("event_ms") or e["ms"]) - start for e in switches if e["game"]]
    posts = [p for p in _read(folder / "posts.json") if p["msg"] == 6 and p["state"] in (1, 2)]
    times = [p["ms"] - start for p in posts]
    if any(not 0 <= t <= end - start for t in times):
        raise ValueError("post outside observation")
    evidence = _foreground_evidence(game_events, metrics["game_samples"], metrics["samples"])
    row = dict(run_id=run_id, status=state, elapsed_s=elapsed, returned=returned,
               activation_ms="|".join(map(str, times)), activations=len(posts),
               posted=sum(p["success"] is True for p in posts),
               post_unknown=sum(p["success"] is None for p in posts),
               post_failed=sum(p["success"] is False for p in posts),
               samples=metrics["samples"],
               foreground_evidence=evidence, event_only=evidence == "event_only",
               game_events=game_events, game_ms="|".join(map(str, game_times)),
               game_samples=metrics["game_samples"],
               game_foreground=None if evidence == "unknown" else evidence != "none",
               other_events=other, typing_complete=None)
    if (folder / "result.json").exists() or (folder / "timing.json").exists():
        row.update(_timing(folder, start, end))
    return row


def _summary(rows):
    times = [r["elapsed_s"] for r in rows if r["status"] == "succeeded"
             and r["elapsed_s"] is not None]
    success = sum(r["status"] == "succeeded" for r in rows)
    evidence = {kind: 0 for kind in ("event_and_sample", "event_only", "sample_only",
                                     "none", "unknown")}
    for row in rows:
        evidence[row["foreground_evidence"]] += 1
    observed = len(rows) - evidence["unknown"]
    foreground = observed - evidence["none"]
    return dict(rounds=len(rows), succeeded=success,
                success_rate=success / len(rows) if rows else None,
                return_observed=sum(r["returned"] is not None for r in rows),
                returned=sum(r["returned"] is True for r in rows),
                activations=sum(r["activations"] for r in rows),
                posted=sum(r["posted"] for r in rows),
                game_foreground_rounds=foreground,
                game_foreground_rate=foreground / observed if observed else None,
                foreground_evidence=evidence,
                event_only_rounds=evidence["event_only"],
                other_window_rounds=sum(bool(r["other_events"]) for r in rows),
                success_seconds=dict(median=statistics.median(times), low=min(times),
                                     high=max(times)) if times else None)


def report(directory, output=None):
    def candidate(path):
        return any((path / name).exists() for name in ("stats.json", "focus.jsonl", "focus"))

    paths = [directory] if candidate(directory) else [
        p for p in sorted(directory.iterdir(), key=lambda p: (len(p.name), p.name))
        if p.is_dir() and candidate(p)
    ]
    rows, invalid, seen = [], [], set()
    for index, folder in enumerate(paths, 1):
        try:
            row = _round(folder)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            invalid.append(index)
            continue
        if row["run_id"] in seen:
            raise ValueError("duplicate run ID")
        seen.add(row["run_id"])
        rows.append(row)
    complete = [r for r in rows if r["typing_complete"]]
    typing = _summary(complete)
    for key in ("sent", "received", "task_sent", "missing", "extra", "skipped", "focus_skips",
                "editor_lost_focus"):
        typing[key] = sum(r[key] for r in complete)
    typing["mismatched_rounds"] = sum(not r["matched"] for r in complete)
    if output and rows:
        with output.open("x", encoding="utf-8-sig", newline="") as stream:
            fields = list(dict.fromkeys(k for r in rows for k in r))
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    interrupted = [r for r in rows if r["typing_complete"] is False]
    return dict(scope="local", submitted=False, rows=rows, invalid=invalid, total=_summary(rows),
                interrupted_typing=len(interrupted),
                interrupted_skips=sum(r["skipped"] for r in interrupted),
                interrupted_missing=sum(r["missing"] for r in interrupted),
                complete_typing=typing)
