from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image


# Reference captures contain the outer Windows frame. The Steam backend captures
# the game client area, which is this rectangle for every archived 1890x1094 capture.
CLIENT_CROP = (1, 31, 1888, 1062)
ENDING_SKILL_SET_CLIENT_SIZE = (2089, 1175)


TEMPLATES: tuple[tuple[str, str, tuple[int, int, int, int], str, str, float], ...] = (
    (
        "Task.Stop.AlarmFailure",
        "alarm_failure_race_result.png",
        (292, 959, 247, 72),
        "alarm_failure",
        "Auto 闹钟失败停止点：コンティニュー按钮本体",
        0.80,
    ),
    (
        "Task.Stop.CompletionConfirm",
        "completion_confirm_main.png",
        (150, 35, 150, 32),
        "completion_confirm",
        "Auto 育成完了停止点：育成完了確認标题",
        0.84,
    ),
    (
        "Task.Page.OpeningFastForward",
        "opening_story_skip.png",
        (856, 994, 68, 68),
        "training_opening_skip",
        "开局动画页面锚点：右下角快进按钮",
        0.78,
    ),
    (
        "Task.Page.AutoEntryButton",
        "training_main_before_auto.png",
        # Crop inside the rounded button to exclude the surrounding seasonal
        # background; the full 90x52 crop only scored 0.755 on autumn training
        # main screens and made ongoing-training attach wait as unknown page.
        (850, 288, 74, 38),
        "training_main",
        "育成主画面 Auto／おまかせ入口按钮",
        0.88,
    ),
    (
        "Task.Page.AutoRunningMarker",
        "training_main_auto_started.png",
        (700, 1022, 122, 38),
        "training_main",
        "育成主画面 Auto 运行中标记：呼び止める",
        0.62,
    ),
    (
        "Task.SkillSelection.SortDefault",
        "ending_skill_description_on.png",
        (595, 844, 129, 18),
        "skill_sort_control",
        "技能选择页排序按钮紧裁：デフォルト",
        0.88,
    ),
    (
        "Task.SkillSelection.SortAscending",
        "ending_skill_description_on.png",
        (751, 845, 56, 18),
        "skill_sort_control",
        "技能选择页排序按钮紧裁：昇順",
        0.88,
    ),
    (
        "Task.SkillSelection.SortDescending",
        "ending_skill_sort_descending.png",
        (751, 845, 56, 18),
        "skill_sort_control",
        "技能选择页排序按钮紧裁：降順",
        0.88,
    ),
)

# This capture is already the raw 1888x1062 game client image (without the
# Windows title bar), so its crop and normalized region use client coordinates
# directly instead of the reference-window conversion used above.
CLIENT_TEMPLATES: tuple[tuple[str, tuple[int, int, int, int], str, str, float], ...] = (
    (
        "Task.Stop.HotSpringEvent",
        # Crop only the white "温泉旅行" title text. The full pink banner is
        # shared by ordinary training events (e.g. "武者震い") and produced a
        # false positive around 0.85 against the old 0.84 threshold.
        (240, 204, 84, 25),
        "hot_spring_event",
        "Auto 温泉事件停止点：左上温泉旅行标题文字",
        0.84,
    ),
)

# Client-area captures for the ending-skill preset-group flow. These templates
# are intentionally cropped to the visible control edge with no surrounding
# card background.
ENDING_SKILL_SET_TEMPLATES: tuple[
    tuple[str, str, tuple[int, int, int, int], str, str, float], ...
] = (
    (
        "Task.SkillSelection.SkillSetButton",
        "ending_skill_selection.png",
        (279, 954, 168, 76),
        "skill_set_action",
        "结局技能页：スキルセット按钮紧裁",
        0.86,
    ),
    (
        "Task.SkillSet.OneClickAcquire",
        "ending_skill_set_top.png",
        (506, 353, 191, 43),
        "skill_set_action",
        "预设组选择弹窗：一括獲得按钮紧裁",
        0.86,
    ),
    (
        "Task.SkillSet.ConfirmDecide",
        "ending_skill_set_confirm.png",
        (612, 1053, 269, 67),
        "skill_set_confirm",
        "一括獲得確認弹窗：決定按钮紧裁",
        0.86,
    ),
)


POINTS_FULL_WINDOW: dict[str, tuple[float, float]] = {
    "task.home.enter_training": (718.0, 963.0),
    "task.opening.fast_forward": (886.0, 1005.0),
    "task.opening_shortening.confirm": (544.5, 792.0),
    "task.race_recall.confirm": (675.4, 722.0),
    "task.race_recall.close": (545.0, 723.0),
    "task.training_main.auto_button": (886.5, 306.0),
    "task.hot_spring.skip": (563.0, 1065.0),
    "task.auto_plan.start": (676.0, 1011.0),
    "task.preparation.next": (544.0, 919.0),
    "task.final_confirm.start": (676.4, 1011.0),
    "task.final_confirm.auto_setting_button": (637.0, 270.0),
    "task.trainer_ability.ok": (675.6, 1011.0),
    "task.completion_confirm.skill": (369.0, 934.0),
    "task.completion_confirm.finish": (690.0, 934.0),
    "task.completion_choice.factor": (405.5, 626.0),
    "task.completion_choice.finish": (684.0, 625.5),
    "task.completion_popup.continue": (674.8, 792.0),
    "task.completion_popup.home": (414.0, 792.5),
    "task.alarm_failure.continue": (418.0, 1011.0),
    "task.alarm_failure.next": (671.0, 1008.0),
    "task.alarm_dialog.skill": (545.0, 682.0),
    "task.alarm_dialog.rematch": (676.0, 792.0),
    "task.alarm_dialog.cancel": (418.0, 792.0),
    "task.tp_shortage.recover": (676.1, 722.5),
    "task.tp_quantity.ok": (675.6, 792.0),
    "task.tp_recovery.close": (544.7, 1015.0),
    "task.factor_confirm.change": (750.0, 575.0),
    "task.factor_confirm.decide": (675.4, 722.5),
    "task.awakening_confirm.decide": (675.5, 1011.0),
    "task.settlement.next": (544.7, 1008.0),
    "task.evolution.tap": (545.0, 1000.0),
    "task.skill_acquire.confirm": (676.5, 1011.0),
    "task.skill_acquire.close": (545.0, 723.0),
    "task.skill_selection.description_toggle": (329.0, 852.0),
    "task.skill_selection.sort_default": (658.0, 855.5),
    "task.skill_selection.sort_order": (779.5, 855.5),
    "task.skill_selection.decide": (545.0, 918.0),
    "task.skill_selection.back": (206.0, 1011.0),
    "task.awakening.selection.decide": (675.5, 1011.0),
    "task.factor.selection.decide": (675.5, 1011.0),
    "task.regained_factor.entry_next": (545.0, 708.0),
    "task.regained_factor.next_candidate": (793.0, 155.0),
    "task.regained_factor.confirm": (545.0, 1004.0),
    "task.regained_factor.confirmation_confirm": (676.0, 1004.0),
}

CLIENT_POINTS: dict[str, tuple[float, float]] = {
    "task.skill_selection.skill_set": (0.173768, 0.844255),
    "task.skill_set.close": (0.2877, 0.9234),
    "task.skill_set.confirm_decide": (0.357348, 0.924681),
}


BOXES: dict[str, tuple[float, float, float, float]] = {
    "task.alarm_skill.toggle": (0.13, 0.745, 0.09, 0.055),
    "task.alarm_skill.points": (0.25, 0.30, 0.20, 0.06),
    "task.alarm_skill.list": (0.18, 0.36, 0.28, 0.39),
    "task.awakening.options": (0.135, 0.10, 0.31, 0.56),
    "task.factor.selection.grid": (0.135, 0.10, 0.31, 0.70),
    "task.regained_factor.list": (0.135, 0.14, 0.31, 0.64),
    "task.skill_set.list": (0.15, 0.12, 0.29, 0.59),
}


def _client_point(x: float, y: float) -> list[float]:
    left, top, width, height = CLIENT_CROP
    return [round((x - left) / width, 6), round((y - top) / height, 6)]


def _client_region(box: tuple[int, int, int, int]) -> list[float]:
    left, top, width, height = CLIENT_CROP
    x, y, region_width, region_height = box
    return [
        round((x - left) / width, 6),
        round((y - top) / height, 6),
        round(region_width / width, 6),
        round(region_height / height, 6),
    ]


def _client_source_region(box: tuple[int, int, int, int]) -> list[float]:
    _left, _top, width, height = CLIENT_CROP
    x, y, region_width, region_height = box
    return [
        round(x / width, 6),
        round(y / height, 6),
        round(region_width / width, 6),
        round(region_height / height, 6),
    ]


def _normalized_region(
    box: tuple[int, int, int, int],
    size: tuple[int, int],
) -> list[float]:
    width, height = size
    x, y, region_width, region_height = box
    return [
        round(x / width, 6),
        round(y / height, 6),
        round(region_width / width, 6),
        round(region_height / height, 6),
    ]


def _safe_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build local multi-round task UI pack")
    parser.add_argument("--capture-dir", default="data/reference-captures/uma-multiround")
    parser.add_argument(
        "--hot-spring-capture",
        default="data/reference-captures/uma-hot-spring/hot_spring_event_client.png",
    )
    parser.add_argument(
        "--ending-skill-set-capture-dir",
        default="data/reference-captures/uma-ending-skill-set",
    )
    parser.add_argument("--output-root", default="data/shared/assets-pack")
    parser.add_argument("--version", default="2026.12.31.9")
    args = parser.parse_args()

    capture_dir = Path(args.capture_dir).resolve()
    output = Path(args.output_root).resolve() / f"uma-task-ui-{args.version}"
    templates_dir = output / "templates"
    templates_dir.mkdir(parents=True, exist_ok=True)
    for stale in templates_dir.glob("*.png"):
        stale.unlink()

    template_index: dict[str, dict] = {}
    for name, source_name, full_box, page, description, threshold in TEMPLATES:
        source = capture_dir / source_name
        if not source.is_file():
            raise SystemExit(f"素材包缺少截图：{source}")
        image = Image.open(source).convert("RGB")
        x, y, width, height = full_box
        crop = image.crop((x, y, x + width, y + height))
        relative = f"templates/{name}.png"
        crop.save(output / relative)
        template_index[name] = {
            "file": relative,
            "page": page,
            "description": description,
            "method": "template",
            "threshold": threshold,
            "region": _client_region(full_box),
            "source": source_name,
            "source_box_px": list(full_box),
        }

    hot_spring_capture = Path(args.hot_spring_capture).resolve()
    if not hot_spring_capture.is_file():
        raise SystemExit(f"素材包缺少温泉事件截图：{hot_spring_capture}")
    hot_spring_image = Image.open(hot_spring_capture).convert("RGB")
    for name, client_box, page, description, threshold in CLIENT_TEMPLATES:
        x, y, width, height = client_box
        crop = hot_spring_image.crop((x, y, x + width, y + height))
        relative = f"templates/{name}.png"
        crop.save(output / relative)
        template_index[name] = {
            "file": relative,
            "page": page,
            "description": description,
            "method": "template",
            "threshold": threshold,
            "region": _client_source_region(client_box),
            "source": str(hot_spring_capture),
            "source_box_px": list(client_box),
        }

    ending_skill_set_dir = Path(args.ending_skill_set_capture_dir).resolve()
    for (
        name,
        source_name,
        client_box,
        page,
        description,
        threshold,
    ) in ENDING_SKILL_SET_TEMPLATES:
        source = ending_skill_set_dir / source_name
        if not source.is_file():
            raise SystemExit(f"素材包缺少结局技能预设组截图：{source}")
        client_image = Image.open(source).convert("RGB")
        x, y, width, height = client_box
        crop = client_image.crop((x, y, x + width, y + height))
        relative = f"templates/{name}.png"
        crop.save(output / relative)
        template_index[name] = {
            "file": relative,
            "page": page,
            "description": description,
            "method": "template",
            "threshold": threshold,
            "region": _normalized_region(
                client_box,
                ENDING_SKILL_SET_CLIENT_SIZE,
            ),
            "source": source_name,
            "source_box_px": list(client_box),
        }

    points = {name: _client_point(*point) for name, point in POINTS_FULL_WINDOW.items()}
    points.update(CLIENT_POINTS)
    boxes = {
        name: [round(float(value), 6) for value in box]
        for name, box in BOXES.items()
    }
    template_data = {
        "schema": "uma.task-ui.templates.v1",
        "display_mode": "landscape",
        "coordinate_space": "normalized_game_client",
        "reference_capture_size": [1890, 1094],
        "reference_client_crop": list(CLIENT_CROP),
        "templates": template_index,
        "points": points,
        "boxes": boxes,
    }
    _safe_json(output / "templates.json", template_data)
    _safe_json(
        output / "layout.json",
        {
            "schema": "uma.task-ui.layout.v1",
            "display_mode": "landscape",
            "points": points,
            "boxes": boxes,
        },
    )
    manifest = {
        "schema": "uma.task-ui.pack.v1",
        "pack_version": args.version,
        "display_mode": "landscape",
        "calibrated": True,
        "source_capture_size": [1890, 1094],
        "runtime_client_crop": list(CLIENT_CROP),
        "built_at": datetime.now(timezone.utc).isoformat(),
        "counts": {
            "templates": len(template_index),
            "points": len(points),
            "boxes": len(boxes),
        },
        "reserved_stop_points": [],
        "usage": "local_multi_round_recognition",
    }
    _safe_json(output / "manifest.json", manifest)
    (output / "README.md").write_text(
        "# Multi-round task UI pack\n\n"
        "Generated from local game captures for the multi-round task observer.\n"
        "Contains active Auto stop anchors and normalized action points/regions.\n"
        "Hot-spring event detection and double-click skip action are calibrated.\n",
        encoding="utf-8",
    )
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
