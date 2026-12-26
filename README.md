# ok-use-ok-mcp-orchestration

在 ok-nte 等 ok-script 项目中，让 ok-use 观察窗口、ok-script MCP 独占执行任务，再用实际画面核对结果。同一窗口同一时间只交给一方输入。适合排查任务卡住、重载后行为未变、领奖未生效和跨语言 OCR 问题。

只想知道上一次为什么失败？直接看[离线复盘](#离线复盘)。只想确认当前界面？从[只读观察](#只读观察)开始。

排查后台失焦时，见[焦点监测与多轮 CSV](references/focus.md)。已有记录可离线运行 `focus-report`。新启动的 ok-nte 实例会自动保护已有的设备和轨外之境配置。普通权限的 `close` 可以通过已授权的 ok-use 按原启动权限收尾，见[运行条件](references/mcp-client.md#收尾权限)和[自动恢复范围](references/mcp-client.md#配置恢复)。

## 安装与依赖

将整个目录放入宿主发现的 skills 目录，例如项目内的 `.agents/skills/ok-use-ok-mcp-orchestration`，或用户目录下的 `.codex/skills/`、`.codebuddy/skills/`、`.claude/skills/`。保留文件夹名称。若已有项目副本，确认当前宿主加载了哪一份。

脚本使用实际加载的技能路径。示例使用 Codex 用户级安装与项目虚拟环境，按实际路径和宿主替换（如 `.codebuddy` 或项目内的 `.agents/skills/...`）。

```powershell
$skill = Join-Path $HOME '.codex\skills\ok-use-ok-mcp-orchestration'
$cli = Join-Path $skill 'scripts\mcp_cli.py'
```

- 离线操作（`status`、`recover`、`audit`、`focus-report`、`retro-init`）和单元测试只需 Python 3.12 标准库。实机焦点观察使用项目已有的 pywin32。
- 在线操作复用目标项目安装的 ok-script，CLI 使用目标环境中的 ok-script 实例发现接口，通过 Python 标准库直连本机 MCP。项目无需提供 `tools/mcp/_mcpx.py`。
- 启动服务 `start` 还会使用运行环境中的 psutil。
- 用 Python 操作桌面前，按 [ok-use](https://github.com/ok-oldking/ok-use) 说明安装并切到 ok-use 解释器。新环境可用 `uv tool install ok-use`。直接用已配置的 ok-use MCP 看图无需再安装 Python 客户端。

## 自检

在目标项目根目录运行。按场景选一项依赖检查。

```powershell
.\.venv\Scripts\python.exe $cli doctor online
.\.venv\Scripts\python.exe $cli doctor start
$desktop = Join-Path (uv tool dir) "ok-use/Scripts/python.exe"
& $desktop $cli doctor desktop
```

退出码 2 时先核对解释器，再按 `missing`、`hints` 和宿主安装说明补齐。检查不会导入业务代码、安装软件或连接服务。通过后仍需在线预检。

本地基线与自测：

```powershell
.\.venv\Scripts\python.exe $cli --project . preflight
.\.venv\Scripts\python.exe -m unittest discover -s "$skill\tests" -p "test*.py"
```

`status` 看本地连接文件摘要，`preflight` 另列本地 run、Git HEAD、工作区状态、项目版本和 CLI 环境安装版本。不带 `--check-mcp` 时二者都不能证明服务在线。

在线只读核验用 `guide`。它只核查服务与运行记录，不会启动、提交、终止或切换焦点。有运行 ID 时加 `--run-id`：

```powershell
$run = '替换为真实ID'
.\.venv\Scripts\python.exe $cli --project . guide --wait-ready 30
.\.venv\Scripts\python.exe $cli --project . guide --run-id $run
```

返回单个 JSON。`--wait-ready` 范围 0–120 秒，默认 0，仅在 `no_live_instance` 时等待，网络调用自身有超时，不会重试提交。`--run-id` 必须取自当前任务，输出不含连接令牌或原始日志。

| state | 下一步 | 退出码 |
| --- | --- | --- |
| idle | 确认唯一窗口和画面，提交前再次检查空闲 | 0 |
| busy | 按 `active_ids` 确认归属，只等待已有 ID，多条时排查 | 3 |
| offline / unavailable / unconfirmed | 核查服务、权限、实例与记录，保持只读 | 2 |
| terminal | 成功核对实际画面，失败或取消查对应日志 | 成功 0，失败或取消 4 |

`idle=true` 仅说明本次执行器检查空闲。失败的任务也能释放执行器。已知 ID 返回终态时不要重新提交。

## 只读观察

只看界面可单用 ok-use，无需启动另一套服务。用 ok-use MCP 定位目标窗口，再读取控件或截图。只读请求不执行探针、重载、按键或切换语言。游戏画面优先指定窗口截图，只能看到另一会话或画面不可信时停止输入。

> 只看当前窗口，确认是否已经领奖。不要点击、切换焦点或启动任务。

窗口定位、输入限制与采样方式见 [交接与恢复](references/handoff.md) 和 [SKILL.md](SKILL.md)。

## 显式启动

在受信任的宿主项目根目录运行。下面使用用户目录安装的技能，项目内有旧副本时请核对实际路径和 `--help`。

```powershell
.\.venv\Scripts\python.exe $cli --project . guide
```

仅当 `guide` 返回 `offline` 且已获准启动时，先检查启动权限。以下为 Windows 异环示例。

```powershell
.\.venv\Scripts\python.exe $cli --project . start --check-only --target-exe HTGame.exe
```

返回 `start_here` 时去掉 `--check-only`，加 `--wait-ready 60` 启动一次。返回 `use_authorized_elevated_launcher` 时仅通过已获授权且已提升的启动环境执行，不先启动普通权限服务。[启动诊断](references/mcp-client.md#显式启动与故障定位)说明了已有实例、权限未知和只读场景。

启动不会提交任务或自动提权。已有服务会返回 `started=false`，原环境保持不变。超时后用 `guide --wait-ready 60` 续查，保留启动锁和 PID 文件。只有本轮确认启动的新服务，才能在获授权并再次核实 PID 与空闲状态后关闭。

服务空闲时，检查能否从同一实例取得新截图。

```powershell
.\.venv\Scripts\python.exe $cli --project . warmup
```

核对 `pid`、`capture_ready=true` 和 `cached=false`。`warmup` 最多尝试三次，成功后还会复核空闲状态。`run-task` 和 `run-code` 提交前会自动执行这项检查。运行中的 `shot` 可能返回缓存帧。

测轴时优先用测轴技能的 `workflow.py start` 指定站点和队伍，两个启动入口选一个。详见[启动与故障定位](references/mcp-client.md)。

## 获授权提交

执行任务需要可用的项目 MCP。提交前先做在线预检和空闲核对。未带 `--check-mcp` 的 `preflight` 与 `assert-idle` 只检查本地记录，不能证明服务在线或空闲。

```powershell
.\.venv\Scripts\python.exe $cli --project . preflight --check-mcp --target-exe HTGame.exe
if ($LASTEXITCODE -ne 0) { throw 'Input preflight failed' }
.\.venv\Scripts\python.exe $cli --project . assert-idle --check-mcp
```

以上为 Windows 异环实测示例。其他游戏换成实际进程名。确认 `input_permissions.ready=true` 和目标 PID 匹配后再交接。`assert-idle` 还可加 `--run-id` 额外核对指定任务。提交前的自动复查范围及只读、启动游戏流程见[输入权限与本轮退出](references/mcp-client.md#输入权限与本轮退出)。

以下三条命令只选一条。先核对授权范围、任务 ID 和文件内容。PowerShell 5.1 建议用 `--args-file` 传 JSON。

```powershell
.\.venv\Scripts\python.exe $cli --project . call reload_tasks '{"task_ids":["src.tasks.Example.Example"]}'
.\.venv\Scripts\python.exe $cli --project . run-code logs\mcp\observations\probe.py
.\.venv\Scripts\python.exe $cli --project . run-task logs\mcp\observations\entry.py
```

- `run-code`：提交探针文件（按 UTF-8 读取，兼容 BOM），适合单次观察或探针。
- `run-task`：文件需存在且为 `.py`，模块内定义非 `TriggerTask` 的 `class Task(BaseTask)`，同步实现 `reset_to_start`、`verify_start_state`、`run`。
- `reload_tasks`：通过 `call` 调用。省略 `task_ids` 会重载全部，空列表不选任何任务，失败时旧实现仍在。

委派或交接时，从同一次在线预检取服务 PID 与最新记录 ID（没有记录用 `.`），给 `run-task`、`run-code` 同时传 `--expected-pid PID --expected-latest ID`。两项缺一、进程变化或记录变化会返回 `handoff_mismatch` 且不发送任务。此时先查 `guide` 和 `recover`，不要自动刷新参数后重投。两项都省略保留本地直接调用行为。

单条提交不加 `--wait`，立即保存返回的 `run_id`，再单独等待。带 `--wait` 的提交会依次输出提交摘要和等待结果两份 JSON。`wait` 默认每 5 秒轮询、总等待 600 秒、停滞检测关闭（0）。状态、phase 或 `run.log` 大小和修改时间变化都会重置停滞计时。

```powershell
.\.venv\Scripts\python.exe $cli --project . wait $run --timeout 600 --poll-interval 5 --stall-timeout 90
```

等待退出码 0 表示成功，3 表示等待超时或停滞，4 表示等待到失败或取消。等待只停止轮询，不会取消任务。需要中止时仅对有权停止的任务请求 `stop_task`，随后继续确认终态。按 `run_id` 查 `logs/mcp/<run_id>/status.json` 和 `run.log`。CLI 对常用 run 和截图只给摘要，其他通用 `call` 结果可能含本机信息，分享前筛选。

`shot` 落盘并显示来源、尺寸、`captured_at` 与 `cached` 等可用字段。运行中可能只有缓存帧，实时结果另用 ok-use 在同一目标窗口核实。任务成功本身不代表验收完成，还需以实际画面和日志核对。报告按“已完成的业务结果、运行 ID 与证据、恢复状态、剩余未知”组织。

## 按 ID 续查

有运行 ID 时只查该 ID，不要重新提交。

```powershell
.\.venv\Scripts\python.exe $cli --project . guide --run-id $run
.\.venv\Scripts\python.exe $cli --project . wait $run
.\.venv\Scripts\python.exe $cli --project . recover --run-id $run
# 回执丢失时才用下一行，传入交接前真实存在的记录 ID
.\.venv\Scripts\python.exe $cli --project . recover --after $previous
```

`guide --run-id` 返回指定任务状态和 `log_alerts`。`log_alerts` 只扫描 `run.log` 末尾 64 KiB：`null` 表示文件缺失或不可读，空列表只表示该段无已知标记。已知 ID 返回终态时不要重新提交。需要时用 `wait` 对已有 ID 续查到终态。

`recover --run-id ID` 只读本地记录，不连接服务、不启动或重投任务，也不判定空闲或授权重试。只有提交前记录时用 `recover --after PREVIOUS_ID` 列出创建时间更晚的候选。即使只有一个候选，也要按时间、操作、项目和任务确认归属。退出码 0 只表示查到记录或候选，2 包括无候选、锚点缺失、时间相同、记录损坏或无法读取。若提交前没有记录，`.` 不是有效 ID，直接核对运行目录和原执行者回执。

若原任务已结束但应用在清理前中断，先核对备份、当前值和进程归属，再恢复本轮变更。PID 已换或配置被用户修改时停止覆盖。详见[中断后恢复](references/mcp-client.md#中断后恢复) 与[回执和失败恢复](references/mcp-client.md#回执和失败恢复)。

## 离线复盘

离线复盘不连接服务，也不提交任务。`audit` 只读本地记录，`retro-init` 会写入复盘文件。`status`、`recover`、`audit`、`retro-init` 和单元测试只需 Python 3.12 标准库。完整字段与分流规则见 [audit 与 retro-init](references/retro.md)。

```powershell
.\.venv\Scripts\python.exe $cli --project . audit $old $new
.\.venv\Scripts\python.exe $cli --project . retro-init --topic station-handoff --run-id $new
```

`audit` 接收一个或多个运行 ID，重复 ID 会被拒绝。输出 `submitted=false`。退出码 0 表示没有本工具识别的异常，2 表示需要补查或参数错误。按 `next` 与 `inspect_ids` 跟进。`counts` 为完整日志的分类计数，缺日志不等于零告警。离线结果不能证明在线空闲、清理完成或设置已还原。

`retro-init --topic 主题名 [--run-id ID] [--overwrite]` 生成 `logs/mcp/observations/retro_YYYYMMDD_<主题>.md` 骨架。同日同主题默认拒绝覆盖，仅在确需替换旧记录时加 `--overwrite`。不传 ID 时留待补充，避免把上一次执行误记为本次。

复盘只使用不含个人信息的主题短名、相对路径和必要结论。不粘贴原始日志、探针结果、凭据、截图或账号信息，复盘文件只留本机。

## 参考资料与边界

- [SKILL.md](SKILL.md)：操作流程、状态表与交接规则。
- [连接与命令](references/mcp-client.md)：在线预检、运行契约、等待与退出码。
- [交接与恢复](references/handoff.md)：历史记录、异常中断、坐标与输入限制。
- [多语言 OCR](references/multilingual-ocr.md) 和 [本地复盘](references/retro.md)：专项验收与离线复盘。

CLI 检查无法锁住其他客户端或桌面，等待结束后还需检查任务终态与实际画面。凭据、日志与截图只保留在本地。不要输出或提交连接凭据、账号、完整本机路径、原始日志和截图。

采用 [MIT 许可证](LICENSE)，版权归 [os233](https://github.com/os233)。
