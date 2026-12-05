# 会话复盘记录

每次完成实机验收后写一条复盘记录，路径固定为 `logs/mcp/observations/retro_YYYYMMDD_<主题>.md`。该文件只留本地，不提交仓库；不写 token、账号、UID、完整本机路径或截图内容。

## 模板

```markdown
# 复盘 YYYY-MM-DD <主题>

## 版本基线
- ok-script: <版本>
- git HEAD: <短 SHA>
- MCP pid: <pid>
- 上游基线提交/PR: <短 SHA / 是否有未处理反馈>
- 窗口/客户区: <标题关键词>, <分辨率>, controllable=<true/false>

## 基线观察
- 场景/客户端语言/面板状态:
- 关键坐标或比例区域:
- 传给 run_code 的常量/配置:

## 执行
- 提交方式: run_code / run_task / reload_tasks
- run_id: <id>
- 终态: succeeded / failed / cancelled
- 产物: logs/mcp/<run_id>/run.log, status.json

## 规则核对
- [ ] 状态门禁遵守（运行期间 ok-use 只读）
- [ ] 截图 max_size ≤ 900，放大用落盘裁剪
- [ ] 标定未调用内部导航方法
- [ ] reload 后用 inspect.getsource 验证新代码
- [ ] 验收用实时桌面帧，非 cached 帧
- [ ] 审查 finding 已逐条映射证据或标记未验证
- [ ] 证据只留本地

## 结果与问题
- 可见结果:
- 体力/次数对齐:
- 审查反馈覆盖: <finding -> 证据 / 未验证>
- 规则违反或新坑:
- 根因（可验证事实，不写推测）:

## 后续
- 需要改代码/配置:
- 需要重跑的语言或场景:
- 未验证项:
```

## 使用约定

1. 复盘紧跟阶段 3 验收，不要等会话结束再补写。
2. 一条记录只对应一个主题或一次 run；多语言回归按语言分别写。
3. 「规则违反或新坑」写成可复现的操作序列，供下次直接对照 SKILL.md 与 references 更新。
4. 复盘里出现的路径用仓库相对路径；证据图片只写文件名，不写绝对位置。
