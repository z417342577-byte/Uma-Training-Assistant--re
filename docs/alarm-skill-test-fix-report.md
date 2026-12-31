# 闹钟与结局技能页测试修复报告（技能点 OCR、完整扫描、技能学习、防误触排序、温泉模板与结局批次优化）

## 文档用途

本文记录 2026-12-31 真实 Steam 会话测试中发现的闹钟技能页、结局技能页和温泉事件问题、根因、修复内容与验证结果，供新的对话审查当前未提交更新、执行完整验证并提交推送。

本对话没有执行 `git commit` 或 `git push`，也没有运行完整 `scripts/verify.ps1`。开始推送前先阅读：

1. `AGENTS.md`；
2. `docs/source-repository-push-handoff.md`；
3. `docs/source-repository-push-incremental-update.md`；
4. 本文。

当前分支为 `main`，跟踪 `origin/main`；前序闹钟技能页、防误触排序与奖励过渡页修复已经包含在提交 `34867b2 fix: repair alarm skill flow and reward transition` 中并已同步到 `origin/main`。

## 当前未提交更新清单

截至本报告更新时，`git status --short` 共 12 个已跟踪文件修改，没有新增未跟踪源码文件。按功能分为三组：

**温泉事件误命中修复**

- `scripts/build_task_ui_pack.py`：温泉事件停止点模板从整条粉色标题栏缩小为“温泉旅行”文字区域；`Task.Page.AutoEntryButton` 模板向内裁掉季节背景边缘；
- `src/uma_assistant/workflows/task_page_classifier.py`：新增 `is_hot_spring_event_text()` / `hot_spring_ocr_confirmed()`，要求 OCR 同时包含“温泉旅行”和 `SKIP`；
- `src/uma_assistant/workflows/task_page_source.py`：温泉锚点命中后必须通过 OCR 联合确认，否则记录 `task.page_source.anchor_rejected` 并继续 Auto 等待；
- `tests/test_task_page_classifier.py`、`tests/test_task_page_source.py`：联合确认与误命中忽略回归测试。

**结局技能目标跳过与批次优化**

- `src/uma_assistant/workflows/alarm_skill_reader.py`：新增 `SkillAcquireReport`；
- `src/uma_assistant/workflows/task_page_adapters.py`：新增 `acquire_with_report()`，缺失／灰色／未确认目标记入 `skipped` 不再暂停，支持从已扫描底部反向选择；
- `src/uma_assistant/workflows/ending_skill.py`：`_plan_all_stages()` 一次规划全部等级，购买合并为一批、升级合并为一批，结果记录 `skipped_skill_ids` 与 `skipped_reasons`；
- `src/uma_assistant/workflows/alarm_retry.py`：按实际选中目标记账，跳过目标不计入 `learned_skill_ids`；扫描后使用 `start_from_current=True` 直接从底部向上选择，不再回顶重扫；
- `tests/test_task_dynamic_adapters.py`、`tests/test_task_modules.py`：批次合并、底部反向选择、缺失／灰色目标跳过回归测试。

**报告文档**

- `docs/alarm-skill-test-fix-report.md`：本文，包含上述全部未提交更新的测试依据、验证结果、边界说明与推送步骤。

本地忽略素材包 `data/shared/assets-pack/uma-task-ui-2026.12.31.7` 已按新构建脚本重建，不进入源码提交。推送对话请以 `git status` 实际结果为准，复核工作树后执行完整验证并提交推送。

## 实机测试现象

### 1. 说明省略开启后技能点数字 OCR 丢失

20:28 的真实会话中，技能点清晰显示为 `1557`，整图 Windows OCR 只读出 `現在のスキルPt`，`AlarmSkillCompactReader` 返回 `skill_points=None`，任务在 `task.alarm_retry 技能页未提供技能点` 暂停。

20:39 与 20:42 的后续运行中又出现三位数场景：

- 20:39 的截图为 `551pt`，整图 OCR 仍然只读出标签；
- 20:42 用户手动学习技能后剩余 `126pt`，再次打开闹钟技能页时局部 OCR 返回空结果，任务再次因“技能页未提供技能点”暂停；
- 中间学习前曾出现 `347pt`，整图 OCR 有时能读出、有时不能读出。

### 2. 技能列表扫描未到达最底部

20:40:55 进入说明省略已为 ON 的技能页后，20:40:55～20:41:40 之间连续出现约 30 次页面观察，正好对应“回到顶部 10 页 + 向下扫描 10 页 + 学习前再次回到顶部 10 页”的循环上限。扫描循环使用原始 OCR 技能名比较，OCR 名称抖动时无法判断“已到顶/已到底”，且最大页数只有 10；长列表因此可能在到达底部前被截断。

### 3. 点击了技能名区域而不是绿色“+”学习按钮，且点击坐标落在滚动残影上

20:41:40 和 20:41:43 两次选择技能都在列表仍有滚动惯性时使用了旧观察坐标：

- 日志中第一次点击 `ウマ好み` 的归一化纵坐标为 `0.6657`，而点击前截图实际该行名称中心约为 `0.6083`，偏移约 61px；
- 第二次点击 `尻尾上かり` 的纵坐标为 `0.4388`，而点击前截图实际该行约为 `0.4021`，偏移约 39px。

两次点击均未选中技能，随后点击下方“決定”时按钮仍为灰色；点击后截图出现“獲得スキルを選択してください”提示，任务等待页面变化约 25 秒。

用户随后提供的现场截图进一步确认：学习技能的正确操作是点击每一行右侧的绿色“+”小按钮，而不是点击技能名称框；以 `126pt` 为例，需要 `140pt` 的技能其“+”按钮为暗灰色、不可点击，持有技能点范围内的 `54/81/72pt` 技能“+”按钮为亮绿色、可点击。

### 4. 学习完成后页面停留在技能选择页，返回闹钟确认框缺少一步

20:42:09～20:42:11 完成“スキル獲得確認”和“獲得完了”弹窗关闭后，游戏停留在技能选择页而不是自动返回闹钟确认框。原 `AlarmRetryHandler` 直接要求 `acquire()` 返回 `ALARM_DIALOG`，因此以“技能学习完成后未返回闹钟确认框”暂停。

### 5. 最新一轮实机验证与底部排序按钮误触（21:02～21:07）

用户重启助手加载前一轮修复后，21:02～21:07 的接续育成真实会话验证了主要链路：

- `1773pt` 由整图 OCR 缺失后以 `3.0x` 局部放大读出；技能选择阶段技能点依次变为 `1773 → 1671 → 1606 → 1489`；
- `直線巧者`、`尻尾上がり`、`品行方正` 的学习按钮点击成功，日志分别以 `skill_points_decreased`、`select_button_disabled` 等证据记录 `task.skill_selection.select_verified`；
- “スキル獲得確認”→“獲得完了”弹窗正常关闭，随后点击“戻る”回到闹钟确认框，再重赛成功并返回 `training_main`。

该轮同时暴露了一个新的误触问题：选择底部被工具栏部分遮挡的 `真っ向勝員` 时，计算出的“+”按钮点击点为 `(0.4155, 0.755847)`，实际落在列表底部工具栏的“昇順”按钮区域，游戏排序文字随后由“昇順”变为“降順”，列表顺序跳跃，增加了后续扫描操作量。

更严重的是，旧选中证据包含“目标行消失且决定按钮已亮”这一分支，误触排序后列表重排导致目标行离开当前视野，旧逻辑错误地把它记为已选中；最终“スキル獲得確認”弹窗实际只有 `直線巧者`、`尻尾上がり`、`品行方正` 三个技能，`真っ向勝員` 并未学习。

对应最新现场截图（本地忽略文件，不提交）：

- 误触前：`data/screenshots/click-task.skill_selection.select-a12a86cc-before.png`（排序按钮为“昇順”）；
- 误触后：`data/screenshots/click-task.skill_selection.select-45241680-after.png`（排序按钮变为“降順”，列表顺序改变）；
- 确认弹窗：`data/screenshots/click-task.skill_acquire.confirm-0da850fc-before.png`（实际仅 3 个技能）。

### 6. 温泉事件模板误命中普通育成事件（21:10）

21:10:17 Auto 等待阶段，普通育成事件“武者震い”画面命中了 `Task.Stop.HotSpringEvent` 模板（得分 `0.8465`，旧阈值 `0.84`），同时视觉分类为 `training_main`（`0.9967`）。处理器误以为进入温泉事件，点击 `task.hot_spring.skip` 后普通事件推进到下一幕 Loading，刷新分类变为 `training_main`，最终在 `第一次点击 SKIP 后页面意外变为 training_main` 暂停。

对应现场截图（本地忽略）：

- 误触前普通事件：`data/screenshots/click-task.hot_spring.skip_first-f29888bd-before.png`；
- 误触后事件画面：`data/screenshots/click-task.hot_spring.skip_first-aaffdab6-after.png`；
- 真正温泉参考图：`data/reference-captures/uma-hot-spring/hot_spring_event_client.png`。

对应现场截图（均被 `.gitignore` 忽略，只存在于当前工作区，不应提交）：

- 1557pt：`data/screenshots/click-task.skill_selection.enable_description_omission-02ec6655-after.png`、`...-75f69ea1-before.png`；
- 551pt：`data/screenshots/click-task.skill_selection.enable_description_omission-91560f26-after.png`；
- 347pt 未选中状态：`data/screenshots/click-task.skill_selection.select-5b3d8664-before.png`、`...-ad78cb17-after.png`、`...-decide-1c24a900-before.png`、`...-decide-4a4d1dfb-after.png`；
- 126pt 不透明画面：`data/screenshots/click-task.skill_acquire.close-fd92f081-after.png`；
- 126pt 淡入过渡画面：`data/screenshots/click-task.alarm_dialog.open_skill-26ef1641-after.png`；
- 126pt 可点击/不可点击“+”按钮参考图：用户提供的剪贴板截图（`1890×1094`，未放入仓库）。

### 7. 结局技能学习的批次与可选目标问题（21:18～21:30）

两次结局技能运行日志：

- 第一次：21:19:50 扫描 32 页／104 个技能到底部；21:21:27～21:23:43 连续确认选中 34 个技能；21:24:16 因 `技能列表向下滚动达到 40 页上限，仍未找到指定技能：skill_201661, skill_204052` 暂停；
- 恢复后第二次：21:28:06 扫描 32 页／107 个技能；21:30:08～21:30:10 选中 `下り版巧者`、`遊びはおしまいっ′` 后，遇到 `真っ向勝負(0pt)` 的灰色“+”按钮，旧逻辑以 `目标技能的 + 按钮不可点击（可能技能点不足）` 暂停。

原逻辑的问题：`EndingSkillHandler` 按 `level 1→4`、每级 `purchase→upgrade` 分别调用 `plan_ending_stage()` 和 `skill_page.acquire()`；每个批次都会重新 `_scroll_to_top()` 并完整扫过列表。虽然单次 `acquire()` 内会点击当前安全区的全部可见目标，但跨批次仍造成多次回顶／往返拖动。同时 `acquire()` 把每个计划目标都当作必须找到，白色因子继承和事件提供的技能一旦不在页面中就持续搜索 40 页并暂停。

### 8. 重启后接续育成未识别 Auto 按钮（22:13）

- 22:13:19 与 22:13:49 两次接续育成启动后，观察器连续多次返回 `ocr_page_hint=unknown`、`visual_page=""`、`visual_score=0.0`，停留在 `task.page_source.transition_wait`；用户手动点击游戏内 Auto 按钮打开 `auto_plan_dialog` 后，22:13:56 才识别并自动点击“開始”。
- 现场截图对比：`click-task.training_main.open_auto_plan-c6066e9d-before.png`（22:07 新育成主画面）与 `click-task.auto_plan.start-b97a3bef-after.png`（22:13 接续育成主画面，秋季背景且右侧为“予約レース一覧”）。旧 `Task.Page.AutoEntryButton` 模板为整块 `90×52`，包含按钮外侧背景；22:13 画面匹配分数仅 `0.7554`（阈值 `0.88`），同时该帧 OCR 只读出不完整“おま”，导致整页判定 unknown。
- 修复：将 `AutoEntryButton` 模板从 `training_main_before_auto.png` 的 `(842,282,90,52)` 向内裁剪为 `(850,288,74,38)`，排除圆角外的季节背景；重建本地素材包后用真实 `UiTemplateMatcher` 验证，22:07 画面 `1.0000`、22:13 画面 `1.0000`，`best_page=training_main`，温泉参考画面该模板仅 `0.0601`。
- 后续 22:40:09、22:40:28 两次接续育成仍出现 `visual_score=0.0 / unknown`；核对进程启动时间 `22:13:08` 早于素材包重建时间 `22:18:12`，且 `AppService.task_ui_pack()` 将素材包缓存在 `_task_ui_pack_cache` 中，停止/重开任务不会重新读取已更新的本地 `.7` 素材包。验证新模板必须完全退出并重启助手进程，而不是只重新启动育成任务。

### 9. 游戏更新弹窗（22:32）

- 22:32:30 用户手动停止育成任务；当时游戏弹出更新提示窗口。更新弹窗出现期间 Auto 锚点探测持续未命中，任务没有执行任何点击，也没有自动产生暂停事件。
- 已验证的行为约束：更新弹窗上的按钮不能点击；点击后游戏会回到登录加载界面，当前育成会话上下文会丢失，继续自动操作没有意义。
- 处理约定：更新弹窗属于**中断当前任务**的停止事件，出现后应立即安全中断任务并保留日志，不点击弹窗按钮，等待用户完成更新后重新接管或重新开始任务。
- 当前实现状态：尚未为该更新弹窗建立模板／OCR 检测器或 `game_update_popup` 页面类型（当前本地没有该弹窗的客户区截图样本）；自动等待阶段只能由用户手动停止。后续实机再次出现时需先保存客户区截图或只读 OCR 结果，再标定弹窗模板／关键词并在页面观察与调度器中接入安全中断处理。

## 根因与修复

### 技能点局部 OCR 回退

文件：`src/uma_assistant/workflows/alarm_skill_reader.py`

- 整图 OCR 会把绿色标签“現在のスキルPt”和右侧橙色数字合并在同一行，数字命中不稳定；只裁剪整条技能点栏仍只读出标签。
- 旧局部回退使用动态缩放，在 1062 高度截图上刚好落在 `2.8125x`，实测该倍率对 `126/551/347` 均返回空结果，属于 OCR 识别盲区。
- 修复为单独裁剪标签右侧的数字区域 `skill_points_digits_box=(0.335, 0.30, 0.115, 0.06)`，依次尝试 `3.0x`、`4.0x` 放大；两者均无结果时，再按橙色数字色差生成黑字白底掩码，以 `3.0x`、`4.0x` 再做 OCR。橙色掩码也能处理页面淡入导致的整帧泛白画面。
- 局部 OCR 结果仍为空时返回 `None`，不会把缺失技能点误判为 0；同一观察对象只尝试一次，临时 PNG 在 `finally` 中清理。
- 事件日志 `task.skill_reader.points_ocr_fallback` 现在记录每次尝试的缩放倍数、识别文本、成功值、是否使用掩码及失败原因；异常回退记录 `task.skill_reader.points_ocr_fallback_failed`。

### 完整滚动扫描到底部

文件：`src/uma_assistant/workflows/task_page_adapters.py`（`SkillSelectionPageAdapter`）

- 将默认最大滚动页数从 10 提升到 40。
- 列表视图比较改为规范化技能名（`match_key`）加名称中心纵坐标，并允许少量 OCR 名称抖动；单次拖动后通过 `_wait_for_stable_view()` 连续观察，确认画面稳定后才使用行坐标。
- `_scroll_to_top()` 与 `_scan_all_offers()` 通过“拖动前后画面是否一致”判断到顶/到底；扫描未确认到达底部而达到页数上限时直接抛出 `PageActionError`，不再带着不完整列表继续计划。
- 扫描合并改为优先保留更完整的识别结果（`available`、有价格、有提示等级、`owned`），避免先出现一帧漏读价格导致后续正确价格被忽略。
- 扫描完成记录 `task.skill_selection.scan_completed`，包含页数、合并后技能数与 `reached_bottom=True`。

### 点击绿色“+”按钮并校验决定按钮状态

文件：`src/uma_assistant/workflows/alarm_skill_reader.py`、`src/uma_assistant/workflows/task_page_adapters.py`

- `SkillOfferRow` 新增 `select_point` 与 `select_enabled`。
- “+”按钮位置由行名称中心推导：`x=0.4155`，`y=名称中心+0.0195`；该坐标与现场截图中的亮绿色“+”按钮中心一致（误差 1～2px）。
- 通过亮绿色 HSV 像素比例判断“+”按钮是否可点击：现场截图中可点击按钮比例约 `0.53～0.65`，不可点击/灰色按钮为 `0.0`，阈值设为 `0.25`。
- 通过“決定”按钮区域亮绿色比例判断是否可提交：当前灰色决定按钮约 `0.067`，亮绿色可用按钮（对照“スキル獲得”确认按钮）约 `0.63`，阈值设为 `0.22`。
- 学习前先等待滚动稳定；每次只点击一个可见目标的绿色“+”，点击后重新观察并刷新技能点、行状态和决定按钮状态，再选择下一个目标。
- 选中校验证据包括：出现选中标记、目标行“+”由亮变暗、技能点减少、决定按钮由灰变亮（首次选择）。首次校验失败会使用最新稳定坐标重试一次；仍失败则暂停。
- 可见目标的“+”为灰色时抛出“目标技能的 + 按钮不可点击（可能技能点不足）”，不会点击灰按钮；所有选择完成后若决定按钮仍为灰色，抛出“技能已选但决定按钮仍为灰色，未点击决定”，不会空点决定。
- 新增事件：`task.skill_selection.select_verified`、`task.skill_selection.select_button_disabled`、`task.skill_selection.decide_disabled`。

### 学习完成后返回闹钟确认框

文件：`src/uma_assistant/workflows/alarm_retry.py`

- 批量学习并关闭“獲得完了”弹窗后，如果返回页仍是 `SKILL_SELECTION`，由 `AlarmRetryHandler` 点击“戻る”（复用技能选择页的 `leave_without_learning()` 返回加载适配器），步骤记录 `leave_skill_page_after_learning`，确认回到 `ALARM_DIALOG` 后再执行重赛。
- 结局技能流程仍沿用 `EndingSkillHandler`：每个阶段结束后继续停留在技能页，最后再返回完成确认页，行为不变。

### 防止列表底部工具栏误触排序按钮

文件：`src/uma_assistant/workflows/alarm_skill_reader.py`、`src/uma_assistant/workflows/task_page_adapters.py`

- 现场像素检查确认：列表底部“デフォルト / 昇順（降順）”工具栏覆盖在最下方技能行之上；被遮挡行的“+”按钮仍可能露出部分亮绿色，导致颜色检测误判为可点击，而点击其计算中心会落到排序按钮。
- `AlarmSkillListLayout` 新增安全点击纵向区间 `select_min_y=0.395`、`select_max_y=0.742`。`_offer_rows()` 只暴露“+”按钮中心位于该区间内的行；顶部或底部被裁切/遮挡的行不参与可见目标点击，`acquire()` 会继续向下滚动，待目标行进入安全区间后再点击。
- 移除不安全的 `row_replaced_and_decide_enabled` 选中证据：目标行在点击后消失且决定按钮原本已亮，不再视为选中成功；只有选中标记、按钮由亮变暗、技能点减少或决定按钮从灰变亮（首次选择）等行级/状态变化才算确认。
- 实测截图复核：`select-08242f7d-before.png` 中仅暴露 `先行コーナー/先行のコツ/ウマ好み`，部分被遮挡的 `尻尾上がり` 被排除；`select-a12a86cc-before.png` 中仅暴露 `尻尾上がり/お先に失礼っ!/遊びはおしまいっ!`，遮挡的 `真っ向勝員` 被排除；`select-28d07c46-before.png` 中安全区内最低的 `探求心`（`select_y=0.7384`）仍正常暴露。

### 温泉事件标题文字模板与 OCR 联合判定

文件：`scripts/build_task_ui_pack.py`、`src/uma_assistant/workflows/task_page_classifier.py`、`src/uma_assistant/workflows/task_page_source.py`（并重建本地忽略素材包 `data/shared/assets-pack/uma-task-ui-2026.12.31.7`）

- 旧实现的实际链路：`AutoInterventionWatcher.probe_once()` 只做模板匹配；命中后 `TaskPageClassifier.classify()` 直接优先返回 anchor；`温泉旅行 + SKIP OFF/ON` 的 OCR 规则只存在于无 anchor 时的 OCR 分类分支。因此 Auto 停止点路径实际上只依赖左上标题栏模板。旧文档中顶部“終了／挑戦終了”和右侧事件框“温泉旅行”本来就仅作为人工核对信息，没有参与自动判定。
- 旧模板裁剪整条 `384×44` 粉色标题栏；普通育成事件与温泉事件共用同款粉色标题栏，标题文字只占一小部分，导致“武者震い”画面相似度被拉到 `0.8482`，高于 `0.84` 阈值。
- 将 `Task.Stop.HotSpringEvent` 裁剪区域改为仅包含白色“温泉旅行”文字的 `(240, 204, 84, 25)`，阈值保持 `0.84`。重建素材包后实测模板匹配：真正温泉参考图 `1.0000`（命中）；普通事件“武者震い” `0.6670`（不命中）；旧 55 张多轮参考截图最高约 `0.4005`（不命中）。
- 新增 `is_hot_spring_event_text()` / `hot_spring_ocr_confirmed()`：要求同一帧 OCR 同时出现“温泉旅行”和 `SKIP`（`SKIP OFF` / `SKIP ON` / OCR 连写均可）才确认温泉事件。`温泉旅行` 可来自左上标题或右侧事件栏，`SKIP` 对应底部 SKIP 控件；顶部“終了／挑戦終了”仍不作为硬性条件，避免非终盘温泉事件漏判。
- `ObservedTaskPageSource.wait_for_actionable_page()` 在 `hot_spring_event` 锚点命中后调用该联合确认；若 OCR 缺少上述特征，记录 `task.page_source.anchor_rejected` 并继续 Auto 等待，不把普通事件当作温泉事件点击，也不累计为锚点冲突。
- 本地素材包被 `.gitignore` 忽略，推送只包含构建脚本与源码修改；其他工作区需按同一构建脚本重建素材包后才会得到新的文字模板。

### 结局技能可选目标缺失/不可用时安全跳过

文件：`src/uma_assistant/workflows/alarm_skill_reader.py`、`src/uma_assistant/workflows/task_page_adapters.py`、`src/uma_assistant/workflows/ending_skill.py`、`src/uma_assistant/workflows/alarm_retry.py`

- 新增 `SkillAcquireReport` 与 `SkillSelectionPageAdapter.acquire_with_report()`：返回 `selected_ids`、`skipped`、`reached_edge`、`search_direction`；原 `acquire()` 作为兼容包装保留。
- 可见目标“+”为灰色、点击后无法确认选中、完整搜索后仍找不到目标，均记入 `skipped` 并继续处理其他目标，不再直接抛 `PageActionError`。
- 若本批选中了其他技能且“決定”变绿，继续正常提交；若本批没有选中任何技能且“決定”仍灰，则记录 `task.skill_selection.nothing_selected` 并安全返回，不点击灰色决定。
- 跳过汇总记录 `task.skill_selection.targets_skipped`；`EndingSkillHandler` 最终结果新增 `skipped_skill_ids` 与 `skipped_reasons`，并在 `task.ending_skill` 事件中记录跳过原因。
- `AlarmRetryHandler` 同样优先使用报告中的实际 `selected_ids`，跳过目标不再计入 `learned_skill_ids`。

### 结局技能一次规划、合并批次并复用扫描位置

文件：`src/uma_assistant/workflows/ending_skill.py`、`src/uma_assistant/workflows/task_page_adapters.py`

- `EndingSkillHandler._plan_all_stages()` 用一份模拟的技能列表按原等级／类型顺序一次性计算所有批次的 `purchase_ids` 与 `upgrade_ids`，保持点数预算与升级来源依赖语义。
- 实测点击不再按 level／kind 分成最多 8 次 `acquire`：所有新手技能合并为一次 `acquire_ending_purchases`，所有升级技能合并为一次 `acquire_ending_upgrades`；同一安全区内继续由 `_select_visible_targets()` 点完所有可见目标后再拖动。
- `_scan_all_offers()` 到达底部后记录 `_scanned_at_bottom=True`；`EndingSkillHandler` 紧接着调用第一批时传 `start_from_current=True`，`acquire_with_report()` 直接在已扫描底部向上逐屏选择，省去一次完整回顶再向下的遍历。后续升级批次再按正常方向扫描。
- 每个页面的稳定等待、安全纵向区间 `[0.395, 0.742]`、单点选中校验规则保持不变；报告仍可通过 `last_acquire_report` 获取本批结果。

### 同步到闹钟技能

文件：`src/uma_assistant/workflows/alarm_retry.py`

- 闹钟技能原有优先级规则保持不变：仍按四级优先度及提示等级 Lv5／Lv4 规划，一次 `plan_retry_purchases()` 生成全部目标，因此本身就是单学习批次；
- 在 `skill_page.offers` 完成整表扫描后，`acquire_with_report(selected_ids, start_from_current=True)` 直接从已扫描底部向上逐屏选择，省去回顶再向下的完整遍历；
- 复用同一 `SkillAcquireReport`：缺失／灰色／未确认目标安全跳过，只把实际选中目标写入 `learned_skill_ids`；无选中且决定按钮仍灰时不点击决定；
- 新增回归测试验证 `start_from_current=True` 以及跳过目标不计入学习结果。

## 本次修改文件

已经包含在提交 `34867b2` 中的前序修复文件：

- `src/uma_assistant/workflows/alarm_skill_reader.py`
- `src/uma_assistant/workflows/task_page_adapters.py`（含 `SkillSelectionPageAdapter` 与 `AlarmFailurePageAdapter` 奖励过渡页修复）
- `src/uma_assistant/workflows/alarm_retry.py`
- `tests/test_alarm_skill_reader.py`
- `tests/test_task_dynamic_adapters.py`
- `tests/test_task_modules.py`
- `tests/test_task_page_adapters.py`
- `docs/alarm-skill-test-fix-report.md`
- 另含 `docs/source-repository-push-incremental-update.md`、`docs/multi-round-task-next-conversation-handoff.md`、`docs/testing-and-bugfix-handoff.md` 等交接文档。

当前工作树尚未提交的增量：

- `scripts/build_task_ui_pack.py`（温泉事件模板文字区域裁剪）；
- `src/uma_assistant/workflows/task_page_classifier.py`（温泉 OCR 联合确认）；
- `src/uma_assistant/workflows/task_page_source.py`（锚点未获 OCR 确认时忽略）；
- `tests/test_task_page_classifier.py`、`tests/test_task_page_source.py`（联合判定回归测试）；
- `src/uma_assistant/workflows/alarm_skill_reader.py`、`src/uma_assistant/workflows/task_page_adapters.py`（`SkillAcquireReport`、`acquire_with_report()`、缺失/灰色目标安全跳过、从已扫描底部反向选择）；
- `src/uma_assistant/workflows/ending_skill.py`（一次规划全部等级、合并购买/升级批次、记录跳过结果）；
- `src/uma_assistant/workflows/alarm_retry.py`（按报告中的实际选中目标记账）；
- `tests/test_task_dynamic_adapters.py`、`tests/test_task_modules.py`（批次合并、反向扫描、可选目标跳过回归测试）；
- `docs/alarm-skill-test-fix-report.md`（本文，追加当前未提交更新整理、温泉模板与结局技能修复说明）。

没有新增数据库模型、schema migration 或纳入版本控制的素材包二进制；本地忽略素材包 `uma-task-ui-2026.12.31.7` 已按新构建脚本重建。`data/` 下的数据库、日志、截图和素材包仍为本地运行数据，不应提交。

## 验证记录

### 自动化测试

本对话最后一次执行：

```powershell
& '.\scripts\verify-fast.ps1' -Suite core
```

结果：`Ran 230 tests ... OK`。

新增或更新的回归测试覆盖：

- 整图 OCR 缺数字时局部放大成功恢复 `1557`；
- 第一倍率失败后切换到第二倍率恢复 `126`；
- 淡入泛白画面通过橙色掩码恢复 `126`；
- 整图已读出技能点时不重复调用局部 OCR；
- 局部 OCR 完全无数字时保持 `None` 并缓存失败尝试；
- “+”按钮亮绿色/灰色状态与决定按钮状态的像素判定；
- 滚动动画未停时等待稳定后再点击，且点击稳定后的“+”坐标而不是旧观察坐标；
- 灰色“+”按钮不点击；决定按钮灰色时在点击决定前停止；
- 超过 10 页的长列表能够扫描到最底部并返回全部技能；
- 闹钟学习完成后从技能选择页返回闹钟确认框再重赛。
- 底部工具栏遮挡区域内的行不会暴露为可点击目标，避免误触排序按钮；
- 点击后目标行消失且决定按钮原本已亮时，不再误判为选中成功。
- 温泉 OCR 联合确认必须同时包含“温泉旅行”和 `SKIP`，仅普通事件文字时返回不确认；
- 温泉锚点命中但 OCR 无温泉特征时忽略命中并继续等待，有 OCR 特征时才返回 `HOT_SPRING_EVENT`。
- 结局技能一次规划全部等级：同点数的多个购买目标合并到一次学习批次，升级目标合并到紧随其后的批次；
- 扫描后在底部直接 `start_from_current=True` 向上选择，不先回顶再重新向下扫描；
- 缺失目标、灰色不可点目标和未确认选中目标记入 `SkillAcquireReport.skipped`，不再因 40 页上限或灰色“+”暂停；
- 本批没有任何可学目标且决定按钮仍灰时不点击决定，成功选中其他目标时仍正常提交；
- 结局技能结果记录实际 `learned_skill_ids`、`upgraded_skill_ids`、`skipped_skill_ids` 与 `skipped_reasons`。
- 闹钟技能扫描后以 `start_from_current=True` 直接从底部向上选择，缺失目标跳过且不计入 `learned_skill_ids`。

本对话没有运行完整 `scripts/verify.ps1`；推送对话在提交前仍须按基础交接文档运行完整验证。

### 真实截图验证

使用本对话的真实 Windows OCR（`resources/ocr/windows_ocr.ps1`）和修改后的 `AlarmSkillCompactReader` 验证：

- `1557`、`126`、`551`、`347` 均能通过整图或局部回退正确读出；
- `126` 不透明画面在 `3.0x` 成功，`2.8125x` 的旧盲区不再使用；
- `126` 淡入画面普通裁剪 OCR 全空时，橙色掩码 OCR 可读出 `126`；
- 将同一批截图缩放到 `1280×720`、`1600×900`、`1888×1062`、`1920×1080`、`2560×1440` 后，每个分辨率下 `3.0x` 与 `4.0x` 至少有一个能读出 `126/551/347/1557`；
- `347pt` 现场截图中可点击的 4 行“+”按钮 `select_enabled=True`，按钮坐标与实际亮绿色中心一致；
- `126pt` 已获得技能与不可用按钮区域 `select_enabled=False`，灰色决定按钮 `decide_enabled=False`；
- 用户提供的 `126pt` 参考图中，`140pt` 技能对应灰色“+”区亮绿色比例为 `0.0`，`54/81/72pt` 技能对应亮绿色比例为 `0.53～0.54`。
- 21:02～21:07 的真实运行已确认技能点 OCR 回退、绿色“+”选择、选中证据、弹窗关闭、返回闹钟确认框和重赛恢复 Auto 均可工作；最新截图也确认安全区间已排除被底部工具栏遮挡的行。
- 重建素材包后已用真实 `UiTemplateMatcher` 验证：温泉参考图 `Task.Stop.HotSpringEvent = 1.0000` 命中，普通事件“武者震い”得分 `0.6670` 不命中，`training_main` 视觉分类 `0.9967` 不再被温泉锚点覆盖；旧 55 张多轮参考截图该模板最高约 `0.4005`。
- 温泉参考图 OCR 实际包含“温泉旅行”和“SKIPOFF”，满足联合确认；21:10 普通事件“武者震い”OCR 只有“育成ウマ娘イベント武者震いおまかせ中呼び止める”，不满足联合确认。

21:02～21:07 的真实运行暴露了排序按钮误触，21:10 又暴露了温泉模板误命中普通事件；21:18～21:30 的两次结局技能运行又暴露了批次重复往返扫描与可选目标找不到导致暂停。本文已完成上述全部修复并补充回归测试，但这些最后修复尚未经过新一轮重启后的真实 Steam 会话复测。

## 已知边界与后续实机重点

1. 安全区间修复后尚未完成真实 Steam 复测，需要确认列表滚到底部时最后一行可以完全进入 `select_y <= 0.742` 的安全区域；如果最后一行始终被工具栏覆盖而无法进入安全区，需要改为拖动后小幅回滚或调整列表滚动余量。
2. “+”按钮坐标和亮绿色阈值基于当前横屏 `1888×1062` 客户区截图标定；若游戏 UI 缩放、主题或素材包变化，需要重新标定 `select_button_x`、`select_button_y_offset` 与 HSV/比例阈值。
3. 列表稳定等待会增加长列表扫描耗时（每次拖动至少多一次 OCR 确认）；当前最大 40 页，真实会话需要确认耗时和底部判定。
4. 温泉模板文字区域裁剪与 AutoEntryButton 内缩裁剪依赖本地参考截图重建素材包；未重建旧素材包的其他环境仍可能使用旧模板。后续会话需确认重启后实际加载的是重建后的 `.7` 素材包。
5. 温泉停止点现在要求模板与 OCR 双确认；如果真实温泉画面在动画中暂时读不出“温泉旅行”或 `SKIP`，本次命中会被忽略并在后续探测继续重试，后续实机需确认动画/淡入帧不会持续漏判。
6. 结局技能批次合并、闹钟技能从已扫描底部反向选择的改动均尚未真实会话复测；结局购买与升级仍分为最多两批，升级批次会重新按正常方向扫描。若同一级别技能总价超过当前技能点，结局 `plan_ending_stage` 与闹钟 `plan_retry_purchases` 仍使用确定性 tie-break；如需完全无顺序的预算分配策略，需另行明确规则。
7. 其余多轮任务边界保持不变：`ALARM_REMATCH_FIRST` 独立分类、继承编成 `recall_slot()` 坐标与滚动、竖屏任务、接续育成未实现安全协议的页面、训练员 ID 仅 9 位、App 多轮任务界面重构等仍未完成。
8. 游戏更新弹窗目前没有自动检测器；出现时助手不会自动中断，需用户手动停止。后续需补充弹窗截图样本并实现“检测即中断、绝不点击按钮”的专用处理。

## 推送给新对话的执行步骤

1. 阅读 `AGENTS.md`、`docs/source-repository-push-handoff.md`、`docs/source-repository-push-incremental-update.md` 和本文。
2. 执行并审阅 `git status --short --branch`、`git diff --stat`、`git diff --check`；确认当前未提交的 12 个文件均在本报告清单中，`ending_skill.py`、`scripts/build_task_ui_pack.py`、`task_page_classifier.py`、`task_page_source.py` 与 `task_page_adapters.py` 的改动没有被遗漏。`34867b2` 已在 `origin/main`，无需重复提交。
3. 审查源码、测试和文档中不含本地敏感信息；确认不暂存 `data/screenshots/`、`data/logs/`、`data/uma-assistant.sqlite3`、`data/shared/assets-pack/`、`data/reference-captures/`、`.tmp_tests/` 等被忽略运行数据。
4. 运行完整验证：`& '.\scripts\verify.ps1'`（或 `powershell -ExecutionPolicy Bypass -File scripts\verify.ps1`，注意 Windows PowerShell 5.1 对无 BOM UTF-8 脚本的编码问题，当前环境可用 PowerShell 7）。若失败，先定位修复并只运行相关快速集回归，再重跑完整验证。
5. 暂存并检查：

```powershell
git add -A
git status --short
git diff --cached --stat
git diff --cached --check
```

6. 提交并推送，不要强制推送。当前未提交更新可合并为一个提交，建议提交信息：

```powershell
git commit -m "fix: repair skill learning flow and hot spring event detection"
git push origin main
```

## 建议给推送对话的提示词

> 阅读 `AGENTS.md`、`docs/source-repository-push-handoff.md`、`docs/source-repository-push-incremental-update.md` 和 `docs/alarm-skill-test-fix-report.md`。当前工作树未提交增量包含：温泉事件模板文字裁剪与“温泉旅行 + SKIP”OCR 联合确认；AutoEntryButton 模板内缩排除季节背景以修复重启后接续育成无法识别 Auto 按钮；结局技能一次规划全部等级、合并购买/升级批次、扫描后从底部反向选择、缺失/灰色/未确认目标安全跳过并写入报告；闹钟技能同步使用扫描后从底部反向选择与同一跳过报告逻辑。先审查全部改动和忽略文件边界，运行完整 `scripts/verify.ps1`，通过后提交并推送到 `origin/main`，不要强制推送，不要提交数据库、日志、本地素材包或实机截图。
