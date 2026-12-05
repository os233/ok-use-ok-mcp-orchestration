"""ok-script MCP 薄命令行客户端，复用项目的 tools/mcp/_mcpx.py。

示例（在仓库根目录执行）：
    .\\.venv\\Scripts\\python.exe <skill>/scripts/mcp_cli.py --project . status
    .\\.venv\\Scripts\\python.exe <skill>/scripts/mcp_cli.py --project . tools
    .\\.venv\\Scripts\\python.exe <skill>/scripts/mcp_cli.py --project . tasks --grep Anomaly
    .\\.venv\\Scripts\\python.exe <skill>/scripts/mcp_cli.py --project . run-task src/tasks/BankEntrancePath.py --wait
"""

import argparse
import json
import os
import sys
from urllib.parse import urlsplit


def build_parser():
    parser = argparse.ArgumentParser(description="ok-script MCP CLI")
    parser.add_argument("--project", default=".", help="ok-nte 仓库根目录")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("tools", help="列出 MCP 工具")
    sub.add_parser("status", help="只读显示 MCP 连接摘要, 不输出 token")
    tasks = sub.add_parser("tasks", help="列出已注册任务")
    tasks.add_argument("--grep", default=None, help="只保留包含该文本的任务")
    sub.add_parser("shot", help="截图落盘并只打印路径与尺寸")

    call = sub.add_parser("call", help="调用任意 MCP 工具")
    call.add_argument("tool")
    call.add_argument("args", nargs="?", default="{}", help="JSON 参数对象")

    wait = sub.add_parser("wait", help="轮询 run 到终态")
    wait.add_argument("run_id")
    wait.add_argument("--timeout", type=int, default=600)

    run_task = sub.add_parser("run-task", help="提交任务文件")
    run_task.add_argument("file_path")
    run_task.add_argument("--wait", action="store_true")
    run_task.add_argument("--timeout", type=int, default=600, help="--wait 的超时秒数")

    run_code = sub.add_parser("run-code", help="从文件提交探针代码")
    run_code.add_argument("file_path")
    run_code.add_argument("--wait", action="store_true")
    run_code.add_argument("--timeout", type=int, default=600, help="--wait 的超时秒数")

    return parser


def show(value):
    if isinstance(value, (dict, list)):
        print(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        print(value)


def filter_tasks(value, pattern):
    """Keep only task JSON objects that contain the pattern (case-insensitive)."""
    text = value.get("text") if isinstance(value, dict) else None
    if not isinstance(text, str) or not pattern:
        return value
    lowered = pattern.lower()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        kept = [item for item in parsed if lowered in json.dumps(item, ensure_ascii=False).lower()]
        return {"text": json.dumps(kept, ensure_ascii=False, indent=2)}
    objects = text.replace("}\n{", "}\x00{").split("\x00")
    kept = [chunk for chunk in objects if lowered in chunk.lower()]
    return {"text": "\n".join(kept)}


def safe_url(value):
    """Return a URL without userinfo, query or fragment so tokens never leak."""
    if not isinstance(value, str) or not value:
        return "<missing>"
    try:
        parts = urlsplit(value)
    except ValueError:
        return "<invalid-url>"
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}{parts.path}" if parts.scheme else host


def screenshot_summary(value):
    """Reduce a screenshot result to path and size, never printing image data."""
    payload = value
    if isinstance(value, dict) and "path" not in value and isinstance(value.get("text"), str):
        try:
            payload = json.loads(value["text"])
        except json.JSONDecodeError:
            return value
    if not isinstance(payload, dict) or "path" not in payload:
        return value
    keys = ("path", "width", "height", "cached")
    return {key: payload[key] for key in keys if key in payload}


def main():
    args = build_parser().parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    root = os.path.abspath(args.project)
    os.chdir(root)

    if args.cmd == "status":
        path = os.path.join(root, "logs", "mcp", "connection.json")
        if not os.path.isfile(path):
            raise SystemExit("no connection file; start MCP service first")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        show({"pid": data.get("pid"), "url": safe_url(data.get("url"))})
        return

    sys.path.insert(0, os.path.join(root, "tools", "mcp"))
    import _mcpx as m

    m.init()

    if args.cmd == "tools":
        show(m.tools())
    elif args.cmd == "tasks":
        value = m.call("list_tasks")
        if args.grep:
            value = filter_tasks(value, args.grep)
        show(value)
    elif args.cmd == "shot":
        show(screenshot_summary(m.call("screenshot", {})))
    elif args.cmd == "call":
        try:
            payload = json.loads(args.args)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"invalid JSON args: {exc}")
        if not isinstance(payload, dict):
            raise SystemExit("MCP call args must be a JSON object")
        show(m.call(args.tool, payload))
    elif args.cmd == "wait":
        show(m.wait(args.run_id, timeout=args.timeout))
    elif args.cmd == "run-task":
        result = m.call("run_task", {"file_path": os.path.abspath(args.file_path)})
        show(result)
        if args.wait:
            run_id = result.get("run_id") if isinstance(result, dict) else None
            if not run_id:
                raise SystemExit("run submitted without run_id; cannot wait")
            show(m.wait(run_id, timeout=args.timeout))
    elif args.cmd == "run-code":
        with open(args.file_path, encoding="utf-8") as fh:
            source = fh.read()
        result = m.call("run_code", {"source": source})
        show(result)
        if args.wait:
            run_id = result.get("run_id") if isinstance(result, dict) else None
            if not run_id:
                raise SystemExit("run submitted without run_id; cannot wait")
            show(m.wait(run_id, timeout=args.timeout))


if __name__ == "__main__":
    main()
