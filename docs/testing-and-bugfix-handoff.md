# 多轮任务实机测试与缺陷修复交接

## 用途

本文交给新的对话，主要任务是继续真实 Steam 会话测试、复现日志中的问题、修复缺陷并补回归测试。源码提交与推送步骤另见 `docs/source-repository-push-handoff.md`，不要在本对话中重复执行推送。

开始前先阅读：

1. `AGENTS.md`；
2. 本文；
3. `docs/multi-round-task-next-conversation-handoff.md`；
4. `docs/task-runtime-lifecycle-remediation-report.md`；
5. 被修改模块对应的专项文档。

当前源码优先于所有历史对话结论。

## 当前运行环境

- 源码目录：`D:\uma`。
- 游戏进程：`UmamusumePrettyDerby_Jpn` 正在运行。
- 助手进程在 20:17:14 重启，已加载 `uma-task-ui-2026.12.31.7`。
- 当前任务在 20:29:15 被用户停止；最后一次真实失败见下方“首要待修问题”。
- 最新横屏任务素材包：`data/shared/assets-pack/uma-task-ui-2026.12.31.7`，包含 6 个模板、42 个点位、3 个活动停止锚点、0 个预留停止点。
- 素材包和参考截图均被 `.gitignore` 忽略，只存在于当前工作区。

实机测试必须从用户交互桌面启动助手（`start.cmd` 或 `start.ps1`）。Codex 工具进程运行在隔离桌面，不能看到或操作真实游戏窗口；不能用工具进程中的窗口枚举结果判断游戏是否运行。

## 最新实机运行结果（20:17～20:29）

这次运行已经证明以下修复在真实 Steam 会话中生效：

- 新手育成准备、最终确认、开局快进、比赛日程呼出和 Auto 启动均可完成；
- Auto 停止点探测使用 3 个活动锚点，`unavailable_anchor_keys=[]`；
- 失败页锚点命中 `alarm_failure`，相似度 `0.9911`；
- 点击“コンティニュー”后进入闹钟确认框；
- 点击“スキル獲得”后进入技能学习页；
- 说明省略开关原地刷新成功，日志出现 `task.alarm_retry.description_omission_toggled`，状态读取为 `on`。

随后任务在 20:28:41 暂停：

```text
task.alarm_retry 技能页未提供技能点
```

## 首要待修问题：说明省略开启后无法读取技能点

真实截图中技能点清晰显示为 `1557`，但 `AlarmSkillCompactReader.read()` 返回：

```text
description_omission = ON
skill_points = None
offers = 4 个可见技能
```

Windows OCR 在该帧只读出：

```text
現在のスキルPt
```

没有读出数字 `1557`。因此问题不是读取区域错误，而是数字 OCR 命中缺失。

现场截图：

- 开关前：`data/screenshots/click-task.skill_selection.enable_description_omission-75f69ea1-before.png`
- 开关后：`data/screenshots/click-task.skill_selection.enable_description_omission-02ec6655-after.png`

建议后续对话先做：

1. 用最后一张真实截图复现 `task_dynamic_readers.py` / `alarm_skill_reader.py` 的技能点读取；
2. 检查是否可对技能点区域放大、提高对比度、单独 OCR，或使用数字识别回退；
3. 不能把缺失技能点默认为 0，否则会错误判断没有可学技能；
4. 加真实截图或等价 OCR 丢字回归测试，再运行相关 `verify-fast.ps1 -Suite core`。

## 修复后必须继续实机验证的流程

解决技能点读取后，依次验证以下完整链路。它们已有单元／定向测试，但最近一次真实会话尚未完整走通。

### 1. 闹钟技能与重赛

- 说明省略 ON 后读取技能点、紧凑列表、学习技能；
- 点击使用闹钟；
- 重赛后的过渡保护：旧失败页淡出不能触发二次点击；
- 重赛成功且 Auto 恢复时进入训练等待；
- 重赛再次失败且达到单场次数上限时，点击失败页“次へ”继续，不再暂停；
- 后续轮次不因上一轮闹钟次数达到上限而提前终止。
- 主动放弃使用闹钟时，第一次点击失败页“次へ”会进入比赛奖励过渡页（`RESULT_REWARD`，底部有“ライブ”和绿色“次へ”）；处理器还需自动点击第二个绿色“次へ”，之后才把控制权交回 Auto。

关键文件：`task_page_source.py`、`alarm_retry.py`、`task_page_adapters.py`、`rounds.py`。

### 2. 结局技能学习与指定因子

当前正式数据库状态已经确认：

- 任务 `task_bdb10204a6ea49cf` 绑定 `ending_skill_b67feef4768c`；
- 该结局技能预设已启用，包含 96 条规则，最后保存于 `11:55:39 UTC`。

需要确认 `COMPLETION_CONFIRM` 会先进入结局技能页，而非直接跳到结算方式。若再次未进入，先检查当前任务绑定的预设 `enabled` 是否仍为 `True`。

### 3. 指定因子后进入觉醒选择

- 指定因子完成后再次点击“育成完了”，允许直接进入 `AWAKENING_SELECTION`；
- 不应再因没有再次出现完成方式弹窗而暂停。

### 4. 角色觉醒技能统一不进化

- 同页一组或多组进化时，每组都必须选中“進化しない”；
- 支持上下滚动发现屏幕外的组；
- 所有阴性选项选中后“決定”变绿，才允许提交；
- 确认页点击决定后继续后续结算；
- 场景技能进化页仍按原逻辑处理。

关键文件：`task_dynamic_readers.py`、`task_page_adapters.py`、`awakening_evolution.py`。

### 5. 温泉事件

- 左上粉色“温泉旅行”模板命中，现场参考相似度曾为 `1.00`，旧 55 张截图最高误匹配 `0.4128`；
- 第一次点击 SKIP 后仍停留在温泉页；
- 第二次点击进入超速跳过；
- 等待离开温泉页并恢复 Auto 等待；
- 不得在第一次点击后页面意外跳转时继续第二击。

关键文件：`hot_spring_event.py`、`task_page_adapters.py`、`task_screen_observer.py`。

### 6. 后台异常终态

- 未预期异常应显示“运行失败”，不能继续保持“运行中”；
- 会话应写入 `failed`，对应 pending run 应为 `aborted`；
- 数据库 schema migration 后旧记录可正常读取；
- 旧任务会话终态不能被迟到工作线程重新打开。

## 最近已修复但尚未充分实机复测的内容

- 闹钟重赛旧结果页淡出误判和 `TrainingMainPageAdapter.rematch()` 属性异常；
- 放弃闹钟后的比赛奖励过渡页第二次“次へ”点击；
- 后台异常控制状态、任务会话和 pending run 的失败收尾；
- 结局技能预设启用后进入技能学习页；
- 指定因子后直接进入觉醒选择；
- 双觉醒组统一选择“進化しない”及滚动扫描；
- 温泉事件两次 SKIP 及超速跳过；
- 当前配置扫描和库存扫描的 ID-only 账号识别；
- 单实例、启动对账、停止和关闭时的孤儿运行收尾。

## 调试实机问题的方法

### 日志

```powershell
Get-Content D:\uma\data\logs\events.jsonl -Tail 300 |
  ForEach-Object { $_ | ConvertFrom-Json } |
  Where-Object { $_.kind -notin @('task.observer.anchor_probe') } |
  ForEach-Object { '{0} {1} {2} {3}' -f $_.timestamp,$_.kind,$_.message,($_.details | ConvertTo-Json -Compress -Depth 6) }
```

第一异常点优先检查：

- `task.background.failed`
- `task.orchestrator` 中的暂停消息
- `task.observer.loading_timeout`
- `task.page_source.page_change_timeout`
- `task.page_source.rematch_outcome_timeout`
- `game_click.failed`

### 锚点探测

- 未命中时不要只看顶层 `score=0`，应查看 `best_score`、`best_anchor_key` 和 `best_matches`。
- 如需当前真实画面诊断，在交互桌面运行：

```powershell
.venv\Scripts\python.exe -X utf8 scripts\diagnose_task_anchor.py
```

该脚本只读抓帧并输出模板、OCR 与分类结果，不点击游戏。

### 截图

- 最近截图：`D:\uma\data\screenshots`。
- 每次点击有 `before` / `after` PNG；关键页锚点命中后的工作图通常不落盘。
- 需要长期保留真实样本时，先手动复制到独立目录，避免被启动清理策略删除。

## 配置陷阱

- 任务绑定预设与预设自身 `enabled` 是两个字段；绑定成功不代表启用。
- 账号中存在多个同名/不同名方案时，管理弹窗默认显示按名称排序的第一项；必须明确选择目标任务绑定的预设后再保存。
- 接续育成只复用当前运行账号，不重新打开资料页；遇到没有 Auto 入口且未实现安全推进协议的页面会暂停。

## 测试与代码修改约定

- 不运行完整 `scripts/verify.ps1`，除非用户明确要求完整验证或准备提交推送。
- 修改 UI：`verify-fast.ps1 -Suite ui`。
- 修改扫描／识别：`-Suite scanner`。
- 修改服务层／账号／生命周期：`-Suite service`。
- 修改诊断／回放：`-Suite diagnostics`。
- 修改页面契约、分类、适配器、调度器或纯逻辑：`-Suite core`。
- 跨模块时用逗号组合。
- 修改代码后，用户必须重启助手才能加载新源码；未重启的旧进程不能用于判断新代码是否仍复现问题。

## 当前仍存在的后续边界

1. `ALARM_REMATCH_FIRST` 独立页面分类尚未闭环；当前依赖 Auto 恢复后进入训练主页面。
2. 继承编成 `recall_slot()` 坐标和滚动未标定。
3. 竖屏任务和素材暂缓。
4. 接续育成只推进已有安全协议页面，其他页面暂停。
5. 训练员 ID 仅支持 9 位，OCR 漏位保护尚未实现。
6. App 多轮任务界面待单独重新设计，涉及任务字段或预设交互接口时应另开专项对话。
7. 真实 Steam 连续多轮、暂停恢复、停止收尾和长时资源占用仍需要系统验证。

## 建议给新对话的提示词

> 阅读 `AGENTS.md` 和 `docs/testing-and-bugfix-handoff.md`，以当前源码和最新日志为准继续真实 Steam 会话测试与缺陷修复。先处理说明省略 ON 后技能点 OCR 丢失数字的问题，再按文档顺序验证闹钟重赛、结局技能、指定因子、觉醒不进化、温泉事件和后台失败终态。代码修改后遵守根目录测试约定，只运行相关 `verify-fast.ps1` 测试集，不自动运行完整验证。
