# 连接与命令

在目标项目根目录运行。`$cli` 指向宿主实际加载的 skill，`--project` 指向要检查的仓库。使用 `--args-file` 可兼容 Windows PowerShell 5.1 与 7.3+。使用 CodeBuddy 或项目副本时，将 `.codex` 换成 `.codebuddy` 或改用项目内的 `.\.agents\skills\...` 路径。

```powershell
$cli = Join-Path $HOME '.codex\skills\ok-use-ok-mcp-orchestration\scripts\mcp_cli.py'
.\.venv\Scripts\python.exe $cli --project . preflight
.\.venv\Scripts\python.exe $cli --project . preflight --check-mcp --target-exe HTGame.exe
if ($LASTEXITCODE -ne 0) { throw 'Input preflight failed' }
.\.venv\Scripts\python.exe $cli --project . tools
.\.venv\Scripts\python.exe $cli --project . tasks --grep Anomaly
.\.venv\Scripts\python.exe $cli --project . assert-idle --check-mcp
```

## 显式启动与故障定位

`start [--config src.config:config] [--wait-ready 45]` 使用当前解释器和项目工作目录运行 `-m ok mcp --port 0`，只支持默认产物目录。等待范围为 1–120 秒，单次网络调用有独立超时。配置会加载项目代码，必须使用可信项目与对应虚拟环境。Windows 隐藏启动，不请求管理员权限。使用 ok-script 运行环境已有的 psutil 核对父子关系。

Windows 异环冷启动前用 `start --check-only --target-exe HTGame.exe`。其他游戏换成实际进程名。该命令只读，核对已有实例或比较当前 CLI 进程与唯一游戏进程的提升状态。核对 `target_pid` 与目标窗口匹配。已有在线实例时按其实际 PID 检查，禁止重复启动。

- `next=start_here` 时在当前环境执行一次去掉 `--check-only` 的启动命令。
- `next=use_authorized_elevated_launcher` 时退出 2，未创建服务。仅在授权范围内且 ok-use 的 `get_status` 已确认 `elevated=true` 时，使用 `run_command`，指定 `shell="none"`、项目根目录和项目虚拟环境解释器的绝对路径，执行同一个启动入口，超时留足启动等待时间。不要额外请求提权。权限不明、目标缺失或多实例时保持只读。
- 实际 `start` 在项目锁内重新检查，启动后用服务 PID 复核 `input_permissions.ready`。启动期间游戏 PID 变化或服务权限不匹配会返回错误。即使 `started=true` 也须停止交接，先查 `guide` 和本轮归属，不能再启动一次。

同项目启动请求通过 `logs/mcp/.startup.lock` 的操作系统文件锁串行化，文件存在不表示正在上锁。等待期间 `.startup.pid` 保存启动器 PID。即使等待超时，后续调用也会检查该 PID。不要靠删除文件重试。只有启动时确认归属且退出前再次核实实际服务 PID 与空闲状态，才能在授权范围内关闭本轮服务。

| 结果 | 处理 |
| --- | --- |
| idle / busy | 正常空闲退出 0，忙碌退出 3。空闲但权限检查失败退出 2，按 error 排查 |
| launch_failed / process_exited | 检查解释器、项目目录、配置模块、进程权限和退出码 |
| startup_timeout / startup_pending | 保留启动器 PID，使用 guide --wait-ready 60 续查 |
| startup_lock_unavailable / invalid_pending_pid | 核对并发调用、目录写权限和待确认记录 |
| unconfirmed_connection / connection_override_offline | 先核对现有进程和连接覆盖项，禁止盲目新建 |
| instance_changed / ambiguous_instances | 停止输入与清理，重新核对服务归属 |

以上故障返回非零。服务上线不保证窗口捕获和按键投递可用。若用户仅授权服务检查，止于空闲核对。

服务未上线、窗口拒绝按键和截图设备准备失败分属不同阶段。先查 guide。只有用户授权启动可信项目且确认没有 GUI 正在接管时才执行 start。不要通过多次启动来修复输入权限或 WGC 错误。Windows 虚拟环境的启动器 PID 可能不同于实际监听进程 PID，收尾前必须核对服务归属和在线空闲。

## 连接与证据范围

- `status` 看连接文件，`preflight` 另列本地 run、Git HEAD、工作区状态、项目版本和 CLI 环境安装版本。二者都不能证明服务在线。未带 `--check-mcp` 的 `assert-idle` 只检查本地记录。
- 在线命令使用目标环境的 `ok.core.mcp_server.discover_mcp_servers` 和默认 `logs/mcp` 目录，可通过 `--artifact-dir` 指定自定义产物目录。CLI 内置连接逻辑，即使项目存在 `tools/mcp/_mcpx.py` 也不加载。版本或目录不兼容时，改用目标项目原生工具并按其实例记录核对。没有足够证据时只观察。
- 框架从 `connections/<pid>-<port>.json` 和兼容快照 `connection.json` 发现服务，校验监听端口、PID 和可用的进程启动时间。CLI 要求唯一有效实例且项目目录匹配。若已设置 `MCP_CONNECTION`，其 PID、URL、令牌必须与发现结果一致。不要打印整个记录或写死端口。
- 无在线实例时先核对 GUI 和项目启动约定。授权后优先用 start。需要检查进程早退的终端输出时，确认没有残留进程后才使用 `.\.venv\Scripts\python.exe -m ok mcp --config src.config:config --port 0`。同项目 GUI 可能替换控制台服务。重启后重新预检。
- `--check-mcp` 复核工具列表、活跃 ID 和额外指定的 ID。`historical_runs` 仅表示记录早于当前进程。`unknown_runs` 或 `mcp_error` 均阻止交接。框架没有全局列举所有活动任务的工具，检查结果存在时间窗口。

## 连接异常时怎么处理

每条在线命令会建立独立会话，只连接已核实的 `127.0.0.1` 上的 `/mcp`，不走系统代理、不跟随重定向。支持 JSON 和 SSE 响应。命令结束时尝试释放会话。已提交的 run 由服务进程管理，可用下一条命令继续查询。

| 现象 | 下一步 |
|---|---|
| `missing tools/mcp/_mcpx.py` | 检查 `$cli` 是否还指向旧版副本。切换到新版 skill 后重新预检，无需复制项目脚本 |
| `no_live_instance` | 检查目标项目和运行环境，确认服务已启用且当前进程能核实监听端口。旧连接文件可能仍存在 |
| `ambiguous_instances`、`project_mismatch` 或 `connection_mismatch` | 核实项目、并存实例和 `MCP_CONNECTION` 指向。不要选择第一个端口试跑 |
| `connection_changed` | 连接文件在执行期间变化或被替换，CLI 拒绝隐式切换实例；请重新预检 |
| `http_401`、`http_403`、`http_404` | 检查服务是否重启、连接记录或会话是否过期。重新预检，不打印令牌 |
| `rpc_error`、`tool_error`、断线或响应 ID 异常 | 核对工具参数、本地 run 记录和实际画面。CLI 不自动重发提交。查不到结果时保留现场，避免重复扣费 |

### WGC 捕获与提权

游戏已提升、MCP 未提升时，WGC 可能正常截图，但后台输入仍会被 Windows 拒绝。先核对实际服务的 PID 和归属。仅在获授权且旧实例已退出时，用权限匹配的服务重新运行 `preflight --check-mcp --target-exe HTGame.exe` 核实权限与窗口，再做截图检查。

冷启动时设备线程可能尚未设置 capture_method，服务已在线也会报上述错误。启动后需在空闲核对通过后再用 `warmup` 确认截图：最多请求三次，间隔 0.5 秒，仅接受非缓存、尺寸有效且已落盘的新帧；未空闲或三次均失败时返回非零且 `submitted=false`。失败先查 guide、窗口和权限。只重试截图，不自动重投任务。

## 选对执行入口

命令行无头 MCP（`python -m ok mcp ...`）可能未启动 GUI 管理的后台服务，如声音触发监听。独占任务的 `ignore_pause=True` 允许任务继续执行，但 `executor.paused` 仍可能为 `True`，依赖该标志的辅助逻辑可能跳过动作。

原生工具可先用 `list_skills` 和 `get_skill` 读取已安装版本的相关说明。按 `list_tasks` 的真实 `task_id` 选择注册任务。`tasks --grep` 对任务记录的全部字段做不区分大小写的子串筛选。

| 目标 | 方法与约束 |
|---|---|
| 单次观察或探针 | `run-code` 读取 UTF-8 文件。`self` 是新的 BaseTask，可用 `get_task(task_id)` 获取注册实例。跳过起始状态验证，片段仍可发输入。末尾表达式结果见本地 `status.json` |
| 更新已注册任务 | `call reload_tasks` 后等待对应 ID 成功。省略 `task_ids` 会重载全部，空列表不选任何任务。同模块和插件可能一同更新。失败时旧实现仍在 |
| 运行完整流程 | `run-task` 文件需在模块内定义非 `TriggerTask` 的 `class Task(BaseTask)`，同步实现 `reset_to_start`、`verify_start_state`、`run`。普通注册任务可通过 GUI 或符合契约的薄入口调用，避免复制业务逻辑 |

在 `run_code` 中嵌套调用注册任务时，`TaskExecutor.sleep()` 只轮询宿主 `CodeTask.sleep_check()`。注册任务自身的周期检查或中断（如声音闪避）可能因此超时。依赖这些检查时，使用 GUI 或由合规入口的宿主显式转发 `sleep_check()` 给注册任务。

下面是独立示例，按需选用。将示例 ID 和文件替换为已核对的目标。每个提交都要单独等到终态再做下一步。

```powershell
.\.venv\Scripts\python.exe $cli call reload_tasks '{"task_ids":["src.tasks.Example.Example"]}'
.\.venv\Scripts\python.exe $cli run-code logs\mcp\observations\probe.py --wait --stall-timeout 90
.\.venv\Scripts\python.exe $cli run-task logs\mcp\observations\entry.py --wait --timeout 600
```

修改未随任务模块重载的基类、外部 helper 或注册配置后，需要按项目约定重启所属运行时。用行为探针验证实例实际执行的逻辑。`inspect.getsource` 可能只读到更新后的磁盘文件。

## 等待、停止和验收

```powershell
$run = '替换为真实ID'
# PowerShell 5.1 推荐写入 UTF-8 文件后用 --args-file 传参，避免丢失 JSON 双引号
@{run_id=$run} | ConvertTo-Json -Compress | Set-Content -Encoding UTF8 payload.json
.\.venv\Scripts\python.exe $cli call get_run_status --args-file payload.json
.\.venv\Scripts\python.exe $cli wait $run --timeout 600 --poll-interval 5 --stall-timeout 90
# 仅在确需中止获授权的任务时运行
.\.venv\Scripts\python.exe $cli call stop_task --args-file payload.json
.\.venv\Scripts\python.exe $cli wait $run
.\.venv\Scripts\python.exe $cli assert-idle --check-mcp --run-id $run
```

- `wait` 和 `--wait` 默认每 5 秒查询，总等待预算默认 600 秒（剩余预算会透传给单次轮询超时），停滞检测默认关闭。状态、phase 或日志大小和修改时间变化都会重置停滞计时。长任务可单独查询，避免把正常静默误判为卡死。
- 退出码 `0` 表示命令完成（未等待时仅表示调用返回）；`1` 表示请求、连接或本地读取出错；`2` 表示参数错误（非法 JSON、缺失文件）或安全/空闲检查未通过；`3` 表示等待超时或停滞，任务可能仍在执行；`4` 表示等待到失败或取消。旧 `--force` 仍执行检查。
- 提交加 `--wait` 会依次输出提交和等待两个 JSON 对象。按 `run_id` 查 `logs/mcp/<run_id>/status.json` 和 `run.log`。CLI 对常用 run 和截图只给摘要，其他通用 `call` 结果可能含本机信息，分享前筛选。
- `shot` 落盘并显示来源、尺寸、`captured_at` 与 `cached` 等可用字段。运行中可能只有缓存帧。实时结果另用 ok-use 在同一目标窗口核实。详见 [交接与恢复](handoff.md)。

## 从用户目标到下一步

```powershell
& $ProjectPython $McpCli --project $ProjectRoot guide --wait-ready 30
& $ProjectPython $McpCli --project $ProjectRoot guide --run-id $run
```

返回单个 JSON。`--wait-ready` 范围 0–120 秒，默认 0。仅在 `no_live_instance` 时等待，网络调用自身有超时。不会重试提交。`--run-id` 必须取自当前任务。输出不含连接令牌或原始日志。

| state | 下一步 | 退出码 |
| --- | --- | --- |
| idle | 确认唯一窗口和画面，提交前再次检查空闲 | 0 |
| busy | 按 `active_ids` 确认归属，只等待已有 ID，多条时排查 | 3 |
| offline / unavailable / unconfirmed | 核查服务、权限、实例与记录，保持只读 | 2 |
| terminal | 成功核对实际画面，失败或取消查对应日志 | 成功 0，失败或取消 4 |

`idle=true` 仅说明本次执行器检查空闲。失败的任务也能释放执行器。已知 ID 返回终态时不要重新提交。单条提交不加 `--wait`，立即保存 ID，再单独等待。带 `--wait` 的提交会依次输出提交摘要和等待结果两份 JSON。报告按“已完成的业务结果、运行 ID 与证据、恢复状态、剩余未知”组织。

## 收尾权限

Windows 的 `start` 在启动回执中保存启动进程的提升状态。关闭本轮自建实例时，从原项目的虚拟环境执行一次，PID 使用实际服务 PID，最新 ID 为空时用点号。

```powershell
.\.venv\Scripts\python.exe $cli --project . close --expected-pid $servicePid --expected-latest $latest
```

同权限直接执行。普通入口遇到高权限服务时，先核对启动回执、PID、创建时间、服务权限、最新任务和空闲状态。核对通过后释放启动锁，通过已授权的 ok-use 转交固定的关闭命令。接收进程重新加锁，复核回执指纹和上述条件，并在请求退出前验证备份可读。保持原启动权限，退出后再恢复配置。

自动交接仅用于可信项目。使用项目 `.venv\Scripts\python.exe` 和用户目录下 uv 默认安装的 `AppData\Roaming\uv\tools\ok-use\Scripts\python.exe`。要求 ok-use 已在运行并授权 full 模式，且未指定 `MCP_CONNECTION`。不会弹 UAC 或修改权限设置。正常交接的回执含 `via=ok-use`、`caller_elevated=false`、`launcher_elevated=true`、`closer_elevated=true`。

- `matching_launcher_unavailable`、`config_backup_inaccessible` 或权限核对失败时，尚未发退出请求。先确认执行环境和备份可读性。普通服务由高权限入口请求关闭会返回 `use_standard_launcher`，用原来的普通环境重新核对。
- `closed=null` 或 `close_unconfirmed` 表示未能确认接收进程的结果。只查 `guide`、原 PID、运行记录和配置内容，不自动重发。回执或任务已变时重新确认归属。

## 官方启动器后台点击

仅适用于获准冷启动的 Windows 国服。用项目虚拟环境运行 `doctor start` 和 `guide`。先确认没有其他任务占用。游戏已开时复用，冷启动需获准并确认无未结算挑战，正常关闭后等旧进程退出。用 ok-use 的 `get_status` 确认执行进程 PID 和权限。不要直接启动游戏本体。

1. 找到配置指向的官方 NTEGame.exe。已在托盘时核实该进程的启动器主窗口，用 `window_action(action="show_noactivate")` 恢复。没有进程才启动配置指定的官方启动器。检查窗口归属、版本和按钮。需要更新、人工登录或 UAC 时暂停，不代填凭据。
2. 在项目根目录用权限匹配的项目解释器异步执行下方脚本。游戏需提升时使用已授权的高权限 ok-use 的 `run_command`，超时留足 270 秒。参数依次取实际脚本、启动器窗口句柄、ok-use 服务 PID、一个不存在的本地记录目录。脚本只在权限匹配时临时禁用本轮游戏尚未显示的窗口，显示后约 8 秒在 finally 中恢复。不要中途终止脚本。

```powershell
.\.venv\Scripts\python.exe -B $launcherScript --launcher-hwnd $launcherHwnd --ok-use-pid $desktopPid --output $newFolder
```

3. `$launcherScript` 为编排技能的 `scripts/nte_launcher.py`。看到本轮 `ready.json` 后复核没有 HTGame.exe，90 秒内在最新启动器截图定位「开始游戏」。用 ok-use 的 `click(window=启动器句柄, mode="background", x=按钮中心横坐标, y=按钮中心纵坐标)` 点击一次。控件 invoke 成功不能证明已启动。核对启动器收起、唯一新游戏进程、`result.json` 的 PID、窗口句柄以及 `restored=true` 和 `background=true`。超时先查进程和窗口，不重复点击。脚本的后台字段是结束时状态，判断瞬时切换另做事件监测。
4. 登录是独立阶段。实测简中国服在右侧只有三个图标时已显示「进入游戏」，此时点击可能无响应。一次约 250 毫秒的前台停留也未推进。另一次先切前台等约 3 秒，第四个图标自行出现，随后点击进入加载。这个样本不能推断所有客户端都需要前台。

后续后台对照中，第四个图标也能自行出现。日间天空降低了齿轮边缘的对比度，因此齿轮按白色形状匹配。普通后台点击和仅延长按下时间均未进场，短暂对齐系统光标并向游戏窗口发送按下和松开后进入了站台。这一轮未要求将游戏置前。结果只覆盖该客户端和窗口环境。

在 MCP 离线、窗口独占时，用项目解释器运行下方命令，传入本轮启动目录和同一 ok-use 服务 PID。脚本通过本地 ok-use 读取游戏客户区，与项目 `ok_templates/21.png` 的设置、进入游戏和切换账号图标对照。只支持已核实的简中 16:9 界面。两个连续画面都就绪才点击一次。后台模式短暂移动鼠标，只向游戏窗口发送消息，结束时若用户未移动鼠标则还原。超时检查本地 `login.png` 和返回状态，不盲点、不代填登录凭据、不提交任务。

```powershell
.\.venv\Scripts\python.exe -B $cli --project . login --launch-dir $newFolder --ok-use-pid $desktopPid
```

默认只走后台。用户明确允许本轮短暂前台登录时才追加完整的 `--allow-foreground`。仅在后台等待超时、仍明确处于缺第四个图标的登录页时借用前台，退出时复查原窗口。用户中途切窗就停止，不抢回。每轮启动目录只允许一次点击，已点过但没有推进时先复核现场。返回 `verify_hud` 后仍需用 ok-use 新截图确认队伍 HUD 和 PID，再做 MCP 权限预检。异常时先看原窗口是否恢复。

分别报告启动保护退出时的状态、登录是否借用前台及恢复情况、任务运行期间的焦点记录。全程后台验收需在显示启动器前开始连续监测，直到确认 HUD，分别记录启动器和游戏。窗口切入事件与前台采样可能单独出现，分开列出，不能据此认定谁主动切窗。

## 配置恢复

只有使用默认 `src.config:config` 启动新 ok-nte 服务时，CLI 才在启动锁内、创建进程前备份已有的 `configs/devices.json` 和 `configs/TracklessRealmTask.json`。它通过 `src/interaction/NTEInteraction.py` 识别项目。`--check-only`、复用已有服务、只读命令不会创建备份。其他文件和自定义配置入口仍需按本轮授权单独处理。

备份仅保存在本机 `logs/mcp/.config-*` 目录。启动回执 `.started.json` 记录备份目录、文件指纹和服务归属，不打印配置正文。备份可能含本机路径，禁止上传。服务首次就绪时只认两种变化。

- 设备配置允许 `selected_exe` 从单元素列表 `["HTGame.exe"]` 变为空字符串。冷启动后首次截图还可能把 `selected_hwnd` 与 `preferred` 同步改为新窗口及对应的 `pc_句柄`。只接受就绪时核实的目标 PID 下唯一可见游戏窗口，并按原配置推算整份文件的预期字节。切到别的窗口、字段不配对或额外编辑均保留冲突。
- 轨外之境只接受完整补齐已知默认项，已有选项保持原值。旧版包括中行线队伍 3、三路补给保持现状、羽毛预算 0、沿用关闭和补打 1 次。新版还会补齐预设队伍 1–6 缺少的战斗轴，新增值必须均为「未绑定」。只补部分缺失的战斗轴、改动已有绑定、增加未知字段或改变值类型，都会保留冲突。受保护配置恢复只覆盖文件，站内编队须另查游戏画面。

用原来的 `close --expected-pid PID --expected-latest ID` 收尾。CLI 核对进程身份和空闲状态，等本轮进程退出后再复查归属、备份和当前文件。仅在当前内容与就绪时确认的临时版本或预期的首次截图版本逐字节相同时恢复原文件。恢复后读回验证，清除已恢复或未改变的备份。缺失文件不自动重建，新建文件不删除。

出现 `config_review_required` 或 `config_owner_changed` 时，即使 `closed=true` 也会退出 2。先查 `configs` 各项和本轮备份，保留冲突文件，不重复关闭或强行覆盖。启动超时、进程意外退出、回执缺失、首次就绪后才出现的变化都不能单凭文件名认定归属。先用 `guide` 核对现场，再按中断流程复查。不要在退出期间同时用 GUI 编辑配置。

## 中断后恢复

委派前把目标、操作范围、是否允许新提交、目标窗口、服务 PID、上一条记录 ID 和本轮临时改动写入本机交接记录。拿到回执后立刻补上运行 ID。进程更新后先重新读取记录，不能依赖上次会话中的变量仍存在。不要把原始日志、令牌或本机路径写进共享技能。

```powershell
& $ProjectPython $McpCli --project $ProjectRoot recover --run-id $run
# 回执丢失时才用下一行，传入交接前真实存在的记录 ID
& $ProjectPython $McpCli --project $ProjectRoot recover --after $previous
```

- 已知 ID 时只看该记录的 state。成功后 phase 仍可能是 running。终态复核业务结果，失败核对阶段，活动记录等有在线核验授权后再用 guide。
- 只有交接前 ID 时，按创建时间列出更晚记录。即使只有一个候选，也要对照时间、操作、项目和任务确认归属。重启期间可能已有别的任务结束。未返回回执不能推出未提交。
- 退出码 0 只表示查到记录或候选。退出码 2 包括无候选、锚点缺失、时间相同、记录损坏或无法读取。查看 uncertain_count 和 error。若交接前没有记录，点号不是有效 ID，直接核对运行目录和原执行者回执。
- 本地结果不判定空闲，不恢复输入，也不授权重试。若原任务已结束但应用在清理前中断，先核对备份、当前值和进程归属，再恢复本轮变更。PID 已换或配置被用户修改时停止覆盖。

## 回执和失败恢复

| 现象 | 如何判断和继续 |
| --- | --- |
| 离线却看到 running | `unverified_ids` 是未获服务核验的本地记录。只把在线核实的 `active_ids` 当作活跃任务。不可据此认定空闲或清理旧记录 |
| 委派工具明确拒绝，命令没有执行 | 保留拒绝原因。核实同一 PID、原窗口、记录未变、在线空闲且仍有授权，修正调用后仍由原执行者尝试。禁止用全权限绕过 |
| 回执丢失、超时或输出无法解析 | 先查 guide 和运行目录。`latest_record` 仅供比对，按时间、实例和任务确认归属。即使当前空闲也可能刚跑完，无法排除提交时不重发 |
| 已有 ID | 只查本 ID。活动中等待，状态未知时查记录，失败时保留阶段和证据。终态后核对在线空闲和实际画面 |
| 用户要求暂停或任务结束 | 停止新提交。只恢复本轮临时改动，先核对内容没有被外部更改。只关闭本轮启动且 PID 仍匹配的空闲实例 |

交接示例：“只运行给定命令一次。返回退出码、原始 JSON 和 run_id。若失败，注明是否已经发出命令。不改文件，不自行重试。” 回执和路径只在本机使用，公开复盘不带令牌、截图或原始 ID。

## 输入权限与本轮退出

在 Windows 使用 `preflight --check-mcp --target-exe HTGame.exe` 核对唯一目标及 MCP 进程的令牌提升状态。需要宿主的 psutil 和 pywin32。找不到进程、多实例、查询失败或目标已提升而服务未提升时禁止交接。沙箱进程列表可能不完整，先在实际桌面核对。通过不保证窗口接收输入。

Windows 下项目含 `src/interaction/NTEInteraction.py` 时，`run-task`、`run-code` 及对应的 `call` 默认检查 `HTGame.exe`。其他项目提交时也可显式传 `--target-exe` 指定进程。CLI 在截图前和取得新帧后检查权限。权限不足或无法核实返回 `input_permissions_failed`，两次检测间游戏 PID 改变返回 `target_pid_changed`。两种情况均退出 2，`submitted=false`，先核对进程与窗口，禁止自动重投。

`guide`、`shot`、`warmup` 和状态查询不要求游戏输入权限。只有已核实不会向游戏发键或点击的只读脚本、仅启动游戏的入口才可在 `start` 和相应脚本命令中声明 `--no-game-input`。这是调用方声明，CLI 不会隔离脚本。进入登录或游戏操作前须另做目标权限预检，禁止用该选项绕过失败的输入检查。

仅对本轮 start 创建的独占实例，在拿到终态且确认无人使用时执行 `close --expected-pid PID --expected-latest ID`，空记录用点号。工具核对本地启动凭据、在线连接的创建时间、最新回执和空闲状态，再请求宿主 exit_process。关闭前检查不能替代服务端互斥。超时只查 guide，不重复关闭。

audit 的 state 是回执状态，last_phase 是最后记录的执行阶段。错误时刻取自本机日志，不包含原文。成功终态只表明执行器完成，业务恢复仍需项目证据。

Windows 复跑时旧连接可能指向已复用的 PID。在线实例发现仍优先，只有查询到当前进程创建时间明确晚于连接记录时才按过期连接处理。没有时间证据或无查询权限时仍按原规则阻止重复启动，不结束同号进程。
