# 源码库审查、完整验证与推送交接

## 用途

本文交给新的对话，用于在当前工作区完成最终审查、完整验证、提交并推送源码库。当前会话没有执行 `git commit` 或 `git push`，也没有运行完整 `scripts/verify.ps1`。

开始前先阅读：

1. 根目录 `AGENTS.md`；
2. 本文；
3. `docs/task-runtime-lifecycle-remediation-report.md`；
4. `docs/multi-round-task-next-conversation-handoff.md`；
5. 其他涉及改动的专项文档。

## 当前 Git 状态

- 分支：`main`，跟踪 `origin/main`。
- 远端：`https://github.com/z417342577-byte/Uma-Training-Assistant--re`。
- 当前 HEAD：`3b15d24 chore: initialize clean repository`，仍是仓库最初提交。
- 当前所有开发成果均未提交。不要把工作树中的大量修改误认为只来自最后一轮对话；其中包含多轮任务、扫描、资料库、界面、运行时生命周期等多个阶段累计的改动。
- `git diff --stat` 当前约为 63 个已跟踪文件修改、17,243 行新增、2,963 行删除，另有大量未跟踪源码、测试、文档和资源。
- `git diff --check` 已通过。工作副本存在 LF/CRLF 提示，这是仓库当前换行规范提示，不是空白错误。
- 删除项包括旧的 `src/uma_assistant/workflows/trainer_ability.py` 和 `tests/test_trainer_ability_workflow.py`；多轮任务已改用 `task_trainer_ability.py`，提交前确认没有残留导入。

## 已完成的主要功能

### 多轮任务框架

- 总调度器、强类型页面契约、页面分类、观察器、视口检查、动态读取器和业务处理器已接入。
- 支持新育成与接续游戏内育成两种入口。
- 支持准备链、训练员能力默认确认、TP 恢复、闹钟重赛、结局技能、指定因子、觉醒与剧本技能、元因子、结算和回合转换。
- 逻辑运算、任务模型、调度器与页面适配测试已补齐。

### 账号识别

- 所有自动账号扫描统一使用训练员数字 ID，昵称不参与身份判定。
- 已有账号保留昵称快照；新账号使用基于 ID 的稳定显示名。
- 非 9 位 ID 和 OCR 漏位保护仍未实现，详见 `docs/account-id-only-scan-handoff.md`。

### 多轮任务运行稳定性

- 闹钟达到单场次数上限或上限为 0 时不再暂停，点击失败页“次へ”继续并等待 Auto 恢复；回合判定也不再因闹钟上限提前结束批次。
- 闹钟重赛点击后增加过渡保护期和新页面稳定性确认，避免旧失败页淡出帧导致二次点击。
- 后台线程或启动确认发生未预期异常时，控制状态进入 `failed`；会话保存失败原因、类型、检查点和堆栈，本轮 pending run 改为 `aborted`。
- `TaskSessionStatus` 支持 `failed`，`SCHEMA_VERSION = 8`，旧库可原地迁移。

### 技能说明省略

- 说明省略开关改为同一技能页内原地点击与稳定重拍，不再等待页面种类变化。
- 状态判断改为颜色优先、OCR 辅助：高绿色比例直接判 ON；OCR 提供 OFF/ON 明确语义；OCR 无结论时再用中性色基线判断 OFF；其余保持 UNKNOWN。

### 觉醒技能进化

- 角色觉醒技能进化页统一选择每个组的“進化しない”，支持滚动扫描同页双组和多组。
- 场景技能进化页保留原有逻辑。
- 指定因子后再次点击“育成完了”允许直接进入觉醒选择、觉醒确认或进化结果动画，不再误要求再次出现完成方式弹窗。

### 温泉事件

- `Task.Stop.HotSpringEvent` 已从预留改为启用，主模板为左上粉色“温泉旅行”标题条。
- OCR 辅助特征包括“温泉旅行”和 `SKIP OFF`。
- `HotSpringEventHandler` 连续点击两次 SKIP OFF，第一次后确认仍在温泉页，第二次进入超速跳过并等待离开页面，随后交回 Auto 等待。
- 当前本地素材包为 `uma-task-ui-2026.12.31.7`，包含 6 个模板、42 个点位、6 个区域，无预留停止点。

### 离线回放与诊断

- 多轮任务专用截图回放可重跑任务分类器并统计清单命中。
- 命令行支持 `scripts/offline_replay.py task-pages`；桌面诊断页提供“多轮页面回放”。
- 锚点探测在未命中时记录 `best_score`、`best_anchor_key` 和每个锚点分数。
- `scripts/diagnose_task_anchor.py` 可只读抓取当前游戏客户区并输出模板、OCR 和分类诊断。

### 运行记录生命周期与桌面单实例

- `RunRepository.commit()` 返回 `bool`，已终止记录不会被迟到的提交覆盖。
- 只有暂停会话拥有的 pending run 计入“待恢复运行”。
- 启动、停止、任务替换和退出时执行孤儿会话／运行收尾。
- 桌面端按数据库路径使用单实例互斥量。
- 详见 `docs/task-runtime-lifecycle-remediation-report.md`。

## 本地运行数据与源素材包

以下内容被 `.gitignore` 忽略，正常 `git add -A` 不会提交：

- `data/uma-assistant.sqlite3`：用户真实数据库；
- `data/logs/`、`data/screenshots/`、`data/exports/`；
- `data/shared/assets-pack/`，包括当前 `uma-task-ui-2026.12.31.7`；
- `data/reference-captures/`，包括 `uma-multiround` 和 `uma-hot-spring/hot_spring_event_client.png`；
- `.tmp_tests/`。

当前工作区依靠这些本地文件运行，功能验证也已完成。它们不会出现在 GitHub 的源码提交中：

- 不要在未确认仓库资产策略前使用 `git add -f` 提交数据库、日志、截图或完整游戏素材；
- 如果希望全新克隆可从零重建 `.7` 素材包，需要在提交前决定是否把必需的原始参考截图或裁剪模板放到受版本控制的 `resources/` 目录，并调整 `scripts/build_task_ui_pack.py` 的默认来源路径；
- 只提交源码与生成脚本时，新机器仍需按现有流程准备本地参考截图后再运行 `build_task_ui_pack.py`。

`data/catalog-assets/support-cards/` 是 `.gitignore` 明确放开的源码资源例外，目前有 575 张 PNG，共约 142 MB。提交前确认这批卡面资源确实需要进入仓库，并检查单个文件和总提交体积。

## 当前测试基线

本对话遵守快速测试约定，已执行的相关验证：

- `scripts/verify-fast.ps1 -Suite core`：最新 206 项通过；
- `scripts/verify-fast.ps1 -Suite core,service`：在觉醒最终改动前 301 项通过；
- `scripts/verify-fast.ps1 -Suite core,diagnostics`：203 项通过；
- `scripts/verify-fast.ps1 -Suite ui`：74 项通过（生命周期报告最新基线）；
- `scripts/verify-fast.ps1 -Suite service`：104 项通过（生命周期报告基线）；
- 素材包 `.7` 离线回放：旧 55 张归档 55/55 命中，现场温泉截图 `hot_spring_event / 1.00`；
- 说明省略颜色优先：归档和现场共 4 张 OFF/ON 截图读取正确；
- 真实觉醒双组截图可识别独立的“進化しない”选项及选中状态。

当前任务已进入准备提交推送的阶段，新对话应运行完整验证：

```powershell
.\scripts\verify.ps1
```

如果失败，使用 `-Detailed` 或定向测试定位，修复后先运行相关快速测试集；完整验证通过后再提交。不要跳过失败测试或使用 `--no-verify`。

## 建议的推送步骤

1. 阅读 `AGENTS.md` 和本交接文档，执行 `git status --short --branch`、`git diff --stat`、`git diff --check`。
2. 检查删除项、重命名和关键接口是否一致；重点核对 `TaskSessionStatus`、`RunRepository.commit()`、`HotSpringEventPage`、觉醒不进化流程和 schema v8。
3. 检查源码、测试、文档中是否包含本地绝对路径、API Key、数据库内容或用户账号隐私。
4. 确认 575 张支援卡 PNG 是否纳入本次提交；它们由 `.gitignore` 明确允许，但会显著增加仓库体积。
5. 运行完整 `scripts/verify.ps1`。
6. 审查暂存内容：

```powershell
git add -A
git status --short
git diff --cached --stat
git diff --cached --check
```

7. 确认没有暂存 `data/uma-assistant.sqlite3`、日志、实机截图、`.tmp_tests`、本地素材包或其他用户数据。
8. 提交并推送：

```powershell
git commit -m "feat: complete multi-round task workflow and runtime reliability"
git push origin main
```

不要强制推送。推送前确认远端没有新提交；如有，先审查并正常合并或变基。

## 仍未完成或后续单独立项

- 真实 Steam 会话的长时连续运行与会话恢复验证；
- `ALARM_REMATCH_FIRST` 独立页面分类尚未闭环，当前依赖 Auto 恢复后进入训练主页面；
- 继承编成 `recall_slot()` 坐标和滚动尚未标定；
- 竖屏素材与任务配置暂缓；
- 接续育成遇到未实现安全推进协议的页面时仍会暂停；
- 训练员 ID 非 9 位格式及 OCR 漏位多路一致性保护；
- App 多轮任务界面需要单独重新设计梳理，涉及字段／接口变动时建议另开对话；
- 结局技能预设绑定和启用是两个字段，当前主界面未显示“预设停用”提示，后续界面调整时应明确展示。

## 建议给新对话的提示词

> 阅读 `AGENTS.md` 和 `docs/source-repository-push-handoff.md`，再按文档读取必要报告。先审查当前分支、工作树和关键接口，确认本地被忽略的运行数据与源码资源边界，然后运行完整 `scripts/verify.ps1`。通过后完成暂存内容审查、提交并推送到 `origin/main`。不要强制推送，不要提交数据库、日志、实机截图或 API Key。
