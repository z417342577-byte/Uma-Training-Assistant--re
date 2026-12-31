# 多轮任务框架现状与交接说明

## 目标与边界

- 本框架只服务于“多轮任务”，不嵌入支援卡扫描、资料库扫描、账户登记等通用功能。
- 采用“业务处理器 + 强类型页面契约 + 底层页面观察器”的混合结构。处理器只调用 `TaskPage` 及其子类型的方法，不直接读取 OCR 文本、模板坐标或 `ScreenControl.role/key/state`。
- 多轮任务不要求绑定账号。启动时只确认一次当前登录账户，结果保存在本次运行上下文，不写回 `task.account_id`。
- 多轮任务启动时以训练员数字 ID 作为账号唯一依据。ID 已存在时，个人资料昵称 OCR 发生截断或字符差异不会阻塞任务；系统记录差异并保留账号库中的原昵称，不用不可靠的 OCR 结果覆盖昵称快照。其他手动绑定与扫描流程仍保留昵称差异确认。
- 结算推进处理器只负责点击关闭、决定、下一步，不解析评价、奖励、二つ名或活动积分。殿堂自动扫描属于服务层的独立开关，不进入结算推进处理器。
- 新对话开始前先阅读根目录 `AGENTS.md`。测试只运行与改动相关的 `scripts/verify-fast.ps1` 测试集，不自动运行完整 `scripts/verify.ps1`。

## 已完成模块

主要源码位于 `src/uma_assistant/workflows/`：

| 模块 | 文件 | 作用 |
|---|---|---|
| 底层快照与结果 | `task_module.py` | `ScreenControl`、`TaskScreenState`、`TaskScreenPort`、`TaskModuleResult`；供未来观察器和回放使用 |
| 强类型页面契约 | `page_contracts.py` | `PageKind` 及所有页面协议，是处理器与观察器之间的主接口 |
| 启动账号确认 | `task_startup.py` | 返回主页、打开资料页、识别并登记账户、返回主页；只执行一次 |
| 训练准备与开始 | `training_start.py`、`training_tp_recovery.py` | 沿用预设路线进入育成；处理种马沿用或栏位呼出、训练员能力、TP 不足恢复、单击开始 |
| 训练员能力自动发动 | `task_trainer_ability.py` | 多轮任务内部标准子处理器：只判断最終確認的自動設定状态；OFF 时打开设置页、按默认勾选和默认时长直接确认，返回后再次验证 ON |
| 技能进化 | `awakening_evolution.py` | 处理觉醒进化选择、确认及连续多页 |
| 指定因子 | `specified_factor.py` | 第一顺位不可选时自动使用第二顺位；不解析适应性等级，只依据页面可选择性 |
| 闹钟重赛 | `alarm_retry.py` | 按闹钟技能预设学习技能并重赛；没有当前可学技能时正常跳过技能页继续重赛；达到单场上限或允许次数为 0 时点击“次へ”继续流程并等待 Auto 恢复，不中断任务 |
| 闹钟技能读取 | `alarm_skill_reader.py` | 识别“説明省略”ON/OFF，动作前检查视口；以说明省略 ON 紧凑列表解析技能名、价格、提示等级和已学／可选状态 |
| 结局技能 | `ending_skill.py` | 按 1～4 级优先度处理学习和升级；同级技能不区分先后 |
| 元因子扫描与选择 | `regained_factor.py` | 对应 `REGAINED_FACTOR_SELECTION`，即“重新获得因子扫描与选择”模块；返回 `factor_meets_target` |
| 结算推进 | `settlement_advance.py` | 点击新种马详情、称号、结果、奖励、活动奖励的关闭／决定／下一步，直到育成完了弹窗 |
| 回合切换与判定 | `round_transition.py`、`rounds.py` | 根据 `RoundOutcome` 决定继续育成、回主页成功、回主页停止或暂停 |
| 总调度器 | `task_orchestrator.py` | 单循环处理启动确认、训练准备、育成等待、页面分派、结算汇总、回合提交与转换；支持按会话恢复 |
| 接续进行中的育成 | `ongoing_training.py` | 新任务入口模式：复用当前运行账号，不返回主页；定位 Auto 按钮、启动默认方案，或通过实现安全推进协议的页面逐步接近 Auto 入口 |
| 停止点锚点与观察底座 | `task_screen_observer.py` | Auto 低频内存锚点探测、可复用捕获帧观察、工作图自动清理、温泉事件预留注册项 |
| 视口防漂移 | `task_viewport.py` | 以实际运行窗口尺寸建立基线；锚点探测、页面观察和动作前检查方向、宽高比与布局；变化时保存截图并暂停 |
| 页面分类器 | `task_page_classifier.py` | 锚点优先、视觉提示和 OCR 结构规则映射 `PageKind`，保留故事／事件短缩、日程确认／完成、Auto 未启动／运行等子状态 |
| 动态内容读取 | `task_dynamic_readers.py`、`alarm_skill_reader.py` | 读取技能紧凑列表、角色觉醒与剧本技能进化选项、指定因子可选状态和元因子候选组；读取器只输出业务模型和受控点击点 |
| 页面适配与工厂 | `task_page_adapters.py` | 通用视口检查、归一化点击、受控拖动和重新观察；页面工厂为静态页与四类动态页创建强类型适配器 |
| 生产页面源 | `task_page_source.py` | 将 `AutoInterventionWatcher`、`TaskScreenObserver`、页面分类器和工厂组合为 `TaskPageSource`；锚点冲突会重新等待 |
| 会话持久化 | `repositories.py`、`database.py` | `TaskSessionRepository` 保存阶段、轮次、run、运行时账号和阶段摘要；仅关键边界写入 |
| 通用状态机 | `state_machine.py` | 既有主管状态机，不与执行控制重复使用 |

当前上述多轮任务相关源码约 5,396 行；测试主要在 `tests/test_task_modules.py`、`tests/test_task_startup.py`、`tests/test_task_orchestrator.py`、`tests/test_task_screen_observer.py`、`tests/test_task_viewport.py`、`tests/test_alarm_skill_reader.py`、`tests/test_task_trainer_ability.py`、`tests/test_task_page_classifier.py`、`tests/test_task_page_adapters.py`、`tests/test_task_page_source.py`。

## 边界清理结果

- 以下通用入口已不再读取活动任务、传入任务点击上下文或写回任务账号：`open_profile_and_read()`、`run_current_configuration_scan()`、`run_inventory_scan()`、`run_automatic_library_scan()`、`run_completed_training_hall_scan()`。
- `run_current_configuration_scan()` 不再从活动任务补充默认剧本，只接受调用方明确传入的 `scenario_id`。
- `workflows/__init__.py` 只保留原有通用工作流导出，多轮任务处理器从具体模块显式导入。
- 业务处理器允许依赖领域模型、规则引擎和页面契约；不得依赖 UI、服务层、OCR 或库存扫描器。
- 相关快速验证：`scripts/verify-fast.ps1 -Suite core,service,ui` 已通过；最后补充暂停恢复分支后，又定向运行了 19 项运行时、启动与界面控制测试并通过。

## 已接入的服务能力

- `start_task()` 执行预检、设置活动任务并创建暂停／停止控制。
- `run_task_startup()` 与 `launch_task_startup()` 保留为单次启动确认接口；桌面端启动按钮已改用 `launch_task_run()`。
- `launch_task_run()` 在单个后台工作线程中组装多轮素材包、OCR、点击执行器、页面源、处理器和提交回调，启动确认成功后直接进入唯一总调度主循环，并在暂停时保留 `session_id` 供恢复。
- `ExecutionControl` 已提供线程安全暂停、继续、停止和检查点。
- `complete_training_run()`、`finalize_training_round()` 已提供单轮提交和回合判定接口。
- `tasks` 表保存任务配置，`runs` 表保存单轮 pending／committed／aborted 状态，`task_sessions` 表保存多轮会话的阶段与恢复所需摘要。
- `RunRepository.create_pending()` 支持传入运行时确认的 `account_id`，不会再因任务未绑定账号而失败，也不修改 `task.account_id`。

## 总调度器落地结果

- `MultiRoundTaskOrchestrator.run()` 是唯一多轮主循环；旧的 `MultiRoundLoop` 已移除。
- 首次运行执行一次启动账号确认；传入 `resume_session_id` 时使用会话中的运行时账号，重新观察当前页面继续分派，不重复启动确认。
- 账号确认返回主页后，主页适配器会等待 `NOWLoading` 等加载遮罩消失再点击育成入口；若首次点击仍返回主页，训练准备处理器会重新观察并重试，而不是把正常加载过渡误判为未知页面。运行状态页按实际阶段区分账号确认、训练准备和主循环暂停。
- `TRAINING_ACTIVE` 阶段改为调用 `TaskPageSource.wait_for_actionable_page()`，不再由调度器按固定间隔调用 `current_page()` 轮询。等待接口必须只返回已离开 Auto 等待页面的可介入页面。
- 每轮开始时调用 `create_pending()`，结算到达育成完了弹窗时汇总 `alarms_used`、`factor_meets_target` 和提交结果构造 `RoundOutcome`。
- 提供 `finalize_round` 时调用服务层回调；否则直接提交 run。完成后由 `RoundTransitionHandler` 与 `decide_next_action()` 决定下一轮或结束。
- 仅在启动、本轮开始、准备完成、进入结算、取得因子目标、提交结果和回合切换等边界保存会话；未知页面暂停并保存原因。
- `CompletionConfirmPage.confirm_completion()` 已补齐；指定因子和觉醒进化处理器支持从子页面恢复。
- 闹钟技能学习入口先读取“説明省略”状态：OFF 时通过页面适配器调用 `TaskScreenObserver.before_action()`，点击并稳定刷新后确认 ON；已经是 ON 时不重复点击，状态未知或切换后仍非 ON 时安全暂停。技能点可识别但没有匹配或可选技能属于正常业务结果：页面适配器离开技能页后继续闹钟重赛，旧预设中的历史 `pause` 策略也不会再中断流程。真正故障仍会暂停，包括技能点无法识别、无法离开技能页或离开后未返回闹钟确认框。
- 单场闹钟次数只限制重赛尝试次数，不再作为任务暂停或停止条件。达到上限或上限为 0 时：若当前在失败结果页，点击“コンティニュー”右侧的“次へ”；若恢复时位于闹钟确认框，先点击“キャンセル”，页面仍停留在失败结果页时再点击“次へ”，若取消后页面已经自动推进则直接继续。点击“次へ”后等待页面离开失败结果页，并回到育成 Auto 停止点等待。回合判定也不再因 `alarms_used` 达到上限而返回主页，只有达到最大轮数才结束批次。
- 结局技能页在技能点可识别但没有可购买／可进阶技能时按全部优先级完成空规划并返回育成完了確認，不中断结算流程；只有技能点状态未知或页面动作失败时暂停。

## 正确的育成完成流程

```text
育成完了確認
→ 结局技能学习
→ 有色因子指定
→ 点击确认，离开育成完了確認
→ 技能进化（AwakeningEvolutionHandler）
→ 元因子扫描与选择（RegainedFactorHandler）
→ 新种马详情、称号、育成结果、活动奖励等页面（SettlementAdvanceHandler）
→ 育成完了弹窗（RoundTransitionHandler）
→ 继续育成或返回主页
```

“重新获得因子扫描与选择”就是元因子选择模块，不需要再新增一个元因子页面类型。

## 正确的开局到 Auto 启动流程

```text
最終確認
→ 如任务要求训练员能力自动发动：读取最終確認的“自動設定”状态；OFF 时打开弹窗并按游戏默认勾选与默认时长直接确认，返回后再次确认“自動設定ON”
→ 点击“育成開始！”
→ 进入育成开场剧情，点击右下角的快进按钮
→ イベント短縮設定：直接决定“すべてのイベントを短縮”与“未読イベントは短縮しない”
→ マイローテ呼び出し確認：直接点击決定
→ レース予約完了提示：点击閉じる
→ 育成主画面（おまかせ按钮可见，Auto 尚未启动）
→ 点击おまかせ，打开已选定的默认 Auto 方案对话框，直接点击開始
→ 画面出现“おまかせ育成を開始しました”并进入おまかせ中状态
→ 进入 Auto 停止点锚点等待
```

这条链路属于总调度器进入 `TRAINING_ACTIVE` 前的人工介入阶段，不属于 Auto 停止点轮询。比赛日程和 Auto 方案都由游戏内既有预设提供，观察器只负责确认页面类型并定位按钮，不解析日程条目、Auto 方案文字或选择状态。训练员能力自动发动设置在每轮进入 `FINAL_CONFIRM` 时都要检查并确保为 ON；业务处理器不读取或修改能力勾选和时长，弹窗直接使用游戏默认状态确认。`TrainingPreparationHandler` 已接通开局剧情快进、事件短缩、比赛日程呼出确认、Auto 主画面和おまかせ方案启动链。

## 尚未完成

1. **页面观察器余下分层**
- 已完成：`TaskPageSource.wait_for_actionable_page()`、`StopPointRegistry`、`AutoInterventionWatcher`、`TaskScreenObserver`、`ViewportGuard`、横屏多轮任务素材包 `uma-task-ui-2026.12.31.6`、`TaskPageClassifier`、`TaskPageFactory`、`ObservedTaskPageSource` 和四类动态读取器。页面适配器已覆盖首页、准备链、开局剧情／事件短缩、比赛日程呼出、最终确认、训练员能力默认确认、TP 恢复、闹钟失败／确认与取消继续、结局／闹钟技能批量学习、觉醒选择／确认、指定因子选择／确认、元因子连续读取与确认、进化结果动画、结算推进和最终弹窗；`hot_spring_event` 保持 `reserved`。
- 待完成：保存继承编成槽位 `recall_slot()` 的坐标与滚动；竖屏素材与配置。两项按当前范围暂缓。
- 素材包生成脚本为 `scripts/build_task_ui_pack.py`；缺失正式模板时 `AutoInterventionWatcher` 会明确拒绝等待，不会用占位模板或假识别继续运行。
- 已归档 `batch-01` 至 `batch-08` 共 55 张横屏实机截图，页面映射、状态和待补清单见 `docs/multi-round-capture-intake.md`。其中“シナリオ選択”复用为 `TRAINING_PREPARATION`／`SCENARIO_SELECT`，“最終確認”复用为 `FINAL_CONFIRM`／`TRAINING_START`；剧本技能进化选择补充到 `AWAKENING_SELECTION.scenario` 子状态，组合进化结果确认继续使用 `AWAKENING_CONFIRM`。
   - 闹钟失败／确认、育成完了確認、结局技能 OFF/ON、指定因子、觉醒选择／确认、元因子连续滚动与确认、新种马详情、称号、结果、活动奖励、最终育成完了弹窗、训练员能力自动设定完整状态、`EVOLUTION_RESULT_ANIMATION`、`SKILL_ACQUIRE_CONFIRM`、`SKILL_ACQUIRE_COMPLETE` 和完整 Auto 启动状态均已提供。首期必须截图已全部补齐。
   - 觉醒技能进化按 0～N 个页面处理：先处理育成马娘自身金色技能，再处理剧本通用金色技能；没有可进化技能时页面直接省略，不视为异常。
   - 元因子候选滚动按连续屏归档，下一屏顶部两行与上一屏底部两行重叠，供后续 OCR 行去重和候选组拼接。
- `COMPLETION_POPUP` 点击“もう一度育成する”会返回 `SCENARIO_SELECT`；回合转换已把它归为 `training_preparation`，下一轮从剧本选择重新执行完整准备和 Auto 启动流程。
- 批量学习技能后的“获得技能”小弹窗由技能页 `acquire()` 动作负责关闭；技能进化后的点击推进动画由 `AwakeningConfirmPage.confirm()` 负责推进，重新观察到 `RESULT_REWARD` 后再返回处理器。

2. **服务后台宿主接入（已完成）**
   - `AppService.build_task_runtime()` 组装横屏任务素材包、Windows OCR、`GameClickExecutor`、`ObservedTaskPageSource`、`TaskStartupWorkflow` 和 `TaskDispatcherHandlers`，并把结束回调接到 `finalize_training_round()`。
   - `AppService.launch_task_run()` 使用单个后台工作线程运行启动确认与 `MultiRoundTaskOrchestrator`。暂停后优先按任务会话 `session_id` 恢复；启动阶段失败时重新执行启动确认。
   - 训练员能力预设、闹钟技能预设、结局技能预设、继承因子预设和 TP 恢复道具均在服务装配层转换为多轮任务处理器配置；多轮业务层不读取仓储或 UI 对象。
   - `replay_task_page_classification()` 与 `AppService.replay_task_page_directory()` 提供多轮任务专用离线回放；桌面端“运行与诊断”页和 `scripts/offline_replay.py task-pages` 共用同一实现。

3. **横屏实机初运行与稳定性验证**
   - 当前已完成日志与单元／定向测试验证；真实 Steam 会话的首轮运行、Auto 停止点、点击坐标、OCR、长时连续多轮稳定性及工作项调用数据仍需在游戏窗口可用时执行。
   - 各模块单元测试随开发同步编写；这一阶段负责跨模块集成与实机校准。

## 页面观察器复核数据

- 多轮页面契约：`page_contracts.py` 310 行，包含 38 个 `PageKind`、28 个页面协议、46 个方法，其中 `TRAINER_ABILITY_SETTINGS`、`TRAINING_OPENING_SKIP`、`RACE_SCHEDULE_RECALL_CONFIRM`、`AUTO_PLAN_DIALOG`、`EVOLUTION_RESULT_ANIMATION`、`SKILL_ACQUIRE_CONFIRM` 和 `SKILL_ACQUIRE_COMPLETE` 已加入，`HOT_SPRING_EVENT` 保持预留。
- 现有可复用观察基础设施：`game_navigation.py` 530 行、`image_analysis.py` 402 行、`windows_ocr.py` 325 行、`click_actions.py` 317 行、`ui_pack.py` 108 行、`uma_pages.py` 110 行。
- 现有通用横屏 UI 素材包有 33 个模板、23 个点击点、10 个区域；多轮任务专用横屏包 `uma-task-ui-2026.12.31.6` 已生成，包含 2 个停止锚点（闹钟失败、育成完了確認）、1 个开局动画页面锚点（右下角快进按钮）、1 个 Auto 入口按钮锚点、1 个 Auto 运行中标记、41 个归一化点位和 6 个读取区域。闹钟失败锚点使用完整的“コンティニュー”按钮本体，避免把上方动态区域带入模板。
- 现有 `uma_pages.py` 可输出 19 类页面，但与 30 个多轮 `PageKind` 仅重合 7 类，仍缺 23 类。
- `inventory_scanner.py` 2,320 行，主要服务于库存扫描、位置识别与 LLM 结构化读取，不适合整体作为多轮观察器基类。`trainer_ability.py` 520 行说明若每个复杂页面都独立实现观察器，总规模会迅速超过 2,000 行。

## 页面观察器标准搭建方案（基础层已实现）

### 边界与分层

页面观察器仍属于多轮任务独立框架，依赖方向固定为：

```text
MultiRoundTaskOrchestrator
→ TaskPageSource
→ 强类型 TaskPage 适配器
→ TaskScreenObserver
→ DeviceBackend / WindowsOcrEngine / UiTemplateMatcher / GameClickExecutor
```

- 业务处理器只接收强类型 `TaskPage`，不读取截图、OCR 文本、模板坐标或原始控件状态。
- 观察器只依赖设备、截图、OCR、模板、UI 素材包、执行控制和事件日志等底层能力。
- 不复用 `GamePageNavigator` 的通用导航目标，不引入 `InventoryScanner`、支援卡扫描或资料库扫描的页面逻辑。
- 页面类型、锚点模板、点位、区域和事件统一使用多轮任务命名空间。

### Auto 等待阶段：只检查停止点锚点

Auto 期间不持续运行页面观察器。进入 `TRAINING_ACTIVE` 后，由页面源调用阻塞式等待接口，例如：

```text
wait_for_actionable_page(active_page_kinds) -> TaskPage
```

等待接口内部使用 `AutoInterventionWatcher`，只检查少量会让 Auto 停止、需要多轮任务接管的页面锚点。停止点范围为：

| 停止点 | 目标页面 | 处理方式 |
|---|---|---|
| Auto 遇到闹钟失败提示 | `ALARM_FAILURE` | 锚点命中后进入闹钟重赛流程 |
| Auto 到达育成完了確認 | `COMPLETION_CONFIRM` | 锚点命中后进入结局技能、指定因子和结算流程 |
| 育成内 Auto 进入温泉事件后停止 | `HOT_SPRING_EVENT` | **预留接口**；锚点与动作待实机素材标定，命中后交给可选处理器，未配置处理器时安全暂停并保留截图 |

温泉事件是低概率事件，短期内不要求构造稳定锚点或完整处理器，但调度器和页面契约已保留接入位置。后续获得少量实机截图后，只需新增温泉事件锚点和可选处理器，不需要修改总调度循环。

其余技能学习、觉醒进化、指定因子、元因子和结算子页面不参与 Auto 期间的轮询，只在主停止点命中后按需观察。

每次探测只执行以下工作项：

1. 调用 `DeviceBackend.capture_game_viewport()` 获取当前帧。
2. 直接在内存中按停止点锚点的归一化区域裁剪，不保存 PNG。
3. 只对已启用停止点锚点执行局部模板匹配，首期约为闹钟失败和育成完了確認的 2～4 个锚点，不运行全页模板扫描。
4. 未命中时不调用 OCR、不构造 `PageKind`、不写截图、不写数据库。
5. 锚点命中后复用本次捕获帧交给 `TaskScreenObserver`；观察器再执行一次页面确认、构造强类型页面。需要 OCR 时只生成一张工作图，正常轮询不保留为独立文件，诊断模式再额外留存。
6. 若锚点误命中但完整页面确认失败，记录一次锚点冲突并回到低频等待；连续冲突达到阈值后暂停并保留截图。

`HOT_SPRING_EVENT` 目前处于 `reserved` 状态：没有锚点素材时直接跳过匹配，不增加探测工作项；一旦识别到该页面且未注册处理器，调度器暂停在 `TRAINING_ACTIVE` 并写入明确原因，等待后续处理器补齐。

探测间隔、局部区域尺寸和稳定判定参数都是实机标定参数，不在方案阶段固定为不可调整常量。

### 人工介入阶段：按动作边界观察

进入技能学习、觉醒进化、指定因子、元因子选择、结算推进等人工页面后，不再使用 Auto 停止点探测，而是由页面适配器在每次动作和页面边界按需观察：

- 技能选择按批次学习，每批只观察一次技能页，不按技能数量逐项截图。
- 结局技能和闹钟技能继续保留现有批量学习逻辑。
- 元因子候选组是主要的连续读取场景，只在进入该页面及滚动读取时观察。
- 点击动作由 `GameClickExecutor` 执行；是否保留点击前／后审计截图列为实机测量项。

### 观察器内部组件

| 组件 | 职责 | 运行时机 |
|---|---|---|
| `AutoInterventionWatcher` | 低频内存捕获、停止点 ROI 裁剪、少量已启用锚点匹配；跳过 `reserved` 温泉锚点 | 仅 `TRAINING_ACTIVE` 等待阶段 |
| `TaskScreenObserver` | 一次捕获生成 OCR 行、模板结果、截图引用和归一化坐标 | 锚点命中或人工页面动作边界 |
| `TaskPageClassifier` | 将观察结果映射为 `PageKind`，给出命中证据和未知原因 | 需要确认页面的观察点 |
| `TaskPageFactory` | 根据 `PageKind` 创建对应强类型页面适配器 | 页面确认完成后 |
| 页面适配器 | 实现 `page_contracts.py` 中的按钮、选择、滚动和提交动作 | 处理人工页面时 |
| 专用读取器 | 技能选择、觉醒进化、指定因子、元因子四类动态内容读取 | 仅对应页面需要结构化内容时 |

普通按钮页只共享一个薄型页面基类，不逐页复制观察和点击代码。动态读取器只解析业务确实需要的数据，不把整个页面转成通用控件树。

### 调度器接口调整

现有 `TaskPageSource.current_page()` 保留给训练准备、人工页面和动作后的单次观察使用。阻塞式等待能力已经加入契约并由调度器调用，避免在 `TRAINING_ACTIVE` 中反复轮询 `current_page()`：

```text
current_page() -> TaskPage
wait_for_actionable_page(active_page_kinds) -> TaskPage
```

`wait_for_actionable_page()` 负责 Auto 停止点探测，只有命中并确认真实页面后才返回。总调度器、回合判定和业务处理器接口不因观察器内部实现而改变。

### 接续游戏内育成核心版

- `MultiRoundTask.entry_mode` 支持 `new_training` 与 `attach_ongoing_training`；接续模式在账号上下文准备后进入 `ATTACHING_TRAINING`，不执行新育成的剧本、角色和支援卡准备链。
- 接续启动使用 `TaskAttachContextStartup` 复用助手当前已登记账号，不返回主页或打开个人资料页。单轮接续预检不要求重新填写角色、剧本和支援卡；当 `max_rounds > 1` 时仍要求完整新开局配置。
- `OngoingTrainingAttachHandler` 只调用强类型页面能力：Auto 已运行则直接进入 `TRAINING_ACTIVE`；检测到 Auto／おまかせ按钮时打开现有 Auto 方案并点击默认開始，重新确认运行后才能进入等待阶段。
- `AutoEntryAdvancePage.advance_toward_auto_entry()` 是无 Auto 页面的一步安全推进协议。首期接入开局快进／事件短缩和比赛日程呼出页面；其他页面没有该协议时明确暂停，不根据 OCR 文本猜按钮。
- 任务素材包增加 Auto 入口按钮和“呼び止める”运行标记。`TrainingMainPageAdapter` 优先使用视觉标记判断按钮可见及 Auto 运行状态，OCR 仅作兼容回退。
- 接续模式在 UI 的“开始方式”中选择；运行状态页显示“正在接续育成”。后续增加无 Auto 页面时，只需补充页面适配器和素材，不修改总调度器、服务后台线程或接续主流程。

### 全局 Loading 过渡处理

- `TaskScreenObserver.observe_stable()` 统一识别 `NOWLoading`、`Loading`、`読み込み中`、`ローディング` 等过渡文字；命中后不执行点击，重新捕获并等待页面稳定。
- `ObservedTaskPageSource.current_page()`、`wait_for_actionable_page()` 以及所有页面适配器的动作后观察都调用稳定观察入口。因此剧本选择、最终确认、技能学习、觉醒进化、结算和回合切换后的 loading 都由同一机制处理。
- 部分过渡可能先显示无文字的黑屏或纯动画；页面源在分类结果为未知时继续低频重试，直到出现可识别页面或达到超时上限。
- 点击页面动作后，页面源按“动作前页面类型 + 子状态”等待新页面或新子状态；旧页面残影、`Connecting` 和纯动画帧不会被当成最终结果。开局动画直接以右下角快进按钮模板锚定 `TRAINING_OPENING_SKIP.story`，无需等动画自然结束。
- 账号启动阶段使用的 `GamePageNavigator` 也使用相同 loading 判定，避免主页、个人资料页和准备链在 `NOWLoading` 遮罩期间被提前点击。
- Loading 等待上限复用助手设置中的最大等待时间，默认 60 秒；超时后记录 `task.observer.loading_timeout` 或 `navigation.loading_timeout` 并安全暂停，不会盲点。等待期间仍会检查执行控制，可响应用户暂停或停止。

### 视口基线约束

- `ViewportGuard` 默认读取任务启动时的 `DeviceBackend.get_viewport_geometry()` 作为基线，不要求用户还原到 1280×720、1920×1080 等固定尺寸。
- 每次锚点探测、页面观察以及页面适配器执行点击／拖动／滚动前都必须重新读取几何信息。`TaskScreenObserver.before_action()` 是页面动作前的统一检查入口。
- 保持横屏方向，且当前宽高比与基线相差不超过可配置容差（默认 5%）时，继续使用归一化坐标和模板缩放。
- 方向变化、宽高比超出容差、视口尺寸无效或显式布局标识变化时，禁止继续匹配和点击；系统保存一帧 `task-viewport-mismatch-*.png`，将基线几何、当前几何、原因码和截图路径写入事件日志及会话暂停载荷。
- 运行中窗口尺寸发生轻微变化仍按同一配置运行；若窗口布局明显变化，应将其视为新的视口配置并重新标定。
- `HOT_SPRING_EVENT` 继续保持 `reserved`，首期不要求提供温泉素材。

### 素材与实施顺序

1. 首期横屏停止点锚点已生成：闹钟失败提示、育成完了確認各 1 个稳定锚点；`hot_spring_event` 保持 `reserved`，获取实机样本后再启用。
2. 通用观察底座、规则化页面分类器、页面工厂和 `ObservedTaskPageSource` 已建立；53 张实机截图 OCR 分类全部通过。
3. 静态确认与导航页适配器、四类动态读取器和对应适配器均已建立；技能批量学习包含确认弹窗与获得完成弹窗。继承编成槽位调用按当前范围暂缓。
4. 待游戏窗口可捕获后，以真实 Steam 长时会话验证 Auto 停止、技能批量学习弹窗、觉醒进化动画和元因子连续滚动拼接。
5. 竖屏保留相同接口，等横屏初运行与稳定性测试通过后单独标定；首期不维护两套并行规则。

### 实机测量与负载分析

当前不对硬件占用给出静态百分比或截图容量推算。观察器和调度器接入后，通过真实 Steam 会话采集工作项调用数据，再据实分析：

- 每轮停止点探测次数、平均间隔和最大连续未命中次数。
- 每次局部锚点匹配耗时、内存捕获耗时、命中率和误命中率。
- 预留温泉锚点的启用状态、跳过次数；若实机触发，记录首次命中、处理器未配置暂停和后续素材补充结果。
- 停止点命中后的一次确认耗时、OCR 次数与耗时、PNG 保存次数与字节数。
- 技能批量学习、元因子滚动、结算推进各自触发的工作项次数。
- 点击执行器产生的点击次数及审计截图数量、字节数和耗时。
- 单轮与多轮运行的总截图数、总写盘量、峰值内存和端到端页面响应延迟。

观察器事件日志应至少记录：`task.observer.anchor_probe`、`task.observer.observation`、`task.observer.visual_failed` 和现有 `game_click.*`，并带 `capture_reused`、`working_image_bytes`、`duration_ms`、锚点命中结果及可用／预留锚点数量。先拿到工作项调用数据，再讨论 CPU、磁盘和探测间隔是否需要继续优化。

## 下一步建议

当前代码、横屏素材、动态读取器和后台宿主已接通。下一步先让真实 Steam 游戏窗口处于可捕获状态，完成首轮启动到 Auto、停止点介入、技能批量学习、觉醒进化、元因子选择、结算和回合切换的连续验证；同步汇总工作项调用数据，再决定探测间隔、素材范围和硬件优化。横屏稳定后再补充竖屏与继承编成槽位调用。
