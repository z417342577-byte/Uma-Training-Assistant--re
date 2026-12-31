# 多轮任务运行记录生命周期修复报告

## 结论与交接范围

本次问题属于共享运行记录、服务生命周期、桌面单实例和总览统计，不需要在多轮任务对话里重新实现，也无需修改多轮页面观察器或业务处理器。因此修复已在本对话完成。

本报告供“多轮任务”对话阅读。多轮任务对话需要知晓新的终态约束和运行记录提交语义；除非后续确实修改总调度器，否则不需要重复处理运行记录清理。

## 现场问题

总览中的“待恢复运行 8”来自 SQLite 的 `runs.status = 'pending'` 记录数，不是进程数，也不代表有 8 个后台线程。当时的 8 条记录构成为：

- 4 条对应因页面识别问题暂停的会话；
- 2 条对应已由用户停止、但没有回写 `runs` 终态的会话；
- 1 条对应已经发生后台异常、但数据库仍保留为 `running/pending` 的历史脏记录；
- 1 条对应仍在 Auto 等待阶段工作的“神威哥”任务。

同时本机存在两套助手解释器进程。旧实例没有退出，并继续每约 3 秒进行一次 Auto 停止点锚点探测；再次启动只是又创建了一套实例。旧实例仍在运行时，新实例读取同一个数据库，所以卡片继续显示 8。

## 最终状态语义

修复后，`runs` 与 `task_sessions` 按以下规则关联：

- 一轮正在运行时，`run.status = 'pending'`，`session.status = 'running'`；
- 多轮任务因业务条件暂停时，`run.status` 保持 `pending`，`session.status = 'paused'`；只有这一种情况计入总览“待恢复运行”；
- 用户停止、后台异常、应用重启对账或应用关闭时，待恢复轮次改为 `aborted`，所属开放会话改为 `stopped`；
- `completed/stopped/failed` 是会话终态，不能重新改回 `running/paused`；
- `aborted` 是运行记录终态，迟到的完成提交不能把它改回 `committed`。

总览数字现在计算“状态为 `paused` 的会话所拥有的 `pending` 运行记录”。运行中的任务不再被误计为待恢复；已停止、失败、完成和孤儿记录也不会计入。

## 已实现改动

1. 运行记录与恢复统计
   - `RunRepository.commit()` 只允许把 `pending` 置为 `committed`，返回布尔值；已是终态时不再改写。
   - `RunRepository.pending(task_id=None)` 支持按任务查询待收尾记录。
   - 新增 `RunRepository.recoverable_count()`，只统计暂停会话关联的待恢复运行。
   - 总览 `AppService.dashboard()['pending_runs']` 改用上述真实待恢复统计。

2. 会话终态保护
   - `TaskSessionRepository.save()` 禁止把 `completed/stopped/failed` 会话重新打开。这样可以阻止已停止任务的迟到工作线程把会话重新写回 `paused`。

3. 运行生命周期收尾
   - 新增 `AppService.reconcile_orphaned_task_runtime()`：把仍有开放会话的任务会话标为 `stopped`，把对应和孤立的 `pending` 运行标为 `aborted`，并写入 `task.runtime.reconciled` 审计事件。
   - 桌面启动在取得单实例锁后、创建工作台前执行一次启动对账。
   - 用户手动停止任务时立即执行该任务的收尾。
   - 应用关闭时等待后台线程最多 1 秒，然后收尾仍存在的开放会话与运行记录。
   - 启动或替换新任务时，先收尾被替换任务及当前任务遗留的开放会话与运行记录。
   - `complete_training_run()` 对已被中止的运行记录返回 `already_aborted`，不触发完成后的殿堂扫描。

4. 桌面单实例
   - 新增 `runtime/single_instance.py`，按规范化数据库路径生成 `Local\UmaTrainingAssistant-<摘要>` Windows 命名互斥量。
   - 同一数据目录只允许一个交互式助手实例。第二个实例在打开数据库前退出，并显示“助手已经在本机运行”的提示。
   - `cli.main()` 的 UI 入口改为调用 `run_desktop()`，由该统一入口持有和释放互斥量。

## 关键接口与文件

- `src/uma_assistant/data/repositories.py`
  - `RunRepository.commit(run_id, result_payload) -> bool`
  - `RunRepository.pending(task_id: str | None = None)`
  - `RunRepository.recoverable_count() -> int`
  - `TaskSessionRepository.save()` 终态不可重新打开约束
- `src/uma_assistant/service/app_service.py`
  - `AppService.reconcile_orphaned_task_runtime(task_id=None, reason=...)`
  - `stop_task_control()`、`close()`、`start_task()` 生命周期收尾
  - `dashboard()['pending_runs']` 新语义
- `src/uma_assistant/runtime/single_instance.py`
  - `SingleInstanceLock`
  - `notify_already_running()`
- `src/uma_assistant/ui/app.py`、`src/uma_assistant/cli.py`、`src/uma_assistant/ui/__init__.py`
  - `run_desktop()` 单实例保护、启动对账和退出释放
- `tests/test_task_runtime_service.py`、`tests/test_data_and_service.py`
  - 单实例、暂停统计、重启对账、停止收尾、关闭收尾、终态保护和中止后禁止迟到提交的回归测试

## 给“多轮任务”对话的约束

阅读本报告后，多轮任务侧继续遵守以下边界：

1. 一轮开始仍由 `RunRepository.create_pending()` 创建 `pending` 记录；正常完成后继续调用提交回调。
2. 业务暂停可以保留 `pending`，但会话必须保持 `paused`；只有这种组合会出现在总览“待恢复运行”中。
3. 用户停止、异常失败或应用退出后的 `aborted/stopped` 是终态。不要尝试重新打开旧会话或把已中止运行重新提交；需要继续时，应按现有恢复流程创建新的运行生命周期。
4. `RunRepository.commit()` 现在返回 `bool`。如果多轮总调度器或服务回调需要判断是否真正提交成功，应检查该返回值；`False` 表示记录已经是 `committed` 或 `aborted` 终态。
5. 本次没有修改 `src/uma_assistant/workflows/task_orchestrator.py`。现有 `RunStopped` 路径继续由总调度器保存 `stopped` 会话，服务层同步把运行记录置为 `aborted`，仓储终态保护负责阻止迟到写入覆盖结果。
6. 不要在仍有活动工作线程时调用 `reconcile_orphaned_task_runtime()`；该方法只应在启动取得实例所有权、任务停止完成、替换任务或应用退出这些生命周期边界调用。

## 验证结果

本次按项目约定只运行相关快速测试，没有运行完整 `scripts/verify.ps1`。

- `scripts/verify-fast.ps1 -Suite service -Detailed`：104 项通过。
- 增加会话终态保护后，定向运行 `test_task_runtime_service` 与 `test_data_and_service`：46 项通过。
- `scripts/verify-fast.ps1 -Suite ui`：74 项通过。
- `scripts/verify-fast.ps1 -Suite core`：196 项通过。
- 组合运行 `ui,core` 时，`test_skill_preset_ui` 曾出现一次与本次改动无关的跨 Tk 根图片句柄失效；该测试集单独运行 8 项通过，随后单独运行 `ui` 与 `core` 均全部通过。

## 首次启用新代码的现场操作

本次没有直接修改正在使用的 `<源码根目录>\data\uma-assistant.sqlite3`，也没有终止当前运行的助手进程。

当前仍在运行的旧版本进程没有持有新的单实例互斥量。因此首次启用新代码前，需要先把现有助手实例全部关闭一次，再启动新版本。新版本首次启动会按启动对账规则把遗留开放会话改为 `stopped`、把遗留 `pending` 运行改为 `aborted`，之后总览“待恢复运行”应显示 0。之后再次启动会被单实例互斥量拦截，不会再产生并行助手实例。
