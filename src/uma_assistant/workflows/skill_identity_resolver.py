from __future__ import annotations

import hashlib
import io
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from uma_assistant.recognition.image_analysis import difference_hash, load_bgr
from uma_assistant.recognition.skill_learning import LearningCollector, LearningSample
from uma_assistant.recognition.skill_refiner import (
    SkillNameRefiner,
    SkillRefinementRequest,
    SkillRefinementResult,
    resolve_refined_skill,
    skill_name_key,
)
from uma_assistant.workflows.skill_list_row_parser import SkillListRowCandidate
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


@dataclass(frozen=True, slots=True)
class ResolvedSkillIdentity:
    """Identity result for one parsed OCR row."""

    raw_name_key: str
    skill_id: str
    display_name: str
    identity_confirmed: bool
    refinement_status: str = "not_needed"
    refined_name: str = ""


@dataclass(frozen=True, slots=True)
class _CachedRefinement:
    observation: TaskScreenObservation
    identity: ResolvedSkillIdentity
    row_index: int


class SkillIdentityResolver:
    """Strict skill-name matching and optional refiner orchestration.

    The resolver only decides skill identity. It never changes price, owned,
    selected, button availability or skill points.
    """

    def __init__(
        self,
        *,
        skill_ids_by_name: Mapping[str, str] | None = None,
        name_refiner: SkillNameRefiner | None = None,
        name_refiner_shadow: bool = False,
        learning_collector: LearningCollector | None = None,
        event_log: Any | None = None,
        cache_across_pages: bool = True,
    ) -> None:
        self.name_refiner = name_refiner
        self.name_refiner_shadow = bool(name_refiner_shadow)
        self.learning_collector = learning_collector
        self.event_log = event_log
        self.cache_across_pages = bool(cache_across_pages)
        self._skill_ids_by_name = {
            skill_name_key(name): str(skill_id)
            for name, skill_id in (skill_ids_by_name or {}).items()
            if skill_name_key(name) and str(skill_id or "").strip()
        }
        self._skill_names_by_id: dict[str, str] = {}
        for name, skill_id in (skill_ids_by_name or {}).items():
            identifier = str(skill_id or "").strip()
            display_name = str(name or "").strip()
            if identifier and display_name and identifier not in self._skill_names_by_id:
                self._skill_names_by_id[identifier] = display_name
        self._refinement_cache: dict[tuple[str, str], _CachedRefinement] = {}

    def resolve_name(self, display_name: str) -> str:
        """Return the legacy strict lookup result, including the normalized key fallback."""

        key = skill_name_key(display_name)
        if not key:
            return ""
        return self._skill_ids_by_name.get(key, key)

    def resolve(
        self,
        candidate: SkillListRowCandidate,
        observation: TaskScreenObservation | None = None,
        *,
        allow_refinement: bool = True,
    ) -> ResolvedSkillIdentity:
        display_name = candidate.compact_text
        raw_name_key = skill_name_key(display_name)
        if not raw_name_key:
            return ResolvedSkillIdentity(
                raw_name_key="",
                skill_id="",
                display_name=display_name,
                identity_confirmed=False,
            )
        strict_id = self._skill_ids_by_name.get(raw_name_key)
        if strict_id:
            return ResolvedSkillIdentity(
                raw_name_key=raw_name_key,
                skill_id=strict_id,
                display_name=display_name,
                identity_confirmed=True,
            )
        unresolved = ResolvedSkillIdentity(
            raw_name_key=raw_name_key,
            skill_id=raw_name_key,
            display_name=display_name,
            identity_confirmed=False,
        )
        if observation is None or not allow_refinement:
            return unresolved
        return self._refine_row(
            observation,
            candidate,
            display_name,
            raw_name_key,
            unresolved,
        )

    @staticmethod
    def _encode_png(image: np.ndarray) -> bytes:
        rgb = np.ascontiguousarray(np.asarray(image)[:, :, :3][:, :, ::-1])
        buffer = io.BytesIO()
        Image.fromarray(rgb).save(buffer, format="PNG", optimize=False)
        return buffer.getvalue()

    @staticmethod
    def _refinement_crop(
        observation: TaskScreenObservation,
        candidate: SkillListRowCandidate,
    ) -> np.ndarray | None:
        bgr = observation.bgr
        if bgr is None and observation.image_path:
            try:
                image_path = Path(observation.image_path)
                if image_path.is_file():
                    bgr = load_bgr(image_path)
            except Exception:
                bgr = None
        if bgr is None:
            return None
        image_height, image_width = int(bgr.shape[0]), int(bgr.shape[1])
        # Candidate coordinates originate from the observation OCR image. Use
        # its dimensions when available to keep crop math compatible with the
        # historical reader implementation.
        ocr = observation.ocr
        source_width = float((ocr.image_width if ocr is not None else 0) or image_width)
        source_height = float((ocr.image_height if ocr is not None else 0) or image_height)
        scale_x = image_width / max(source_width, 1.0)
        scale_y = image_height / max(source_height, 1.0)
        line_left = candidate.x * scale_x
        line_top = candidate.y * scale_y
        line_width = candidate.width * scale_x
        line_height = max(8.0, candidate.height * scale_y)
        pad_y = max(2.0, round(line_height * 0.18))
        pad_right = max(7.0, round(line_height * 0.80))
        left = max(0, int(line_left) - 2)
        top = max(0, int(line_top) - int(pad_y))
        right = min(image_width, int(round(line_left + line_width + pad_right)))
        bottom = min(image_height, int(round(line_top + line_height + pad_y)))
        if right - left < 4 or bottom - top < 4:
            return None
        return np.ascontiguousarray(bgr[top:bottom, left:right])

    def _emit_event(self, kind: str, message: str, **details: Any) -> None:
        if self.event_log is None:
            return
        try:
            self.event_log.write(kind, message, **details)
        except Exception:
            return

    def _refine_row(
        self,
        observation: TaskScreenObservation,
        candidate: SkillListRowCandidate,
        display_name: str,
        raw_name_key: str,
        unresolved: ResolvedSkillIdentity,
    ) -> ResolvedSkillIdentity:
        crop = self._refinement_crop(observation, candidate)
        if crop is None:
            return unresolved
        png = self._encode_png(crop)
        png_hash = hashlib.sha256(png).hexdigest()
        try:
            crop_signature = difference_hash(crop)
        except Exception:
            crop_signature = png_hash
        cache_key = (raw_name_key, crop_signature)
        cached = self._refinement_cache.get(cache_key)
        if cached is not None:
            if cached.identity.refinement_status != "error" or (
                cached.observation is observation
                and cached.row_index == candidate.row_index
            ):
                return cached.identity

        result: SkillRefinementResult
        if self.name_refiner is not None:
            request = SkillRefinementRequest(
                crop_png=png,
                image_width=int(crop.shape[1]),
                image_height=int(crop.shape[0]),
                page_type="skill_selection",
                source_hash=png_hash,
            )
            try:
                result = self.name_refiner.refine(request)
            except Exception as exc:
                result = SkillRefinementResult(
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                )
        else:
            result = SkillRefinementResult(
                status="error",
                error="skill name refiner is not configured",
            )

        resolved_id = ""
        resolved_name = ""
        if result.ok:
            resolved_id, resolved_name = resolve_refined_skill(
                result,
                self._skill_ids_by_name,
                self._skill_names_by_id,
            )
        applied = bool(resolved_id and not self.name_refiner_shadow)
        if result.ok or result.status != "error":
            event_kind = (
                "task.skill_reader.name_refiner_applied"
                if applied
                else "task.skill_reader.name_refiner_shadow"
                if self.name_refiner_shadow and resolved_id
                else "task.skill_reader.name_refiner_rejected"
            )
            self._emit_event(
                event_kind,
                "技能名称已由独立 OCR Worker 重新识别"
                if applied
                else "技能名称 OCR 候选未应用",
                success=applied,
                skill_id=resolved_id,
                refined_name=resolved_name,
                raw_text=result.raw_text,
                body_text=result.body_text,
                symbol=result.symbol,
                symbol_confidence=round(float(result.symbol_confidence), 6),
                text_confidence=round(float(result.text_confidence), 6),
                model_version=result.model_version,
                elapsed_ms=round(float(result.elapsed_ms), 3),
                total_elapsed_ms=round(float(result.total_elapsed_ms), 3),
                quality_flags=list(result.quality_flags),
            )
        elif result.status == "error":
            self._emit_event(
                "task.skill_reader.name_refiner_failed",
                "独立 OCR Worker 未返回可用技能名称",
                success=False,
                error=result.error,
                model_version=result.model_version,
                elapsed_ms=round(float(result.elapsed_ms), 3),
                total_elapsed_ms=round(float(result.total_elapsed_ms), 3),
            )

        if not resolved_id and self.learning_collector is not None and png:
            reason = (
                "low_confidence"
                if "low_symbol_confidence" in result.quality_flags
                or "low_text_confidence" in result.quality_flags
                else "unresolved"
            )
            self.learning_collector.enqueue(
                LearningSample(
                    crop_png=png,
                    source_hash=hashlib.sha256(
                        f"{observation.image_path}|{raw_name_key}".encode("utf-8")
                    ).hexdigest(),
                    image_width=int(crop.shape[1]),
                    image_height=int(crop.shape[0]),
                    page_type="skill_selection",
                    candidate_text=display_name,
                    refined_text=resolved_name or result.refined_text,
                    symbol=result.symbol,
                    text_confidence=float(result.text_confidence),
                    symbol_confidence=float(result.symbol_confidence),
                    model_version=result.model_version,
                    reason=reason,
                    quality_flags=result.quality_flags,
                )
            )

        if applied:
            identity = ResolvedSkillIdentity(
                raw_name_key=raw_name_key,
                skill_id=resolved_id,
                display_name=resolved_name or display_name,
                identity_confirmed=True,
                refinement_status=result.status,
                refined_name=resolved_name,
            )
        else:
            identity = ResolvedSkillIdentity(
                raw_name_key=raw_name_key,
                skill_id=unresolved.skill_id,
                display_name=display_name,
                identity_confirmed=False,
                refinement_status=result.status,
                # Preserve the worker candidate even when it is outside the
                # preset catalog.  Page continuity can use the visible name
                # without turning this row into a learnable target.
                refined_name=result.refined_text if result.ok else "",
            )
        self._refinement_cache[cache_key] = _CachedRefinement(
            observation=observation,
            identity=identity,
            row_index=candidate.row_index,
        )
        return identity
