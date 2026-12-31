from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from uma_assistant.recognition.image_analysis import UiTemplateMatcher, as_bgr
from uma_assistant.recognition.uma_pages import classify_ocr_lines, compact_ocr_text
from uma_assistant.recognition.windows_ocr import WindowsOcrEngine
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.runtime.screenshots import save_bgra_png
from uma_assistant.service import AppService
from uma_assistant.workflows.task_page_classifier import TaskPageClassifier
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读抓取当前游戏客户区并诊断多轮任务模板锚点，不执行点击"
    )
    parser.add_argument("--output", default="", help="可选诊断 PNG 输出路径")
    args = parser.parse_args(argv)
    service = AppService(AppPaths.discover())
    backend, device = service.connect_startup_backend()
    captured = backend.capture_game_viewport()
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    image_path = (
        Path(args.output).resolve()
        if args.output
        else service.paths.screenshots_dir / f"task-anchor-diagnostic-{timestamp}.png"
    )
    save_bgra_png(image_path, captured)

    pack = service.require_calibrated_task_ui_pack()
    matcher = UiTemplateMatcher(pack)
    bgr = as_bgr(captured)
    template_matches = []
    for template in pack.templates.values():
        match = matcher.match(bgr, template)
        template_matches.append(
            {
                "name": template.name,
                "page": template.page,
                "score": round(float(match.score), 4) if match is not None else 0.0,
                "threshold": template.threshold,
                "matched": bool(match is not None and match.matched),
                "bbox": list(match.bbox) if match is not None else [],
                "normalized_center": (
                    [round(float(value), 6) for value in match.normalized_center]
                    if match is not None
                    else []
                ),
            }
        )
    template_matches.sort(key=lambda item: item["score"], reverse=True)

    ocr = WindowsOcrEngine().recognize(image_path, language="ja")
    lines = [line.text for line in ocr.lines]
    visual = matcher.best_page(bgr)
    observation = TaskScreenObservation(
        captured=captured,
        bgr=bgr,
        image_path=str(image_path),
        ocr=ocr,
        ocr_text=compact_ocr_text(lines),
        ocr_page_hint=classify_ocr_lines(lines),
        ocr_error="",
        visual=visual,
        anchor_hit=None,
        retained_image=True,
        duration_ms=0,
    )
    classification = TaskPageClassifier().classify(observation)
    geometry = backend.get_viewport_geometry()
    report = {
        "image_path": str(image_path),
        "backend_id": str(getattr(device, "backend_id", "")),
        "viewport": {"width": captured.width, "height": captured.height},
        "geometry": {
            "width": geometry.width,
            "height": geometry.height,
            "dpi_scale": geometry.dpi_scale,
        },
        "task_ui_pack": pack.version,
        "template_matches": template_matches,
        "visual_page": visual.page if visual is not None else "",
        "visual_score": round(float(visual.score), 4) if visual is not None else 0.0,
        "ocr_page_hint": observation.ocr_page_hint,
        "ocr_text": observation.ocr_text[:2000],
        "classification": {
            "page_kind": classification.page_kind,
            "known": classification.known,
            "source": classification.source,
            "substate": classification.substate,
            "evidence": list(classification.evidence),
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
