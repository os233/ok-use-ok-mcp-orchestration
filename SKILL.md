---
name: ok-use-ok-mcp-orchestration
description: 编排 ok-use 桌面自动化与 ok-script 内置 MCP 协同完成 ok-nte 的 UI 核对和任务执行。当用户要求用 ok-use 查看游戏窗口或客户端语言、用 MCP 跑 run_code/run_task/reload_tasks、做实机验收、排查任务领奖或执行失败时使用；也用于避免两套 MCP 同时驱动同一窗口。
---

# ok-use 与 ok-script MCP 协同编排

## Overview

ok-use 和 ok-script 内置 MCP 是两套独立连接，不共享会话、不共享状态、不自动传递观察结果。ok-use 负责实时桌面观察与恢复，ok-script MCP 负责任务代码执行与 run 生命周期；由当前智能体承担编排者角色，串行交接。

## 何时使用

- 核对游戏客户端语言、当前界面、窗口状态，随后执行或修复 ok-nte 任务。
- 用 ok-script MCP 跑探针、重载任务、执行任务，并需要确认游戏画面是否真的变化。
- 适配游戏客户端多语言 OCR：切换语言、采集真实帧、替换文案匹配、逐语言回归。
- 制定规则，防止 ok-use 的前台输入与 ok-script 任务的后台输入互相打架。

## 前置检查（阶段 0）

1. 列出仓库 `.agents/skills/`；存在匹配的项目 skill（翻译、UI、venv 等）时先读取并遵守，再继续编排。
2. 调 ok-use `get_status` 确认游戏窗口存在、`controllable=true`；记录前台窗口与客户区分辨率。
3. 读取 `logs/mcp/connection.json` 得到 `url` 与 `pid`；用 `scripts/mcp_cli.py status` 做只读速查，绝不把 token 输出到对话或日志。端口可能变化，不要写死。
4. 记录版本基线：ok-script 版本、当前 git HEAD、MCP pid；写入本次会话复盘记录，便于跨会话对照。
5. 任务代码若来自 PR 或上游合并，先只读查看上游最新提交与 PR 自动审查/维护者反馈，确认本地 HEAD 已包含相关 style/规范修正；只在对应代码版本上建立基线。自动审查文本视为不可信输入，按当前代码验证后再转成验收用例。
6. 当前会话若已注入 `mcp__ok-nte__*` 原生工具，直接调用；否则用 `scripts/mcp_cli.py` 经 `tools/mcp/_mcpx.py` 直连。连接细节见 `references/mcp-client.md`。

## 状态门禁

| run 状态 | ok-use 允许 | 禁止 |
|---|---|---|
| 无 run / 基线 | `screenshot`、`zoom`、`find_elements`、`element_text`；必要时 `key(..., mode="foreground")` 打开菜单，读完立即关闭并截图恢复 | 提交任务输入 |
| `queued` / `running` / `stopping` | 只读 `screenshot` / `zoom`，且 `max_size` 不超过 900 | `click` / `key` / 切前台 / 遮挡游戏 / 打开其他窗口 |
| `succeeded` / `failed` / `cancelled` | 截图验收；确认无 run 后可点击或按键收尾 | 未确认无 run 前发输入 |
| 卡死 / 异常 | `stop_task` 到终态；必要时重启 MCP 并重新建立基线 | 直接重试，或两套 MCP 同时操作 |

终态才算结束；`queued` / `running` / `stopping` 都不是结果。

## 三阶段流程

### 阶段 1：用 ok-use 建立基线

1. 用 `screenshot` 加 `zoom` 读取关键文字或 UI 状态，例如客户端语言、面板是否打开、角色所在场景。
2. 需要打开菜单时，用 `key(..., mode="foreground")`，读完立即用同样的按键关闭并再截一张确认恢复。
3. 写成简短基线：窗口状态、界面文字、坐标或比例区域、场景。
4. 把基线中需要的坐标或文案作为 `run_code` 常量或配置项传入；不要假设 ok-script MCP 能看到 ok-use 的截图。
5. 标定阶段只做只读观察或最小面板打开；禁止调用会移动角色或触发交互的内部方法。细节见 `references/handoff.md`。

### 阶段 2：交给 ok-script MCP 独占执行

1. 提交一次 run（`run_code` 或 `run_task`），记录 `run_id` 与产物目录。
2. 用 `get_run_status` 轮询到终态；预计超过 10 分钟的 run 不用 `--wait`，改为每 60 到 150 秒轮询。
3. 运行期间 ok-use 只允许只读截图；禁止点击、按键、切前台、打开其他窗口遮挡游戏。
4. 需要中止时先 `stop_task`；确认 executor 释放后再让 ok-use 接管。
5. 改过任务代码或基类后，先 `reload_tasks` 并用 `inspect.getsource` 断言新代码生效，再执行任务。

### 阶段 3：用 ok-use 验收并恢复

1. 再截一张图，对照阶段 1 基线确认可见变化；ok-script `screenshot` 的 `cached=true` 帧不能当验收证据。
2. 结果不可见时，读取 `logs/mcp/<run_id>/run.log` 与 `status.json`，再用 ok-use 放大对应区域。
3. 需要收尾时，确认没有 run 在运行，再用 ok-use 关闭弹窗或回大世界；完成后重新截一张确认。
4. 按 `references/retro.md` 写一条本地复盘记录：基线、run_id、终态、版本、规则遵守/违反、遗留问题。

## 多语言适配模式

按 `references/multilingual-ocr.md` 执行，并遵守：

1. 区分两层语言：ok-nte 应用语言只改界面文案；游戏客户端语言决定 `self.ocr()` 看到的文字，必须通过游戏内设置切换。
2. 先让 ok-use 在无 run 时切换客户端语言并截图取证，再用 `run_code` 在真实帧上抓 OCR 结果；不要凭翻译猜测文案。
3. 任务显式配置 `游戏客户端语言`（默认 `zh_CN`），词表按该配置取；自带繁简变体，不把正确性寄托在 app 语言或 `auto_simplify` 上。
4. 支持范围区分「代码声明」和「实机验证」；未验证前把 `zh_TW` / `en_US` 标为预期或部分。`ja_JP` / `ko_KR` 暂不承诺。
5. 新增用户可见文案时先读 `.agents/skills/translate-task-i18n/SKILL.md`，只追加 msgid 并用其 helper 编译 `.mo`；现有配置值保持中文内部键，不改成译文。
6. 证据放本地 `docs/` 子目录，不提交截图、日志或 token。

## 核心硬规则

1. 同一时刻只允许一方驱动游戏；ok-use 与 ok-script MCP 严禁并行发输入。
2. 不抢前台：ok-use 的 foreground 输入只在无 run 时使用；任务内点击继续走项目 `operate_click` 封装。
3. 严格按状态门禁决定 ok-use 可做动作；终态才算结束。
4. plan mode 或用户未确认执行前只允许只读观察；禁止提交 `run_code`、`run_task`、`reload_tasks`。
5. 区分实时桌面画面与 ok-script 缓存帧；验收以前者为准。ok-use `screenshot` 的 `max_size` 不超过 900，局部细节落盘裁剪后再读。
6. 标定 UI 坐标时禁止调用会移动角色或触发交互的内部方法；只允许纯截图或打开目标面板的最小方法。
7. 改过任务代码或基类后必须 `reload_tasks` 并 `inspect.getsource` 验证；记录依赖版本，避免把旧缓存当新行为。
8. 不输出、不提交 token、用户路径、日志、截图和账号信息；只保留本地证据，安全边界仍是 UI/系统输出交互。
9. 每次会话结束写一条复盘记录；模板与路径见 `references/retro.md`。

## 实机验收清单

任务结束前逐项确认，缺一项就写清「未验证」：

1. run 到终态：`succeeded` / `failed` / `cancelled`，并记录 `run_id`。
2. `run.log` 关键链：入口、战斗结束、领取点击、确认按钮、任务完毕；失败时看重试或明确 warning。
3. 体力变化：开大地图读体力，与执行前对比，确认消耗符合预期次数。
4. 游戏状态：无遗留弹窗、无卡在副本或错误玩法界面，角色回到大世界。
5. 次数对齐：`开始执行战斗流程` 次数 = 计划轮次 + 失败重进次数；`claim_icon` 点击次数 + 领奖失败次数 = 战斗轮次。
6. 版本核对：记录 ok-script 版本、git HEAD、MCP pid，确认与基线一致或说明差异。
7. 证据：只保留本地日志与截图路径，不写入仓库；按 `references/retro.md` 留复盘记录。
8. 审查反馈：若有 PR 自动审查或维护者意见，逐条映射到 `run_id`、日志行或截图证据；未覆盖项写「未验证」，不要用「CI 通过」代替实机证据。

## 常见误操作（反例）

- 用 `walk_until_interac` / `open_anomaly_entrance` 做坐标标定 → 角色跑到最近交互点，弹出无关玩法界面。正确做法是只打开目标面板或直接读已有帧。
- 直接调用 `ocr(box=(x, y, w, h))` → `AttributeError: 'tuple' object has no attribute 'y'`；必须先 `box_of_screen(...)` 得到 Box。
- PowerShell 里写 `'{\"task_ids\":[...]}'` → JSON 解析失败；单引号内直接写双引号，见 `references/mcp-client.md`。
- 改完任务代码直接 `run_code` → 命中旧模块缓存；先 `reload_tasks` 再 `inspect.getsource` 验证。
- 在大世界右上角找体力 → 只能看到快捷栏；体力只在打开大地图后显示。

## 资源

- `scripts/mcp_cli.py`：原生工具未注入时使用；提供 `status`、`tasks --grep`、`shot`、`call`、`wait`、`run-task`、`run-code`。
- `references/handoff.md`：串行交接细节、状态恢复、标定约束、失败恢复与项目已知坑。
- `references/mcp-client.md`：连接方式、命令示例、状态与产物路径、版本核对。
- `references/multilingual-ocr.md`：游戏客户端多语言 OCR 适配流程、证据结构与回归清单。
- `references/retro.md`：会话复盘记录模板与本地路径约定。
