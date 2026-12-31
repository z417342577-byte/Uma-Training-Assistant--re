# 2027-01-01 未提交修改交接报告（推送前阅读）

## 文档用途

本文记录本对话完成的未提交改动，供负责提交、推送更新的对话复核。

本对话没有执行 `git commit`、`git push` 或完整 `scripts/verify.ps1`。当前工作树同时包含其他对话的未提交修改，且部分修改与本对话改动位于同一文件。不要直接把当前整个文件 diff 都归属于本对话，也不要未经检查执行覆盖式操作。

开始前先阅读：

1. `AGENTS.md`；
2. 本文；
3. `docs/source-repository-push-handoff.md`（如存在）；
4. `docs/alarm-ending-skill-preset-followup-handoff.md`；
5. 当前 `git status`、`git diff` 和源码。

当前源码优先于历史文档。`docs/alarm-ending-skill-preset-followup-handoff.md` 中列出的部分后续项，已经被并行对话继续实现；推送前应以 `git diff` 为准重新核对。

## 一、本对话完成的修改

### 1. 技能 OCR 识别与双圈状态

主要文件：

- `src/uma_assistant/workflows/alarm_skill_reader.py`
- `tests/test_alarm_skill_reader.py`

完成内容：

- 技能名称归一：处理单圈规则变体 `〇/●/◯ -> ○`、`カ -> 力`、OCR 误读词组 `各ウマ娘 -> 冬ウマ娘`，保留 `○` 与 `◎` 为不同技能。
- 增加带唯一性保证的模糊匹配：
  - 高质量匹配必须领先第二名；
  - 对较远 OCR 变体使用较低阈值，但必须领先第二名至少一个安全余量；
  - 有歧义时宁可返回原始名称，不猜测错误技能 ID。
- 新增技能行局部 OCR：
  - 全图 OCR 名称未匹配时，对名称区域放大识别；
  - 全图 OCR 漏读价格且绿色 `+` 可用时，对价格区域放大识别；
  - 增加成功缓存与失败次数限制，并限制每帧局部 OCR 次数，防止高频 OCR。
- 修复本轮实机发现的漏识别，包括 `彼方の呼び声`、`阿吽の呼吸`、`憂いなし`、`レースの真髄・力`、`冬ウマ娘◎` 等 OCR 变体。
- 增加回归测试：`○/◎` 技能 ID 区分、`獲得済` 完成判断、绿色加号状态、模糊匹配歧义保护、局部名称/价格 OCR、性能缓存限制。

### 2. 结局技能列表复查与进阶状态

主要文件：

- `src/uma_assistant/workflows/task_page_adapters.py`
- `src/uma_assistant/workflows/ending_skill.py`
- `src/uma_assistant/engines/skills.py`
- `tests/test_task_page_adapters.py`
- `tests/test_task_modules.py`
- `tests/test_engines.py`

完成内容：

- `SkillSelectionPageAdapter.rescan_offers()`：从当前底部反向复查技能列表并合并 OCR 结果。
- `EndingSkillHandler`：首轮规划后仍有较多技能点时执行一次反向复查，并用复查结果重新规划。
- 计划器对可见 `◎` 且原 `○` 行不在列表中的进阶规则，允许推断原阶段已完成；仍由当前价格、剩余点数、`獲得済` 和按钮状态决定是否选择。
- 补充回归测试：剩余点数触发复查、`◎` 可见来源推断、点数不足/已完成状态。

注意：并行对话已在此区域继续增加购买后刷新/多批次循环和 `select_enabled` 处理。推送前应将本对话中的“首轮反向复查”与并行改动一起审阅，不要只保留其中一半。

### 3. 页面推进与结算操作

主要文件：

- `src/uma_assistant/workflows/task_page_classifier.py`
- `src/uma_assistant/workflows/task_page_source.py`
- `src/uma_assistant/workflows/task_page_adapters.py`
- `src/uma_assistant/workflows/task_dynamic_readers.py`
- 对应测试文件。

完成内容：

- 新增进化结果后的受限过渡推进：识别并点击 OCR 可见的 `次へ`、`TAP`、`タップ`，稳定未知画面下使用已标定推进点，最多 8 次，并对危险操作文字做保护。
- 奖励页面新增子状态：`rank_reveal`、`summary`、`fans`、`items`；活动奖励新增 `event_points`、`reward_popup`，解决连续两个同类页面被当成“页面未变化”的问题。
- `wait_for_page_change` 支持结算页面在动作后接受同类下一页。
- 结算推进按钮改为等待推进点区域真正出现绿色可用按钮后再点击，避免奖励页按钮尚未出现时提前点击。
- 修复再获得因子最后一页 `元因子`：读取为独立候选组 `original`，扫描循环不再在最后一组前提前结束。
- 补充页面分类、页面等待、适配器按钮状态、`元因子` 回归测试。

### 4. 性能降载与截图优化

主要文件：

- `src/uma_assistant/workflows/task_screen_observer.py`
- `src/uma_assistant/runtime/screenshots.py`
- `tests/test_task_screen_observer.py`

完成内容：

- Auto 停止点探测耗时大于等于 500ms 时自动拉长下一次探测间隔，大于等于 1500ms 时更快退避，最高 15 秒；恢复正常后回到配置的基础间隔。
- 记录 `task.observer.anchor_probe_backoff` 事件，便于后续诊断。
- `save_bgra_png` 使用 NumPy 完成 BGRA 到 RGB/扫描行转换，新增 `compress_level` 参数。
- OCR 临时工作图使用 zlib 等级 1；诊断留存截图仍使用等级 6。
- 基于本轮实际 1888×1062 截图的离线基准：旧实现平均 `138.8ms`，新实现等级 1 平均 `75.8ms`，约减少 45% 预处理时间。

### 5. 方案界面文案澄清

文件：

- `src/uma_assistant/ui/training_presets.py`

本对话只修改了以下文案，不包含该文件中并行对话新增的其他方案/目录功能：

- `从白色技能进阶` -> `从已有技能进阶`；
- `进阶前技能 ID` -> `进阶前技能 ID（原技能）`；
- 说明文字补充 `○ -> ◎` 双圈升级含义。

### 6. 文档

本对话新增：

- `docs/alarm-ending-skill-preset-followup-handoff.md`
- 本文 `docs/push-handoff-uncommitted-changes-2027-01-01.md`

`docs/run-2026-12-31-2250-analysis-handoff.md` 是本对话开始前已有的未跟踪输入文档，不作为本对话新增修改。

## 二、当前工作树中的并行未提交修改

以下文件/区域不是本对话完成的，推送前需要与并行对话确认是否一起提交：

- 目录/事件技能与导航相关：
  - `README.md`
  - `resources/catalog/README.md`
  - `resources/catalog/event-skill-references.json`
  - `resources/catalog/scenario-exclusive-skills.json`
  - `scripts/fetch_event_skill_references.py`
  - `src/uma_assistant/data/event_skills.py`
  - `src/uma_assistant/data/preset_catalog.py`
  - `src/uma_assistant/recognition/uma_pages.py`
  - `tests/test_current_configuration_scan.py`
  - `tests/test_uma_navigation.py`
- 方案持久化/UI/服务层相关：
  - `src/uma_assistant/data/database.py`
  - `src/uma_assistant/data/repositories.py`
  - `src/uma_assistant/domain/models.py`
  - `src/uma_assistant/service/app_service.py`
  - `src/uma_assistant/ui/app.py`
  - `src/uma_assistant/ui/training_presets.py` 中除上述三条文案外的其他修改
  - `tests/test_skill_preset_ui.py`
- 与本对话文件重叠的并行改动（必须一起审阅）：
  - `src/uma_assistant/workflows/ending_skill.py` 中购买后刷新、多批次循环等后续逻辑；
  - `src/uma_assistant/engines/skills.py` 中 `SkillOffer.select_enabled` 及按钮禁用跳过；
  - `src/uma_assistant/workflows/task_page_adapters.py` 中 `refresh_offers()`、`_offer_quality` 的 `select_enabled` 排序等；
  - `src/uma_assistant/ui/training_presets.py` 中方案编辑器和目录选择相关扩展。

不要使用 `git add -A` 后不复核直接提交。建议推送对话先读取完整 diff，按最终变更范围组织提交；如果本对话与并行对话的改动需要合并发布，应在提交信息中同时反映 OCR/任务推进/性能修复与目录/事件技能/方案 UI 更新，或拆成可独立验证的提交。

## 三、验证记录

本对话运行过的相关快速测试：

```text
scripts/verify-fast.ps1 -Suite scanner,core
Ran 326 tests
OK
```

此前阶段还通过：

```text
scripts/verify-fast.ps1 -Suite scanner,core,diagnostics
Ran 335 tests
OK
```

```text
scripts/verify-fast.ps1 -Suite scanner,core,ui
Ran 398 tests
OK
```

没有运行完整 `scripts/verify.ps1`。由于当前工作树包含并行对话的新增改动，推送对话在提交/推送前应重新运行完整验证，确认最终合并后的工作树全部通过。

## 四、提交前检查清单

1. 完整审阅 `git status --short` 和 `git diff`，确认并行改动是否属于同一次发布。
2. 检查本对话部分没有被并行改动覆盖，尤其：
   - OCR 名称归一、唯一性模糊匹配、局部名称/价格 OCR 缓存限制；
   - `○/◎` 不混同及 `獲得済` 状态判断；
   - 反向复查、同类页面推进、结算按钮就绪等待、`元因子`；
   - Auto 锚点退避和截图压缩优化。
3. `git diff --check` 确认无空白错误。
4. 运行完整 `scripts/verify.ps1`（当前已进入提交/推送准备阶段，符合 `AGENTS.md` 完整验证条件）。
5. 确认未提交 `data/logs`、`data/screenshots`、本地素材包或临时 `.codex_*` 脚本。
6. 提交或推送后，实机验证前需要完全退出并重启助手进程，才能加载新源码。

## 五、仍建议实机复核

- 结局技能页是否能在购买 `○` 后识别并继续处理 `◎`；
- 五状态（点数不足、可学、已学一次、可补第二次、已完成双圈）在实机中的识别和点击；
- 技能进化后的称号、奖励、活动页面是否能连续自动推进；
- 游戏窗口卡顿时 Auto 锚点退避是否生效，以及 OCR 扫描时是否仍有明显卡顿；
- 再获得因子最后一组 `元因子` 是否完成扫描后再进入选择。
