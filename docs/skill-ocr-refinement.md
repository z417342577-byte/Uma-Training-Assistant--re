# 技能名称 OCR 细化与受控增量学习

本文记录多轮任务技能学习页的离线名称识别模块、运行边界、部署方式和验收结果。该模块只处理技能学习页的名称行；Windows OCR 仍负责页面分类、技能点、价格、按钮和 `○/◎` 状态判断。

## 运行结构

```text
SkillSelectionPageAdapter
  -> AlarmSkillCompactReader
  -> Windows OCR + 固定字符归一化 + 严格技能库精确匹配
  -> 仅严格匹配失败时
       -> WorkerSkillNameRefiner（JSON 行管道监督器）
       -> 独立 Python Worker 进程
       -> RapidOCR rec-only + 四分类符号 CNN
       -> 候选文本、符号概率、模型版本和耗时
  -> Reader 对全部候选再做精确匹配；唯一命中才采用，零命中或多命中均安全跳过
```

运行态已经移除旧的模糊匹配、目标技能集合唯一性兜底和 Windows OCR 局部名称重试。价格、技能点、按钮和 `○/◎` 状态仍由原 Windows OCR 链路负责；单个数字等不可信价格会被视为漏读并进入局部价格 OCR 回退。

固定字符归一化只折叠明确的历史 OCR 变体（`〇/●/◯ -> ○`、`カ -> 力`）；`各ウマ娘` 等季节系歧义文本不再自动映射为冬技能，而会安全拒绝。细化结果写入 `SkillOffer` 时使用技能目录规范名。

Worker 由主程序监督，主进程只使用标准库客户端，不导入 `rapidocr`、`onnxruntime` 或模型。Worker 启动时校验本地模型文件大小与 SHA256，限定 CPU 2 线程，按需启动，超时或连续失败后熔断并安全失败，长时间空闲后退出。模型缺失或哈希不匹配时 Worker 拒绝启动。

## 模型与校验

- 主体文字：本地 `japan_PP-OCRv4_rec_mobile.onnx`，显式传入本地 `Rec.model_path`，不触发模型下载。
- 符号模型：项目离线训练的 28×28 四分类 CNN，输出 `none / ○ / ◎ / ×`；ONNX 132,218 字节。
- 推理前只读取紧裁名称行右侧区域，使用主导背景色分离、UI 横条过滤和远距离离群图形过滤，再保持长宽比缩放。
- Worker 返回原始文本、去符号主体、预测符号、各符号概率、候选文本、文本置信度和符号置信度。Reader 会对候选逐个严格匹配；如果不同候选解析到不同技能，则拒绝采用。
- 资源清单固定在 `resources/ocr/skill_refiner_manifest.json`，包含 RapidOCR 与符号模型路径、大小、SHA256、类别顺序、阈值和许可证入口。

## 冻结集验收

测试集为 485 张真实技能页截图中的 1,937 个紧裁名称行，其中普通技能库样本 1,927 行，继承固有技能 10 行单独统计。

原始 `ground_truth_rows.json` 存在 24 条可见符号标注错误：人工复核按“OCR 输出相同的代表行”批量填写标签，把同组中的单圈与双圈统一成了代表行的标签。对 24 张原图逐行确认后，`reports/ocr-benchmark/symbol_label_corrections.json` 记录了修正；原始标签仍保留并可继续复算。

| 指标 | 结果 |
|---|---:|
| 普通技能严格命中（修正可见符号标注后） | 1,767 / 1,927（91.70%） |
| 普通技能严格命中（保留原始标注） | 1,743 / 1,927（90.45%） |
| 圈号行符号识别 | 208 / 213（97.65%） |
| 高置信度 `○/◎` 互换 | 0 |
| 错误技能锁定 | 0 |
| 库外继承固有技能行 | 10 行，错误锁定 0 |
| 符号模型热推理 P50 / P95 | 约 0.09 / 0.16 ms |

剩余未命中主体集中在 14 个形近字技能族（如 `迸る気迫`、`弧線のプロフェッサー`、`ハヤテ一文字`、`正々堂々`）以及 5 条右侧符号被画面或裁剪截断的样本。这些情况返回安全失败，不会映射到另一个普通技能。主体文字微调属于后续独立模型迭代；第一版上线验收由 RapidOCR + 符号模型完成。

## 受控增量学习

在线阶段只采集，不训练、不修改权重：

- `LearningCollector` 在严格匹配失败后异步保存紧裁 PNG 和元数据，按 PNG SHA256 去重，队列满时丢弃，不阻塞任务。
- 学习裁剪图和 `samples.sqlite3` 位于 `data/skill-ocr-learning/`，使用独立清理策略，不受普通截图 7 天保留期影响。
- 训练标签只来自可信技能库文本和游戏字体渲染，不采用 OCR 未确认预测作为标签。
- `skill_ocr_learning_pipeline.py` 依次执行目录/字体同步、合成训练集、符号 CNN 训练、ONNX 导出、真实 Worker 全链路批量回归、门槛判定和版本注册。
- 发布评测会分别在独立 Worker 进程中运行候选模型和当前活动模型，收集普通技能准确率、错误锁定、库外继承固有技能错误锁定、`○/◎` 互换、Worker 错误、冷启动、端到端 P95 和峰值内存，并比较延迟与内存退化。
- 默认只生成候选模型；传入 `--promote` 后，只有全部门槛通过才发布。`ModelRegistry` 同时更新模型文件、`skill_refiner_manifest.json` 中的路径、大小、SHA256 和版本，以及本地注册表；任一步失败都会恢复到发布前文件，不达标候选记录为 rejected。
- 回滚会同时恢复上一版本的模型文件和 Worker 清单；首次正式发布前会捕获当前模型作为 `baseline-*` 版本，确保没有已注册活动版本时也能回滚。
- 执行正式发布或回滚前必须确认多轮任务、OCR 测试和 Worker 均处于空闲状态；发布完成后的下一次任务会启动新 Worker 加载新清单。
- 目录同步把首次快照作为已知基线；后续新增技能若包含 RapidOCR 词表外的主体字符，会标记 `requires_vocab_expansion=true` 并直接阻止自动发布，`○/◎/×` 仍由符号模型负责。

## 配置与灰度

`AssistantSettings` 增加：

- `skill_ocr_refinement_mode`：`shadow`（默认）、`enabled`、`disabled`。
- `skill_ocr_learning_enabled`：默认开启只读样本采集。
- `skill_learning_retention_days`：学习样本保留天数，默认 180 天；独立策略另有 256 MiB 总量上限。

设置页的“常规与运行”页签提供同样的模式下拉框、本地样本采集开关和样本保留天数；保存“常规设置”时写入这些配置。

普通截图、运行日志和学习样本的完整触发时机、频率与测试检查方法见 [运行产物与图像清理策略](runtime-artifact-cleanup-policy.md)。后续测试对话不得把普通截图的增长归因于技能细化，也不得通过截图清理规则删除学习样本。

开发或灰度也可用环境变量 `UMA_SKILL_OCR_MODE` 覆盖模式。`shadow` 会调用 Worker 并记录候选、符号置信度和耗时，但不改变学习决策；`enabled` 才把唯一严格命中的细化结果写入 `SkillOffer`。事件包括 `task.skill_reader.name_refiner_applied / shadow / rejected / failed`，可用于灰度统计冷启动、P50/P95、调用量、未识别率、安全跳过率和误学习率。

实机灰度结束后可运行 `scripts/skill_ocr_gray_report.py <数据目录>\logs`，汇总调用数、候选采用率、安全跳过率、Worker 与端到端 P50/P95、符号置信度和模型版本分布。

## 多轮任务测试窗口交接

本节供新的多轮任务实机测试对话窗口直接使用。测试窗口开始前必须先阅读仓库根目录的 `AGENTS.md` 和 [运行产物与图像清理策略](runtime-artifact-cleanup-policy.md)，并检查 `git status`；工作树中可能同时存在其他任务的未提交改动，不得覆盖、回退或格式化无关文件。

### 1. 本轮测试目标

本轮测试验证“真实多轮任务”运行链路，不在测试期间训练或发布模型：

1. 先用 `shadow` 模式验证 Worker 能启动、识别、记录候选和安全跳过，且不改变学习决策；
2. 用事件日志和采集库确认 `○/◎` 符号、未识别行、拒绝原因、耗时和模型版本可追踪；
3. 影子阶段无错误锁定、无 Worker 熔断或异常重启后，再切换到 `enabled` 验证实际技能学习；
4. 验证普通截图与技能学习样本分别执行独立清理策略，且学习样本不会随普通截图到期而被误删；
5. 测试结束后把结论和证据保存到被忽略的 `reports/`，不要提交交接或分析文档。

### 2. 测试前检查

在仓库根目录执行：

```powershell
git status --short
scripts\verify-fast.ps1 -Suite core,scanner,service
$env:PYTHONPATH = Join-Path (Get-Location) "src"
& .venv\Scripts\python.exe -X utf8 scripts\skill_ocr_worker_selfcheck.py `
    --manifest resources\ocr\skill_refiner_manifest.json
```

自检入口会自动切换到已配置的 Worker Python，因此基础 `.venv` 不需要安装 `requests`、`rapidocr` 或 `onnxruntime`。如果找不到 Worker Python，脚本会明确退出并提示先准备 Worker 环境。

Worker 解释器按以下顺序查找：

1. 环境变量 `UMA_SKILL_OCR_WORKER_PYTHON`；
2. `runtime\ocr-worker\Scripts\python.exe`；
3. 当前开发工作区兼容入口 `runtime\ocr-bench\rapid\Scripts\python.exe`。

正式发布环境不能依赖开发基准环境，必须先通过 `scripts\setup_ocr_worker_env.ps1` 准备 Worker，或使用 `scripts\build_ocr_worker_release.ps1` 生成并部署独立 Worker 运行包。

自检必须返回 `"ok": true` 和 `"network_disabled": true`。如果模型文件缺失或 SHA256 不匹配，应先修复 Worker/模型部署，不进入实机步骤。

### 3. 运行模式与开关

设置路径：助手设置 → 常规与运行 → “技能名称 OCR 细化”。

- `仅严格匹配（关闭细化）`：不启动 Worker，只使用 Windows OCR 和严格技能库匹配。
- `影子记录（不改变学习决策）`：启动 Worker，记录候选、置信度、符号和耗时，但 `SkillOffer` 仍使用原严格匹配结果。
- `启用本地细化（灰度通过后）`：Worker 候选经 Reader 再次精确匹配且唯一时才改变技能 ID 和名称；歧义、低置信度、超时或异常均安全跳过。

“采集未识别和低置信度样本（仅本地保存，不训练）”是独立开关。运行态只采集样本，不训练、不修改模型权重；离线训练和发布只能通过独立学习流水线执行。

环境变量 `UMA_SKILL_OCR_MODE` 会覆盖设置页中的模式。使用界面切换模式时，先确认该环境变量未设置：

```powershell
Remove-Item Env:UMA_SKILL_OCR_MODE -ErrorAction SilentlyContinue
```

### 4. 影子模式实机步骤

1. 在设置页选择 `影子记录（不改变学习决策）`，勾选本地样本采集并保存；
2. 启动至少一轮包含技能学习页的多轮任务，并让页面同时出现普通技能名称、`○/◎` 技能和至少一个 Windows OCR 无法严格命中的名称；
3. 观察任务是否正常完成，不因 Worker 启动或失败而卡住；
4. 检查事件日志确认出现 `task.skill_reader.name_refiner_shadow / rejected / failed`，且没有反复的 `task.skill_refiner.initialization_failed`；
5. 检查采集器和采集图片已生成，重复帧不应重复增加同一图片；确认样本位于 `data\skill-ocr-learning\`，在存储页显示为独立的“技能学习样本”；
6. 运行灰度汇总脚本：

```powershell
& .venv\Scripts\python.exe -X utf8 scripts\skill_ocr_gray_report.py `
    data\logs --output reports\skill-ocr-gray-report.json
```

如果数据目录通过 `UMA_ASSISTANT_DATA_DIR` 或 `UMA_ASSISTANT_APP_ROOT` 改到了其他位置，把命令中的 `data\logs` 替换为实际日志目录。

影子阶段通过条件：

- Worker 自检和真实启动成功，模型版本与资源清单一致；
- 无错误技能锁定，影子候选不改变任何学习决定；
- `○/◎` 没有高置信度互换；无法确认的行进入 rejected/failed 并安全跳过；
- Worker 在首次冷启动后不频繁重启、不触发熔断；
- 日志记录 Worker 耗时、端到端耗时、符号置信度、质量标记和模型版本；
- 采集库和图片目录可读，重复图片已去重；
- 普通截图与学习样本清理策略保持分离：超过普通截图保留期但未超过学习样本保留期的裁剪图仍被保留；
- 任务价格、技能点、按钮状态和页面推进仍由原 Windows OCR 链路正确处理。

### 5. 启用本地细化实机步骤

只有影子阶段全部通过后才执行：

1. 切换为 `启用本地细化（灰度通过后）` 并保存；
2. 再次运行多轮任务，优先覆盖普通名称、单圈 `○`、双圈 `◎`、已拥有技能、按钮禁用和 OCR 未严格命中的技能行；
3. 确认事件中出现 `task.skill_reader.name_refiner_applied`，候选唯一匹配后学习的是正确技能，未识别行不会点击错误目标；
4. 检查真实学习结果、技能点消耗和升级目标；
5. 重新生成灰度汇总报告并保存到 `reports/`。

启用阶段通过条件：

- 实际学习/升级的技能与画面名称一致，错误技能锁定为 0；
- `○` 与 `◎` 不互换，圆圈状态判断保持正确；
- 歧义、低置信度、截断符号和 Worker 异常均安全跳过；
- Worker 热调用不接近请求超时阈值，端到端 P95 不持续触发 2.5 秒超时；
- 无持续内存增长、进程泄漏或任务结束后仍残留 Worker；
- 原有多轮任务页面推进、账号、支援卡、库存和导航流程无回归。

### 6. 失败处理与回退

出现以下任一情况，立即切回 `影子记录`，必要时切到 `仅严格匹配`：

- 错误技能锁定或 `○/◎` 互换；
- Worker 初始化失败、反复崩溃、频繁熔断或请求持续超时；
- 采集器或事件日志阻塞任务；
- 普通截图清理误删学习样本，或学习样本清理误删普通截图；
- 设置页修改模式后行为不符合环境变量/设置优先级；
- 任务出现价格、技能点、按钮状态或页面推进回归。

回退后保留 `data\logs\events.jsonl*` 和 `data\skill-ocr-learning\` 现场，记录问题发生时间、任务、模式、画面名称、预期技能和实际事件；不要原地修改模型或放宽匹配条件。

### 7. 测试窗口交付结果

测试窗口最终应输出一份保存在 `reports/` 的本地记录，至少包含：

- 测试日期、工作树状态、运行模式和 Worker 解释器路径；
- 模型版本、Worker 自检结果和 `verify-fast.ps1` 结果；
- 影子阶段和启用阶段的调用数、采用/跳过率、错误锁定数、`○/◎` 互换数；
- Worker 与端到端 P50/P95、冷启动耗时、重启/熔断次数和内存观察；
- 采集样本数量、图片目录、事件日志路径；
- 清理策略验证结果，包括 `maintenance.retention_cleanup` 事件、普通截图与学习样本的实际保留/删除结果；
- 每个失败样本的时间、任务、OCR 候选、符号概率和实际画面；
- 是否建议保持 `shadow`、切换 `enabled` 或回退 `disabled`。

## 本地资源与发布

- 主程序便携包包含 `resources/ocr` 清单、两个 ONNX 模型、许可证和固定依赖清单，不包含 Worker Python 环境。
- `packaging/uma_assistant.spec` 已同步加入 `resources/ocr`，并继续从主程序中排除 `onnxruntime` 与 `rapidocr`。
- `scripts/setup_ocr_worker_env.ps1` 从锁定依赖创建 `runtime/ocr-worker` 并运行离线自检。
- `scripts/build_ocr_worker_release.ps1` 单独构建 `ocr-worker-runtime-<version>.zip`，避免 Worker 依赖意外进入主程序便携包。
- `scripts/skill_ocr_worker_selfcheck.py` 在禁网状态下校验文件哈希、启动 RapidOCR/ONNX Runtime 并完成一次识别。

## 验证命令

```powershell
scripts\verify-fast.ps1 -Suite core,scanner,service
$env:PYTHONPATH = Join-Path (Get-Location) "src"
& .venv\Scripts\python.exe -X utf8 scripts\skill_ocr_worker_selfcheck.py
& .venv\Scripts\python.exe -X utf8 scripts\skill_ocr_worker_benchmark.py `
    --candidate-model resources\ocr\models\symbol\symbol-cnn.onnx `
    --candidate-version symbol-cnn-v1 `
    --output runtime\ocr-learning\worker-benchmark.json
runtime\ocr-bench\rapid\Scripts\python.exe -X utf8 scripts\skill_ocr_benchmark.py --symbol-model resources\ocr\models\symbol\symbol-cnn.onnx --corrections reports\ocr-benchmark\symbol_label_corrections.json --output runtime\ocr-learning\benchmark.json
```
