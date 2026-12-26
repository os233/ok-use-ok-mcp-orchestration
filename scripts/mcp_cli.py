"""Coordinate ok-use handoffs with a project's ok-script MCP instance."""

import argparse
import http.client
import importlib.util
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
DEFAULT_ARTIFACT_DIR = "logs/mcp"
DEFAULT_TIMEOUT = 600
DEFAULT_STALL_TIMEOUT = 0
DEFAULT_POLL_INTERVAL = 5.0


def _sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


config_guard = _sibling("mcp_config")
close_helper = _sibling("mcp_close")


def _is_positive_finite(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def run_identifier(value):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise argparse.ArgumentTypeError("invalid run_id")
    return value


def add_wait_options(parser):
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="等待上限秒数")
    parser.add_argument(
        "--stall-timeout",
        type=int,
        default=DEFAULT_STALL_TIMEOUT,
        help="无进展秒数, 0 禁用",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL,
        help="轮询间隔秒数",
    )


def add_input_options(parser):
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--target-exe", help="核对 Windows 目标进程权限, ok-nte 默认 HTGame.exe")
    target.add_argument("--no-game-input", action="store_true",
                        help="仅用于已核实不向游戏发输入的只读探针或启动流程")


def build_parser():
    parser = argparse.ArgumentParser(description="ok-script MCP orchestration CLI")
    parser.add_argument("--project", default=".", help="目标项目仓库根目录")
    parser.add_argument(
        "--artifact-dir",
        default=DEFAULT_ARTIFACT_DIR,
        help="MCP 产物目录 (默认 logs/mcp)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    doctor = sub.add_parser("doctor", help="Check dependencies without contacting MCP")
    doctor.add_argument("mode", choices=("online", "start", "desktop"))

    login = sub.add_parser("login", allow_abbrev=False, help="Check NTE login and click once")
    login.add_argument("--launch-dir", type=Path, required=True)
    login.add_argument("--ok-use-pid", type=int, required=True)
    login.add_argument("--allow-foreground", action="store_true")

    preflight = sub.add_parser("preflight", help="检查本地连接、run 与版本基线")
    preflight.add_argument("--target-exe", help="Windows target process name")
    close = sub.add_parser("close", help="仅关闭本工具启动且已核对空闲的 MCP")
    close.add_argument("--expected-pid", type=int, required=True)
    close.add_argument("--expected-latest", required=True)
    close.add_argument("--close-receipt", help=argparse.SUPPRESS)
    idle = sub.add_parser("assert-idle", help="有活跃或未确认的 run 时返回 2")
    idle.add_argument("--run-id", type=run_identifier, help="额外核对指定 run")
    for command in (preflight, idle):
        command.add_argument("--check-mcp", action="store_true", help="核对在线实例和 run")

    guide = sub.add_parser("guide", help="在线只读检查, 输出状态和下一步")
    guide.add_argument("--run-id", type=run_identifier)
    guide.add_argument("--wait-ready", type=int, choices=range(121), default=0, metavar="SECONDS")
    guide.set_defaults(check_mcp=True)

    audit = sub.add_parser("audit", help="离线复盘多次执行, 不连接服务或重投")
    audit.add_argument("ids", nargs="+", type=run_identifier)
    focus = sub.add_parser("focus-report", help="离线汇总前台切换、激活与输入记录")
    focus.add_argument("directory", type=Path)
    focus.add_argument("--csv", type=Path, help="新建逐轮 CSV, 不覆盖已有文件")
    recover = sub.add_parser("recover", help="只读本地记录, 不连接服务或重投")
    lookup = recover.add_mutually_exclusive_group(required=True)
    lookup.add_argument("--run-id", type=run_identifier)
    lookup.add_argument("--after", type=run_identifier, help="提交前记录的运行 ID")

    start = sub.add_parser("start", help="显式启动可信项目的 MCP, 不提交任务")
    add_input_options(start)
    start.add_argument("--check-only", action="store_true", help="只读核对已有实例或启动权限")
    start.add_argument("--config", default="src.config:config")
    start.add_argument(
        "--wait-ready", type=int, choices=range(1, 121), default=45, metavar="SECONDS"
    )

    sub.add_parser("tools", help="列出 MCP 工具")
    sub.add_parser("status", help="只读显示连接文件摘要")
    tasks = sub.add_parser("tasks", help="列出已注册任务")
    tasks.add_argument("--grep", help="按文本筛选任务")
    sub.add_parser("warmup", help="空闲时验证新截图, 不提交任务")
    sub.add_parser("shot", help="截图落盘并打印来源与尺寸")

    call = sub.add_parser("call", help="调用 MCP 工具")
    add_input_options(call)
    call.add_argument("tool")
    call.add_argument("args", nargs="?", default=None, help="JSON 参数对象")
    call.add_argument("--args-file", help="从 UTF-8 JSON 文件读取参数对象")

    wait = sub.add_parser("wait", help="轮询 run 到终态")
    wait.add_argument("run_id", type=run_identifier)
    add_wait_options(wait)
    for name, help_text in (("run-task", "提交 Task 文件"), ("run-code", "提交探针文件")):
        run = sub.add_parser(name, help=help_text)
        add_input_options(run)
        run.add_argument("file_path")
        run.add_argument("--expected-pid", type=int, help="委派预检确认的服务 PID")
        run.add_argument("--expected-latest", help="预检时最新 run ID, 空记录用点号")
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
    rows = value if isinstance(value, list) else task_rows(value)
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


def connection_file(root, artifact_dir=DEFAULT_ARTIFACT_DIR):
    directory = Path(root, artifact_dir)
    override = os.environ.get("MCP_CONNECTION")
    return (Path(root) / override).resolve() if override else directory / "connection.json"


def recorded_process_alive(pid, stamp):
    if not is_pid_alive(pid):
        return False
    if not _is_positive_finite(stamp):
        return True
    try:
        import psutil
    except ImportError:
        return True
    try:
        return psutil.Process(pid).create_time() <= stamp + 1
    except (psutil.Error, OSError):
        return True


def read_connection_info(root, artifact_dir=DEFAULT_ARTIFACT_DIR):
    """Offline snapshot only. The live server is selected separately."""
    path = connection_file(root, artifact_dir=artifact_dir)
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
        "pid_alive": recorded_process_alive(data["pid"], data.get("process_start_time")),
        "url": safe_url(data.get("url")),
    }


def live_server(root, artifact_dir=DEFAULT_ARTIFACT_DIR):
    """Use ok-script's PID, process start time and listening port checks."""
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        from ok.core.mcp_server import discover_mcp_servers

        servers = discover_mcp_servers(root, artifact_directory=artifact_dir)
    if len(servers) != 1:
        raise SystemExit("ambiguous_instances" if servers else "no_live_instance")
    server = servers[0]
    if Path(server["project_directory"]).resolve() != Path(root).resolve():
        raise SystemExit("project_mismatch")
    if os.environ.get("MCP_CONNECTION"):
        override = connection_file(root, artifact_dir=artifact_dir)
        try:
            record = json.loads(override.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit("invalid_connection_override") from exc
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
        self._url = server["url"]
        self._pid = server["pid"]
        self._token = server["token"]
        self._process_start_time = server.get("process_start_time")
        conn_file = server.get("connection_file")
        self._connection_file = Path(conn_file) if conn_file else None
        self.connection = {
            "exists": True,
            "pid": server["pid"],
            "pid_alive": True,
            "url": safe_url(server["url"]),
            "process_start_time": self._process_start_time,
        }
        self.headers = {
            "Authorization": "Bearer " + server["token"],
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.request_id = 0

    def _verify_pinned_connection(self):
        if self._connection_file is None:
            return
        try:
            record = json.loads(self._connection_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise McpError("connection_changed") from exc
        if not isinstance(record, dict):
            raise McpError("connection_changed")
        if (
            record.get("url") != self._url
            or record.get("pid") != self._pid
            or record.get("token") != self._token
        ):
            raise McpError("connection_changed")
        if (
            self._process_start_time is not None
            and record.get("process_start_time") != self._process_start_time
        ):
            raise McpError("connection_changed")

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

    def _rpc(self, method, params=None, *, timeout=None):
        self._verify_pinned_connection()
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if method != "notifications/initialized":
            self.request_id += 1
            message["id"] = self.request_id
        default_timeout = 180 if method == "tools/call" else 20
        effective_timeout = timeout if timeout is not None else default_timeout
        if effective_timeout <= 0:
            raise TimeoutError("request_timeout")
        with closing(
            http.client.HTTPConnection("127.0.0.1", self.port, timeout=effective_timeout)
        ) as conn:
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

    def call(self, name, args, *, timeout=None):
        result = self._rpc("tools/call", {"name": name, "arguments": args}, timeout=timeout)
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


def load_mcpx(root, artifact_dir=DEFAULT_ARTIFACT_DIR):
    client = LocalMcpClient(live_server(root, artifact_dir=artifact_dir))
    try:
        client.initialize()
    except (OSError, http.client.HTTPException, ValueError, McpError):
        client.close()
        raise
    return client


def _call_status_with_timeout(client, run_id, timeout):
    try:
        return client.call("get_run_status", {"run_id": run_id}, timeout=timeout)
    except TypeError:
        return client.call("get_run_status", {"run_id": run_id})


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
    if not isinstance(data, dict) or data.get("run_id") != path.parent.name:
        return {}
    return data


def scan_local_runs(root, started_at=None, artifact_dir=DEFAULT_ARTIFACT_DIR):
    """Treat unconfirmed records as blocking. Age out only runs predating a verified PID."""
    directory = Path(root, artifact_dir)
    result = {"active_runs": [], "unknown_runs": [], "historical_runs": [], "latest_run": None}
    if not directory.is_dir():
        return result
    latest_time = -1
    for entry in directory.iterdir():
        path = entry / "status.json"
        try:
            has_status = path.is_file()
            if not has_status and not (re.fullmatch("[0-9a-f]{32}", entry.name) and entry.is_dir()):
                continue
            data = local_record(path) if has_status else {}
            state = extract_status(data)
            run = {"run_id": entry.name, "status": state or "unknown"}
            if state not in ACTIVE_STATES | TERMINAL_STATES:
                result["unknown_runs"].append(run)
                continue
            mtime = path.stat().st_mtime_ns
        except OSError:
            result["unknown_runs"].append({"run_id": entry.name, "status": "unknown"})
            continue
        if mtime > latest_time:
            latest_time = mtime
            result["latest_run"] = run
        if state in ACTIVE_STATES:
            created_at = data.get("created_at")
            if (
                _is_positive_finite(started_at)
                and _is_positive_finite(created_at)
                and created_at < started_at
            ):
                result["historical_runs"].append(run)
            else:
                result["active_runs"].append(run)
    return result


def checked_runs(root, client=None, run_id=None, artifact_dir=DEFAULT_ARTIFACT_DIR):
    started_at = client.connection.get("process_start_time") if client else None
    runs = scan_local_runs(root, started_at, artifact_dir=artifact_dir)
    if client:
        ids = {run["run_id"] for run in runs["active_runs"]}
        if run_id:
            ids.add(run_id)
        runs["active_runs"] = []
        updated = {}
        for rid in sorted(ids):
            response = client.call("get_run_status", {"run_id": rid})
            state = extract_status(response)
            if extract_run_id(response) != rid or state not in ACTIVE_STATES | TERMINAL_STATES:
                runs["unknown_runs"].append({"run_id": rid, "status": "unknown"})
            else:
                updated[rid] = state
                if state in ACTIVE_STATES:
                    runs["active_runs"].append({"run_id": rid, "status": state})
        if run_id:
            runs["requested_status"] = updated.get(run_id)
        latest = runs.get("latest_run")
        if latest and latest["run_id"] in updated:
            latest["status"] = updated[latest["run_id"]]
    elif run_id:
        path = Path(root, artifact_dir, run_id, "status.json")
        if not path.is_file():
            runs["unknown_runs"].append({"run_id": run_id, "status": "unknown"})
    return runs


def idle(runs):
    return not runs["active_runs"] and not runs["unknown_runs"]


def wait_with_stall_detection(
    mcp_module,
    root,
    run_id,
    timeout=DEFAULT_TIMEOUT,
    stall_timeout=DEFAULT_STALL_TIMEOUT,
    poll_interval=DEFAULT_POLL_INTERVAL,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
    artifact_dir=DEFAULT_ARTIFACT_DIR,
):
    """Stop polling on a deadline without sending a cancellation request."""
    start = last_progress = monotonic_fn()
    deadline = start + timeout
    previous = None
    last_state = "running"
    last_phase = None
    log_path = Path(root, artifact_dir, run_id, "run.log")
    status_file = f"{Path(artifact_dir).as_posix().rstrip('/')}/{run_id}/status.json"
    first_iteration = True

    while True:
        now = monotonic_fn()
        remaining = deadline - now
        if not first_iteration and remaining <= 0:
            return {
                "run_id": run_id,
                "status": last_state,
                "phase": last_phase,
                "stalled": False,
                "timed_out": True,
                "elapsed_sec": round(now - start, 1),
                "status_file": status_file,
            }
        first_iteration = False
        req_timeout = max(0.001, remaining)
        if stall_timeout:
            stall_rem = stall_timeout - (now - last_progress)
            if stall_rem <= 0:
                return {
                    "run_id": run_id,
                    "status": last_state,
                    "phase": last_phase,
                    "stalled": True,
                    "timed_out": False,
                    "stall_sec": round(now - last_progress, 1),
                    "elapsed_sec": round(now - start, 1),
                    "status_file": status_file,
                }
            req_timeout = min(req_timeout, stall_rem)

        try:
            raw = unwrap_payload(_call_status_with_timeout(mcp_module, run_id, req_timeout))
        except TimeoutError:
            after = monotonic_fn()
            stalled_for = after - last_progress
            is_stalled = bool(stall_timeout and stalled_for >= stall_timeout and deadline > after)
            res = {
                "run_id": run_id,
                "status": last_state,
                "phase": last_phase,
                "stalled": is_stalled,
                "timed_out": not is_stalled,
                "elapsed_sec": round(after - start, 1),
                "status_file": status_file,
            }
            if is_stalled:
                res["stall_sec"] = round(stalled_for, 1)
            return res

        state = extract_status(raw)
        if state not in ACTIVE_STATES | TERMINAL_STATES or extract_run_id(raw) != run_id:
            raise ValueError("unconfirmed run status")
        last_state = state
        last_phase = raw.get("phase")
        now = monotonic_fn()
        try:
            stat = log_path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
        except FileNotFoundError:
            signature = None
        progress = (state, last_phase, signature)
        if progress != previous:
            last_progress = now
            previous = progress

        result = {
            "run_id": run_id,
            "status": state,
            "phase": last_phase,
            "stalled": False,
            "timed_out": False,
            "elapsed_sec": round(now - start, 1),
            "status_file": status_file,
        }
        if state in TERMINAL_STATES:
            return result
        remaining = deadline - now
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
        client,
        root,
        run_id,
        args.timeout,
        args.stall_timeout,
        args.poll_interval,
        artifact_dir=getattr(args, "artifact_dir", DEFAULT_ARTIFACT_DIR),
    )
    show(result)
    if result["stalled"] or result["timed_out"]:
        return 3
    return 0 if result["status"] == "succeeded" else 4


def build_retro_markdown(root, topic, run_id=None, artifact_dir=DEFAULT_ARTIFACT_DIR):
    """Only copy structured metadata, never log contents, probe results or diffs."""
    clean_topic = slugify_topic(topic)
    conn = read_connection_info(root, artifact_dir=artifact_dir)
    git = detect_git_baseline(root)
    version = detect_ok_script_version(root)
    state = None
    if run_id:
        path = Path(root, artifact_dir, run_id, "status.json")
        state = extract_status(local_record(path))
    if state not in ACTIVE_STATES | TERMINAL_STATES:
        state = "unknown"
    today = datetime.now().astimezone().date()
    log_rel = f"{Path(artifact_dir).as_posix().rstrip('/')}/{run_id}/run.log" if run_id else None
    lines = [
        f"# 会话复盘 {clean_topic} ({today})",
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
    if log_rel:
        lines.append(f"- 本地日志 {log_rel}")
        audit = audit_record(Path(root, artifact_dir, run_id))
        lines.extend([
            f"- 记录阶段 {audit.get('phase', 'unknown')}",
            f"- 运行总秒数 {audit.get('wall_sec', 'unknown')}",
            f"- 全日志告警计数 {audit.get('counts')}",
            f"- 下一步 {audit['next']}",
            "- 回执与运行归属、执行器空闲、临时服务关闭及设置还原需分别核验",
        ])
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
    return (cleaned[:64].strip("_")) or "session"


def write_retro(root, args):
    artifact_dir = getattr(args, "artifact_dir", DEFAULT_ARTIFACT_DIR)
    directory = Path(root, artifact_dir, "observations")
    directory.mkdir(parents=True, exist_ok=True)
    date = datetime.now().astimezone().strftime("%Y%m%d")
    topic = slugify_topic(args.topic)
    target = directory / f"retro_{date}_{topic}.md"
    content = build_retro_markdown(root, topic, args.run_id, artifact_dir=artifact_dir)
    try:
        with target.open("w" if args.overwrite else "x", encoding="utf-8") as output:
            output.write(content)
    except FileExistsError:
        raise SystemExit("retro already exists (pass --overwrite to replace)") from None
    show({"path": sanitize_path(target, root), "written": True})
    return 0


def guidance(report, runs, run_id, confirmed):
    active = runs["active_runs"]
    verified = (
        report.get("mcp_reachable") and "mcp_error" not in report and "scan_error" not in report
    )
    missing = report.get("mcp_error") == "no_live_instance"
    status = runs.get("requested_status")
    if not verified:
        state, action = ("offline" if missing else "unavailable"), "check_service"
    elif runs["unknown_runs"] or (run_id and status not in ACTIVE_STATES | TERMINAL_STATES):
        state, action = "unconfirmed", "inspect_records"
    elif active:
        state, action = "busy", "wait" if len(active) == 1 else "inspect_records"
    elif not confirmed:
        state, action = "unconfirmed", "inspect_records"
    elif run_id:
        state, action = "terminal", "verify_result" if status == "succeeded" else "inspect_failure"
    else:
        state, action = "idle", "verify_window"
    return {
        "state": state, "next": action, "run_id": run_id, "status": status,
        **({"error": report["mcp_error"]} if "mcp_error" in report else {}),
        "pid": report.get("connection", {}).get("pid"),
        "process_start_time": report.get("connection", {}).get("process_start_time"),
        "idle": state in ("terminal", "idle"),
        "active_ids": [row["run_id"] for row in active] if verified else [],
        "unverified_ids": [] if verified else [row["run_id"] for row in active],
        "latest_record": runs.get("latest_run"),
        "unknown_count": len(runs["unknown_runs"]),
        "historical_count": len(runs["historical_runs"]),
        "submitted": False,
    }


def startup_failure(reason, **details):
    return {
        "state": "unavailable", "error": reason, "next": "check_service",
        "submitted": False, "idle": False, "started": False, **details,
    }


def service_probe(root, args):
    return inspect_runs(root, argparse.Namespace(
        cmd="guide", check_mcp=True, run_id=None, artifact_dir=args.artifact_dir,
    ))


def belongs_to_launcher(pid, launcher):
    if pid == launcher:
        return True
    # Windows venv launchers may start a child using the base interpreter.
    import psutil

    try:
        return psutil.Process(pid).ppid() == launcher
    except psutil.Error:
        return False


def game_input_target(root, args):
    if args.no_game_input:
        return None
    if args.target_exe:
        return args.target_exe
    if sys.platform == "win32" and (root / "src/interaction/NTEInteraction.py").is_file():
        return "HTGame.exe"
    return None


def check_service_permissions(result, target, expected_target_pid=None):
    if not target or not result.get("idle"):
        return result
    permissions = input_permissions(result["pid"], target)
    result["input_permissions"] = permissions
    if not permissions["ready"]:
        result.update(error="input_permissions_failed", next="check_service")
    elif expected_target_pid is not None and permissions["target_pid"] != expected_target_pid:
        result.update(error="target_pid_changed", next="verify_window")
    return result


def launch_once(root, args, pending):
    target = game_input_target(root, args)
    probe = service_probe(root, args)
    if probe["state"] != "offline":
        return check_service_permissions({**probe, "started": False}, target)
    if os.environ.get("MCP_CONNECTION"):
        return startup_failure("connection_override_offline")
    if pending.exists():
        saved = pending.read_text(encoding="ascii").strip()
        if not saved.isdecimal() or not 0 < int(saved) <= 0x7FFFFFFF:
            return startup_failure("invalid_pending_pid")
        if is_pid_alive(int(saved)):
            return startup_failure("startup_pending", launcher_pid=int(saved))
    if read_connection_info(root)["pid_alive"]:
        return startup_failure("unconfirmed_connection")
    plan = {}
    if target:
        permissions = input_permissions(os.getpid(), target)
        plan = {"target_exe": target, "target_pid": permissions.get("target_pid"),
                "target_elevated": permissions.get("target_elevated"),
                "launcher_elevated": permissions.get("service_elevated")}
        if not permissions["ready"]:
            if permissions.get("target_elevated") and permissions.get("service_elevated") is False:
                return startup_failure("launcher_permission_mismatch", **plan,
                                       next="use_authorized_elevated_launcher")
            return startup_failure(permissions["reason"], **plan, next="verify_window")
    if args.check_only:
        return {"state": "planned", "next": "start_here", "idle": False,
                "started": False, "submitted": False, **plan}
    launcher = close_helper.elevated(os.getpid())
    if os.name == "nt" and launcher is None:
        return startup_failure("launcher_permission_unknown")
    guard = None
    if (args.config == "src.config:config"
            and (root / "src/interaction/NTEInteraction.py").is_file()):
        try:
            guard = config_guard.snapshot(root, pending.parent)
        except (OSError, ValueError) as exc:
            return startup_failure("config_backup_failed", cause=type(exc).__name__)
    command = [sys.executable, "-m", "ok", "mcp", "--config", args.config, "--port", "0"]
    try:
        child = subprocess.Popen(
            command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        if guard:
            config_guard.restore(root, pending.parent, guard)
        return startup_failure("launch_failed", cause=type(exc).__name__)
    pending.write_text(str(child.pid), encoding="ascii")
    deadline = time.monotonic() + args.wait_ready
    while True:
        code = child.poll()
        if code is not None:
            pending.unlink()
            return startup_failure("process_exited", launcher_pid=child.pid, exit_code=code)
        probe = service_probe(root, args)
        if probe["state"] != "offline":
            pid = probe.get("pid")
            if not pid:
                return {**probe, "started": False, "launcher_pid": child.pid}
            if child.poll() is not None or not belongs_to_launcher(pid, child.pid):
                return startup_failure("instance_changed", pid=pid, launcher_pid=child.pid)
            stamp = probe.get("process_start_time")
            if _is_positive_finite(stamp):
                receipt = pending.with_name(".started.json")
                owner = {"pid": pid, "start": stamp, "launcher_elevated": launcher}
                if guard:
                    owner["config_guard"] = guard
                    try:
                        config_guard.seal(
                            root, pending.parent, guard,
                            target_pid=plan.get("target_pid") if target == "HTGame.exe" else None,
                        )
                    except (OSError, ValueError):
                        probe = dict(probe, error="config_checkpoint_failed", next="verify_config")
                    probe = {**probe, "protected_configs": list(guard["files"])}
                receipt.write_text(json.dumps(owner), encoding="ascii")
            elif guard:
                probe = dict(probe, error="missing_process_stamp", next="verify_config")
            pending.unlink()
            result = {**probe, "started": True, "launcher_pid": child.pid, **plan}
            return check_service_permissions(result, target, plan.get("target_pid"))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return startup_failure("startup_timeout", launcher_pid=child.pid, next="guide")
        time.sleep(min(1, remaining))


def start_service(root, args):
    return locked_service(root, args, close=False)


def close_owned(root, args):
    result = locked_service(root, args, close=True)
    if result.get("reason") == "handoff_close":
        # Release the startup lock before the matching process reacquires it.
        return close_helper.handoff(root, args, result["digest"])
    return result


def locked_service(root, args, *, close):
    if close and (args.artifact_dir != DEFAULT_ARTIFACT_DIR
                  or not (root / DEFAULT_ARTIFACT_DIR / ".started.json").is_file()):
        return {"closed": False, "submitted": False, "reason": "no_start_receipt"}
    if args.artifact_dir != DEFAULT_ARTIFACT_DIR:
        return startup_failure("unsupported_artifact_dir")
    if not close and not re.fullmatch(r"[A-Za-z_]\w*(?:\.\w+)*:[A-Za-z_]\w*", args.config):
        return startup_failure("invalid_config")
    directory = root / DEFAULT_ARTIFACT_DIR
    if not close and args.check_only:
        return launch_once(root, args, directory / ".startup.pid")
    directory.mkdir(parents=True, exist_ok=True)
    # The OS releases the lock even when the starting CLI is interrupted.
    with (directory / ".startup.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if close:
                return {"closed": False, "submitted": False, "reason": "startup_lock_unavailable"}
            return startup_failure("startup_lock_unavailable", cause=type(exc).__name__)
        if close:
            return _close_owned(root, args)
        return launch_once(root, args, directory / ".startup.pid")


def _close_owned(root, args):
    """Exit through the pinned host only after confirming ownership and idle runs."""
    blocked = {"closed": False, "submitted": False}
    receipt = root / DEFAULT_ARTIFACT_DIR / ".started.json"
    if args.artifact_dir != DEFAULT_ARTIFACT_DIR or not receipt.is_file():
        return {**blocked, "reason": "no_start_receipt"}
    receipt_bytes = receipt.read_bytes()
    digest = config_guard.digest(receipt_bytes)
    if args.close_receipt is not None and args.close_receipt != digest:
        return {**blocked, "reason": "close_receipt_changed"}
    owner = json.loads(receipt_bytes)
    guard = owner.pop("config_guard", None)
    launcher = owner.pop("launcher_elevated", None)
    pid = args.expected_pid
    with closing(load_mcpx(root)) as client:
        stamp = client.connection.get("process_start_time")
        if (not _is_positive_finite(stamp) or client.connection["pid"] != pid
                or owner != {"pid": pid, "start": stamp}):
            return {**blocked, "reason": "owner_mismatch"}
        runs = checked_runs(root, client)
        latest = runs["latest_run"]
        if not idle(runs) or args.expected_latest != (latest["run_id"] if latest else "."):
            return {**blocked, "reason": "busy_or_changed"}
        caller = close_helper.elevated(os.getpid())
        if launcher is not None or guard is not None or args.close_receipt is not None:
            service = close_helper.elevated(pid)
            if launcher is None:
                launcher = service
            if service is None or caller is None or service is not launcher:
                return {**blocked, "reason": "close_permission_unconfirmed"}
            if args.close_receipt is not None and not (caller and launcher):
                return {**blocked, "reason": "close_handoff_mismatch"}
            if launcher and not caller:
                return {**blocked, "reason": "handoff_close", "digest": digest}
            if caller and not launcher:
                return {**blocked, "reason": "use_standard_launcher"}
        if guard is not None:
            try:
                config_guard.check_access(receipt.parent, guard)
            except (OSError, TypeError, KeyError, ValueError):
                return {**blocked, "reason": "config_backup_inaccessible"}
        result = unwrap_payload(client.call("exit_process", {"reason": "owned session complete"}))
        if result.get("pid") != pid or result.get("state") != "exiting":
            return {**blocked, "reason": "exit_unconfirmed"}
    deadline = time.monotonic() + 15
    while recorded_process_alive(pid, stamp):
        if time.monotonic() >= deadline:
            return {**blocked, "reason": "exit_timeout"}
        time.sleep(0.2)
    result = {"pid": pid, "closed": True, "submitted": False,
              "launcher_elevated": launcher, "closer_elevated": caller}
    if guard is not None:
        try:
            connection = read_connection_info(root)
            if (receipt.read_bytes() != receipt_bytes or is_pid_alive(pid)
                    or connection["pid_alive"] or connection.get("error")):
                return dict(result, error="config_owner_changed")
            restored = config_guard.restore(root, receipt.parent, guard)
            result["configs"] = restored
            if any(v not in ("unchanged", "restored") for v in restored.values()):
                result["error"] = "config_review_required"
        except (OSError, ValueError, KeyError, TypeError):
            result["error"] = "config_review_required"
    return result


def input_permissions(pid, target):
    if os.name != "nt":
        return {"ready": False, "reason": "requires_windows"}
    try:
        import psutil
        import pywintypes
        import win32api
        import win32security
    except ImportError:
        return {"ready": False, "reason": "requires_psutil_and_pywin32"}

    def elevated(process_id):
        process = win32api.OpenProcess(0x1000, False, process_id)
        token = win32security.OpenProcessToken(process, 8)
        return bool(win32security.GetTokenInformation(token, 20))

    try:
        matches = [p.pid for p in psutil.process_iter(["name"])
                   if (p.info["name"] or "").casefold() == target.casefold()]
        if len(matches) != 1:
            return {"ready": False, "reason": "target_not_unique", "matches": len(matches)}
        service, game = elevated(pid), elevated(matches[0])
    except (psutil.Error, pywintypes.error, OSError):
        return {"ready": False, "reason": "token_unavailable"}
    return {"target_pid": matches[0], "target_elevated": game, "service_elevated": service,
            "ready": service or not game}


def log_alerts(path):
    """Return diagnostic labels from the last 64 KiB, or None if unavailable."""
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - 65536))
            tail = stream.read(65536)
    except OSError:
        return None
    return classify_alerts(tail)


def classify_alerts(tail):
    alerts = []
    if re.search(rb"PostMessage failed[^\r\n]*\(5,", tail):
        alerts.append("input_access_denied")
    if b"Selected capture method is not supported" in tail:
        alerts.append("capture_unsupported")
    return alerts


def same_source(records):
    valid = [
        value.lower() for record in records
        if isinstance(value := record.get("source_sha256"), str)
        and re.fullmatch("[0-9a-fA-F]{64}", value)
    ]
    if len(set(valid)) > 1:
        return False
    return True if len(valid) == len(records) >= 2 else None


ACTION_MARKER = re.compile(
    rb"^\d\d:\d\d:\d\d\.\d{3} INFO Task:(?:MCP_EFFECT=(requested|observed|key_sent)\s*$"
    rb"|(?:REAL\d+|TERMINAL) (?:(?P<requested>supply button=\d+ reserved=)"
    rb"|(?P<observed>after action=)|(?P<key_sent>X sent=True)\s*$))"
)


def action_marker(line):
    match = ACTION_MARKER.match(line)
    if match:
        return match.lastgroup or match[1].decode("ascii")


def audit_record(directory, *, record=None):
    """Classify local evidence only. Never infer online idleness or cleanup."""
    data = local_record(directory / "status.json") if record is None else record
    state = extract_status(data)
    row = {"run_id": directory.name, "state": "unknown", "next": "inspect_records"}
    if state not in ACTIVE_STATES | TERMINAL_STATES:
        return row
    phase = data.get("phase")
    if phase not in ("preparing", "running", "finished", "queued", "stopping"):
        phase = "unknown"
    counts = {}
    windows = {}
    effects = {}
    try:
        with (directory / "run.log").open("rb") as stream:
            for line in stream:
                if event := action_marker(line):
                    effects[event] = effects.get(event, 0) + 1
                alerts = classify_alerts(line)
                if b"Native WGC GPU readback stalled" in line:
                    alerts.append("capture_stall")
                alerts.extend(level for level in ("WARNING", "ERROR")
                              if f" {level} ".encode() in line)
                if not alerts:
                    continue
                stamp = re.match(rb"^((?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\.\d{3}) ", line)
                for alert in alerts:
                    counts[alert] = counts.get(alert, 0) + 1
                    if stamp:
                        value = stamp[1].decode("ascii")
                        windows.setdefault(alert, [value, value])[1] = value
    except OSError:
        counts = None
        windows.clear()
    row["action_evidence"] = effects if counts is not None else None
    row["alert_windows"] = windows
    first_error, last_error = windows.get("ERROR", (None, None))
    if state in ACTIVE_STATES:
        action = "verify_online"
    elif counts is None:
        action = "inspect_records"
    elif "input_access_denied" in counts:
        action = "verify_input_permissions"
    elif state == "failed" and phase == "preparing" and "capture_unsupported" in counts:
        action = "verify_preparing_and_idle"
    elif effects:
        action = "verify_effects"
    elif state != "succeeded":
        action = "inspect_failure"
    elif counts:
        action = "inspect_alerts"
    else:
        action = "verify_business_result"
    row.update(state=state, phase=phase, last_phase=phase, terminal=state in TERMINAL_STATES,
               counts=counts, next=action, first_error=first_error, last_error=last_error,
               succeeded_with_errors=state == "succeeded" and bool(counts and counts.get("ERROR")))
    start, end = data.get("created_at"), data.get("finished_at")
    if _is_positive_finite(start) and _is_positive_finite(end) and end >= start:
        row["wall_sec"] = round(end - start, 3)
    return row


def recovery_record(directory, *, data=None):
    if data is None:
        data = local_record(directory / "status.json")
    state = extract_status(data)
    if state not in ACTIVE_STATES | TERMINAL_STATES:
        return None
    created = data.get("created_at")
    operation = data.get("operation")
    return {
        "run_id": directory.name,
        "state": state,
        "created_at": created if _is_positive_finite(created) else None,
        "operation": operation if isinstance(operation, str) and operation in SUBMISSIONS else None,
    }


def recover_local(directory, args):
    """Local evidence cannot establish online idleness or authorize another submission."""
    result = {
        "scope": "local", "submitted": False, "run_id": args.run_id, "next": "inspect_records",
    }
    if args.run_id:
        target = directory / args.run_id
        data = local_record(target / "status.json")
        record = recovery_record(target, data=data)
        if not record:
            return result, 2
        state = record["state"]
        if state in ACTIVE_STATES:
            result["next"] = "verify_online"
        else:
            result["next"] = "review_result" if state == "succeeded" else "inspect_failure"
        audit = audit_record(target, record=data)
        result["action_evidence"] = audit["action_evidence"]
        if audit["action_evidence"] and state in TERMINAL_STATES:
            result["next"] = "verify_effects"
        return {**result, "record": record}, 0

    anchor = recovery_record(directory / args.after)
    if not anchor or anchor["created_at"] is None:
        return {**result, "error": "unverified_anchor"}, 2
    candidates = []
    uncertain = 0
    try:
        for entry in directory.iterdir():
            if entry.name == args.after or not re.fullmatch(r"[a-zA-Z0-9_-]+", entry.name):
                continue
            if not (entry / "status.json").is_file() and not (
                re.fullmatch("[0-9a-f]{32}", entry.name) and entry.is_dir()
            ):
                continue
            record = recovery_record(entry)
            if not record or record["created_at"] in (None, anchor["created_at"]):
                uncertain += 1
            elif record["created_at"] > anchor["created_at"]:
                candidates.append(record)
    except OSError:
        return {**result, "error": "scan_failed"}, 2
    candidates.sort(key=lambda row: (row["created_at"], row["run_id"]))
    result.update(candidates=candidates, uncertain_count=uncertain, after=args.after)
    if not candidates or uncertain:
        return result, 2
    result["next"] = "verify_ownership"
    return result, 0


def guide_runs(root, args):
    deadline = time.monotonic() + args.wait_ready
    while True:
        result = inspect_runs(root, args)
        remaining = deadline - time.monotonic()
        if result["state"] != "offline" or remaining <= 0:
            break
        time.sleep(min(2, remaining))
    show(result)
    if result["state"] == "busy":
        return 3
    if not result["idle"]:
        return 2
    return 4 if result["next"] == "inspect_failure" else 0


def inspect_runs(root, args):
    artifact_dir = getattr(args, "artifact_dir", DEFAULT_ARTIFACT_DIR)
    online = args.check_mcp
    report = {"scope": "online" if online else "local"}
    if args.cmd == "preflight":
        report.update(
            connection=read_connection_info(root, artifact_dir=artifact_dir),
            git=detect_git_baseline(root),
            ok_script=detect_ok_script_version(root),
        )
    client = None
    try:
        if online:
            client = load_mcpx(root, artifact_dir=artifact_dir)
            tools = client.tools()
            if "get_run_status" not in tools:
                raise SystemExit("missing get_run_status")
            report.update(mcp_reachable=True, connection=client.connection, tool_count=len(tools))
        runs = checked_runs(
            root,
            client,
            getattr(args, "run_id", None),
            artifact_dir=artifact_dir,
        )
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
        try:
            runs = scan_local_runs(root, artifact_dir=artifact_dir)
        except OSError as scan_exc:
            report["scan_error"] = type(scan_exc).__name__
            runs = {
                "active_runs": [],
                "unknown_runs": [],
                "historical_runs": [],
                "latest_run": None,
            }
    finally:
        if client is not None:
            client.close()
    confirmed = (
        idle(runs)
        and "mcp_error" not in report
        and "scan_error" not in report
        and Path(root, artifact_dir).is_dir()
    )
    if args.cmd == "guide":
        result = guidance(report, runs, args.run_id, confirmed)
        if args.run_id:
            result["log_alerts"] = log_alerts(Path(root, artifact_dir, args.run_id, "run.log"))
        return result
    if args.cmd == "assert-idle":
        show({**report, **runs, "idle": confirmed})
        return 0 if confirmed else 2
    conn = report["connection"]
    ready = confirmed and conn["pid_alive"] and conn["url"].startswith("http://")
    if args.target_exe:
        permissions = input_permissions(conn["pid"], args.target_exe) if online and ready else {
            "ready": False, "reason": "online_idle_required",
        }
        report["input_permissions"] = permissions
        ready = ready and permissions["ready"]
    show({**report, "runs": runs, "ready_for_baseline": ready})
    return 2 if online and not ready else 0


def _fail_arg(parser, message):
    if parser is not None:
        parser.error(message)
    raise SystemExit(2)


def tool_request(args, root, parser=None):
    if args.cmd == "run-task":
        target = (root / args.file_path).resolve()
        if not target.is_file() or target.suffix.lower() != ".py":
            _fail_arg(parser, f"run-task requires an existing .py file: {args.file_path}")
        return "run_task", {"file_path": str(target)}
    if args.cmd == "run-code":
        target = (root / args.file_path).resolve()
        if not target.is_file():
            _fail_arg(parser, f"run-code file not found: {args.file_path}")
        return "run_code", {"source": target.read_text(encoding="utf-8-sig")}
    if args.cmd == "tasks":
        return "list_tasks", {}
    if args.cmd in ("shot", "warmup"):
        return "screenshot", {}

    args_file = getattr(args, "args_file", None)
    raw_args = getattr(args, "args", None)
    if args_file and raw_args is not None:
        _fail_arg(parser, "cannot pass both positional args and --args-file")
    if args_file:
        source_path = (root / args_file).resolve()
        if not source_path.is_file():
            _fail_arg(parser, f"args-file not found: {args_file}")
        raw_text = source_path.read_text(encoding="utf-8-sig")
    else:
        raw_text = "{}" if raw_args is None else raw_args

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError:
        _fail_arg(parser, "invalid JSON args")
    if not isinstance(payload, dict):
        _fail_arg(parser, "MCP call args must be a JSON object")
    return args.tool, payload


def dependency_report(mode):
    packages = {"ok_use": "ok-use"} if mode == "desktop" else {"ok": "ok-script"}
    if mode == "start":
        packages["psutil"] = "psutil"
    missing = [pkg for name, pkg in packages.items() if not importlib.util.find_spec(name)]
    hints = []
    if missing:
        if mode == "desktop":
            hints.append("Use ok-use Python. For a new tool environment: uv tool install ok-use")
        else:
            hints.append("Use project Python and restore host dependencies per its README.")
    return {"mode": mode, "missing": missing, "hints": hints, "submitted": False}


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        report = dependency_report(args.mode)
        show(report)
        return 2 if report["missing"] else 0
    if hasattr(args, "poll_interval") and (
        args.timeout <= 0
        or args.stall_timeout < 0
        or not math.isfinite(args.poll_interval)
        or args.poll_interval <= 0
    ):
        parser.error("timeout and interval must be positive, stall-timeout must be nonnegative")
    root = Path(args.project).resolve(strict=True)
    artifact_dir = getattr(args, "artifact_dir", DEFAULT_ARTIFACT_DIR)
    if args.cmd == "login":
        state = read_connection_info(root, artifact_dir)
        if state["pid_alive"] or state.get("error") or os.environ.get("MCP_CONNECTION"):
            show({"phase": "login", "submitted": False, "next": "guide"})
            return 2
        desktop = Path.home() / "AppData/Roaming/uv/tools/ok-use/Scripts/python.exe"
        command = [str(desktop), "-I", "-B", str(Path(__file__).with_name("nte_login.py")),
                   str(args.launch_dir.resolve()), str(args.ok_use_pid)]
        if args.allow_foreground:
            command.append("--allow-foreground")
        try:
            result = subprocess.run(command, cwd=root, check=False)
        except OSError:
            show({"phase": "login", "submitted": False, "next": "check_ok_use"})
            return 2
        return result.returncode
    if args.cmd == "close":
        result = close_owned(root, args)
        show(result)
        return 0 if result["closed"] and not result.get("error") else 2
    if args.cmd == "focus-report":
        try:
            data = _sibling("mcp_focus").report(
                root / args.directory, root / args.csv if args.csv else None
            )
        except (OSError, ValueError) as exc:
            show({"error": "focus_report_failed", "cause": type(exc).__name__, "submitted": False})
            return 2
        show(data)
        return 0 if data["rows"] and not data["invalid"] else 2
    if args.cmd == "audit":
        if len(set(args.ids)) != len(args.ids):
            parser.error("duplicate run ID")
        directories = [root / artifact_dir / rid for rid in args.ids]
        records = [local_record(d / "status.json") for d in directories]
        rows = [audit_record(d, record=r) for d, r in zip(directories, records)]
        inspect = [row["run_id"] for row in rows if row["next"] != "verify_business_result"]
        show({
            "scope": "local", "submitted": False, "runs": rows, "inspect_ids": inspect,
            "same_source": same_source(records),
            "pending": ["verify_business_result", "verify_online_idle", "verify_restoration"],
        })
        return 2 if inspect else 0
    if args.cmd == "recover":
        result, code = recover_local(root / artifact_dir, args)
        show(result)
        return code
    if args.cmd == "start":
        result = start_service(root, args)
        show(result)
        if result["state"] == "busy":
            return 3
        return 0 if result["state"] in ("planned", "idle") and not result.get("error") else 2
    if args.cmd == "status":
        conn = read_connection_info(root, artifact_dir=artifact_dir)
        show(conn)
        return 0 if conn["exists"] and "error" not in conn else 1
    if args.cmd == "guide":
        return guide_runs(root, args)
    if args.cmd in ("preflight", "assert-idle"):
        return inspect_runs(root, args)
    if args.cmd == "retro-init":
        return write_retro(root, args)

    preparsed = None
    if args.cmd not in ("tools", "wait"):
        preparsed = tool_request(args, root, parser)

    with closing(load_mcpx(root, artifact_dir=artifact_dir)) as client:
        return run_online(client, root, args, preparsed=preparsed)


def prepare_submission(client, root, args, tool, artifact_dir):
    pid = client.connection["pid"]
    target = game_input_target(root, args) if tool in ("run_task", "run_code") else None
    target_pid = None
    anchor = getattr(args, "expected_latest", None)
    expected = getattr(args, "expected_pid", None)
    report = {"pid": pid, "capture_ready": False, "submitted": False}
    while True:
        runs = checked_runs(root, client, artifact_dir=artifact_dir)
        if not idle(runs):
            return {**report, **runs, "capture_ready": False, "reason": "busy_or_unconfirmed"}
        if expected is not None or anchor is not None:
            latest = runs["latest_run"]
            if not expected or expected != pid or anchor != (latest["run_id"] if latest else "."):
                return {"reason": "handoff_mismatch"}
        if target and (not report.get("attempts") or report["capture_ready"]):
            permissions = input_permissions(pid, target)
            report["input_permissions"] = permissions
            if not permissions["ready"]:
                return {**report, "reason": "input_permissions_failed"}
            if target_pid is not None and target_pid != permissions["target_pid"]:
                return {**report, "reason": "target_pid_changed"}
            target_pid = permissions["target_pid"]
        if tool == "reload_tasks" or report["capture_ready"] or report.get("attempts") == 3:
            return report
        report["attempts"] = report.get("attempts", 0) + 1
        try:
            frame = unwrap_payload(client.call("screenshot", {}, timeout=7))
        except McpError as exc:
            if str(exc) != "tool_error":
                raise
            report["reason"] = "capture_failed"
        else:
            path = frame.get("path") if isinstance(frame, dict) else None
            if (
                isinstance(path, str)
                and frame.get("cached") is False
                and all(type(frame.get(k)) is int and frame[k] > 0 for k in ("width", "height"))
                and Path(path).is_absolute()
                and Path(path).is_relative_to(root / artifact_dir)
                and Path(path).is_file() and Path(path).stat().st_size
            ):
                report.pop("reason", None)
                report.update(screenshot_summary(frame, root), capture_ready=True)
                continue
            report["reason"] = "invalid_or_cached_frame"
        if report["attempts"] < 3:
            time.sleep(0.5)


def run_online(client, root, args, preparsed=None):
    artifact_dir = getattr(args, "artifact_dir", DEFAULT_ARTIFACT_DIR)
    if args.cmd == "tools":
        show(client.tools())
        return 0
    if args.cmd == "wait":
        return wait_for_result(client, root, args.run_id, args)

    tool, payload = preparsed if preparsed is not None else tool_request(args, root)
    if tool in SUBMISSIONS or args.cmd == "warmup":
        report = prepare_submission(client, root, args, tool, artifact_dir)
        if report.get("reason"):
            show({**report, "blocked": True, "submitted": False})
            return 2
        if args.cmd == "warmup":
            show(report)
            return 0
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
        if tool in {"get_run_status", "stop_task"}:
            expected_id = payload.get("run_id")
            if expected_id and run_id != expected_id:
                raise SystemExit("mismatched run_id in response")
            if extract_status(record) not in ACTIVE_STATES | TERMINAL_STATES:
                raise SystemExit("invalid run status in response")
        status_file = f"{Path(artifact_dir).as_posix().rstrip('/')}/{run_id}/status.json"
        keys = ("run_id", "operation", "state", "status", "phase", "source_sha256")
        show(
            {
                **{key: record[key] for key in keys if key in record},
                "status_file": status_file,
            }
        )
        if getattr(args, "wait", False):
            return wait_for_result(client, root, run_id, args)
    else:
        show(result)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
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
