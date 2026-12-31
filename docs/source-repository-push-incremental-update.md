# 源码库推送增量更新：放弃闹钟后的比赛奖励过渡页

## 文档用途

本文是 `docs/source-repository-push-handoff.md` 的增量补充，供新对话在提交推送前阅读。基础提交范围、完整验证命令、忽略文件边界和推送步骤仍以基础交接文档为准。

基础文档生成后，生产代码只新增了一项修复：主动放弃闹钟继续比赛后，第一次点击失败页“次へ”会进入比赛奖励过渡页，该页右下仍有绿色“次へ”，必须再次点击后才会恢复 Auto。

## 实机依据

用户在真实 Steam 会话中观察到以下流程：

```text
比赛失败结果页
→ 点击次へ
→ 比赛奖励过渡页（RESULT_REWARD）
   - 左侧粉色“ライブ”
   - 右侧绿色“次へ”
   - 可见獲得アイテム、ファン数等奖励内容
→ 还需点击右侧绿色“次へ”
→ 恢复 Auto
```

原实现只点击了第一个“次へ”，把随后返回的 `RESULT_REWARD` 直接交回 Auto 停止点等待，导致页面停在奖励过渡画面。

## 增量代码修改

### `src/uma_assistant/workflows/task_page_adapters.py`

`AlarmFailurePageAdapter.continue_without_rematch()` 现在执行：

1. 点击失败结果页右侧绿色“次へ”；
2. 如果返回 `PageKind.RESULT_REWARD`，继续点击奖励过渡页右下同一个绿色“次へ”位置；
3. 第二次点击的 `action_id` 为 `task.alarm_failure.next_after_continue`；
4. 等待页面离开 `RESULT_REWARD` 后才返回，随后由总调度器交回 Auto 停止点等待；
5. 如果第一次点击后直接进入训练主画面或其他非奖励页面，则保持原流程，不额外点击。

本次没有修改素材包：第二次点击复用已标定的 `task.alarm_failure.next` 点位，当前素材包仍为 `uma-task-ui-2026.12.31.7`。

### `tests/test_task_page_adapters.py`

新增回归测试：

- `test_alarm_failure_continue_clicks_race_reward_transition_next_again`

测试验证失败页第一次点击进入 `RESULT_REWARD` 后，会执行第二次受保护点击，并在返回训练页面前共执行两次点击。

## 增量文档更新

- `docs/testing-and-bugfix-handoff.md` 补充放弃闹钟后的奖励过渡页流程；
- `docs/multi-round-task-next-conversation-handoff.md` 补充二次“次へ”说明；
- 本文件记录本次增量范围和未包含项。

## 最新测试基线

- `scripts/verify-fast.ps1 -Suite core`：218 项通过；
- 基础交接文档记录的 206 项基线现已更新为 218 项；
- 本次只修改相关适配器和测试，没有重新运行完整 `scripts/verify.ps1`。

推送对话在提交前仍应按基础交接文档运行完整验证，不能把 218 项快速测试当作完整测试结果。

## 尚未包含在本次增量中的问题

20:28 的真实实机运行还发现了另一个独立问题：

- 说明省略开关已成功切换为 `on`；
- 真实截图中技能点为 `1557`，但 Windows OCR 未识别数字；
- `AlarmSkillCompactReader.read()` 返回 `skill_points=None`，任务因“技能页未提供技能点”暂停。

该问题只是记录在 `docs/testing-and-bugfix-handoff.md`，**尚未修复，也不属于本次源码增量**。推送对话不要把它误认为已在本次修改中解决。

本次二次点击修复也还没有新的真实 Steam 会话复测结果；后续测试对话应在重启助手后验证奖励过渡页第二次点击及 Auto 恢复。

## 推送给新对话的提示词

> 阅读 `AGENTS.md`、`docs/source-repository-push-handoff.md` 和 `docs/source-repository-push-incremental-update.md`。本次在原有推送范围上新增了放弃闹钟后的比赛奖励过渡页第二次“次へ”点击修复，`core` 最新为 218 项通过。请按基础交接文档审查全部工作树、运行完整 `scripts/verify.ps1`，确认增量文件已包含后提交并推送到 `origin/main`。技能点 OCR 丢数字尚未修复，不属于本次推送阻断项。
