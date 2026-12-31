from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.inventory_scanner import SUPPORT_DETAIL_CROP, VisionInventoryScanner
from uma_assistant.recognition.image_analysis import UiTemplateMatcher, as_bgr
from uma_assistant.recognition.uma_pages import classify_ocr_lines, compact_ocr_text
from uma_assistant.recognition.windows_ocr import WindowsOcrEngine
from uma_assistant.runtime.screenshots import crop_rgb_png
from uma_assistant.workflows.game_navigation import GamePageNavigator
from uma_assistant.workflows.task_page_classifier import TaskPageClassifier
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp"}


def _natural_key(path: Path) -> list[Any]:
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", path.name)]


def _image_files(directory: str | Path) -> list[Path]:
    root = Path(directory)
    if not root.is_dir():
        raise ValueError(f"回放目录不存在：{root}")
    return sorted((item for item in root.iterdir() if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES), key=_natural_key)


def _write_report(path: str | Path | None, report: dict[str, Any]) -> None:
    if path is None:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def replay_page_classification(
    directory: str | Path,
    *,
    ocr_engine=None,
    ui_pack=None,
    template_matcher=None,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    engine = ocr_engine or WindowsOcrEngine()
    matcher = template_matcher or (UiTemplateMatcher(ui_pack) if ui_pack is not None else None)
    frames: list[dict[str, Any]] = []
    for image in _image_files(directory):
        try:
            result = engine.recognize(image, language="ja")
            text = compact_ocr_text(line.text for line in result.lines)
            ocr_page = classify_ocr_lines(line.text for line in result.lines)
            visual_page = ""
            visual_score = 0.0
            if matcher is not None:
                try:
                    visual = matcher.best_page(image)
                except Exception:
                    visual = None
                if visual is not None:
                    visual_page = visual.page
                    visual_score = float(visual.score)
            page = GamePageNavigator.combine_page_evidence(ocr_page, visual_page, visual_score)
            frames.append(
                {
                    "file": image.name,
                    "page": page,
                    "ocr_page": ocr_page,
                    "visual_page": visual_page,
                    "visual_score": round(visual_score, 4),
                    "ocr_excerpt": text[:800],
                    "error": "",
                }
            )
        except Exception as exc:
            frames.append(
                {
                    "file": image.name,
                    "page": "unknown",
                    "ocr_page": "unknown",
                    "visual_page": "",
                    "visual_score": 0.0,
                    "ocr_excerpt": "",
                    "error": str(exc),
                }
            )
    report = {
        "schema": "uma.replay.pages.v1",
        "directory": str(Path(directory).resolve()),
        "frames": frames,
        "counts": {page: sum(1 for item in frames if item["page"] == page) for page in sorted({item["page"] for item in frames})},
    }
    _write_report(output_path, report)
    return report


def _expected_task_page_kinds(
    directory: str | Path,
    *,
    expected_pages: dict[str, Any] | None = None,
    manifest_path: str | Path | None = None,
) -> tuple[dict[str, list[str]], Path | None]:
    if expected_pages is not None:
        normalized: dict[str, list[str]] = {}
        for name, value in expected_pages.items():
            values = [value] if isinstance(value, str) else list(value or [])
            normalized[Path(str(name)).name] = [str(item) for item in values if str(item or "")]
        return normalized, None

    root = Path(directory)
    candidate = Path(manifest_path) if manifest_path is not None else root / "capture-manifest.json"
    if not candidate.is_file():
        if manifest_path is not None:
            raise FileNotFoundError(f"回放清单不存在：{candidate}")
        return {}, None
    payload = json.loads(candidate.read_text(encoding="utf-8"))
    entries = payload.get("captures", []) if isinstance(payload, dict) else payload
    normalized = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not entry.get("file"):
            continue
        raw_kinds = entry.get("page_kinds") or entry.get("page_kind") or []
        kinds = [raw_kinds] if isinstance(raw_kinds, str) else list(raw_kinds)
        normalized[Path(str(entry["file"])).name] = [
            str(item) for item in kinds if str(item or "")
        ]
    return normalized, candidate


def _task_replay_crop(ui_pack) -> tuple[tuple[int, int] | None, tuple[int, int, int, int] | None]:
    if ui_pack is None:
        return None, None
    manifest = dict(getattr(ui_pack, "manifest", {}) or {})
    source_size = manifest.get("source_capture_size") or manifest.get("reference_capture_size")
    crop = manifest.get("runtime_client_crop") or manifest.get("reference_client_crop")
    if not (isinstance(source_size, list) and len(source_size) == 2):
        return None, None
    if not (isinstance(crop, list) and len(crop) == 4):
        return None, None
    return (
        (max(1, int(source_size[0])), max(1, int(source_size[1]))),
        tuple(max(0, int(item)) for item in crop),
    )


def replay_task_page_classification(
    directory: str | Path,
    *,
    ui_pack=None,
    ocr_engine=None,
    template_matcher=None,
    classifier=None,
    output_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
    expected_pages: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Replay multi-round task classification without connecting to the game.

    Reference captures are cropped to the runtime client viewport before OCR and
    visual matching. Unexpected pages are retained as evidence rather than being
    silently coerced into a known page kind.
    """

    root = Path(directory)
    images = _image_files(root)
    engine = ocr_engine or WindowsOcrEngine()
    matcher = template_matcher or (UiTemplateMatcher(ui_pack) if ui_pack is not None else None)
    task_classifier = classifier or TaskPageClassifier()
    expected, used_manifest = _expected_task_page_kinds(
        root,
        expected_pages=expected_pages,
        manifest_path=manifest_path,
    )
    expected_size, client_crop = _task_replay_crop(ui_pack)
    frames: list[dict[str, Any]] = []
    temp_root = Path(tempfile.gettempdir()) / f"uma-task-replay-{uuid.uuid4().hex}"
    temp_root.mkdir(parents=True, exist_ok=True)
    try:
        for index, image in enumerate(images):
            expected_kinds = list(expected.get(image.name, []))
            expectation = "unchecked"
            try:
                bgr = as_bgr(image)
                height, width = bgr.shape[:2]
                cropped = bool(
                    expected_size == (width, height)
                    and client_crop is not None
                    and client_crop[0] + client_crop[2] <= width
                    and client_crop[1] + client_crop[3] <= height
                )
                if cropped:
                    left, top, crop_width, crop_height = client_crop
                    bgr = bgr[top : top + crop_height, left : left + crop_width].copy()
                    rgb = bgr[:, :, ::-1].copy()
                    ocr_source = temp_root / f"{index + 1:04d}-{image.stem}.png"
                    Image.fromarray(rgb).save(ocr_source)
                else:
                    ocr_source = image
                height, width = bgr.shape[:2]
                result = engine.recognize(ocr_source, language="ja")
                lines = [line.text for line in result.lines]
                ocr_text = compact_ocr_text(lines)
                ocr_page_hint = classify_ocr_lines(lines)
                visual = None
                if matcher is not None:
                    try:
                        visual = matcher.best_page(bgr)
                    except Exception:
                        visual = None
                observation = TaskScreenObservation(
                    captured=CapturedViewport(width, height, width * 3, "BGR", b""),
                    bgr=bgr,
                    image_path=str(image),
                    ocr=result,
                    ocr_text=ocr_text,
                    ocr_page_hint=ocr_page_hint,
                    ocr_error="",
                    visual=visual,
                    anchor_hit=None,
                    retained_image=False,
                    duration_ms=0,
                )
                classification = task_classifier.classify(observation)
                page_kind = classification.page_kind if classification.known else ""
                if expected_kinds:
                    expectation = "matched" if page_kind in expected_kinds else "mismatch"
                frames.append(
                    {
                        "file": image.name,
                        "page_kind": page_kind,
                        "known": classification.known,
                        "confidence": round(float(classification.confidence), 4),
                        "source": classification.source,
                        "substate": classification.substate,
                        "evidence": list(classification.evidence),
                        "ocr_page_hint": ocr_page_hint,
                        "visual_page": visual.page if visual is not None else "",
                        "visual_score": round(float(visual.score), 4) if visual is not None else 0.0,
                        "ocr_excerpt": ocr_text[:800],
                        "expected_page_kinds": expected_kinds,
                        "expectation": expectation,
                        "client_cropped": cropped,
                        "error": "",
                    }
                )
            except Exception as exc:
                if expected_kinds:
                    expectation = "mismatch"
                frames.append(
                    {
                        "file": image.name,
                        "page_kind": "",
                        "known": False,
                        "confidence": 0.0,
                        "source": "error",
                        "substate": "",
                        "evidence": [],
                        "ocr_page_hint": "",
                        "visual_page": "",
                        "visual_score": 0.0,
                        "ocr_excerpt": "",
                        "expected_page_kinds": expected_kinds,
                        "expectation": expectation,
                        "client_cropped": False,
                        "error": str(exc),
                    }
                )
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)

    actual_counts: dict[str, int] = {}
    for frame in frames:
        key = str(frame["page_kind"] or "unknown")
        actual_counts[key] = actual_counts.get(key, 0) + 1
    report = {
        "schema": "uma.replay.task_pages.v1",
        "directory": str(root.resolve()),
        "manifest": str(used_manifest.resolve()) if used_manifest is not None else "",
        "ui_pack_version": str(getattr(ui_pack, "version", "")) if ui_pack is not None else "",
        "frames": frames,
        "counts": dict(sorted(actual_counts.items())),
        "summary": {
            "frames": len(frames),
            "known": sum(1 for frame in frames if frame["known"]),
            "unknown": sum(1 for frame in frames if not frame["known"]),
            "errors": sum(1 for frame in frames if frame["error"]),
            "checked": sum(1 for frame in frames if frame["expectation"] != "unchecked"),
            "matched": sum(1 for frame in frames if frame["expectation"] == "matched"),
            "mismatched": sum(1 for frame in frames if frame["expectation"] == "mismatch"),
        },
    }
    _write_report(output_path, report)
    return report


def _detail_candidates(directory: str | Path) -> list[Path]:
    images = _image_files(directory)
    matched = [
        item
        for item in images
        if re.fullmatch(r"scan-support-detail-\d+\.png", item.name, re.IGNORECASE)
    ]
    if matched:
        return matched
    return [item for item in images if not item.stem.endswith("-crop")]


def replay_support_detail_recognition(
    directory: str | Path,
    llm_client,
    *,
    ocr_engine=None,
    ui_pack=None,
    display_mode: str = "landscape",
    max_tokens: int = 1600,
    output_path: str | Path | None = None,
    parse_attempts: int = 3,
    max_frames: int = 300,
    sleep_fn=time.sleep,
) -> dict[str, Any]:
    root = Path(directory)
    ocr = ocr_engine or WindowsOcrEngine()
    scanner = VisionInventoryScanner(
        llm_client,
        ocr_engine=ocr,
        ui_pack=ui_pack,
        display_mode=display_mode,
        max_tokens=max_tokens,
        parse_attempts=max(1, int(parse_attempts)),
    )
    detail_crop = scanner._box("support_detail.crop", SUPPORT_DETAIL_CROP)
    system_prompt, user_prompt = scanner._support_detail_prompt()
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    frames = _detail_candidates(root)[: max(1, int(max_frames))]
    temp_dir = Path(tempfile.gettempdir()) / f"uma-replay-{uuid.uuid4().hex}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        for index, frame in enumerate(frames):
            crop_path = frame
            crop_sibling = frame.with_name(f"{frame.stem}-crop{frame.suffix}")
            if crop_sibling.is_file():
                crop_path = crop_sibling
            elif frame.suffix.lower() == ".png":
                try:
                    crop_path = crop_rgb_png(frame, temp_dir / f"{index + 1:04d}-crop.png", detail_crop)
                except Exception:
                    crop_path = frame
            ocr_hint, ocr_text = scanner._detail_ocr_context(frame)
            entry = None
            last_error = ""
            for attempt in range(1, scanner.parse_attempts + 1):
                prompt = user_prompt
                if attempt > 1:
                    prompt += "\n上一次回复未通过结构校验，请重新读取当前图片并只返回规定 JSON 对象。"
                if ocr_hint:
                    prompt += f"\nWindows OCR 辅助线索（可能有误，请与图像核对）：{ocr_hint}"
                try:
                    data = llm_client.complete_json(
                        crop_path,
                        system_prompt=system_prompt,
                        user_prompt=prompt,
                        max_tokens=max_tokens,
                        attempts=1,
                    )
                except Exception as exc:
                    last_error = str(exc)
                    if attempt < scanner.parse_attempts:
                        sleep_fn(min(0.4 * attempt, 1.5))
                    continue
                raw_card = scanner._support_card_payload(data)
                if raw_card is None:
                    last_error = "响应缺少 support_card 对象"
                    if attempt < scanner.parse_attempts:
                        sleep_fn(min(0.4 * attempt, 1.5))
                    continue
                raw_card.setdefault("card_name", raw_card.get("display_name") or raw_card.get("name") or raw_card.get("title"))
                entry = scanner._normalize_entry("support_cards", raw_card)
                if entry is not None:
                    break
                last_error = "卡名缺失、过长或结构无效"
                if attempt < scanner.parse_attempts:
                    sleep_fn(min(0.4 * attempt, 1.5))
            if entry is None:
                warnings.append(f"{frame.name}：{last_error or '识别失败'}")
                continue
            entry["metadata"]["replay_file"] = frame.name
            entry["metadata"]["ocr_page"] = classify_ocr_lines(ocr_text)
            records.append(entry)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    report = {
        "schema": "uma.replay.support_details.v1",
        "directory": str(root.resolve()),
        "frames": len(frames),
        "parsed": len(records),
        "failed": len(warnings),
        "records": records,
        "warnings": warnings,
    }
    _write_report(output_path, report)
    return report
