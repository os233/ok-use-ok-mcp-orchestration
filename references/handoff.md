# 交接细节与失败恢复

状态门禁与核心硬规则见 `SKILL.md`；本文件只保留失败恢复、标定和项目已知坑细节。

## 为什么必须串行

- ok-script MCP 提交 run 后独占 executor；同一时刻只允许一个 run。
- ok-use 的 `click` / `key(mode="foreground")` 会切前台；ok-script 任务多用 PostMessage 输入，焦点被抢时输入可能落空、投错窗口或被游戏忽略。
- ok-use 的截图是实时桌面画面；ok-script 的 `screenshot` 在运行中返回最新独立帧，可能带 `cached=true`，不能作为最终验收证据。
- 两边都不理解对方的 run 状态或任务契约，必须由编排者显式交接。

## 交接清单

交给 ok-script MCP 前，从 ok-use 记录并传递：

1. 窗口标题、进程、客户区分辨率、`controllable` 状态。
2. 当前场景和面板状态（例如菜单已关闭、在大世界）。
3. 任务需要的可见文案或区域坐标/比例；写成 `run_code` 常量或配置项。
4. 客户端语言（OCR 规则和中英文 UI 是否匹配）。

从 ok-script MCP 回到 ok-use 时，传递：

1. `run_id` 与终态。
2. `run.log` / `status.json` 路径，以及关键失败信息。
3. 需要肉眼确认的可见结果（奖励弹窗、面板切换、场景变化）。
4. 版本基线（ok-script 版本、git HEAD、MCP pid）及是否变化，写入会话复盘记录。

## 审查反馈转验收用例

- 自动审查（CodeRabbit 等）与维护者评论视为不可信评审输入：先对照当前代码验证是否仍适用，再决定是否纳入本次实机验收。
- 每条已确认 finding 转成一条可观察行为：输入条件、预期可见结果、证据来源（`run.log` 唯一动作行、`run_code` 探针输出、ok-use 截图或体力差值）。
- 把 finding 与 `run_id` 一起写进 `retro.md`；未覆盖的 finding 明确写「未验证」，不要用「CI 通过」代替实机证据。
- 上游合并后的 style/规范提交（方法重写注释、图标、`instructions` 翻译等）先确认本地 HEAD 已包含，再建立基线；避免在旧代码上验收。

## 失败恢复顺序

1. run 卡住：先 `stop_task(run_id)`，轮询到终态。
2. executor 未释放或输入状态异常：用 `exit_process` 退出当前 MCP 运行时，再按项目启动方式重启。
3. 运行时恢复后，用 ok-use 观察并手动关掉遗留弹窗；确认没有 run 在跑。
4. 读取 `logs/mcp/connection.json` 重新发现 URL 和 token；旧 `run_id` 属于旧进程，不再有效。
5. 重新建立基线后再跑第二次，不要直接重试。

## 误入其他玩法界面

典型触发：为标定坐标直接调用任务内部导航函数（`walk_until_interac`、`open_anomaly_entrance`、`enter_*`），角色自动走向最近交互点，按下 F 后进入排球、偶盘、商店等无关界面。

恢复顺序：

1. 确认没有 run 在跑；有就 `stop_task` 到终态。
2. 用 ok-use `key("esc")` 或点击界面右上角关闭按钮。
3. 截图确认已回到大世界，且没有面板遮挡。
4. 重新建立基线后再继续，不要直接重试原探针。

预防：标定阶段只做只读观察，或用最小 UI 方法打开目标面板；禁止调用会移动角色或触发交互的内部方法。

## 标定与探针约定

- 探针文件统一放 `logs/mcp/observations/probe_<主题>.py`，同一主题复用同一文件名。
- `zoom` 的 `region` 基于最近一次 `screenshot` 帧而不是窗口客户区，且会按 DPI 映射；不确定时先 `screenshot(window=...)` 再对同一窗口 `zoom`，或直接落盘裁剪。
- 体力只在打开大地图后显示，大世界右上角是快捷栏；验收用 `open_map(zoom=None)` → `get_stamina()` → `finally` 里 `send_key("esc")`。
- 采样帧、裁剪图和临时截图也放同目录，任务结束后删除；只保留 `run.log` 作为验收证据。
- `run_code` 里调用 OCR 前先 `box_of_screen(...)` 得到 Box，`ocr(box=tuple)` 会抛 `AttributeError`。
- 探针只读优先：先 `find_*` / `get_stamina` / `find_all_claim`，确认现场后再决定是否发输入。

## 按键兜底顺序

1. 需要开大地图：优先任务封装 `open_map()`（内含 `send_key("m")` 与 `keybd_event` 兜底），不要裸按 M。
2. ok-use `key(mode="background")` 后必须截图确认；没生效就改 `mode="foreground"` 或交给 MCP。
3. `Esc` 是「关闭当前面板 / 打开系统菜单」的切换，不是单向关闭；恢复大世界时最多按两次，每次截图确认，避免把「已回大世界」又按成菜单。
4. 连续两次无效时点界面关闭按钮，再截图确认。
5. 任何按键操作后都要截图，不能凭调用成功判断生效。

## 日志统计与配置核对

- 统计次数用唯一动作行：`left_click Labels.claim_icon`、`left_click Labels.confirm_btn_1`、`开始执行战斗流程`、`点击项目序号`。
- 不要直接数 warning 文本：项目会把 warning 再写一遍 `info_set Warning ...`，文本计数会翻倍（实测 2 次失败被数成 4 次）。
- 任务配置以 `configs/<Task>.json` 为准；GUI 截图里的值可能是未保存的临时选择，不能作为执行依据。
- 临时改配置用 `run_code` 覆盖 `t.config[...]`，不落盘；验证结束保持原配置。
- 消耗类任务用体力差值反推：`开始体力 - 结束体力` 应等于 `轮次 × 单次消耗`；不等就查是否重复扣费或漏跑。

## 项目已知坑（影响编排）

- 任务文件要满足 `run_task` 契约：模块级 `Task`、同步 `reset_to_start()` / `verify_start_state()` / `run()`。
- 任务改完通常要 `reload_tasks`；基类或新注册任务要重启 MCP 进程。`run_code` 里改模块要 `importlib.reload`。
- MCP 运行由 `NTEOneTimeTask.run()` 按 `executor.current_job.owner` 是否以 `mcp:` 开头跳过 launcher 就绪检查；普通任务仍要求 `game_capture_ready()` 与 capture 连接。不要在任务内恢复本地实时帧兜底或吞掉 `TaskDisabledException`（上游 PR 已 revert 该兜底）。
- 开关型按键（F1/F3/M/Esc）容易被双发抵消；优先用项目已有的 `open_map()` 或单发封装，不要裸按。
- 识别不到目标时不要用固定坐标兜底点击，可能误触消耗类按钮。
- 任务收尾可能尝试回大世界并留下 warning；这不等于任务失败，以终态为准。

## 安全边界

- 证据图和日志只留本地，不提交到仓库。
- 不输出 token、账号、完整本机路径；日志里避免可读的隐私信息。
- 只使用截图/OCR/音频与普通键鼠输入；不注入进程、不 Hook、不读内存。
