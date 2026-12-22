# ok-use-ok-mcp-orchestration

离线执行复盘见 [audit 与 retro-init](references/retro.md)，支持多回执失败分流与清理核验。

在 ok-nte 等 ok-script 项目中，让 ok-use 观察窗口、ok-script MCP 独占执行任务，再用实际画面核对结果。适合排查任务卡住、重载后行为未变、领奖未生效和跨语言 OCR 问题。

## 安装与依赖自检

按下方「使用」安装技能目录。脚本使用实际加载的技能路径。离线查记录只需 Python 3.12 标准库。在线操作复用目标项目安装的 ok-script，启动服务还要 psutil。单独使用桌面 Python 客户端时，按 [ok-use](https://github.com/ok-oldking/ok-use) 说明安装并配置服务，新环境可用 `uv tool install ok-use`。直接用已配置的 ok-use MCP 看图无需再安装 Python 客户端。

在项目根目录运行。示例采用用户级技能与 uv 工具环境，按实际路径替换。

```powershell
$cli = "$HOME/.codex/skills/ok-use-ok-mcp-orchestration/scripts/mcp_cli.py"
.\.venv\Scripts\python.exe $cli doctor online
.\.venv\Scripts\python.exe $cli doctor start
$desktop = Join-Path (uv tool dir) "ok-use/Scripts/python.exe"
& $desktop $cli doctor desktop
```

按场景选一项。退出码 2 时先核对解释器，再按 `missing`、`hints` 和宿主安装说明补齐。检查不会导入业务代码、安装软件或连接服务。通过后仍需在线预检。

## 显式启动开发服务

在受信任的宿主项目根目录运行。下面使用用户目录安装的技能，项目内有旧副本时请核对实际路径和 `--help`。

```powershell
$cli = "$HOME/.codex/skills/ok-use-ok-mcp-orchestration/scripts/mcp_cli.py"
.\.venv\Scripts\python.exe $cli --project . guide
# 仅在确认离线且获准启动时执行下一行
.\.venv\Scripts\python.exe $cli --project . start --wait-ready 60
.\.venv\Scripts\python.exe $cli --project . preflight --check-mcp
.\.venv\Scripts\python.exe $cli --project . assert-idle --check-mcp
```

`guide` 始终只读。只有 `start` 负责拉起服务，不发送任务，不自动提权。返回 `started=true` 才表示核实了新服务的归属。重复调用发现已有服务会返回已有状态和 `started=false`，不改其环境。测轴请优先使用测轴技能的 `workflow.py start` 传入站点和队伍。详见[启动诊断与交接](references/mcp-client.md)。

## 使用

将整个目录放入宿主发现的 skills 目录，例如项目内的 `.agents/skills/ok-use-ok-mcp-orchestration`，或用户目录下的 `.codex/skills/`、`.codebuddy/skills/`、`.claude/skills/`。保留文件夹名称。若已有项目副本，确认当前宿主加载了哪一份。

可以直接提出这样的请求。

> 用 ok-use 核对当前界面，再用 MCP 验收指定任务。只允许后台操作，结束后说明可见结果和未验证项。

从 [SKILL.md](SKILL.md) 开始。只读观察可单用 ok-use。执行任务需要可用的项目 MCP。CLI 使用目标环境中的 ok-script 实例发现接口，通过 Python 标准库直连本机 MCP。项目无需提供 `tools/mcp/_mcpx.py`。离线检查和单元测试只需 Python 3.12 标准库。

```powershell
# 在目标项目根目录执行。这里以 Codex 用户级安装为例
$skill = Join-Path $HOME '.codex\skills\ok-use-ok-mcp-orchestration'
.\.venv\Scripts\python.exe "$skill\scripts\mcp_cli.py" --project . preflight
# 单独运行 skill 测试
.\.venv\Scripts\python.exe -m unittest discover -s "$skill\tests" -p "test*.py"
```

- [连接与命令](references/mcp-client.md) 介绍在线预检、运行契约、等待与退出码。
- [交接与恢复](references/handoff.md) 解释历史记录、异常中断、坐标与输入限制。
- [多语言 OCR](references/multilingual-ocr.md) 和 [本地复盘](references/retro.md) 用于专项验收。

CLI 检查无法锁住其他客户端或桌面。等待结束后还需检查任务终态与实际画面。凭据、日志与截图只保留在本地。

采用 [MIT 许可证](LICENSE)，版权归 [os233](https://github.com/os233)。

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

`idle=true` 仅说明本次执行器检查空闲。失败的任务也能释放执行器。已知 ID 返回终态时不要重新提交。单条提交不加 `--wait`，立即保存 ID，再单独等待。旧版带等待的提交可能打印两份 JSON。报告按“已完成的业务结果、运行 ID 与证据、恢复状态、剩余未知”组织。
