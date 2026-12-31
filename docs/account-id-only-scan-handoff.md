# 账号扫描改为“仅按训练员 ID 识别”交接说明

## 文档用途

本文用于在新对话中继续优化助手内所有需要识别游戏账号的功能。

多轮任务此前针对“训练员 ID 正确，但昵称 OCR 截断”完成了一次局部修复；当时其他功能仍混用训练员 ID、昵称和昵称差异确认。本文的目标是把所有账号识别入口统一为：**训练员数字 ID 是唯一身份依据，昵称只作为可选显示信息，不参与账号判定。** 该旧边界统一改造现已完成，状态见下一节。

## 当前实施状态

本文描述的旧边界已按统一 ID-only 方案完成修复，当前源码状态如下：

- `AppService.identify_account_by_trainer_id()` 是统一账号识别入口；旧方法保留为兼容包装。
- 任务启动、当前配置扫描、自动支援卡扫描、自动马娘卡扫描、手动资料页识别和手动绑定均不再因昵称缺失或昵称差异中止、暂停或弹出确认框。
- 已有账号按训练员 ID 匹配并保留原昵称；新账号默认使用基于 ID 的稳定显示名，自动扫描不写入低可靠 OCR 昵称。
- 账号选择与任务归属核对只比较 `account_id`；昵称仅用于界面显示和诊断日志。
- 已补充身份解析及多轮任务、当前配置扫描、库存扫描、手动绑定相关回归测试。
- 最近一次快速验证：`scripts/verify-fast.ps1 -Suite service,scanner` 153 项通过，`-Suite ui` 66 项通过。未运行完整 `scripts/verify.ps1`。

当前仍待处理的边界与本文旧边界无关，但会影响后续账号识别：

- 资料页识别、训练员 ID 规范化和资料页分类仍假定 9 位数字，尚未支持其他位数。
- 尚未实现多路 OCR 一致性和前后缀冲突拦截；在放宽 ID 位数前必须补齐，避免 OCR 漏位把同一账号误判为另一个较短账号。

下文“本轮统一改造前的局部修改”和“统一改造前存在的边界”仅作为历史背景保留，不代表当前源码状态。

## 问题背景

实机个人资料页中，账号库保存的昵称是：

```text
示例训练员名称
```

Windows OCR 对同一资料页只识别出：

```text
示例训练
```

同时训练员数字 ID 被完整识别，并与账号库记录完全一致。旧逻辑要求昵称必须完整相等，因此虽然 ID 已唯一匹配，仍然返回 `confirmation_required`，导致多轮任务暂停。

问题不是同一账号发生改名，而是昵称 OCR 不稳定。继承因子、支援卡事件和游戏画面变化也可能造成昵称截断、漏字或符号差异。

## 本轮统一改造前的局部修改（历史记录）

### 统一改造前已完成的内容

`AppService.identify_task_runtime_account()` 已加入训练员 ID 优先逻辑：

- 训练员 ID 去除格式字符后只保留数字。
- 按训练员 ID 查找已有账号。
- 如果已有账号和昵称不同：
  - 不再返回 `requires_confirmation`；
  - 将已有账号设为当前运行账号；
  - 返回 `matched`；
  - 保持账号库中的原昵称，不使用截断的 OCR 结果覆盖；
  - 写入 `account.task_identity_matched` 日志，记录原昵称、OCR 昵称和 `nickname_retained=true`。

该入口已经用于：

- `AppService.build_task_runtime()` 创建多轮任务运行时；
- `AppService.run_task_startup()` 的启动账号确认；
- `TaskAttachContextStartup` 在接续游戏内育成时直接复用当前已登记账号，不再次导航到资料页。

相关回归测试集中在：

- `tests/test_account_identification.py`
  - `test_task_runtime_accepts_same_trainer_id_with_truncated_ocr_nickname`
- `tests/test_task_startup.py`
  - `test_startup_uses_unique_trainer_id_when_profile_nickname_is_truncated`

### 统一改造前存在的边界（现已在主代码修复）

这次修改是局部修复，还没有把所有账号扫描统一为严格的 ID-only：

1. `TaskStartupWorkflow` 在调用账号识别前仍然要求 `read.trainer_name` 非空；
2. `identify_account()` 默认仍会对已有 ID 的昵称差异返回 `confirmation_required`；
3. 当前配置扫描、库存扫描、自动资料库扫描和“已育成殿堂”扫描仍要求昵称非空；
4. 这些扫描仍会调用 `identify_and_register_account()`，收到 `confirmation_required` 后中断；
5. 运行状态页手动绑定仍会弹出“昵称不一致”确认框；
6. `AccountIdentificationWorkflow` 的步骤文案和接口语义仍写成“读取训练员 ID 和昵称并确认”。

新对话需要完成统一改造，不能再让某个调用方继续要求昵称。

## 目标规则

所有账号扫描统一采用以下规则。

### 身份判定

- 必须成功识别训练员数字 ID。
- 昵称为空、截断、漏字、符号不同、改名，均不影响身份确认。
- ID 相同即同一个账号。
- ID 无法识别、格式明显异常或 OCR 结果不稳定时暂停并重试，不能用昵称兜底匹配。
- 不提供“仅根据昵称绑定账号”的自动流程，避免两个不同账号使用相同昵称时串号。

### 昵称处理

- 昵称只用于界面显示和诊断日志，不参与身份判定。
- 已有账号的昵称快照不被自动 OCR 结果覆盖。
- 自动扫描发现新账号时，如果没有经过用户确认的昵称，使用基于 ID 的稳定显示名，例如：

```text
训练员 0148
```

其中数字取训练员 ID 末四位；如果显示名冲突，再附加完整 ID 片段。

- 用户手动编辑并确认昵称时，可以保存为显示名；自动扫描不能把低置信度 OCR 昵称写入账号库。

### 当前账号

- 识别到唯一训练员 ID 后，将对应账号设置为 `current_account`。
- 扫描某个已选账号或某轮任务所属账号时，只比较解析出的 `account_id` 是否一致。
- 不因昵称不同而询问是否继续。

### 失败策略

只有以下情况允许暂停或失败：

- 没有进入个人资料页；
- 训练员 ID 为空；
- ID 格式校验失败；
- ID 无法稳定复现或 OCR 置信度不足；
- 页面导航失败；
- 数据库创建或查询失败。

昵称识别失败不能作为扫描失败原因。

## 推荐统一接口

建议在 `AppService` 中建立一个统一入口，例如：

```python
def identify_account_by_trainer_id(
    self,
    trainer_id: str,
    observed_trainer_name: str = "",
    *,
    confirmed_display_name: str = "",
    create_if_missing: bool = True,
) -> AccountIdentityResult:
    ...
```

建议行为：

```text
规范化 trainer_id
  → 空或格式无效：返回 paused
  → 按 trainer_id 查账号
      → 已存在：返回 matched，保留原昵称，设置 current_account
      → 不存在且 create_if_missing：
          使用 confirmed_display_name
          或 observed_trainer_name 对应的安全显示名
          或“训练员 <ID末四位>”
          创建账号并返回 created
      → 不存在且禁止创建：返回 paused
```

保留旧接口作为兼容包装，但内部不再让昵称差异返回 `confirmation_required`。建议逐步废弃以下分裂入口：

- `identify_task_runtime_account()`
- `identify_and_register_account()` 的 `confirm_mismatch` 分支
- 扫描流程中单独编写的昵称判断

最终只保留一个账号识别策略，避免多轮任务、库存扫描和其他功能再次出现不同判定。

## 需要修改的调用入口

| 功能 | 当前入口 | 需要调整 |
|---|---|---|
| 多轮任务启动确认 | `TaskStartupWorkflow.run()`、`AppService.run_task_startup()` | 移除“训练员昵称识别失败”暂停条件；只检查 ID；昵称可为空 |
| 多轮任务后台运行时 | `AppService.build_task_runtime()`、`identify_task_runtime_account()` | 改调统一 ID-only 接口；接续模式继续直接复用 `current_account` |
| 当前配置扫描 | `run_current_configuration_scan()` | 重试条件从“page 且 ID 且昵称”改为“page 且有效 ID”；删除昵称非空检查和 `confirmation_required` 中断 |
| 支援卡、马娘卡、殿堂扫描 | 自动库存扫描账号确认段 | 同上；身份只比较 `account_id`，不使用昵称 |
| 育成完成后自动殿堂扫描 | 自动完成扫描账号确认段 | 同上；当前账号与任务所属账号只按 ID 对应关系核对 |
| 手动打开资料页并识别 | `open_profile_and_read()`、运行状态页账号区域 | 允许只显示并登记 ID；昵称可以为空；删除昵称不一致确认框 |
| 手动账号绑定 | `_bind_account()`、`identify_and_register_account()` | 昵称字段改为可选；提示文案改为“按训练员 ID 确认”；不因昵称不同弹窗 |
| 账号登记流程说明 | `account_identification_steps()` | 步骤改为“读取训练员 ID；识别昵称仅用于显示” |

## 兼容性和数据迁移

- 不需要数据库结构迁移；现有 `accounts.account_id`、`trainer_id`、`trainer_name`、`display_name` 可以继续使用。
- 有 `trainer_id` 的历史账号：始终按 ID 匹配。
- 没有 `trainer_id` 的旧账号：不能用自动昵称匹配强行绑定；需要用户手动输入 ID 后完成一次绑定。
- 历史重复显示名不参与自动身份选择。
- 新账号使用 ID 生成显示名时，继续遵守 `display_name` 唯一约束。

## 本轮实施顺序（已完成）

1. 在 `AppService` 实现统一 ID-only 识别函数和对应事件日志。
2. 保留旧方法作为兼容包装，先让所有自动扫描改调新入口。
3. 修改 `TaskStartupWorkflow`：不再要求 `trainer_name` 非空。
4. 修改当前配置扫描、库存扫描、自动资料库扫描和自动殿堂扫描。
5. 修改运行状态页“打开资料页并识别”和手动绑定流程，移除昵称不一致弹窗。
6. 更新 `AccountIdentificationWorkflow` 的步骤说明与日志字段。
7. 统一测试后删除不再使用的 `confirm_mismatch` 自动扫描分支。

## 本轮已补充的测试

### 身份解析

- ID 相同、昵称相同 → `matched`。
- ID 相同、昵称被截断 → `matched`，保留原昵称。
- ID 相同、昵称完全不同 → `matched`，不弹确认。
- ID 相同、昵称为空 → `matched`。
- ID 不存在、昵称非空 → 新建账号，使用 ID 稳定显示名，不让自动 OCR 昵称成为身份来源。
- ID 不存在、昵称为空 → 新建账号，显示名为“训练员 <ID末四位>”。
- ID 为空、昵称与已有账号相同 → 暂停，不能按昵称绑定。
- ID 格式异常 → 暂停。

### 各入口

- 多轮任务启动资料页昵称为空仍可完成账号确认。
- 当前配置扫描不会再出现“昵称识别失败”。
- 库存扫描和自动资料库扫描不会因昵称差异返回 `confirmation_required`。
- 自动殿堂扫描只核对 `account_id`。
- 手动绑定不再出现昵称不一致确认框。
- 两个账号拥有相同昵称但不同 ID 时不会互相匹配。

## 本轮验收标准（旧边界均已满足）

- 代码中不再存在因 `trainer_name` 为空或与历史昵称不同而中断账号扫描的分支。
- 所有自动账号扫描共享同一 ID 解析策略。
- 昵称只出现在显示、日志和手动编辑用途中。
- 训练员 ID 缺失或无效时仍安全暂停，不通过昵称猜测账号。
- 相关测试覆盖多轮任务、当前配置扫描、库存扫描、自动资料库扫描、自动殿堂扫描和手动绑定。

## 新对话建议提示词

可将下面内容直接作为新对话任务描述：

> 阅读 `docs/account-id-only-scan-handoff.md`。把助手 App 内所有账号扫描统一改为“只按训练员 ID 识别”。昵称仅作为可选显示信息和诊断日志，不参与身份判定、不触发昵称不一致确认，也不能因为昵称截断、为空或不同而中断扫描。优先复用多轮任务中的 `identify_task_runtime_account()` 思路，在 `AppService` 建立统一 ID-only 接口，然后改造任务启动、当前配置扫描、库存扫描、自动资料库扫描、自动殿堂扫描、运行状态页手动识别与绑定流程。按文档中的测试矩阵补充测试，只运行相关快速测试集。
