# 多轮任务与预设界面优化完成报告

## 1. 文档用途

本文档记录本轮对“多轮任务”页面、任务数据操作、育成马娘选择控件以及“技能与继承因子预设”弹窗的完整改动，供后续对话直接作为上下文使用。

本轮工作已完成，相关改动已写入当前工作区；未执行 Git 提交、打包或发布操作。

## 2. 需求与完成状态

| 编号 | 需求 | 状态 | 最终行为 |
| --- | --- | --- | --- |
| 1 | 移除支援卡编成输入框 | 已完成 | 删除“支援卡编成 ID”输入框及任务模型字段；支援卡仍要求勾选“支援卡编成已手动完成”后通过预检。 |
| 2 | 移除种马编成页面和栏位 | 已完成 | 删除种马继承方式、编成页面、编成栏位控件和相关任务字段；准备阶段始终沿用当前种马组合，不再按栏位呼出。 |
| 3 | 单场闹钟上限进入模块判断 | 已完成 | `MultiRoundTask.max_alarm_per_run` 经 `TaskDispatcherHandlers.from_task()` 传入 `AlarmRetryHandler`，达到上限后不再重赛并继续流程。 |
| 4 | 任务命名对话框与重命名 | 已完成 | 新建任务保存或首次启动时弹出名称对话框；已保存任务可重命名，并同步任务列表、编成方案页下拉框和运行状态标题。 |
| 5 | 已保存任务支持接续育成复用 | 已完成 | 新增“以接续育成启动所选任务”，复用原任务 ID，不创建新任务，并保留闹钟技能、结局技能、继承因子方案与单场闹钟上限。 |
| 6 | 育成马娘选择后只显示头像 | 已完成 | 选择列表仍显示名字和皮肤；选中后主界面选择框收缩为约 `66×66`，只包住 `64×64` 头像。 |
| 7 | 修复保存任务删除失败 | 已完成 | 删除任务时按依赖顺序清理该任务的体力消耗、会话和运行记录，再删除任务本身；活动任务禁止直接删除。 |
| 8 | 修复删除按钮被挤出 | 已完成 | “新建 / 重命名 / 删除”改为三列等宽紧凑布局，删除按钮完整显示。 |
| 9 | 预设弹窗窗口适配 | 已完成 | 对“技能与继承因子预设”内全部 7 类弹窗增加屏幕尺寸约束；主编辑器内容可滚动，保存等操作固定在底部。 |

## 3. 多轮任务配置改动

### 3.1 任务模型与旧数据兼容

`MultiRoundTask` 已移除以下字段：

- `support_loadout_id`
- `inheritance_setup_mode`
- `inheritance_set_index`
- `inheritance_slot_index`

旧数据库中若仍包含这些 JSON 字段，反序列化时会忽略未知字段，因此旧任务仍可加载。相关兼容测试位于 `tests/test_data_and_service.py`。

`InheritanceSetupMode` 枚举、任务准备计划中的 `RECALL_FORMATION_SLOT` 分支，以及 `InheritanceFormationPage.recall_slot()` 协议和适配器方法已移除。

### 3.2 支援卡与种马准备

- 支援卡编成仍由“支援卡编成已手动完成”复选框确认。
- 未勾选时，预检返回“请先确认支援卡编成已手动完成”。
- 训练准备计划始终把种马步骤标记为 `skip_manual_complete`，原因固定为 `use_last_used_combination`。
- 游戏内出现种马编成页面时，`TrainingPreparationHandler` 固定调用 `continue_with_current()`，不再尝试读取或调用页面/栏位。

### 3.3 单场闹钟上限

任务表单和“比赛与技能预设”均写入 `MultiRoundTask.max_alarm_per_run`。运行装配时：

```text
TaskPage 表单
    -> MultiRoundTask.max_alarm_per_run
    -> AppService.build_task_runtime()
    -> TaskDispatcherHandlers.from_task()
    -> alarm_retry_factory(alarms_used)
    -> AlarmRetryHandler(max_alarm_per_run=..., alarms_used=...)
```

`AlarmRetryHandler` 使用该上限判断是否继续重赛；设置为 `0` 或达到上限时不再打开闹钟重赛流程。测试 `test_task_alarm_limit_is_passed_to_runtime_handler` 锁定了任务值到运行处理器的传递关系。

## 4. 任务命名、重命名与接续执行

### 4.1 任务名称

- 新建任务在“保存任务”或“开始执行任务”前弹出名称输入对话框。
- 空白名称会被拒绝。
- 已保存任务格式显示为“任务名称 · 任务 ID 后六位”。
- 重命名调用 `AppService.rename_task()`，同时：
  - 更新 SQLite `tasks` 表和 JSON payload；
  - 增加 `task_version`；
  - 写入 `task.renamed` 事件日志；
  - 刷新任务列表；
  - 刷新“编成方案”页任务下拉框并保持当前任务选择；
  - 刷新运行状态页标题。

### 4.2 接续育成复用已保存任务

左侧任务列表新增“以接续育成启动所选任务”按钮。其流程为：

1. 将当前任务执行方式设为 `attach_ongoing_training`。
2. 用原 `task_id` 更新并保存同一个任务。
3. 调用现有 `start_task()` 和 `launch_task_run()`。
4. 不创建新任务，因此原任务绑定的以下方案保持不变：
   - `alarm_skill_preset_id`
   - `ending_skill_preset_id`
   - `inheritance_factor_preset_id`
   - `max_alarm_per_run`

对应回归测试为 `test_saved_task_attach_reuses_id_and_keeps_three_presets`。

## 5. 任务删除修复

### 5.1 失败原因

SQLite 的 `runs.task_id` 指向 `tasks.task_id`，但旧表定义没有 `ON DELETE CASCADE`。原删除逻辑只执行：

```sql
DELETE FROM tasks WHERE task_id = ?
```

只要任务产生过运行记录，就会因外键约束而删除失败。

### 5.2 修复后的删除顺序

`TaskRepository.delete()` 在单个事务内依次删除：

1. `stamina_usage`
2. `task_sessions`
3. `runs`
4. `tasks`

`AppService.delete_task()` 额外负责：

- 检查任务是否仍由活动 `ExecutionControl` 持有；
- 若任务正在运行或暂停，抛出“请先停止任务再删除”；
- 若 `assistant_settings.active_task_id` 指向被删除任务，则清空该值；
- 写入 `task.deleted` 事件。

界面删除操作会捕获异常并显示错误对话框，不再让 Tk 回调异常静默失败。

### 5.3 按钮布局

左侧操作区使用三列等宽 `grid`，按钮改用 `Compact.TButton` / `Compact.Danger.TButton`。即使窗口处于最小宽度，删除按钮仍在栏内完整显示。

相关测试：

- `test_delete_task_removes_run_session_and_stamina_history`
- `test_delete_task_rejects_running_or_paused_task`
- `test_task_delete_cleans_history_and_action_buttons_fit`

## 6. 育成马娘头像控件

`SelectionDropdown` 新增 `selected_image_only` 模式，并用于：

- 多轮任务页“选择育成马娘”
- 编成方案页用于技能筛选的育成马娘选择器

显示规则：

- 未选择：按钮保持整列宽度，显示“点击选择育成马娘”等占位文字。
- 打开弹窗：列表仍显示头像、马娘名和皮肤名，方便搜索与辨认。
- 完成选择：按钮改为 `fill="none"`，内边距收缩为 `4px`，头像统一为 `64×64`，实际按钮尺寸约 `66×66`。
- 清空选择：按钮恢复整列宽度与占位文字。
- 更换头像：先完成按钮布局，再替换 `PhotoImage` 引用，避免刷新时引用已释放的旧图片。

弹出列表当前尺寸为 `640×520`，头像列宽 `88`，行高 `80`，头像缓存目录为 `character_avatars_64`，避免继续使用旧的 `42×48` 缓存图。

## 7. 预设弹窗窗口适配

### 7.1 涉及弹窗

以下弹窗均已检查：

1. `AlarmSkillPresetDialog`：闹钟技能方案
2. `EndingSkillPresetDialog`：结局技能方案
3. `InheritanceFactorPresetDialog`：继承因子预设
4. `PresetCatalogPickerDialog`：技能库/因子库选择器
5. `SkillRuleEditDialog`：技能规则编辑
6. `FactorTargetEditDialog`：因子目标编辑
7. `StarRequirementEditDialog`：星级要求编辑

### 7.2 统一屏幕约束

`_center_dialog()` 现在会：

- 将宽度限制在 `screen_width - 32` 内；
- 将高度限制在 `screen_height - 96` 内；
- 同步压缩已设置的 `minsize`，避免最小高度再次把窗口撑出屏幕；
- 将窗口位置限制在安全屏幕范围内；
- 仍尽量居中于父窗口。

### 7.3 主编辑器滚动与固定底栏

新增 `_ScrollableDialogBody`：

- Canvas 内容区按内容请求高度设置滚动范围；
- 子内容宽度跟随可视区域；
- 内容超出可视高度时显示垂直滚动条；
- 窗口足够高时自动隐藏滚动条并回到顶部；
- 鼠标滚轮绑定到普通内容控件，Treeview 保持自身滚动行为。

三个主编辑器均改为：

```text
根窗口
├── 标题与说明（固定顶部）
├── 已保存预设选择栏（固定顶部）
├── _ScrollableDialogBody（占据中间剩余高度）
└── 保存 / 状态 / 关闭操作栏（固定底部）
```

技能库选择器将分页与“添加所选 / 取消”操作栏提前按 `side="bottom"` 布局，确保中间列表缩小时底部操作仍然可见。

对应回归测试为 `test_skill_and_factor_dialogs_keep_actions_visible_on_small_screens`，验证了：

- 在模拟 `1024×700` 屏幕下，三个主编辑器和选择器高度不超过 `604px`；
- 保存、确认按钮底部位于窗口可视区域内；
- 继承因子预设内容可以滚动到底部；
- 在模拟 `800×480` 屏幕下，三个编辑弹窗仍能保持“确定”按钮可见。

## 8. 主要文件

| 文件 | 本轮职责 |
| --- | --- |
| `src/uma_assistant/domain/models.py` | 移除任务中的旧编成字段 |
| `src/uma_assistant/domain/enums.py` | 移除不再使用的 `InheritanceSetupMode` |
| `src/uma_assistant/service/app_service.py` | 任务重命名、任务删除、预检与活动任务保护 |
| `src/uma_assistant/data/repositories.py` | 事务化清理任务关联数据 |
| `src/uma_assistant/workflows/training_preparation.py` | 固定沿用当前种马组合的准备计划 |
| `src/uma_assistant/workflows/training_start.py` | 种马页面固定继续当前组合 |
| `src/uma_assistant/workflows/page_contracts.py` | 移除栏位呼出协议 |
| `src/uma_assistant/workflows/task_page_adapters.py` | 移除未标定的栏位呼出适配器 |
| `src/uma_assistant/ui/app.py` | 任务表单、命名/重命名/接续、删除按钮、头像控件 |
| `src/uma_assistant/ui/theme.py` | 马娘选择列表行高 |
| `src/uma_assistant/ui/training_presets.py` | 预设弹窗屏幕约束、滚动内容与固定底栏 |
| `tests/test_data_and_service.py` | 删除、重命名、旧数据兼容与预检测试 |
| `tests/test_skill_preset_ui.py` | 弹窗小屏幕适配测试 |
| `tests/test_task_modules.py` | 闹钟上限传递与准备流程测试 |
| `tests/test_ui_smoke.py` | 命名同步、接续复用、删除按钮、头像尺寸测试 |
| `tests/test_training_preparation.py` | 准备计划测试 |

## 9. 验证记录

已执行：

```powershell
.\scripts\verify-fast.ps1 -Suite ui
# 75 tests, OK

.\scripts\verify-fast.ps1 -Suite service
# 98 tests, OK

.\scripts\verify-fast.ps1 -Suite core,service
# 283 tests, OK
```

按 `AGENTS.md` 的测试策略，本轮未执行完整 `scripts/verify.ps1`。

## 10. 未包含在本轮验证中的事项

- 未在真实游戏客户端中重新走完整接续育成流程。
- 未重新验证游戏内种马组合、闹钟重赛和预设执行的全部实机页面。
- 未构建或发布安装包。
- 未执行 Git 提交、推送或合并。

后续对话如继续修改任务执行链，应重点复核：

- 已保存任务接续启动后是否始终复用同一 `task_id`；
- 删除任务时运行控制与 SQLite 关联数据的清理顺序；
- 修改预设弹窗布局后，小屏幕下保存按钮是否仍位于可视区域；
- 变更马娘头像尺寸时是否同步更新缓存子目录，避免读到旧尺寸缩略图。
