# ok-script MCP 连接方式

## 优先方式：原生工具

当前 CodeBuddy 会话若已注入 `mcp__ok-nte__*`，直接调用这些工具，不需要命令行客户端。新会话才会注入工具；旧会话不会动态获得新工具。

## 兜底方式：仓库自带客户端

仓库提供 `tools/mcp/_mcpx.py`（仅标准库，兼容 SSE 响应）。skill 自带 `scripts/mcp_cli.py` 是对它的薄封装。

在仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . status
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . tools
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . tasks
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . call get_run_status '{"run_id":"..."}'
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . run-task src/tasks/BankEntrancePath.py --wait
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . run-code path\to\probe.py --wait
```

`status` 只读 `logs/mcp/connection.json`，输出 `pid` 与去掉 token 的 URL，用于会话开始时记录版本基线。`call` 可直接调用任意工具，参数必须是 JSON 对象。

### PowerShell 引号规则

单引号内直接写双引号，不要在双引号前加反斜杠：

```powershell
# 正例
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . call reload_tasks '{"task_ids":["src.tasks.AnomalyTask.AnomalyTask"]}'

# 反例：PowerShell 会把反斜杠原样传给 Python，json.loads 报 Expecting property name
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . call reload_tasks '{\"task_ids\":[\"src.tasks.AnomalyTask.AnomalyTask\"]}'
```

### tasks 输出过滤

`tasks` 会打印全部任务，直接读会占满上下文。用新增的 `--grep` 只保留匹配项；客户端先尝试解析 JSON 数组，失败时退回按对象块过滤：

```powershell
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . tasks --grep Anomaly
```

### 截图落盘与局部裁剪

不要把 ok-use 的整张 base64 截图直接读进上下文。优先让 MCP 落盘，再用 PIL 裁剪：

```powershell
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . shot
# 输出示例：{"path": "...\\logs\\mcp\\observations\\<id>.png", "width": 1920, "height": 1080}

.\.venv\Scripts\python.exe -c "from PIL import Image; im=Image.open(r'logs/mcp/observations/<id>.png'); im.crop((0,120,700,900)).save(r'logs/mcp/observations/crop.png')"
```

然后只 `read_file` 裁剪后的小图。ok-use 直接 `screenshot` 时把 `max_size` 压到 900 以内。

### 重载并验证代码生效

改完任务代码后：

```powershell
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . call reload_tasks '{"task_ids":["src.tasks.AnomalyTask.AnomalyTask"]}'
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . wait <reload_run_id> --timeout 60
```

再在 `run_code` 里断言新代码真的加载：

```python
import inspect

t = self.get_task("src.tasks.AnomalyTask.AnomalyTask")
if "_tap_interac" not in inspect.getsource(t.do_combat_and_claim):
    raise RuntimeError("stale module cache; reload failed")
```

### 长任务异步轮询

预计超过 10 分钟的 run 不要用 `--wait`（默认等待上限约 600 秒），提交后轮询：

```powershell
# 提交，不带 --wait，立即拿到 run_id
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . run-code logs\mcp\observations\probe_run.py

# 每 60 到 150 秒查一次
.\.venv\Scripts\python.exe <skill>\scripts\mcp_cli.py --project . call get_run_status '{"run_id":"<run_id>"}'
```

轮询期间不要用 ok-use 操作游戏；只在终态后接管验收。需要中止时 `call stop_task '{"run_id":"<run_id>"}'` 并等终态。

## 连接文件与端口

- 连接信息在项目根目录 `logs/mcp/connection.json`，含 `url` / `token` / `pid` / `project_directory`。
- 端口可能是 8765 或 8766（占用时会顺延），一律以连接文件为准；不要写死端口。
- `connection.json` 是兼容快照，服务停止后可能过期；确认 URL 可达且 `pid` 进程仍存在再使用。
- token 只用于本地 HTTP 请求；禁止回显到对话、日志或文件。
- 项目 pyproject 排除了 ok-script 的 mcp 依赖，但环境中已有 `mcp` 包且服务可运行时，不必改动依赖。
- 会话开始时记录 ok-script 版本（`pyproject.toml` / `uv.lock`）、git HEAD 与 MCP pid。上游 2026-12-05 升到 3.0.18 并改过 MCP 就绪判定；版本变化后必须重新跑探针回归，不要把旧版本经验当当前事实。

## 无连接文件时

按项目方式启动开发服务，再从连接文件发现地址：

```powershell
.\.venv\Scripts\python.exe -m ok mcp --config src.config:config --port 0
```

GUI 中 MCP 默认关闭；开启 GUI 实例会关闭同项目 console 实例的 MCP 服务。需要同时用 GUI 和 MCP 时，按项目文档使用独立入口。

## 状态与产物

- 状态：`queued` / `running` / `stopping` 非终态；`succeeded` / `failed` / `cancelled` 为终态。
- 产物在 `logs/mcp/<run_id>/`：`source.py`、`run.log`、`status.json` 及任务自定义文件。
- `run_id` 只属于当前进程；重启 MCP 后旧 ID 不再有效。
- 控制台编码可能导致中文乱码；客户端脚本已把 stdout 设为 UTF-8。
