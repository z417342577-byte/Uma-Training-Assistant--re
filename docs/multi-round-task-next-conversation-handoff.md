# 多轮任务后续扩建与实机测试交接文档

## 使用方式

新对话开始前先阅读本文。本文是多轮任务当前总体状态入口；更细的模块说明、截图清单和账号扫描专项设计分别链接到其他文档。

发生冲突时按以下顺序判断：

1. 当前源码和测试；
2. `docs/multi-round-task-ui-optimization-report.md` 与本轮运行生命周期修复报告；
3. 本文记录的最新阶段状态；
4. `docs/multi-round-task-handoff.md` 等模块细节文档；
5. 历史对话中的口头结论。

历史对话已经很长，部分早期结论已被后续实现覆盖，不应继续从旧对话片段推断当前行为。

## 项目约束

- 根目录 `AGENTS.md`：默认只运行 `scripts/verify-fast.ps1` 中与改动相关的测试集，不自动运行完整 `scripts/verify.ps1`。
- 页面观察器、总调度器和业务处理器继续保持多轮任务独立边界。
- 业务处理器只接收强类型 `TaskPage`，不读取 OCR 文本、模板坐标或截图路径。
- 共享层只提供设备、Win32 窗口、OCR、图像分析、SQLite 仓储、执行控制、事件日志和诊断能力。
- 支援卡扫描、库存扫描、账号登记和编成资料库不得调用多轮任务调度器或共享其业务状态。
- 运行中只使用横屏配置；竖屏素材仍按当前范围暂缓。种马准备固定沿用游戏当前组合，不再按编成页面或栏位呼出。

## 当前框架结构

主循环：

```text
MultiRoundTaskOrchestrator
├─ 新育成入口
│  └─ TrainingPreparationHandler
├─ 接续游戏内育成入口
│  └─ OngoingTrainingAttachHandler
├─ ObservedTaskPageSource
│  ├─ AutoInterventionWatcher
│  ├─ TaskScreenObserver
│  ├─ TaskPageClassifier
│  └─ TaskPageFactory / 强类型页面适配器
├─ 业务处理器
│  ├─ 训练准备 / 开局 / Auto 启动
│  ├─ 训练员能力默认确认
│  ├─ 闹钟重赛与技能学习
│  ├─ 结局技能
│  ├─ 觉醒与剧本技能进化
│  ├─ 指定因子
│  ├─ 元因子选择
│  ├─ 结算推进
│  └─ 回合转换
└─ TaskSessionRepository / RunRepository / ExecutionControl
```

执行阶段：

```text
STARTUP
  ├─ entry_mode=new_training → TRAINING_PREPARATION
  └─ entry_mode=attach_ongoing_training → ATTACHING_TRAINING

TRAINING_PREPARATION / ATTACHING_TRAINING
  → TRAINING_ACTIVE
  → SETTLEMENT
  → ROUND_TRANSITION
  → 下一轮 TRAINING_PREPARATION 或 COMPLETED
```

## 已完成的主要模块

### 总调度器和持久化

- `src/uma_assistant/workflows/task_orchestrator.py`
  - 唯一主循环。
  - 启动账号上下文。
  - 新育成与接续育成入口分支。
  - Auto 等待、业务处理器分派、结算和回合转换。
  - 会话恢复与单轮 run 创建。
- `TaskSessionRepository`、`RunRepository` 保存阶段、轮次、任务会话、运行时账号和单轮结果；任务不写回 `task.account_id`。

### 页面观察与识别

- `task_screen_observer.py`
  - 两个有效 Auto 停止点：闹钟失败、育成完了確認。
- 温泉事件已启用独立锚点；命中后连续点击两次 SKIP OFF 进入超速跳过并交回 Auto 等待。
  - `observe_stable()` 处理 loading。
- `page_loading.py`
  - 识别 `NOWLoading`、`Loading`、`Connecting`、`接続中`、`通信中`、`読み込み中`、`ローディング`。
- `task_page_source.py`
  - 当前页面稳定观察。
  - 未知黑屏/动画过渡重试。
  - `wait_for_page_change()` 等待新页面或新子状态。
  - 最终确认点击后只接受有效育成过渡目标，忽略旧页面残影和错误过渡分类。
- `task_viewport.py`
  - 使用实际窗口尺寸建立基线，不要求固定分辨率。
- `task_page_classifier.py`
  - 锚点、视觉和 OCR 规则分类。
  - 觉醒与剧本技能进化选择子状态。
- `task_page_adapters.py`
  - 静态页面和动态页面适配器。
  - 所有点击和拖动经过视口检查。
- `task_dynamic_readers.py`、`alarm_skill_reader.py`
  - 技能紧凑列表。
  - 角色觉醒与剧本技能进化选择。
  - 指定因子可选状态。
  - 元因子颜色、星级和连续屏拼接。

### 业务模块

- `task_trainer_ability.py`
  - 只判断最终确认页自動設定 ON/OFF。
  - OFF 时打开设置页并按游戏默认能力和默认时长确认。
  - 返回后重新确认 ON。
  - 任务未选训练员能力预设时默认仍执行；只有明确存在的停用预设才跳过。
- `alarm_retry.py`
  - 说明省略 ON 紧凑列表。
  - 批量选择和学习。
  - 技能学习确认弹窗与获得完成弹窗。
- 单场闹钟次数只限制重赛尝试次数。达到上限或上限为 0 时点击失败结果页的“次へ”继续流程并等待局内 Auto 恢复；不会再暂停任务，也不会在回合判定时提前结束后续轮次。
  - 当前没有可学习技能属于正常结果：离开技能页并继续重赛；旧预设中的 `pause` 不再中断任务。
- `ending_skill.py`
  - 按 1～4 级处理购买和进阶。
  - 没有可学习技能时完成空规划并返回育成完了確認，不中断结算。
- `awakening_evolution.py`
  - 支持角色自身与剧本通用技能进化 0～N 页。
- `specified_factor.py`、`regained_factor.py`
  - 指定因子可选状态与回退。
  - 元因子连续滚动、去重和选择。
- `settlement_advance.py`、`round_transition.py`
  - 完成结算推进、继续下一轮或停止。

### 接续游戏内育成核心版

- `MultiRoundTask.entry_mode`：
  - `new_training`
  - `attach_ongoing_training`
- `TaskAttachContextStartup`：
  - 接续模式复用当前运行账号。
  - 不返回主页，不打开个人资料页。
- `OngoingTrainingAttachHandler`：
  - Auto 已运行直接进入 `TRAINING_ACTIVE`。
  - 检测到 Auto／おまかせ按钮时打开默认方案并開始。
  - 重新验证 Auto 运行后才进入等待阶段。
  - 无 Auto 页面必须实现 `AutoEntryAdvancePage.advance_toward_auto_entry()`。
  - 未知页面安全暂停，不根据 OCR 猜按钮。
- 首期已接入的无 Auto 页面：
  - 开局快进与事件短缩。
  - 比赛日程呼出确认／完成提示。
- 后续扩展页面时只需要新增页面适配器、素材和测试，不改总调度器或后台线程结构。

## Loading、动画和视觉锚点

- 全局 loading 等待已集中到 `TaskScreenObserver.observe_stable()` 与 `GamePageNavigator`。
- `ObservedTaskPageSource.wait_for_page_change()` 处理动作后的旧页面残影、错误过渡分类和纯动画帧。
- 闹钟确认框点击“コンティニュー”后使用 `wait_for_alarm_rematch_outcome()`：至少 4 秒过渡保护期内忽略旧失败页，保护期后新的 `ALARM_FAILURE` 还需连续稳定约 1.5 秒才可接受；进入 `TRAINING_MAIN`／`TRAINING_ACTIVE` 等 Auto 页面则确认重赛成功。
- 主动放弃使用闹钟时，第一次点击失败页“次へ”会进入比赛奖励过渡页；适配器会继续点击该页右下绿色“次へ”，确认离开 `RESULT_REWARD` 后才交回 Auto 等待。
- 技能页说明省略开关是同一 `SKILL_SELECTION` 页面内的布局切换，`enable_description_omission()` 采用原地点击并重拍观察，不等待页面种类变化；刷新后立即更新开关状态、技能点与紧凑列表缓存。
- 说明省略状态改为颜色优先、OCR 辅助：按钮绿色比例达到高阈值直接判 ON；否则使用 OCR 明确的 OFF／ON；OCR 无结论时再用低绿色与白色／中性色 OFF 基线判断，其余保持 UNKNOWN。即使 OCR 完全缺失，也会先执行颜色判断。
- 开局动画右下角快进按钮模板：`Task.Page.OpeningFastForward`。
- Auto 入口按钮模板：`Task.Page.AutoEntryButton`。
- Auto 运行中标记模板：`Task.Page.AutoRunningMarker`。
- 当前横屏素材包：`uma-task-ui-2026.12.31.7`，包含：
  - 3 个 Auto 停止点模板（闹钟失败、育成完了確認、温泉事件）；
  - 1 个开局快进按钮模板；
  - 2 个 Auto 入口／运行状态模板；
  - 42 个归一化点位（新增温泉事件“SKIP OFF”）；
  - 6 个读取区域。

## 账号识别现状

### 已完成旧边界修复

以下旧边界已在当前源码中修复，后续对话应以源码和测试为准：

- `TaskStartupWorkflow` 不再要求昵称非空；读取到有效训练员 ID 即可继续确认账号。
- 训练员 ID 匹配已有账号时，不因昵称 OCR 截断、为空或与历史昵称不同而暂停或要求确认。
- 账号库原昵称保留，不使用低可靠 OCR 结果覆盖。
- 当前配置扫描、自动支援卡扫描和自动马娘卡扫描统一走 `AppService.identify_account_by_trainer_id()` 的 ID-only 策略。
- 扫描已选账号或任务所属账号时，只比较解析后的 `account_id`，不比较昵称。
- 运行状态页手动识别与绑定已移除昵称不一致确认框；昵称仅作为可选显示信息。
- 任务运行账号继续作为会话上下文，不写回 `task.account_id`；接续育成直接复用当前助手账号上下文。
- 完整实施记录见 `docs/account-id-only-scan-handoff.md`。

### 尚未完成的边界

- 当前识别与校验仍假定训练员 ID 为 9 位，非 9 位合法 ID 可能无法进入资料页识别或被统一校验拒绝。
- OCR 漏位防误识别尚未实现；放宽位数前需要增加多路独立识别一致性校验，避免较短 ID 与较长 ID 互相误匹配。
- 旧边界相关回归测试已补齐；最近一次快速验证为 `service,scanner` 153 项通过、`ui` 66 项通过。

## 素材与截图

- 已归档 `batch-01` 至 `batch-08`，共 55 张横屏实机截图。
- 清单：`docs/multi-round-capture-intake.md`。
- Manifest：`data/reference-captures/uma-multiround/capture-manifest.json`。
- 已覆盖：准备链、最终确认、训练员能力设置、Auto 启动链、停止点、结局／闹钟技能、技能获得弹窗、觉醒与剧本技能进化、指定因子、元因子、结算和最终弹窗。
- 当前不阻塞首期的可选素材：
  - 指定因子第一顺位不可选状态；
  - `ALARM_REMATCH_FIRST`。

## 尚未完成或明确暂缓

1. `ALARM_REMATCH_FIRST` 页面分类与适配器尚未闭环。闹钟重赛获得一位后无法确认成功状态时，任务只会安全暂停。
2. 结局技能学习仍取决于任务绑定的预设是否启用；当前曾出现任务绑定停用预设、账号另有启用预设但未选择的情况。
3. 竖屏素材与配置暂缓。
4. 接续核心版目前只安全推进已实现协议的页面；其他无 Auto 页面会暂停。
5. 真实 Steam 会话的长时稳定性验证尚未完成。
6. 训练员 ID 尚未支持非 9 位格式，也尚未实现 OCR 漏位时的多路一致性保护。

## 重赛过渡与后台失败终态

- `AlarmDialogPageAdapter.rematch()` 点击后交给 `ObservedTaskPageSource.wait_for_alarm_rematch_outcome()` 判定新结果，不再接受旧结果页淡出帧。
- `AlarmRetryHandler` 对打开／再次打开确认框、技能页、重赛结果都检查强类型页面种类；异常页面转为安全暂停，不再盲目 `cast` 后抛出属性错误。
- 后台总控或启动确认发生未预期异常时，控制对象进入 `failed` 终态；当前任务会话保存 `failure_reason`、`failure_type`、`failure_checkpoint` 和堆栈片段，本轮 pending run 标记为 `aborted`。
- `TaskSessionStatus` 新增 `failed`，数据库结构版本升至 `8`，旧库通过原地迁移放宽 `task_sessions.status` 约束。
- 运行状态页会明确显示“运行失败”和错误原因，暂停／继续／停止按钮不再保持可用。

## 温泉事件

- `Task.Stop.HotSpringEvent` 使用左上角粉色“温泉旅行”标题条作为视觉停止锚点，对旧 55 张截图的最高误匹配为 `0.4128`，现场截图为 `1.00`。
- OCR 辅助特征为当前事件中的“温泉旅行”与 `SKIP OFF`；右侧事件框的“温泉旅行”和顶部“終了／挑戦終了”仅作为人工核对信息。
- `HotSpringEventHandler` 通过 `HotSpringEventPage.start_super_skip()` 连续执行两次 SKIP 点击：第一次原地刷新并确认未意外跳页，第二次进入超速跳过并等待离开温泉页面，随后交回 Auto 停止点等待。

## 觉醒技能不进化策略

- 角色觉醒技能进化选择页按用户规则统一选择“進化しない”：读取器保留阴性选项，为同一页多个“進化しない”生成独立键，并使用独立单选点偏移。
- `AwakeningSelectionPageAdapter.select_no_evolution()` 先回到列表顶部，再逐屏向下滚动，点击每个未选中的“進化しない”，使双进化组页面每组都被选择后才提交。
- 场景技能进化页继续使用原有场景勾选逻辑；只有角色觉醒选择页执行统一不进化策略。
- 指定因子完成后再次点击育成完了时，允许直接进入 `AWAKENING_SELECTION`／`AWAKENING_CONFIRM`／`EVOLUTION_RESULT_ANIMATION` 等后续结算页，不再强制要求再次出现完成方式选择弹窗。

## 离线回放

- `replay_task_page_classification()` 可脱离游戏重跑多轮任务页面分类，使用专用任务素材包和 `TaskPageClassifier`，并按清单统计命中和误判。
- 参考截图含 Windows 标题栏时，回放会按素材包的 `runtime_client_crop` 先裁成运行时客户区；普通运行时截屏不会被二次裁切。
- 命令行：`scripts\offline_replay.py task-pages data\reference-captures\uma-multiround`。桌面端“运行与诊断”页提供“多轮页面回放”入口，报告写入数据目录的 `exports`。
- 当前 55 张归档横屏截图离线回放结果为 55/55 命中、0 未知、0 错误；本轮补齐了事件追加报酬弹窗与缺少 `RANK` OCR 时的结算总览分类规则。

## 最近修复但还需要实机确认的内容

以下修复已有单元／定向测试，但最新代码仍需要真实 Steam 会话确认：

- 当前日志中最后一次多轮实机运行（15:43）早于“最终确认点击后只接受有效育成过渡目标”的最终修复，日志中的 `support_confirmation` 暂停不能视为当前代码仍复现。
- 16:37 的当前配置扫描失败同样来自统一 ID-only 改造前的旧进程；当前源码已使用 `identify_account_by_trainer_id()`，需要重启助手后重新实机确认。

- 账户昵称 OCR 截断后按 ID 继续。
- 返回主页遇到 `NOWLoading` 时等待加载稳定。
- 训练员能力 OFF 时自动打开默认设置并确认 ON。
- 点击育成开始后出现 `Connecting` 和旧最终确认残影。
- 进入育成后的开场动画直接以右下角快进按钮作为锚点。
- “开始执行任务”后不再显示“任务已启动”提示弹窗。
- 接续游戏内育成核心入口。
- 闹钟／结局技能没有可学习技能时继续任务。
- 闹钟达到单场上限、上限为 0，或恢复时停在闹钟确认框时，应取消／继续而不是暂停，并确认局内 Auto 恢复。

## 已执行测试

- 最新 `scripts/verify-fast.ps1 -Suite core`：177 项通过。
- 接续育成实现后运行过 `-Suite service,ui`：114 项通过。
- 最新闹钟／结局策略改动后，预设编辑器和数据服务测试 38 项通过。
- 账号识别旧边界统一修复后：`scripts/verify-fast.ps1 -Suite service,scanner` 153 项通过；`-Suite ui` 66 项通过。
- 多轮离线回放与桌面入口改动后：`-Suite core,diagnostics` 197 项通过；首次跨模块组合运行中诊断页新增按钮导致最小窗口测试失败，改为两行布局后 `-Suite ui` 66 项通过，其余 297 项在同次组合运行中已通过。
- 55 张横屏参考截图真实离线回放：55/55 命中、0 未知、0 错误。
- 闹钟上限继续流程改造后：`-Suite core` 182 项通过；`-Suite service` 94 项通过；使用素材包 `.5` 的 55 张真实离线回放仍为 55/55。
- 真实 2 着失败帧锚点复核：`.5` 旧模板得分 `0.7315`（低于 `0.84`）导致 Auto 等待期间全部漏检；`.6` 收紧到“コンティニュー”按钮本体后得分 `0.9324`（高于 `0.80`）。探测日志现会在未命中时记录 `best_score` 和 `best_matches`。
- 锚点收紧与失配分数诊断后：`-Suite core,diagnostics` 203 项通过；素材包 `.6` 回放 55 张截图仍为 55/55。
- 重赛过渡保护、类型保护和后台失败终态完成后：`-Suite core,service,ui` 313 项通过；补充启动线程异常终态后，`-Suite core,service` 283 项通过。未运行完整 `scripts/verify.ps1`。
- 说明省略原地刷新修复后：`-Suite core` 193 项通过；真实前后截图读取结果分别为 `off / 0 个技能` 与 `on / 1659 技能点 / 4 个可见技能`。
- 说明省略改为颜色优先后：`-Suite core` 196 项通过；归档和本次真实共 4 张 OFF／ON 截图均读取正确。
- 温泉事件接入后：`-Suite core,service` 301 项通过；素材包 `.7` 对旧 55 张归档仍为 55/55，现场温泉截图为 `hot_spring_event / 1.00`。
- 觉醒统一“進化しない”与因子后直接进入觉醒页修复后：`-Suite core` 206 项通过；真实双组截图可识别两个独立阴性行及选中状态。
- 放弃闹钟后的比赛奖励过渡页二次“次へ”修复后：`-Suite core` 218 项通过。
- Auto 入口模板验证：
  - Auto 按钮命中 `training_main_before_auto.png`、`training_main_auto_started.png`；
  - 运行标记只命中 `training_main_auto_started.png`。

## 实机测试注意事项

- 实际游戏测试必须从用户交互桌面启动助手：`start.cmd` 或 `start.ps1`。
- Codex 工具进程运行在隔离桌面，可能看不到真实游戏窗口；不能在隔离桌面中用 `EnumWindows` 或设备扫描结果判断游戏窗口不存在。
- 实机日志：`<源码根目录>\data\logs\events.jsonl`。
- 截图目录：`<源码根目录>\data\screenshots`。
- 第一异常点优先检查：
  - `task.background.failed`
  - `task.orchestrator` 暂停事件
  - `task.observer.loading_timeout`
  - `task.page_source.page_change_timeout`
  - `game_click.failed`

## 建议的新对话执行顺序

1. 先确认用户已重启助手并加载最新代码和 `uma-task-ui-2026.12.31.7`。
2. 进行一次受控的新育成单轮实机测试：
   - `entry_mode=new_training`；
   - `max_rounds=1`；
   - 游戏保持横屏、窗口可见。
3. 验证开局动画快进、Auto 启动和停止点等待。
4. 进行一次接续育成核心版测试：
   - `entry_mode=attach_ongoing_training`；
   - 当前账号已登记；
   - 游戏处于育成主画面或已有安全推进协议页面。
5. 根据实机日志逐个补充没有 Auto 按钮页面的安全适配器。
6. 根据真实工作项调用数据再评估探测间隔、截图写盘和硬件负担。
7. 账号识别旧边界已完成统一 ID-only 改造；下一步如要支持非 9 位 ID，先按 `docs/account-id-only-scan-handoff.md` 补充多路识别一致性和漏位保护设计。

## 相关文档

- 模块总体细节：`docs/multi-round-task-handoff.md`
- 截图归档：`docs/multi-round-capture-intake.md`
- 账号扫描 ID-only 交接：`docs/account-id-only-scan-handoff.md`
- 窗口尺寸：`docs/window-resize-v1-module-handoff.md`、`docs/multi-round-window-resize-handoff.md`
- 任务与预设界面优化：`docs/multi-round-task-ui-optimization-report.md`

## 新对话建议提示词

> 阅读 `docs/multi-round-task-next-conversation-handoff.md`，再按其中链接读取必要细节。继续推进多轮任务后续功能和真实 Steam 会话测试。先核对当前源码和工作树状态，不要沿用历史对话中已被覆盖的结论。涉及代码修改时遵守根目录 `AGENTS.md`，只运行相关 `verify-fast.ps1` 测试集，不自动运行完整验证。
