# ok-use-ok-mcp-orchestration

一个用于编排 ok-use 桌面自动化与 ok-script 内置 MCP 的 CodeBuddy skill。它把 ok-nte 的 UI 观察、任务执行和实机验收串成一条可审计的闭环，避免两套 MCP 同时驱动游戏窗口。

## 它会做什么

- 先检查项目 `.agents/skills/`，再确认 ok-use 状态、MCP 连接与版本基线。
- 按 run 状态决定 ok-use 能做只读观察还是可以恢复现场；运行期间禁止前台输入抢焦点。
- 用 ok-use 建立基线，交给 ok-script MCP 独占执行，再用 ok-use 实时截图验收。
- 适配游戏客户端多语言 OCR，并把新增界面文案交给项目 `translate-task-i18n` skill 处理。
- 若任务来自 PR 或上游合并，先核对上游最新提交与自动审查意见，把反馈转成定向验收用例并写入复盘。

## 目录

- `SKILL.md`：触发条件、前置检查、状态门禁、三阶段流程与核心硬规则
- `references/handoff.md`：串行交接、失败恢复、标定约束与审查反馈闭环
- `references/mcp-client.md`：连接方式、CLI 命令、截图裁剪与版本核对
- `references/multilingual-ocr.md`：游戏客户端语言切换、真实帧采集与逐语言回归
- `references/retro.md`：会话复盘记录模板
- `scripts/mcp_cli.py`：原生工具未注入时使用的 MCP 薄客户端

## 安装

把仓库放到 CodeBuddy 的用户级 skills 目录：

```text
~/.codebuddy/skills/ok-use-ok-mcp-orchestration
```

## 用法

直接说“用 ok-use 看游戏窗口和客户端语言，再用 MCP 跑这个任务并验收”。它会先建立基线，再串行交接；任务运行期间不会让 ok-use 抢前台。

## License

MIT。详见 `LICENSE`，版权归 os233（https://github.com/os233）。
