# 赛马娘育成助手

面向《赛马娘 Pretty Derby》日语服的 Windows 桌面育成监督助手。项目以“设备连接、画面识别、资料库、多轮任务、日志与截图回放”为核心，当前仓库是可持续开发的工程首版。

完整产品规格见 [赛马娘育成助手项目方案预览_v0.3.md](赛马娘育成助手项目方案预览_v0.3.md)。

## 当前状态

当前版本为 `0.2.0` 开发版，已经具备可运行的核心工程：

- SQLite 账号隔离、任务版本、体力库存、目录版本、审计事件与 `pending → committed / aborted` 运行记录；任务会话支持 `running`、`paused`、`completed`、`stopped`、`failed` 终态，数据库结构版本为 8，旧库可原地迁移。
- 可插拔 `DeviceBackend` 注册表及能力模型。
- Steam PC 的 Win32 窗口发现、客户区捕获、普通坐标归一化、点击、拖动、滚轮、长按和 Unicode 文本输入。
- DMM、MuMu、Android scrcpy、雷电、ADB 采集、Mac PlayCover 的预留注册槽位。
- 闹钟技能、结局技能、觉醒不进化策略、指定因子、再获得因子、因子评分、赛程冲突、体力恢复道具决策与验证引擎。
- 确定性页面识别共识引擎：标题证据、结构证据、阈值、稳定帧和歧义暂停。
- Windows 原生日文 OCR：资料页训练员 ID 整页识别、昵称区域裁剪放大识别；未知或低置信度时可交给视觉大模型辅助解析。所有自动账号扫描统一以训练员数字 ID 作为唯一身份依据，昵称只用于显示和诊断，不因昵称为空、截断或变化阻断识别。
- 事务式运行环境升级、中断恢复、Windows Job Object 辅助类和防 `cv2.pyd` 占用覆盖约束。
- 轻量引导安装器：发布清单、断点续传、SHA-256、安全解压、暂存目录、自检与版本切换。
- Tk 桌面界面：总览、多轮任务、编成方案、设备、体力库存、目录资料库、运行状态、运行诊断和助手设置；任务可新建命名、重命名、删除，并可直接复用已保存任务以接续育成方式启动。
- 游戏窗口客户区调整：默认保持当前窗口，设置页可保存当前尺寸、显式应用 `1600×900`／`1366×768` 等目标尺寸并恢复原窗口状态；扫描或任务运行期间拒绝调整，多轮任务始终以实际客户区建立视口基线。
- 桌面单实例：按规范化数据库路径持有本机互斥量，同一数据目录不会并行启动多个交互式助手；启动、停止、任务替换和退出时对账并收尾遗留会话与运行记录，总览“待恢复运行”只统计暂停会话拥有的 `pending` 记录。
- 设置页按“常规与运行、AI 模型、游戏与账号、运行环境”四页签组织；支持服务商预设、模型列表测试、DPAPI 加密 API Key 与用途开关。
- 用量页统计今日、本月、按模型和最近调用的输入／输出／总 token；存储空间页按截图、日志、缓存、报告、导出和数据库统计占用并支持安全清理。
- UI 使用浅色暖色侧栏、统一卡片、圆角页签与图标导航。
- 所有分页图像界面统一使用共享的 `PagedThumbnailService + FixedCardPool`：卡片控件固定复用，文字内容在一次界面绘制周期内原子替换，图片作为第二阶段由单后台线程解码补齐；技能卡片使用固定尺寸的单 Canvas 绘制，避免几十个子控件重新布局造成白屏闪烁。磁盘缓存保留缩放后的 PNG，内存 LRU 最多缓存 90 张缩略图，并在当前页稳定后空闲预加载相邻页。支援卡网格和闹钟／结局技能选择器已经接入；后续新增的分页图像功能继续复用同一组件。
- 页面与卡片滚动统一使用 `CoalescedCanvasScroll`：滚轮输入在 8 ms 窗口内合并，滚动条快速拖动在 16 ms 内只保留最新目标位置，均按 24 px 滚动单位移动；位移后同步完成 Tk 空闲重绘，并在 Windows 下对 Canvas 及全部子控件触发原生 `RedrawWindow`，避免高频滚轮或拖动滚动条时留下旧帧拖影。外层页面、任务表单、支援卡网格和技能选择器共用这一实现。
- 预设编辑器统一适配小屏幕：弹窗宽高限制在可用工作区内，较长内容放入可滚动主体，保存、确认和关闭操作固定在底部；育成马娘选择完成后主按钮收缩为只显示头像，打开选择列表时仍保留名称与皮肤信息。
- 多轮任务页只保留基础配置，不选择账号，也不再提供支援卡编成 ID、种马继承方式、编成页面或编成栏位；支援卡继续保留“支援卡编成已手动完成”标记，种马准备固定沿用当前组合。新建任务在保存或启动时通过对话框设置名称，已保存任务可重命名、删除，或直接以接续育成方式复用同一任务启动，原有闹钟、结局技能与继承因子方案会一并保留。育成马娘选择完成后，表单仅显示所选头像。最大轮数和单场闹钟上限使用可直接输入并带上下调整按钮的数值框，并传入任务运行模块判断。
- “开始方式”支持从主页准备一轮新育成，或接续游戏内正在进行的育成。接续模式复用助手当前运行账号，不执行返回主页导航；它会定位育成主画面的 Auto／おまかせ入口并确认默认方案，遇到没有 Auto 入口的已标定页面时只执行页面适配器明确允许的安全推进动作。
- 账号登记是独立只读流程，不要求存在运行任务：运行状态页可直接识别／登记当前账号，编成方案自动使用该账号进行库存扫描和编成配置。
- “编成方案”模块：包含“马娘卡”“比赛日程”“比赛与技能预设”和“技能与继承因子预设”页签。支援卡编成与种马编成不再单独占页，统一整合进“技能与继承因子预设”；旧账号库存、比赛定义与三年日程预设、手动新增、JSON 资料包导入和扫描入口继续保留。已取消“扫描已有殿堂库”入口及公共自动扫描；育成完成后登记当前新种马的独立流程继续保留。“马娘卡”页签提供“一键清理库数据”，经确认后只删除当前账号的已拥有马娘记录并重建其指纹索引，保留其他账号、支援卡与殿堂数据。
- 比赛日程页按游戏内三年日历组织：顶部“第一年／第二年／第三年”按钮切换年份，每年展示 12 个月，每个月上下各有一个“上半月／下半月”预约栏位；点击栏位打开比赛预约弹窗，自动只列出该年月和上下半月开放的可预约比赛，并可按级别与关键字继续筛选、预约或清除当前栏位。内置离线比赛库来自 U-Tools 的 Junior／Classic／Senior 赛程页，共 317 场比赛定义和 424 条年度开放记录；保存时写入该年该半月的比赛 ID。
- “比赛与技能预设”页签绑定已保存任务，维护比赛日程、训练员能力、单场闹钟上限、多轮上限和体力补充；闹钟技能、结局技能和继承因子三类方案移入“技能与继承因子预设”页签，继续使用账号级下拉选择与独立管理编辑器。闹钟方案保存技能顺序和 Lv5/Lv4 偏好；面对当前没有可勾选学习技能的情况会正常跳过技能页并继续重赛，不把素材波动当作任务故障。单场上限用尽或设置为 0 后不再暂停任务，失败结果页会点击“次へ”继续流程并自动恢复局内 Auto；该上限也不会导致后续轮次提前结束。结局方案保存一级至四级处理顺序、学习／进阶关系与技能点预留；继承因子预设保存白色因子优先级、最低数量／等级、粉绿蓝星级要求、完成策略和可选指定因子。
- “技能与继承因子预设”页签提供“扫描当前配置”：先按当前页面判断右侧菜单是否存在；处于 `home_menu` 等带常驻右侧菜单的页面时不做多余返回，直接点击个人资料入口确认当前登录账号，若处于种马编成等右侧已切换为因子栏、菜单关闭的准备页面，则先点击主页退出准备流程后再进入个人资料。确认账号后返回主页或 `home_menu` 状态并点击育成；场景选择页直接点击“次へ”沿用当前显示的剧本，育成马娘选择页直接点击“次へ”沿用默认选中的皮肤，随后进入种马编成页。种马页先读取右侧“因子一覧”的 1 人目页签，在红框列表区域内持续向上拖动，用感知哈希与缩小灰度图差值过滤捕获噪声，连续两次确认未发生真实滚动后判定到底，再点击上方“2 人目”页签按相同方式扫描；未确认到底时不标记完整。每个页签仅取首屏顶部亲本头像与本地马娘头像目录匹配，写入真实马娘名、皮肤与头像，不匹配祖亲头像；扫描亲本同时写入殿堂列表，单击头像卡片可选中条目并在“删除选中殿堂”中删除，双击查看因子详情。支援卡不再从游戏页面单独扫描，直接读取助手内已保存并在当前编成编辑器中选中的支援卡方案，避免额外进入游戏支援卡页面。
- 闹钟技能与结局技能的“从技能库添加”共享同一可学习范围筛选：可分别勾选当前育成马娘的自带／觉醒技能、当前皮肤马娘角色通用事件与皮肤专属事件提供的技能、当前编成支援卡携带技能（练习提示技能与可触发事件技能）、两名亲本及四名祖亲白色通用因子对应的技能、当前任务所选育成剧本事件提供的技能；默认只显示当前配置可学技能，也可切回完整技能库。马娘事件、剧本事件和支援卡事件分别按卡号、剧本和卡号独立保存，因此切换马娘皮肤或剧本会得到不同的可学技能集合。技能选择窗口继续使用双列卡片显示本地图标、名称、技能点价格、效果说明和 `<...>` 限制条件，支持分页、多选和来源过滤。离线事件技能补充库位于 `resources/catalog/event-skill-references.json`，覆盖 575 张支援卡、278 张育成马娘卡和 15 个剧本，由 `scripts/fetch_event_skill_references.py` 生成。
- “运行状态”统一控制页：支援卡、马娘卡扫描和育成任务都在同一页面显示运行中／已暂停／停止中及耗时，只保留一套“暂停、继续、停止”按钮；暂停在下一个点击／截图／模型调用检查点生效，停止阻止后续游戏操作并保留现场。
- 多轮任务由唯一 `MultiRoundTaskOrchestrator` 驱动，页面观察器、分类器、强类型页面适配器与业务处理器分别覆盖训练准备、训练员能力默认确认、TP 恢复、闹钟重赛、结局技能、指定因子、觉醒与剧本技能进化、再获得因子、结算推进、回合转换和温泉事件。角色觉醒页统一逐组选择“進化しない”；温泉事件命中后连续点击两次 `SKIP OFF` 进入超速跳过并交回 Auto 等待；未标定或异常页面保持安全暂停。

整体工程状态基线见 [docs/implementation-status.md](docs/implementation-status.md)，多轮任务的最新进度见 [docs/multi-round-task-next-conversation-handoff.md](docs/multi-round-task-next-conversation-handoff.md) 与 [docs/multi-round-task-ui-optimization-report.md](docs/multi-round-task-ui-optimization-report.md)。多轮任务现已具备页面级自动流程和离线回放，但仍需在真实 Steam 会话中完成长时间连续运行与恢复验证；`ALARM_REMATCH_FIRST`、竖屏素材、非 9 位训练员 ID 与 OCR 多路一致性保护尚未完成，缺少标定数据的页面会安全暂停。

按方案章节逐项核对的矩阵见 [docs/v0.3-conformance.md](docs/v0.3-conformance.md)。部分条目保留了早期里程碑的缺口说明；最新实现以当前源码、测试和专项报告为准。

便携构建链已在隔离目录完成引导 EXE、安装 EXE、运行时包、发布清单、版本说明、SHA-256 以及安装、下载校验、切换、账户创建和卸载的端到端验收。当前源码资源包含 575 张支援卡卡面、111 个技能图标和 278 张马娘头像，并随运行时包和安装包分发。

## 平台状态

| 平台 / 连接方式 | 当前状态 |
|---|---|
| Steam PC | 已实现 Win32 基础后端；页面级自动操作等待识别器标定 |
| Windows · DMM | 已注册为预留接口，可出现在设置页，不能启动任务 |
| MuMu 模拟器 | 已注册为预留接口，可出现在设置页，不能启动任务 |
| Android scrcpy、雷电、ADB、Mac PlayCover | 仅保留扩展槽位 |

预留后端不会返回伪造设备，也不能被保存为有效启动目标。

## 运行环境

- Python 3.10 及以上。
- 桌面界面、数据库、OCR 与任务控制继续使用 Python 标准库；图像分析使用 `numpy`、`opencv-python-headless` 和 `pillow`，定义在 `pyproject.toml` 的核心 `dependencies` 中。
- 打包依赖定义在 `build` extra 中。

开发环境启动桌面应用：

```powershell
.\start.ps1
```

也可以直接双击 `start.cmd`。`start.cmd` 会隐藏 PowerShell 并在后台启动由 `.venv` 管理的桌面界面，适合日常使用；`start.ps1` 适合在终端中查看输出和调试。

源码启动脚本会依次执行：

1. 读取 `UMA_PYTHON` 环境变量指定的 Python（如已设置）。
2. 复用项目 `.venv\Scripts\python.exe`。
3. 查找 `uv` 管理的 Python 3.10+、标准 Python 安装目录和可用的 `py`／`python` 命令。
4. 忽略无法执行的 Windows Store `WindowsApps\python.exe` 占位别名。
5. 没有 `.venv` 时用找到的 Python 3.10+ 自动创建隔离环境。
6. 检查 NumPy、OpenCV headless 和 Pillow；首次缺失时自动安装到 `.venv`，之后直接复用。
7. 验证 Python 版本、`tkinter` 和 `sqlite3`，设置 UTF-8 与 `PYTHONPATH` 后启动。

常用源码启动命令：

```powershell
.\start.ps1 -ShowEnvironment
.\start.ps1 -Doctor
.\start.ps1 -Mode cli devices
.\start.ps1 -Mode cli scan-devices steam_pc
.\start.ps1 -Recreate
```

如果系统找不到完整 Python，可显式指定：

```powershell
$env:UMA_PYTHON = "C:\Path\To\Python310\python.exe"
.\start.ps1 -Recreate
```

## 命令行

```powershell
$env:PYTHONPATH = "$PWD\src"
.\venv\Scripts\python.exe -m uma_assistant doctor
.\venv\Scripts\python.exe -m uma_assistant devices
.\venv\Scripts\python.exe -m uma_assistant scan-devices steam_pc
.\venv\Scripts\python.exe -m uma_assistant accounts add "测试账号"
.\venv\Scripts\python.exe -m uma_assistant catalog status
.\venv\Scripts\python.exe -m uma_assistant visual-index status
.\venv\Scripts\python.exe -m uma_assistant visual-index rebuild
```

目录数据包示例位于 [docs/catalog-package-example.json](docs/catalog-package-example.json)。导入必须先生成差异预览并显式确认。

## 测试

完整验证默认使用精简输出，通过后才显示最终统计；需要逐项测试名称时附加 `-Detailed`：

```powershell
.\scripts\verify.ps1
.\scripts\verify.ps1 -Detailed
```

拆分重构期间可只运行与改动相关的快速测试集，`-Suite` 支持 `core`、`ui`、`scanner`、`service`、`diagnostics`，也可用逗号同时选择多个范围：

```powershell
.\scripts\verify-fast.ps1
.\scripts\verify-fast.ps1 -Suite ui,service
.\scripts\verify-fast.ps1 -Suite scanner
.\scripts\verify-fast.ps1 -Suite diagnostics -Detailed
```

快速验证用于新增功能、缺陷修复和重构过程中的日常回归。即使快速测试全部通过，也不会自动追加完整验证；只有明确要求完整验证，或准备提交、推送、发布安装包时，才运行完整验证。直接运行测试时默认输出也保持精简，需要详细列表再附加 `-v`：

```powershell
$env:PYTHONPATH = "$PWD\src"
.\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
```

## 桌面封包与发布

构建脚本位于 `scripts/build_release.ps1`，要求 `uv`、PyInstaller 和 NSIS：

```powershell
.\scripts\build_release.ps1 `
  -Version 0.2.0 `
  -BaseUrl "https://github.com/z417342577-byte/Uma-Training-Assistant--re/releases/download/v0.2.0" `
  -ManifestUrl "https://github.com/z417342577-byte/Uma-Training-Assistant--re/releases/download/v0.2.0/release-manifest.json"
```

构建结果包括：

- `dist/bootstrap/uma-bootstrap.exe`：轻量引导程序。
- `dist/uma_assistant/uma-assistant.exe`：完整应用目录。
- `release/app-runtime-0.2.0.zip`：运行时组件包。
- `release/release-manifest.json`：下载与校验清单。
- `release/SHA256SUMS.txt`：发布校验和。
- `release/UmaTrainingAssistant-Setup-0.2.0-x64.exe`：NSIS 安装器，需安装 NSIS 并配置正式下载地址后构建。

正式公开版本还应配置 Authenticode 签名。未签名安装包可能触发 Windows SmartScreen 提示。

在只有 Windows .NET Framework 编译器与一份 CPython 3.10 运行时目录的机器上，也可生成可直接下载的便携运行时包和原生 C# 安装器：

```powershell
.\scripts\build_portable_release.ps1 -PythonHome "C:\Path\To\Python310" -Version "0.2.0"
```

该路径会把 Python 运行时、应用源码、清单、引导程序、安装程序和卸载程序写入 `release/`，并复制本版本的 `README.md` 与 `RELEASE_NOTES.md`。默认下载地址已经指向本仓库的 GitHub Releases；正式公开分发前仍需完成 Authenticode 代码签名。

## 数据与安全

数据根目录随应用根目录保存：

```text
源码模式：  <源码根目录>\data
安装模式：  <安装根目录>\data
```

源码模式使用 `<源码根目录>\data`，默认当前用户安装模式使用 `%LOCALAPPDATA%\Programs\UmaTrainingAssistant\data`。数据库、日志、截图、报告、导出、抓取缓存和运行缓存都由 `.gitignore` 排除，不会进入 GitHub 源码仓库。唯一例外是可直接供源码版测试者复用的 `data/catalog-assets`：其中 `skill-icons`（111 个技能图标）、`support-cards`（575 张支援卡卡面，含 148 张 R 卡）和 `character-cards`（278 张马娘头像）纳入源码库，下载中的 `.part`、`.tmp` 文件仍被忽略。

测试、迁移或故障排查可通过 `UMA_ASSISTANT_DATA_DIR` 临时重定向数据目录。安装器与引导器会显式设置应用根目录和数据目录；卸载默认保留 `<安装目录>\data`，只有显式传递 `--delete-data` 才删除。

技能、白因子、支援卡与比赛日程的发行基础目录位于 [resources/catalog](resources/catalog/README.md)，会进入源码库并随运行时包、安装包分发。首次启动且本地目录为空时，程序会把 `base-catalog.json` 导入资料目录；比赛离线库 `race-definitions.json` 按内置版本导入 `race_definitions`，包含每场比赛的三年开放月份、上下半月、级别、赛场、场地与距离。用户后续更新的目录和回滚记录留在 `data` 中；版本未变化时不会覆盖或重新加入用户已删除的比赛。

闹钟技能方案、结局技能方案和继承因子预设按账号隔离保存在独立 SQLite 表中。编辑器保存内部 ID、显示名称快照、顺序与用户设置的约束；技能目录 1031 项对应 111 个唯一图标，图标位于 `data/catalog-assets/skill-icons`，会随源码库和运行时包一同分发。复杂技能／因子筛选规则尚未写死，后续通过 `CatalogPresetProvider.list_candidates()` 的 `query` 与 `filters` 参数扩展，无需修改界面与数据库存储结构。

账号数据不会跨账号混用。真实游戏账号密码、验证码、Cookie 和截图不要提交到仓库。

应用启动并更新内置支援卡目录后，会离线修正当前账号的支援卡名称、稀有度、类型和卡面关联，匹配顺序包括已保存的目录 ID、规范化名称、唯一皮肤标题和模糊匹配；无需重新扫描。仍无法确认的记录会显示“未匹配资料库”，可在“自己的库”中选择记录并点击“绑定选中卡面”手动纠正。

资料库扫描的视觉大模型在“助手设置”中配置提供商、OpenAI 兼容地址、模型名和 API Key。API Key 优先使用 Windows DPAPI 本机加密存储，并以环境变量作为备用；不写入数据库、日志或源码。支援卡和育成马娘两类手动库存扫描都会自动确认账号并导航到目标列表；育成马娘会在左侧网格内向上拖动列表，逐页截图并与本地 278 张头像目录做 ORB 特征比对，不调用视觉模型，检测到“未解放育成ウマ娘”绿色分隔横条后只处理横条以上的已拥有头像并立即结束扫描；所有手动扫描最终仍由用户预览确认后导入，不会点击“決定”或修改编成。已取消“扫描已有殿堂库”。开启“自动将育成任务完成的种马扫描后加入当前账户殿堂马娘库”后，育成任务完成时会直接在元因子选择后的马娘详细界面登记新种马；若该弹窗已被关闭，程序会在结算页点击“詳細”，并在详情弹窗中切换到“継承”页后继续扫描。

支援卡选择页本身不显示卡名，只显示卡面、类型图标、稀有度和突破菱形，因此网格页不再用模型猜测卡名；卡牌详情弹窗才是卡名和属性的可靠来源。

支援卡和育成马娘扫描点击后都不再弹出开始确认框，也不要求用户预先登记账号或把游戏停在列表顶部。程序先自动返回首页、打开个人资料页，用 Windows OCR 读取训练员数字 ID，并以 ID 匹配或创建当前账号；昵称只作为可选显示信息，为空、截断或与历史昵称不同都不会阻断扫描。确认后分别导航到支援卡一览或育成马娘一览。支援卡逐张读取详情；育成马娘通过本地头像目录比对识别本名与皮肤。导航中单次画面未识别或点击未生效会重新观察并重试，连续多次仍无法完成才停止。

视觉模型请求启用 `response_format: json_object`，客户端同时支持代码块和夹带说明文字的 JSON 提取；单张详情卡遇到网络失败、非 JSON 或结构无效会原位重试，仍失败时记录警告并继续下一张，只有连续失败达到阈值才结束扫描。设置页的“最大输出 tokens”默认 1600，适用于会先输出 `reasoning_content` 的推理模型；如果响应 `finish_reason=length`，日志会明确记录截断，单卡重试会把上限临时提高到最多 4096。扫描结果与警告最终显示在导入确认框中，用户可以保留部分结果或取消导入。

“助手设置 → AI 模型 → 扫描稳定性”可调整单卡解析重试次数、页面点击重试次数、连续失败停止阈值、页面识别探测次数、导航点击重试次数和扫描等待秒数。每次导航会记录页面分类、OCR 摘要和截图；每次模型尝试会记录脱敏后的响应片段、错误、重试次数与 token；自动点击继续记录前后截图和坐标。

“运行与诊断”页的“导出诊断包”弹窗提供三档范围并由用户选择是否附带截图：默认的**标准诊断包**收集最近 24 小时、最多 2000 条事件、15 张关键截图，目标上限 25 MB；**最小错误摘要**收集最近 2 小时、最多 500 条事件、5 张关键截图，目标上限 10 MB；**完整诊断包**收集最近 72 小时、最多 10000 条事件、50 张关键截图，目标上限 100 MB。截图优先选择失败、异常、重试、停止和暂停事件关联的画面，其次为任务启动、扫描、导航、点击和育成流程事件，最后补充最近截图；三档分别把截图最长边缩放到 1024／1280／1600 像素。导出前会按事件时间和数量筛选，并按未压缩载荷预算丢弃较早事件或截图，以保证 ZIP 不超过所选上限。设置、总览、模型用量、事件日志和截图中的 API Key、Authorization、Cookie、密码、训练员 ID、Windows 用户路径和疑似密钥字符串都会脱敏，不包含 DPAPI 密钥文件、账号数据库或原始截图。

运行日志按 8 MB 自动分片并保留最近 4 个历史分片，避免单个 `events.jsonl` 无限增长。助手设置中的截图与日志保留天数会在启动时和保存设置后自动执行清理，超过期限的截图和日志事件会删除，其他账号数据库、资料库和导出文件不受影响。

离线回放可完全脱离游戏运行：界面按钮可对截图目录重跑通用页面分类、多轮任务页面分类，或使用已配置模型重跑支援卡详情识别，命令行也可执行：

```powershell
.\.venv\Scripts\python.exe scripts\offline_replay.py pages path\to\screenshots
.\.venv\Scripts\python.exe scripts\offline_replay.py task-pages data\reference-captures\uma-multiround --out replay-task.json
.\.venv\Scripts\python.exe scripts\offline_replay.py support-details path\to\screenshots --out replay.json
```

Steam 自动点击默认复刻初星助手的窗口消息方案：程序读取当前静止鼠标位置，通过 `SetWindowPos` 把目标客户区像素对齐到鼠标下，再用 `PostMessageW` 发送 `WM_LBUTTONDOWN/UP`，因此不调用 `SetCursorPos`、不移动用户鼠标。账号识别和库存扫描结束后会自动把游戏窗口恢复到任务前位置；每次点击保存前后 PNG、客户区像素、窗口状态和执行结果。若实机证明某版本游戏不接受后台鼠标消息，可设置环境变量 `UMA_CLICK_MODE=physical_cursor`，改用真实光标点击回退；游戏以管理员运行时助手也需要同等权限。

Steam 设备列表只保留可见且有有效客户区的游戏主窗口，不显示 `Default IME`、`MSCTFIME UI` 等隐藏辅助窗口。游戏重启导致 PID、窗口句柄变化后，如果本机只有一个赛马娘主窗口，程序会自动重连并把保存的旧设备 ID 更新为当前主窗口。

本机 UI 识别素材包位于 `data\shared\assets-pack\uma-ui-<版本>`，由 `scripts/build_uma_ui_pack.py` 从实机参考截图裁剪生成，包含 `manifest.json`、`templates.json`、`layout.json` 和模板 PNG。当前只收录本助手流程实际需要的账号资料、育成编成入口、三类库存列表、支援卡详情、显示筛选／排序及体力道具界面；持有物仅保留育成训练消耗的 TP 恢复道具 `タフネス30`，不收录用于比赛的 RP 恢复道具或其他无关道具。多轮任务使用独立素材包 `data\shared\assets-pack\uma-task-ui-<版本>`，当前本地版本为 `uma-task-ui-2026.12.31.7`，包含 Auto 停止点、温泉事件、开局快进、Auto 入口／运行状态模板以及归一化点位和读取区域。程序通过 `UiPack` 读取素材包，并优先使用其中的导航点位；实机参考截图、模板和本地素材包均留在被 Git 忽略的 `data` 目录，不进入源码提交。

“助手设置 → 游戏与账号 → 游戏画面模式”可以切换横屏（右侧常驻菜单布局）和竖屏（标准竖屏布局）。横屏素材包是当前已标定版本；竖屏必须使用独立模板、点位和裁剪区域构建 `display_mode=portrait` 素材包。程序会检查游戏视口宽高与设置方向是否一致，竖屏缺少已标定素材包或横竖屏设置不符时会安全暂停，不会复用横屏坐标误点。竖屏截图与 `layout.json` 标定流程见 [docs/portrait-ui-calibration.md](docs/portrait-ui-calibration.md)。

当前版本已增加 Windows DPAPI 本机凭据存储：在设置页输入的 API Key 使用当前 Windows 用户的 DPAPI 加密，保存在 `data\secrets`，界面和日志只显示是否已保存；环境变量仍作为备用来源。

Windows OCR 使用常驻 PowerShell/WinRT 服务：Python 通过 `CREATE_NO_WINDOW` 隐藏启动一次 PowerShell，后续通过 stdin/stdout 单行 JSON 发送图片路径、裁剪区域和语言；PowerShell 内按语言缓存 `OcrEngine`，进程意外退出时 Python 会自动重启并重试当前识别请求，不新增第三方依赖。

图像识别核心位于 `recognition/image_analysis.py`：统一转换 BGRA 截图，提供归一化 ROI、灰度帧差、HSV 颜色比例、OpenCV 区域内模板匹配和 dHash 图像指纹。页面导航会用素材包模板匹配结果补充或纠正 OCR 页面判断；离线页面回放同样记录 OCR 页面、视觉页面和匹配分数。支援卡详情扫描会从卡面插画区域生成 16 位十六进制图像指纹并写入库存记录，本地指纹索引默认保存在 `data\shared\icon-index\fingerprints.json`；确认导入库存后会自动重建索引。后续扫描打开支援卡详情并确认页面后，若卡面指纹与当前账号已有支援卡达到 95% 相似度，会直接复用本地登记并跳过该卡模型调用；其他账号的指纹不会触发复用，未命中或置信度不足的卡仍把本地记录作为辅助提示交给模型核对。也可用 `visual-index rebuild`／`visual-index query` 手动重建和查询。

账号资料包格式示例位于 [docs/account-library-package-example.json](docs/account-library-package-example.json)。导入前会显示各分类数量并要求确认；未配置视觉模型时库存扫描会提示转到 AI 模型设置，比赛日程扫描仍保持独立暂停状态直到实机日历流程完成标定。

## 仓库

GitHub 源码仓库：[z417342577-byte/Uma-Training-Assistant--re](https://github.com/z417342577-byte/Uma-Training-Assistant--re)。本地默认分支为 `main`，跟踪 `origin/main`。正式 Releases 仍在功能、测试、下载地址和代码签名全部完成后发布。
