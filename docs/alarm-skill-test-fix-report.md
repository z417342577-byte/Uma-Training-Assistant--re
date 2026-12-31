# 闹钟技能页测试修复报告（技能点 OCR、完整扫描、技能学习与防误触排序）

## 文档用途

本文记录 2026-12-31 真实 Steam 会话测试中发现的闹钟技能页问题、根因、修复内容与验证结果，供新的对话审查、执行完整验证并提交推送。

本对话没有执行 `git commit` 或 `git push`，也没有运行完整 `scripts/verify.ps1`。开始推送前先阅读：

1. `AGENTS.md`；
2. `docs/source-repository-push-handoff.md`；
3. `docs/source-repository-push-incremental-update.md`；
4. 本文。

当前分支为 `main`，跟踪 `origin/main`，当前 HEAD 为 `bcb83a6 feat: complete multi-round task workflow for v0.2.0`。工作树中除了本报告对应的修改，还包含另一个独立增量“放弃闹钟后的比赛奖励过渡页第二次‘次へ’点击”，详见 `docs/source-repository-push-incremental-update.md`。该增量文档中“技能点 OCR 丢数字尚未修复”的旧说明已被本文取代。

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

对应现场截图（均被 `.gitignore` 忽略，只存在于当前工作区，不应提交）：

- 1557pt：`data/screenshots/click-task.skill_selection.enable_description_omission-02ec6655-after.png`、`...-75f69ea1-before.png`；
- 551pt：`data/screenshots/click-task.skill_selection.enable_description_omission-91560f26-after.png`；
- 347pt 未选中状态：`data/screenshots/click-task.skill_selection.select-5b3d8664-before.png`、`...-ad78cb17-after.png`、`...-decide-1c24a900-before.png`、`...-decide-4a4d1dfb-after.png`；
- 126pt 不透明画面：`data/screenshots/click-task.skill_acquire.close-fd92f081-after.png`；
- 126pt 淡入过渡画面：`data/screenshots/click-task.alarm_dialog.open_skill-26ef1641-after.png`；
- 126pt 可点击/不可点击“+”按钮参考图：用户提供的剪贴板截图（`1890×1094`，未放入仓库）。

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
- 选中校验证据包括：出现选中标记、目标行“+”由亮变暗、技能点减少、决定按钮由灰变亮，或行被替换且决定按钮变亮。首次校验失败会使用最新稳定坐标重试一次；仍失败则暂停。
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

## 本次修改文件

本对话直接修改：

- `src/uma_assistant/workflows/alarm_skill_reader.py`
- `src/uma_assistant/workflows/task_page_adapters.py`（`SkillSelectionPageAdapter` 相关区域；同文件还包含另一对话的 `AlarmFailurePageAdapter` 奖励过渡页修复，提交时请一起审查）
- `src/uma_assistant/workflows/alarm_retry.py`
- `tests/test_alarm_skill_reader.py`
- `tests/test_task_dynamic_adapters.py`
- `tests/test_task_modules.py`
- `docs/alarm-skill-test-fix-report.md`（本文）

当前工作树同时存在但不属于本文修复范围的文件变更：

- `docs/source-repository-push-incremental-update.md`（另一增量的推送说明）；
- `docs/multi-round-task-next-conversation-handoff.md`（奖励过渡页说明更新）；
- `tests/test_task_page_adapters.py`（奖励过渡页回归测试）；
- `docs/testing-and-bugfix-handoff.md`（上一轮实机测试交接文档，工作树未跟踪）；
- `src/uma_assistant/workflows/task_page_adapters.py` 中 `AlarmFailurePageAdapter.continue_without_rematch()` 的奖励过渡页第二次“次へ”点击修复。

没有新增数据库模型、schema migration 或素材包资源；`data/` 下的数据库、日志、截图和素材包仍为本地运行数据，不应提交。

## 验证记录

### 自动化测试

本对话最后一次执行：

```powershell
& '.\scripts\verify-fast.ps1' -Suite core
```

结果：`Ran 222 tests ... OK`。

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

21:02～21:07 的真实运行暴露了排序按钮误触，本文已完成安全区间和误判证据修复并补充单元测试，但该最后修复尚未经过新一轮重启后的真实 Steam 会话复测。

## 已知边界与后续实机重点

1. 安全区间修复后尚未完成真实 Steam 复测，需要确认列表滚到底部时最后一行可以完全进入 `select_y <= 0.742` 的安全区域；如果最后一行始终被工具栏覆盖而无法进入安全区，需要改为拖动后小幅回滚或调整列表滚动余量。
2. “+”按钮坐标和亮绿色阈值基于当前横屏 `1888×1062` 客户区截图标定；若游戏 UI 缩放、主题或素材包变化，需要重新标定 `select_button_x`、`select_button_y_offset` 与 HSV/比例阈值。
3. 列表稳定等待会增加长列表扫描耗时（每次拖动至少多一次 OCR 确认）；当前最大 40 页，真实会话需要确认耗时和底部判定。
4. 其余多轮任务边界保持不变：`ALARM_REMATCH_FIRST` 独立分类、继承编成 `recall_slot()` 坐标与滚动、竖屏任务、接续育成未实现安全协议的页面、训练员 ID 仅 9 位、App 多轮任务界面重构等仍未完成。

## 推送给新对话的执行步骤

1. 阅读 `AGENTS.md`、`docs/source-repository-push-handoff.md`、`docs/source-repository-push-incremental-update.md` 和本文。
2. 执行并审阅 `git status --short --branch`、`git diff --stat`、`git diff --check`；确认工作树同时包含本报告修复与奖励过渡页增量，且 `task_page_adapters.py` 的改动没有被遗漏。
3. 审查源码、测试和文档中不含本地敏感信息；确认不暂存 `data/screenshots/`、`data/logs/`、`data/uma-assistant.sqlite3`、`data/shared/assets-pack/`、`data/reference-captures/`、`.tmp_tests/` 等被忽略运行数据。
4. 运行完整验证：`& '.\scripts\verify.ps1'`（或 `powershell -ExecutionPolicy Bypass -File scripts\verify.ps1`，注意 Windows PowerShell 5.1 对无 BOM UTF-8 脚本的编码问题，当前环境可用 PowerShell 7）。若失败，先定位修复并只运行相关快速集回归，再重跑完整验证。
5. 暂存并检查：

```powershell
git add -A
git status --short
git diff --cached --stat
git diff --cached --check
```

6. 提交并推送，不要强制推送。若希望将两项增量写在同一提交中，可使用类似提交信息：

```powershell
git commit -m "fix: repair alarm skill OCR, scan and selection flow"
git push origin main
```

## 建议给推送对话的提示词

> 阅读 `AGENTS.md`、`docs/source-repository-push-handoff.md`、`docs/source-repository-push-incremental-update.md` 和 `docs/alarm-skill-test-fix-report.md`。当前工作树包含两项增量：放弃闹钟后奖励过渡页第二次“次へ”点击修复，以及闹钟技能页技能点 OCR、完整滚动扫描、绿色“+”学习按钮/决定按钮校验、学习后返回闹钟确认框、防止底部工具栏误触排序按钮与移除行消失误判修复。先审查全部改动和忽略文件边界，运行完整 `scripts/verify.ps1`，通过后提交并推送到 `origin/main`，不要强制推送，不要提交数据库、日志或实机截图。
