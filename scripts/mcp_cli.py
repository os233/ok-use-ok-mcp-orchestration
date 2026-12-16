"""Coordinate ok-use handoffs with a project's ok-script MCP instance."""

import argparse
import http.client
import io
import json
import math
import os
import re
import subprocess
import sys
import time
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit

ACTIVE_STATES = frozenset({"queued", "running", "stopping"})
TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled"})
SUBMISSIONS = {"run_task", "run_code", "reload_tasks"}


def run_identifier(value):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise argparse.ArgumentTypeError("invalid run_id")
    return value


def add_wait_options(parser):
    parser.add_argument("--timeout", type=int, default=600, help="等待上限秒数")
    parser.add_argument("--stall-timeout", type=int, default=0, help="无进展秒数, 0 禁用")
    parser.add_argument("--poll-interval", type=float, default=5.0, help="轮询间隔秒数")


def build_parser():
    parser = argparse.ArgumentParser(description="ok-script MCP orchestration CLI")
    parser.add_argument("--project", default=".", help="目标项目仓库根目录")
    sub = parser.add_subparsers(dest="cmd", required=True)

    preflight = sub.add_parser("preflight", help="检查本地连接、run 与版本基线")
    idle = sub.add_parser("assert-idle", help="有活跃或未确认的 run 时返回 2")
    idle.add_argument("--run-id", type=run_identifier, help="额外核对指定 run")
    for command in (preflight, idle):
        command.add_argument("--check-mcp", action="store_true", help="核对在线实例和 run")

    sub.add_parser("tools", help="列出 MCP 工具")
    sub.add_parser("status", help="只读显示连接文件摘要")
    tasks = sub.add_parser("tasks", help="列出已注册任务")
    tasks.add_argument("--grep", help="按文本筛选任务")
    sub.add_parser("shot", help="截图落盘并打印来源与尺寸")

    call = sub.add_parser("call", help="调用 MCP 工具")
    call.add_argument("tool")
    call.add_argument("args", nargs="?", default="{}", help="JSON 参数对象")

    wait = sub.add_parser("wait", help="轮询 run 到终态")
    wait.add_argument("run_id", type=run_identifier)
    add_wait_options(wait)
    for name, help_text in (("run-task", "提交 Task 文件"), ("run-code", "提交探针文件")):
        run = sub.add_parser(name, help=help_text)
        run.add_argument("file_path")
        run.add_argument("--wait", action="store_true")
        add_wait_options(run)
        run.add_argument("--force", action="store_true", help="兼容旧命令, 仍会核实活跃 run")

    retro = sub.add_parser("retro-init", help="生成本地复盘骨架")
    retro.add_argument("--topic", required=True, help="复盘主题短名")
    retro.add_argument("--run-id", type=run_identifier, help="关联指定 run 的本地状态")
    retro.add_argument("--overwrite", action="store_true", help="覆盖同名复盘")
    return parser


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2), flush=True)


def unwrap_payload(value):
    """Handle both direct results and JSON encoded in MCP text."""
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        try:
            parsed = json.loads(value["text"])
        except json.JSONDecodeError:
            return value
        if isinstance(parsed, (dict, list)):
            return parsed
    return value


def extract_run_id(value):
    payload = unwrap_payload(value)
    if isinstance(payload, dict) and isinstance(payload.get("run_id"), str):
        return payload["run_id"]
    return None


def extract_status(value):
    payload = unwrap_payload(value)
    if isinstance(payload, dict):
        for key in ("state", "status"):
            raw = payload.get(key)
            if isinstance(raw, str) and raw:
                return raw.lower()
    return None


def task_rows(value):
    """FastMCP can emit a list, one object, or concatenated JSON text blocks."""
    payload = unwrap_payload(value)
    if isinstance(payload, list):
        return payload
    if "text" not in payload:
        return [payload]
    remaining = payload["text"].strip()
    rows = []
    decoder = json.JSONDecoder()
    while remaining:
        row, offset = decoder.raw_decode(remaining)
        rows.append(row)
        remaining = remaining[offset:].lstrip()
    return rows


def filter_tasks(value, pattern):
    rows = task_rows(value)
    if pattern:
        query = pattern.casefold()
        rows = [row for row in rows if query in json.dumps(row, ensure_ascii=False).casefold()]
    if isinstance(value, dict) and "text" in value:
        return {"text": json.dumps(rows, ensure_ascii=False, indent=2)}
    return rows


def safe_url(value):
    """Keep only the local endpoint, never credentials, query parameters or fragments."""
    if not isinstance(value, str) or not value:
        return "<missing>"
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return "<invalid-url>"
    if (
        parts.scheme != "http"
        or parts.hostname != "127.0.0.1"
        or not port
        or parts.path not in {"/mcp", "/sse"}
    ):
        return "<invalid-url>"
    return f"http://127.0.0.1:{port}{parts.path}"


def sanitize_path(path, root):
    location = Path(path)
    try:
        return (Path(root) / location).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return location.name


def screenshot_summary(value, root=None):
    payload = unwrap_payload(value)
    if not isinstance(payload, dict) or not isinstance(payload.get("path"), str):
        raise ValueError("missing screenshot path")
    keys = ("path", "width", "height", "cached", "captured_at")
    summary = {key: payload[key] for key in keys if key in payload}
    if root:
        summary["path"] = sanitize_path(summary["path"], root)
    summary["provenance"] = "ok-script-mcp"
    return summary


def is_pid_alive(pid):
    if type(pid) is not int or not 0 < pid <= 0x7FFFFFFF:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(
                kernel.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code))
                and code.value == 259
            )
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def connection_file(root):
    directory = Path(root, "logs", "mcp")
    override = os.environ.get("MCP_CONNECTION")
    return (Path(root) / override).resolve() if override else directory / "connection.json"


def read_connection_info(root):
    """Offline snapshot only. The live server is selected separately."""
    path = connection_file(root)
    info = {"exists": path.is_file(), "pid": None, "pid_alive": False, "url": "<missing>"}
    if not info["exists"]:
        return info
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or type(data.get("pid")) is not int:
        return {**info, "error": "invalid_connection"}
    return {
        **info,
        "pid": data["pid"],
        "pid_alive": is_pid_alive(data["pid"]),
        "url": safe_url(data.get("url")),
    }


def live_server(root):
    """Use ok-script's PID, process start time and listening port checks."""
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        from ok.core.mcp_server import discover_mcp_servers

        servers = discover_mcp_servers(root)
    if len(servers) != 1:
        raise SystemExit("ambiguous_instances" if servers else "no_live_instance")
    server = servers[0]
    if Path(server["project_directory"]).resolve() != Path(root).resolve():
        raise SystemExit("project_mismatch")
    if os.environ.get("MCP_CONNECTION"):
        override = connection_file(root)
        record = json.loads(override.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or any(
            record.get(key) != server[key] for key in ("url", "pid", "token")
        ):
            raise SystemExit("connection_mismatch")
    return server


class McpError(RuntimeError):
    """Safe error code without the server's response body or request details."""


class LocalMcpClient:
    """One CLI invocation, one verified ok-script session, no automatic replay."""

    def __init__(self, server):
        url = urlsplit(server["url"])
        if url.hostname != "127.0.0.1" or url.path != "/mcp" or not url.port:
            raise McpError("invalid_local_endpoint")
        self.port = url.port
        self.connection = {
            "exists": True,
            "pid": server["pid"],
            "pid_alive": True,
            "url": safe_url(server["url"]),
            "process_start_time": server.get("process_start_time"),
        }
        self.headers = {
            "Authorization": "Bearer " + server["token"],
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.request_id = 0

    def initialize(self):
        result = self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "ok-use-ok-mcp-orchestration", "version": "1"},
            },
        )
        version = result.get("protocolVersion")
        if version not in ("2025-03-26", "2025-06-18", "2025-11-25"):
            raise McpError("unsupported_protocol")
        self.headers["MCP-Protocol-Version"] = version
        self._rpc("notifications/initialized")

    def _rpc(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if method != "notifications/initialized":
            self.request_id += 1
            message["id"] = self.request_id
        timeout = 180 if method == "tools/call" else 20
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)) as conn:
            conn.request("POST", "/mcp", json.dumps(message).encode(), self.headers)
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                raise McpError(f"http_{response.status}")
            if method == "initialize":
                session = response.getheader("Mcp-Session-Id")
                if session:
                    self.headers["Mcp-Session-Id"] = session
            if "id" not in message:
                response.read()
                return None
            if response.getheader("Content-Type", "").startswith("text/event-stream"):
                reply = self._event_reply(response)
            else:
                reply = json.loads(response.read())
        if not isinstance(reply, dict) or reply.get("id") != self.request_id:
            raise McpError("unexpected_rpc_response")
        if "error" in reply or not isinstance(reply.get("result"), dict):
            raise McpError("rpc_error")
        return reply["result"]

    def _event_reply(self, response):
        """Older servers may send notifications before the matching response."""
        data = []
        for line in response:
            if line.startswith(b"data:"):
                data.append(line[5:].strip())
            elif not line.strip() and data:
                payload = b"\n".join(data).strip()
                data.clear()
                if not payload:
                    continue
                event = json.loads(payload)
                if isinstance(event, dict) and event.get("id") == self.request_id:
                    return event
        raise McpError("missing_rpc_response")

    def tools(self):
        return [tool["name"] for tool in self._rpc("tools/list", {})["tools"]]

    def call(self, name, args):
        result = self._rpc("tools/call", {"name": name, "arguments": args})
        if result.get("isError"):
            raise McpError("tool_error")
        structured = result.get("structuredContent")
        if structured is not None:
            if isinstance(structured, dict) and set(structured) == {"result"}:
                return structured["result"]
            return structured
        text = "\n".join(c["text"] for c in result["content"] if c["type"] == "text")
        if not text and name in {"list_tasks", "list_skills"}:
            return []
        return unwrap_payload({"text": text})

    def close(self):
        if "Mcp-Session-Id" not in self.headers:
            return
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
                conn.request("DELETE", "/mcp", headers=self.headers)
                response = conn.getresponse()
                if response.status not in (200, 202, 204, 404, 405):
                    raise McpError("session_cleanup_failed")
        except (OSError, http.client.HTTPException, McpError):
            print("MCP session cleanup unconfirmed", file=sys.stderr)


def load_mcpx(root):
    client = LocalMcpClient(live_server(root))
    try:
        client.initialize()
    except (OSError, http.client.HTTPException, ValueError, McpError):
        client.close()
        raise
    return client


def detect_git_baseline(root):
    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=root, stderr=subprocess.DEVNULL, timeout=5
        ).strip()

    try:
        head = git("rev-parse", "--short", "HEAD").decode("ascii")
        return {"head": head, "dirty": bool(git("status", "--porcelain"))}
    except (OSError, subprocess.SubprocessError):
        return {"head": None, "dirty": None}


def detect_ok_script_version(root):
    """Separate the project's declared version from the CLI interpreter's installation."""
    version = source = None
    for name, pattern in (
        ("uv.lock", r'name\s*=\s*"ok-script"\s*\nversion\s*=\s*"([^"]+)"'),
        ("pyproject.toml", r"""ok-script(?:\[[^\]]+\])?\s*([<>=!~]+[^"',\]]+)"""),
    ):
        path = Path(root, name)
        if path.is_file() and (match := re.search(pattern, path.read_text(encoding="utf-8"))):
            version, source = match.group(1).strip(), name
            break
    try:
        installed = metadata.version("ok-script")
    except metadata.PackageNotFoundError:
        installed = None
    return {"version": version, "source": source, "installed": installed}


def local_record(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("run_id", path.parent.name) != path.parent.name:
        return {}
    return data


def scan_local_runs(root, started_at=None):
    """Treat unconfirmed records as blocking. Age out only runs predating a verified PID."""
    directory = Path(root, "logs", "mcp")
    result = {"active_runs": [], "unknown_runs": [], "historical_runs": [], "latest_run": None}
    if not directory.is_dir():
        return result
    latest_time = -1
    for entry in directory.iterdir():
        path = entry / "status.json"
        if not path.is_file() and not (re.fullmatch("[0-9a-f]{32}", entry.name) and entry.is_dir()):
            continue
        data = local_record(path)
        state = extract_status(data)
        run = {"run_id": entry.name, "status": state or "unknown"}
        if state not in ACTIVE_STATES | TERMINAL_STATES:
            result["unknown_runs"].append(run)
            continue
        mtime = path.stat().st_mtime_ns
        if mtime > latest_time:
            latest_time = mtime
            result["latest_run"] = run
        if state in ACTIVE_STATES:
            created_at = data.get("created_at")
            if started_at and type(created_at) in (int, float) and 0 < created_at < started_at:
                result["historical_runs"].append(run)
            else:
                result["active_runs"].append(run)
    return result


def checked_runs(root, client=None, run_id=None):
    started_at = client.connection.get("process_start_time") if client else None
    runs = scan_local_runs(root, started_at)
    if client:
        ids = {run["run_id"] for run in runs["active_runs"]}
        if run_id:
            ids.add(run_id)
        runs["active_runs"] = []
        for rid in sorted(ids):
            response = client.call("get_run_status", {"run_id": rid})
            state = extract_status(response)
            if extract_run_id(response) != rid or state not in ACTIVE_STATES | TERMINAL_STATES:
                runs["unknown_runs"].append({"run_id": rid, "status": "unknown"})
            elif state in ACTIVE_STATES:
                runs["active_runs"].append({"run_id": rid, "status": state})
    elif run_id:
        path = Path(root, "logs", "mcp", run_id, "status.json")
        if not path.is_file():
            runs["unknown_runs"].append({"run_id": run_id, "status": "unknown"})
    return runs


def idle(runs):
    return not runs["active_runs"] and not runs["unknown_runs"]


def wait_with_stall_detection(
    mcp_module,
    root,
    run_id,
    timeout=600,
    stall_timeout=90,
    poll_interval=5.0,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
):
    """Stop polling on a deadline without sending a cancellation request."""
    start = last_progress = monotonic_fn()
    previous = None
    log_path = Path(root, "logs", "mcp", run_id, "run.log")
    while True:
        raw = unwrap_payload(mcp_module.call("get_run_status", {"run_id": run_id}))
        state = extract_status(raw)
        if state not in ACTIVE_STATES | TERMINAL_STATES or extract_run_id(raw) != run_id:
            raise ValueError("unconfirmed run status")
        now = monotonic_fn()
        try:
            stat = log_path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
        except FileNotFoundError:
            signature = None
        progress = (state, raw.get("phase"), signature)
        if progress != previous:
            last_progress = now
            previous = progress

        result = {
            "run_id": run_id,
            "status": state,
            "phase": raw.get("phase"),
            "stalled": False,
            "timed_out": False,
            "elapsed_sec": round(now - start, 1),
            "status_file": f"logs/mcp/{run_id}/status.json",
        }
        if state in TERMINAL_STATES:
            return result
        remaining = timeout - (now - start)
        if remaining <= 0:
            return {**result, "timed_out": True}
        if stall_timeout:
            stalled_for = now - last_progress
            if stalled_for >= stall_timeout:
                return {**result, "stalled": True, "stall_sec": round(stalled_for, 1)}
            remaining = min(remaining, stall_timeout - stalled_for)
        sleep_fn(min(remaining, poll_interval))


def wait_for_result(client, root, run_id, args):
    result = wait_with_stall_detection(
        client, root, run_id, args.timeout, args.stall_timeout, args.poll_interval
    )
    show(result)
    if result["stalled"] or result["timed_out"]:
        return 3
    return 0 if result["status"] == "succeeded" else 4


def build_retro_markdown(root, topic, run_id=None):
    """Only copy structured metadata, never log contents, probe results or diffs."""
    conn = read_connection_info(root)
    git = detect_git_baseline(root)
    version = detect_ok_script_version(root)
    state = None
    if run_id:
        path = Path(root, "logs", "mcp", run_id, "status.json")
        state = extract_status(local_record(path))
    if state not in ACTIVE_STATES | TERMINAL_STATES:
        state = "unknown"
    today = datetime.now().astimezone().date()
    lines = [
        f"# 会话复盘 {topic} ({today})",
        "",
        "## 生成记录时的本地基线",
        f"- Git HEAD {git['head'] or 'unknown'} (dirty={git['dirty']})",
        f"- ok-script 项目版本 {version['version'] or 'unknown'}",
        f"- CLI 环境版本 {version['installed'] or 'unknown'}",
        f"- 连接快照 PID {conn['pid']} (alive={conn['pid_alive']})",
        "",
        "## 观察与执行",
        "- 窗口、分辨率、语言和初始场景 [待补充]",
        "- 实际执行版本、实例与交接检查 [待补充]",
        f"- run_id {run_id or '[待补充]'}",
        f"- 本地记录状态 {state}",
    ]
    if run_id:
        lines.append(f"- 本地日志 logs/mcp/{run_id}/run.log")
    lines.extend(
        [
            "",
            "## 实机验收",
            "- 预期与可见结果 [待补充]",
            "- 资源变化、次数或其他判据 [按需补充]",
            "- 审查反馈与证据 [按需补充]",
            "- 恢复结果、根因和未验证项 [待补充]",
            "",
        ]
    )
    return "\n".join(lines)


def slugify_topic(topic):
    cleaned = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", topic.strip()).strip("_")
    return cleaned or "session"


def write_retro(root, args):
    directory = Path(root, "logs", "mcp", "observations")
    directory.mkdir(parents=True, exist_ok=True)
    date = datetime.now().astimezone().strftime("%Y%m%d")
    topic = slugify_topic(args.topic)
    target = directory / f"retro_{date}_{topic}.md"
    content = build_retro_markdown(root, topic, args.run_id)
    try:
        with target.open("w" if args.overwrite else "x", encoding="utf-8") as output:
            output.write(content)
    except FileExistsError:
        raise SystemExit("retro already exists (pass --overwrite to replace)") from None
    show({"path": sanitize_path(target, root), "written": True})
    return 0


def inspect_runs(root, args):
    online = args.check_mcp
    report = {"scope": "online" if online else "local"}
    if args.cmd == "preflight":
        report.update(
            connection=read_connection_info(root),
            git=detect_git_baseline(root),
            ok_script=detect_ok_script_version(root),
        )
    client = None
    try:
        if online:
            client = load_mcpx(root)
            tools = client.tools()
            if "get_run_status" not in tools:
                raise SystemExit("missing get_run_status")
            report.update(mcp_reachable=True, connection=client.connection, tool_count=len(tools))
        runs = checked_runs(root, client, getattr(args, "run_id", None))
    except (
        SystemExit,
        ImportError,
        OSError,
        http.client.HTTPException,
        RuntimeError,
        ValueError,
        KeyError,
    ) as exc:
        report["mcp_error"] = (
            str(exc) if isinstance(exc, (SystemExit, McpError)) else type(exc).__name__
        )
        if online:
            report.setdefault("mcp_reachable", False)
        runs = scan_local_runs(root)
    finally:
        if client is not None:
            client.close()
    confirmed = idle(runs) and "mcp_error" not in report and Path(root, "logs", "mcp").is_dir()
    if args.cmd == "assert-idle":
        show({**report, **runs, "idle": confirmed})
        return 0 if confirmed else 2
    conn = report["connection"]
    ready = confirmed and conn["pid_alive"] and conn["url"].startswith("http://")
    show({**report, "runs": runs, "ready_for_baseline": ready})
    return 2 if online and not ready else 0


def tool_request(args, root):
    if args.cmd == "run-task":
        return "run_task", {"file_path": str((root / args.file_path).resolve())}
    if args.cmd == "run-code":
        return "run_code", {"source": (root / args.file_path).read_text(encoding="utf-8-sig")}
    if args.cmd == "tasks":
        return "list_tasks", {}
    if args.cmd == "shot":
        return "screenshot", {}
    try:
        payload = json.loads(args.args)
    except json.JSONDecodeError:
        raise SystemExit("invalid JSON args") from None
    if not isinstance(payload, dict):
        raise SystemExit("MCP call args must be a JSON object")
    return args.tool, payload


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(args, "poll_interval") and (
        args.timeout <= 0
        or args.stall_timeout < 0
        or not math.isfinite(args.poll_interval)
        or args.poll_interval <= 0
    ):
        parser.error("timeout and interval must be positive, stall-timeout must be nonnegative")
    root = Path(args.project).resolve(strict=True)
    if args.cmd == "status":
        conn = read_connection_info(root)
        show(conn)
        return 0 if conn["exists"] and "error" not in conn else 1
    if args.cmd in ("preflight", "assert-idle"):
        return inspect_runs(root, args)
    if args.cmd == "retro-init":
        return write_retro(root, args)

    with closing(load_mcpx(root)) as client:
        return run_online(client, root, args)


def run_online(client, root, args):
    if args.cmd == "tools":
        show(client.tools())
        return 0
    if args.cmd == "wait":
        return wait_for_result(client, root, args.run_id, args)

    tool, payload = tool_request(args, root)
    if tool in SUBMISSIONS:
        runs = checked_runs(root, client)
        if not idle(runs):
            show({"blocked": True, "reason": "busy_or_unconfirmed", **runs})
            return 2
    result = client.call(tool, payload)
    if tool == "screenshot":
        show(screenshot_summary(result, root))
    elif tool == "list_tasks":
        rows = filter_tasks(task_rows(result), getattr(args, "grep", None))
        for row in rows:
            if row.get("file_path"):
                row["file_path"] = sanitize_path(row["file_path"], root)
        show(rows)
    elif tool in SUBMISSIONS | {"get_run_status", "stop_task"}:
        record = unwrap_payload(result)
        run_id = extract_run_id(record)
        if not run_id or not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
            raise SystemExit("unconfirmed run_id, inspect local records before retrying")
        keys = ("run_id", "operation", "state", "status", "phase", "source_sha256")
        show(
            {
                **{key: record[key] for key in keys if key in record},
                "status_file": f"logs/mcp/{run_id}/status.json",
            }
        )
        if getattr(args, "wait", False):
            return wait_for_result(client, root, run_id, args)
    else:
        show(result)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except McpError as error:
        show({"error": str(error), "detail": "check run state before retrying"})
        raise SystemExit(1) from None
    except (
        ImportError,
        OSError,
        http.client.HTTPException,
        RuntimeError,
        ValueError,
        KeyError,
    ) as error:
        show({"error": type(error).__name__, "detail": "check project, instance and run locally"})
        raise SystemExit(1) from None
