# 焦点监测与离线回放

## 先复用记录

从项目根目录运行，按实际加载位置调整技能路径。只读取本地文件，既不启动服务也不重投任务。先用 `audit` 确认脚本可比性，同时核对宿主版本、插件版本、前台应用和业务场景。

```powershell
$skill = Join-Path $HOME '.codex\skills\ok-use-ok-mcp-orchestration'
$cli = Join-Path $skill 'scripts\mcp_cli.py'
.\.venv\Scripts\python.exe -B $cli --project . focus-report logs/mcp --csv logs/focus.csv
```

目录可以是一轮的目录，也可以是含多轮子目录的父目录。选择与目标场景对应的目录，避免合并无关历史。CSV 按轮列出 run ID、相对毫秒、激活结果、前台事件、耗时和可用的打字统计。只创建新文件，已有文件不会覆盖。记录缺损、重复 ID、没有可用样本或导出失败均退出 2。有缺损时查看 `invalid` 中的候选序号，不能把部分汇总当成全量结果。

## 需要新实测时

只在用户授权实测后按主技能核对唯一窗口、后台权限、执行器空闲和新帧。在可信的临时 Task 入口中加载技能脚本。把示例路径替换成本次实际路径，保留原有开始条件、资源限制和结束验证。

```python
import runpy
from pathlib import Path

skill = Path.home() / ".codex/skills/ok-use-ok-mcp-orchestration"
monitor = runpy.run_path(str(skill / "scripts/mcp_focus.py"))["monitor"]

# 在已有的 Task.run 中包住原任务调用
def run(self):
    with monitor(self):
        return super().run()
```

仅适用于使用 PostMessage 的 Windows MCP 任务。自定义产物目录用 `monitor(self, artifact_dir)`。按原有 `run-task` 流程只提交一次。监测在任务主体开始时建立并在退出时释放，保持原方法返回值、激活判断和缓存。观察器只统计激活请求、系统前台事件和约 10 毫秒间隔的采样，不发送输入，不记录窗口标题、按键内容或用户输入。失败的任务也保留已采集数据。监测只覆盖包住的代码，不能推断服务启动或任务外的切窗。

新记录保存在运行目录的 `focus/` 下，含 `posts.json`、`focus.jsonl`、`metrics.json`，配合上层 `status.json` 使用。旧版多轮目录支持每轮的 `stats.json`、`receipt.txt`、`posts.json`、`focus.jsonl`，可选 `result.json` 和 `timing.json`。程序不会把执行器成功自动认定为领奖成功。旧记录的 `returned` 需要打开面板、返回路线图和回到主界面三项证据。

## 解释结果

- `activations` 是激活请求数。只有宿主明确返回成功才计入 `posted`，其余分为失败和未知。激活请求和前台事件各自计数，时间接近不能证明因果。相对时间从监测开始计，受系统时钟分辨率影响。
- 每行 `foreground_evidence` 记录下表中的一种情况。`total.foreground_evidence` 和 `complete_typing.foreground_evidence` 分别统计各类轮数。`game_foreground_rate` 是观察到游戏在前台的轮数除以有证据的轮数，分母排除 `unknown`。无有效轮次时为 null。旧字段 `event_only` 继续表示仅有切换事件。
- `other_events` 排除游戏和原前台窗口。不要把其他应用切窗算成游戏抢焦点。

| 证据 | 可报告的观察 |
| --- | --- |
| `event_and_sample` | 有游戏前台事件，采样也观察到游戏在前台 |
| `event_only` | 有游戏前台事件，采样没有命中。持续时间未知 |
| `sample_only` | 采样观察到游戏在前台，未记录到游戏前台事件。切换时刻与原因未知 |
| `none` | 有采样，监测期间两类证据均未命中 |
| `unknown` | 没有采样也没有游戏前台事件，`game_foreground` 为 null |

### 打字验证

- `total` 汇总全部有效轮次。`success_seconds` 只对耗时已知的成功样本计算中位数和范围。`complete_typing` 单列打字覆盖完整的轮次，即使字数不匹配也保留。另报中断轮次、保护性跳过和实际缺字，分母为零时概率未知。
- 仅在明确授权后用独立测试输入框做前台连续打字，先做无任务基线。每次发键前确认测试框及编辑控件仍有焦点，无修饰键或鼠标按下。失焦时停止发键，不追发或强行夺回前台。记录发出、收到、跳过、失焦和最终文本是否一致，禁止保存实际输入文本。对照前须先核实原任务已结束。
- 没有打字数据时 `typing_complete` 为 null，不能报告零丢键。单独的打字测试程序可在同一轮 `focus/` 下提供 `result.json` 和 `timing.json`。前者给出 sent、chars、down、up、exact、wrong、job、skipped、focus_skips，job 是等待该任务的命令退出码。后者给出 sent、received 两组 [系统毫秒, 相对秒] 和 events 中的 [事件名, 系统毫秒]。事件名包括 submit、job_return 和可选的 killfocus。按发送时间划定任务区间，按整轮字符顺序核对，避免边界处误算。
