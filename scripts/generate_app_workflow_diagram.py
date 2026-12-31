from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "app-workflow-overview.png"

WIDTH, HEIGHT = 3000, 2200
BG = "#F7F3EC"
TEXT = "#24313B"
MUTED = "#5F6B70"
UI_FILL = "#FFF8E8"
UI_BORDER = "#D4A54A"
SHARED_FILL = "#EEF3F7"
SHARED_BORDER = "#6889A3"
FEATURE_FILL = "#FAF8F3"
FEATURE_BORDER = "#B8B1A6"
TASK_FILL = "#EAF6F1"
TASK_BORDER = "#16865D"
CARD = "#FFFFFF"
BLUE = "#235E8E"
GREEN = "#137A54"
ORANGE = "#B96522"
RED = "#B34B4B"

FONT_REGULAR = Path(r"C:\Windows\Fonts\msyh.ttc")
FONT_BOLD = Path(r"C:\Windows\Fonts\msyhbd.ttc")


def font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    path = FONT_BOLD if bold and FONT_BOLD.is_file() else FONT_REGULAR
    return ImageFont.truetype(str(path), size)


def rounded_box(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    fill: str,
    outline: str,
    width: int = 3,
    radius: int = 22,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def text_block(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    lines: list[str],
    *,
    size: int = 20,
    color: str = TEXT,
    bold_first: bool = False,
    spacing: int = 8,
) -> int:
    current = y
    for index, line in enumerate(lines):
        fnt = font(size if index or not bold_first else size + 4, bold=bold_first and index == 0)
        draw.text((x, current), line, font=fnt, fill=color)
        bbox = draw.textbbox((x, current), line, font=fnt)
        current = bbox[3] + spacing
    return current


def arrow(
    draw: ImageDraw.ImageDraw,
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    color: str = BLUE,
    width: int = 4,
    head: int = 14,
) -> None:
    draw.line([start, end], fill=color, width=width)
    x1, y1 = start
    x2, y2 = end
    if x1 == x2:
        direction = 1 if y2 > y1 else -1
        points = [(x2, y2), (x2 - head, y2 - direction * head), (x2 + head, y2 - direction * head)]
    elif y1 == y2:
        direction = 1 if x2 > x1 else -1
        points = [(x2, y2), (x2 - direction * head, y2 - head), (x2 - direction * head, y2 + head)]
    else:
        points = [(x2, y2), (x2 - head, y2 - head), (x2 - head, y2 + head)]
    draw.polygon(points, fill=color)


def dashed_arrow(
    draw: ImageDraw.ImageDraw,
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    color: str = ORANGE,
    width: int = 4,
    dash: int = 14,
    gap: int = 9,
    head: int = 14,
) -> None:
    x1, y1 = start
    x2, y2 = end
    dx, dy = x2 - x1, y2 - y1
    distance = max(1, int((dx * dx + dy * dy) ** 0.5))
    ux, uy = dx / distance, dy / distance
    position = 0
    while position < distance - head:
        segment_end = min(position + dash, distance - head)
        draw.line(
            [
                (round(x1 + ux * position), round(y1 + uy * position)),
                (round(x1 + ux * segment_end), round(y1 + uy * segment_end)),
            ],
            fill=color,
            width=width,
        )
        position += dash + gap
    arrow(draw, (round(x2 - ux * head), round(y2 - uy * head)), end, color=color, width=width, head=head)


def chip(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    title: str,
    subtitle: str = "",
    *,
    fill: str = CARD,
    outline: str = "#C9D2D7",
    title_color: str = TEXT,
    title_size: int = 22,
    subtitle_size: int = 16,
) -> None:
    rounded_box(draw, box, fill=fill, outline=outline, width=2, radius=16)
    x1, y1, x2, y2 = box
    center_x = (x1 + x2) // 2
    if subtitle:
        title_font = font(title_size, bold=True)
        subtitle_font = font(subtitle_size)
        draw.text((center_x, y1 + 15), title, font=title_font, fill=title_color, anchor="ma")
        draw.text((center_x, y1 + 48), subtitle, font=subtitle_font, fill=MUTED, anchor="ma")
    else:
        title_font = font(title_size, bold=True)
        draw.text((center_x, (y1 + y2) // 2), title, font=title_font, fill=title_color, anchor="mm")


def build() -> Path:
    canvas = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(canvas)

    # Header
    draw.text((70, 38), "赛马娘育成助手 · 全功能工作流程", font=font(52, bold=True), fill=TEXT)
    draw.text(
        (74, 112),
        "共享基础设施与各功能流程；多轮任务拥有独立页面契约、观察器、适配器、素材包与主循环",
        font=font(24),
        fill=MUTED,
    )
    draw.line([(70, 160), (2930, 160)], fill="#D2CCC1", width=3)

    # Legend
    draw.line([(2270, 64), (2335, 64)], fill=BLUE, width=4)
    arrow(draw, (2310, 64), (2335, 64), color=BLUE, width=4, head=10)
    draw.text((2350, 50), "已接通 / 已实现", font=font(20), fill=TEXT)
    dashed_arrow(draw, (2280, 108), (2335, 108), color=ORANGE, width=4, dash=10, gap=7, head=10)
    draw.text((2350, 94), "预留 / 暂缓接口", font=font(20), fill=TEXT)

    # UI layer
    rounded_box(draw, (60, 185, 2940, 365), fill=UI_FILL, outline=UI_BORDER, width=4)
    draw.text((88, 200), "桌面 UI 功能入口（Tk）", font=font(28, bold=True), fill=TEXT)
    ui_entries = [
        ("总览", "状态概览"),
        ("多轮任务", "任务配置与启动"),
        ("编成方案", "马娘·赛程·预设"),
        ("设备", "连接与能力"),
        ("体力库存", "道具与消耗"),
        ("目录资料库", "技能·因子·赛程"),
        ("运行状态", "暂停·继续·停止"),
        ("运行诊断", "日志·截图·回放"),
        ("助手设置", "AI·窗口·运行环境"),
    ]
    start_x, gap, box_w = 86, 14, 296
    for index, (title, subtitle) in enumerate(ui_entries):
        x = start_x + index * (box_w + gap)
        chip(
            draw,
            (x, 250, x + box_w, 344),
            title,
            subtitle,
            fill=TASK_FILL if title == "多轮任务" else CARD,
            outline=TASK_BORDER if title == "多轮任务" else "#CFC4B1",
            title_color=GREEN if title == "多轮任务" else TEXT,
        )

    # Shared layer
    rounded_box(draw, (60, 395, 2940, 775), fill=SHARED_FILL, outline=SHARED_BORDER, width=4)
    draw.text((88, 410), "共享应用服务与底层基础设施（业务功能通过接口/服务调用）", font=font(28, bold=True), fill=TEXT)
    shared_boxes = [
        (
            (90, 458, 690, 735),
            "AppService / 数据服务",
            [
                "组合根、设置、预检、当前账号、活动任务",
                "Account / Task / Run / Session / Preset 仓储",
                "SQLite 账号隔离与审计事件",
                "Service 负责 UI 与具体执行器之间的装配",
            ],
            BLUE,
        ),
        (
            (715, 458, 1260, 735),
            "设备与窗口",
            [
                "DeviceRegistry + DeviceBackend",
                "Steam PC：Win32 客户区捕获/后台点击",
                "其他平台后端保留扩展槽位",
                "windowing 模块：客户区尺寸保存/应用/恢复",
            ],
            BLUE,
        ),
        (
            (1285, 458, 1960, 735),
            "识别与素材",
            [
                "Windows OCR 常驻 PowerShell/WinRT",
                "OpenCV 模板匹配、ROI、颜色、dHash 指纹",
                "通用 UI 包 + 多轮任务专用 UI 包",
                "多轮分类器/适配器只属于右侧独立框架",
            ],
            GREEN,
        ),
        (
            (1985, 458, 2425, 735),
            "运行控制与诊断",
            [
                "ExecutionControl 暂停/继续/停止",
                "EventLog / Screenshots / 清理",
                "诊断 ZIP、脱敏、离线回放",
                "统一运行状态页",
            ],
            BLUE,
        ),
        (
            (2450, 458, 2905, 735),
            "AI 与凭据",
            [
                "OpenAI 兼容视觉模型客户端",
                "用量统计与 JSON 重试",
                "DPAPI 本机加密 API Key",
                "资料包导入/导出",
            ],
            BLUE,
        ),
    ]
    for box, title, lines, accent in shared_boxes:
        rounded_box(draw, box, fill=CARD, outline="#A9BBC8", width=2, radius=16)
        x1, y1, x2, _ = box
        draw.text((x1 + 18, y1 + 14), title, font=font(23, bold=True), fill=accent)
        text_block(draw, x1 + 18, y1 + 55, lines, size=18, spacing=7)

    # Connections UI <-> shared
    arrow(draw, (520, 365), (520, 455), color=UI_BORDER, width=4)
    arrow(draw, (1500, 365), (1500, 455), color=UI_BORDER, width=4)
    arrow(draw, (2600, 365), (2600, 455), color=UI_BORDER, width=4)

    # Other workflows container
    rounded_box(draw, (60, 805, 1480, 2045), fill=FEATURE_FILL, outline=FEATURE_BORDER, width=4)
    draw.text((88, 824), "其他功能流程（各自独立，不调用多轮任务处理器）", font=font(27, bold=True), fill=TEXT)
    draw.text((88, 865), "共享底层设备、OCR、数据库、控制与诊断；流程之间不共享业务状态机", font=font(18), fill=MUTED)

    feature_boxes = [
        (
            (92, 910, 1448, 1090),
            "① 账号识别与登记（独立只读）",
            [
                "运行状态 → 返回主页/打开资料 → Windows OCR（必要时 LLM）",
                "训练员 ID + 昵称匹配/创建账号 → AccountRepository → current_account_id",
                "只登记当前账号，不启动多轮任务，也不要求任务已绑定账号",
            ],
            BLUE,
        ),
        (
            (92, 1110, 1448, 1330),
            "② 编成方案、资料库与体力库存",
            [
                "马娘卡 / 比赛日程 / 闹钟技能 / 结局技能 / 继承因子 / 支援卡 / 种马编成",
                "训练员能力预设、体力恢复方案、目录版本与账号级预设编辑",
                "目录资料库导入/回滚 → SQLite；预设与库存按 account_id 隔离",
                "该流程只产生任务配置数据，不直接运行多轮任务主循环",
            ],
            ORANGE,
        ),
        (
            (92, 1350, 1448, 1575),
            "③ 当前配置扫描与库存扫描",
            [
                "当前配置扫描：GamePageNavigator + 设备动作 + 因子栏拖动 + 头像匹配",
                "库存扫描：支援卡详情 / 马娘头像匹配 + OCR + LLM + 指纹复用",
                "扫描结果预览确认后写入账号资料库；不调用 TaskOrchestrator",
            ],
            ORANGE,
        ),
        (
            (92, 1595, 1448, 1780),
            "④ 窗口客户区尺寸管理（独立 windowing 模块）",
            [
                "助手设置保存当前尺寸偏好；保存/启动/预检默认不自动改变窗口",
                "用户显式应用/恢复 → AppService → GameWindowManager → Win32",
                "扫描或任务运行时拒绝调整；多轮 ViewportGuard 只读取真实客户区",
            ],
            BLUE,
        ),
        (
            (92, 1800, 1448, 2015),
            "⑤ 诊断、回放、更新与发布环境",
            [
                "EventLog / Screenshots → 诊断包、脱敏、清理与离线回放",
                "离线页面分类 / 支援卡详情识别可脱离游戏重跑",
                "安装器、运行时升级、版本回滚与发布清单属于系统维护链路",
                "各功能均不导入多轮任务的业务处理器或会话状态机",
            ],
            BLUE,
        ),
    ]
    for box, title, lines, accent in feature_boxes:
        rounded_box(draw, box, fill=CARD, outline="#C9C2B7", width=2, radius=16)
        x1, y1, _x2, _y2 = box
        draw.text((x1 + 18, y1 + 14), title, font=font(22, bold=True), fill=accent)
        text_block(draw, x1 + 18, y1 + 54, lines, size=18, spacing=7)

    # Shared -> feature boundary and low-level task dependencies
    arrow(draw, (720, 775), (720, 805), color=SHARED_BORDER, width=4)
    arrow(draw, (1580, 775), (1580, 900), color=TASK_BORDER, width=4)
    draw.text((735, 776), "共享设施", font=font(16), fill=MUTED)
    draw.text((1594, 820), "仅注入低层依赖", font=font(16), fill=GREEN)

    # The service-layer composition root is deliberately outside the framework boundary.
    rounded_box(draw, (1770, 790, 2940, 878), fill="#EEF6FB", outline=BLUE, width=3, radius=15)
    draw.text(
        (1800, 802),
        "外部组装入口（服务层）：AppService.launch_task_run / 后台线程",
        font=font(20, bold=True),
        fill=BLUE,
    )
    draw.text(
        (1800, 839),
        "加载横屏素材包 → 创建页面源与处理器 → 启动确认 → 进入总调度循环（已接通）",
        font=font(17),
        fill=TEXT,
    )

    # Multi-round independent framework boundary
    rounded_box(draw, (1520, 900, 2940, 2145), fill=TASK_FILL, outline=TASK_BORDER, width=7, radius=28)
    draw.text((1550, 918), "多轮任务独立框架", font=font(30, bold=True), fill=GREEN)
    draw.text(
        (1815, 928),
        "独立页面契约 · 任务专用观察器/分类器/适配器 · 专用素材包 · 唯一主循环",
        font=font(19),
        fill=MUTED,
    )

    # Task configuration and the single orchestrator loop
    rounded_box(draw, (1555, 990, 1905, 1090), fill=CARD, outline="#A9C9BD", width=2, radius=15)
    draw.text((1580, 1004), "多轮任务配置", font=font(22, bold=True), fill=TEXT)
    draw.text((1580, 1043), "tasks 表 / 预设引用 / 多轮上限", font=font(17), fill=MUTED)

    rounded_box(draw, (2180, 980, 2905, 1100), fill="#DDF2E8", outline=GREEN, width=4, radius=18)
    draw.text(
        (2205, 995),
        "多轮任务总调度器（MultiRoundTaskOrchestrator）",
        font=font(25, bold=True),
        fill=GREEN,
    )
    draw.text(
        (2205, 1040),
        "唯一循环：启动确认 → 每轮准备 → Auto 等待 → 分派 → 提交 → 回合判定",
        font=font(18),
        fill=TEXT,
    )
    arrow(draw, (1905, 1040), (2180, 1040), color=BLUE, width=4)
    arrow(draw, (2860, 878), (2860, 980), color=BLUE, width=4)
    draw.text((2760, 928), "已接入", font=font(15), fill=BLUE)

    # Page source pipeline
    rounded_box(draw, (1555, 1120, 2905, 1360), fill=CARD, outline="#A9C9BD", width=2, radius=18)
    draw.text((1580, 1135), "ObservedTaskPageSource：多轮任务专用页面观察管道", font=font(23, bold=True), fill=GREEN)
    arrow(draw, (2500, 1100), (2500, 1120), color=GREEN, width=4)

    pipeline_boxes = [
        ((1580, 1190, 1905, 1295), "AutoInterventionWatcher", "低频局部锚点探测"),
        ((1930, 1190, 2195, 1295), "TaskScreenObserver", "单次捕获 / OCR / 模板 / 清理工作图"),
        ((2220, 1190, 2520, 1295), "TaskPageClassifier", "锚点 → 视觉 → OCR → 子状态"),
        ((2545, 1190, 2875, 1295), "TaskPageFactory / 适配器", "强类型 TaskPage + 安全动作"),
    ]
    for index, (box, title, subtitle) in enumerate(pipeline_boxes):
        chip(
            draw,
            box,
            title,
            subtitle,
            fill="#F4FBF7",
            outline="#9BCBB8",
            title_color=GREEN,
            title_size=19,
            subtitle_size=15,
        )
        if index < len(pipeline_boxes) - 1:
            arrow(draw, (box[2], 1242), (pipeline_boxes[index + 1][0][0], 1242), color=GREEN, width=3, head=11)

    rounded_box(draw, (1580, 1310, 2875, 1348), fill="#E7F4ED", outline="#9BCBB8", width=1, radius=10)
    draw.text(
        (1700, 1315),
        "ViewportGuard：探测 / 观察 / 点击前读取真实客户区；方向、宽高比、布局变化时保存截图并安全暂停",
        font=font(17),
        fill=GREEN,
    )

    # Handlers
    rounded_box(draw, (1555, 1385, 2905, 1650), fill=CARD, outline="#A9C9BD", width=2, radius=18)
    draw.text((1580, 1400), "业务处理器（只调用强类型 TaskPage，不读取 OCR/坐标）", font=font(23, bold=True), fill=GREEN)
    arrow(draw, (2130, 1360), (2130, 1385), color=GREEN, width=4)

    handler_row_1 = [
        (1580, 260, "训练准备 / 开局 / Auto启动"),
        (1860, 205, "闹钟重赛"),
        (2085, 235, "结局技能 / 指定因子"),
        (2340, 230, "觉醒进化 / 结果动画"),
        (2590, 285, "元因子选择"),
    ]
    handler_row_2 = [
        (1580, 245, "技能获得确认 / 完成"),
        (1845, 220, "结算推进"),
        (2085, 220, "回合判定"),
        (2325, 250, "训练员能力 / TP恢复"),
        (2595, 280, "温泉事件：已启用"),
    ]
    for x, w, title in handler_row_1:
        chip(
            draw,
            (x, 1450, x + w, 1522),
            title,
            fill="#F5FAF8",
            outline="#B8D8CB",
            title_color=TEXT,
            title_size=19,
        )
    for x, w, title in handler_row_2:
        chip(
            draw,
            (x, 1550, x + w, 1622),
            title,
            fill="#F5FAF8",
            outline="#B8D8CB",
            title_color=TEXT,
            title_size=19,
        )

    # Session / run / decision
    rounded_box(draw, (1555, 1680, 2905, 1940), fill=CARD, outline="#A9C9BD", width=2, radius=18)
    draw.text((1580, 1695), "会话、运行结果与回合控制", font=font(23, bold=True), fill=GREEN)
    arrow(draw, (2130, 1650), (2130, 1680), color=GREEN, width=4)
    state_boxes = [
        ((1580, 1750, 2000, 1900), "TaskSessionRepository", ["阶段、轮次、run_id、运行时账号", "启动/准备/结算/转换边界持久化", "支持 resume_session_id 恢复"]),
        ((2025, 1750, 2440, 1900), "RunRepository", ["本轮开始：create_pending", "完成：committed / 中止：aborted", "任务不写回 task.account_id"]),
        ((2465, 1750, 2875, 1900), "ExecutionControl + RoundOutcome", ["暂停/继续/停止检查点", "factor_meets_target / alarms_used", "decide_next_action → 下一轮或回主页"]),
    ]
    for box, title, lines in state_boxes:
        rounded_box(draw, box, fill="#F8FCFA", outline="#B8D8CB", width=2, radius=14)
        x1, y1, _x2, _y2 = box
        draw.text((x1 + 16, y1 + 12), title, font=font(20, bold=True), fill=GREEN)
        text_block(draw, x1 + 16, y1 + 48, lines, size=16, spacing=5)

    # Loop arrow up the right edge
    draw.line([(2875, 1870), (2922, 1870), (2922, 1040), (2905, 1040)], fill=GREEN, width=4)
    arrow(draw, (2922, 1040), (2905, 1040), color=GREEN, width=4, head=12)
    draw.text((2720, 1906), "继续下一轮", font=font(17), fill=GREEN)

    # Isolation note inside framework
    rounded_box(draw, (1555, 1965, 2905, 2090), fill="#DDF2E8", outline="#9BCBB8", width=2, radius=14)
    draw.text(
        (1580, 1978),
        "独立边界：多轮任务不直接依赖 UI、AppService 内部实现、InventoryScanner、资料库扫描或 GamePageNavigator 业务规则",
        font=font(18, bold=True),
        fill=GREEN,
    )
    draw.text(
        (1580, 2018),
        "允许的共享项仅为低层设施与契约：DeviceBackend / OCR / ImageAnalysis / SQLite 仓储 / ExecutionControl / EventLog / TaskPage接口",
        font=font(17),
        fill=TEXT,
    )

    # Footnote
    draw.text(
        (70, 2165),
        "说明：实线表示当前代码已接通；橙色虚线保留给暂缓接口。多轮任务与其它功能可并行存在，但本轮业务状态不与其他功能共享。",
        font=font(18),
        fill=MUTED,
    )

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(OUTPUT, optimize=True)
    return OUTPUT


if __name__ == "__main__":
    print(build())
