# 本地复盘

需要留档时，在项目根目录用 [连接与命令](mcp-client.md) 中的 `$cli` 和已核实的 `$run` 生成骨架。

```powershell
.\.venv\Scripts\python.exe $cli retro-init --topic anomaly-claim --run-id $run
```

默认写入 `logs/mcp/observations/retro_YYYYMMDD_<主题>.md`。同日同主题会拒绝覆盖，可按语言、场景或轮次区分。仅在确需替换旧记录时加 `--overwrite`。不传 ID 时留待补充，避免把上一次执行误记为本次。

1. 核对自动填入的当前 Git、环境版本、连接快照与执行时的实际基线。实例可能已重启。
2. 补充起始场景、窗口尺寸、语言、交接时的 run 状态和预期结果。记录操作类型、ID 与最终状态。
3. 写明实际可见变化、资源差值或识别真值、恢复情况和遗漏项。遇到异常时记录最小复现、可核实根因、是否重试以及结果。涉及评审时逐条关联证据。
4. 主题使用不含个人信息的短名。只写相对路径和必要结论，不粘贴原始日志、探针结果、凭据、截图或账号信息。复盘文件只留本机。

## 从历史失败还原执行边界

截图成功时，输入仍可能被更高权限的目标拒绝。准备阶段截图失败、运行中断和业务完成后的退出失败需要不同的处置。旧复盘模板只记录本地终态，容易遗漏日志早段的错误，或把运行成功当作清理完成。按运行 ID 扫描完整日志，只报告已知类别及计数，保留需要在线核对的事项。

```powershell
$cli = '.agents/skills/ok-use-ok-mcp-orchestration/scripts/mcp_cli.py'
.\.venv\Scripts\python.exe $cli --project . audit $old $new
.\.venv\Scripts\python.exe $cli --project . retro-init --topic station-handoff --run-id $new
```

audit 只读本地记录。统一输出 submitted=false。0 表示没有本工具识别的异常，2 表示需要补查或参数错误。全日志分类计数覆盖日志开头，guide 仍用于在线核验。缺日志不是零告警，旧记录缺阶段不推断。优先看 next，再逐项核对 counts。

|现场|处置与禁止误判|
|---|---|
|inspect_records / verify_online|核对目录 ID、回执、活动任务和实例。提交命令超时、会话中断或状态未知，按原 ID 续查，不能据此补投。|
|verify_input_permissions|核对目标窗口、输入进程权限、可见状态和真实按键效果。可截图不保证可输入。上次单局提权不沿用。|
|verify_preparing_and_idle|仅表示失败记录带有 preparing 和不支持截图的线索。先查现场、在线空闲和未开始业务的证据。只有项目规则与本次授权均允许才可交由原执行者重试。|
|inspect_failure / inspect_alerts|running 期间报错、已取消、输入拒绝或终态带告警时，先保全证据。不能因业务成功删除告警，不能因出现告警就自动重跑。|
|verify_business_result|成功回执后核对可见结果、任务自身的验收条件、退站和副作用。计时加速需分开看等待、业务执行与清理。|

复盘使用“愿望 → 基线和实际版本 → 尝试与失败阶段 → 修正 → 可见结果 → 未覆盖分支”。退出前确认执行器空闲及 PID 仍属本轮，只关闭自建临时服务。核对服务离线、设置与备份一致、原包恢复及未改动队伍散列。若用户同时改了设置，先保留分歧并报告。离线审计无法证明这些动作已完成。只输出脱敏计数和允许分享的证据，勿附连接文件、原始日志或个人路径。
