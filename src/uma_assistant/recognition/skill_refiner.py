from __future__ import annotations

import unicodedata
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

_OCR_CHARACTER_NORMALIZATION = str.maketrans(
    {
        "〇": "○",
        "●": "○",
        "◯": "○",
        "カ": "力",
    }
)
_OCR_SYMBOL_PLACEHOLDERS = frozenset("0cOoQqUu×:ôоο".casefold())


def _match_key(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    for dash in ("‐", "‑", "‒", "–", "—", "―", "−", "-"):
        text = text.replace(dash, "ー")
    return re.sub(r"[\s_・,，。、:：;；!?！？()（）「」『』【】\[\]/\\]+", "", text)


def skill_name_key(value: object) -> str:
    """Apply the fixed normalization used for strict catalog matching only."""

    key = _match_key(value).translate(_OCR_CHARACTER_NORMALIZATION)
    return key


@dataclass(frozen=True, slots=True)
class SkillRefinementRequest:
    crop_png: bytes
    image_width: int
    image_height: int
    page_type: str = "skill_selection"
    source_hash: str = ""


@dataclass(frozen=True, slots=True)
class SkillRefinementResult:
    status: str = "error"
    candidates: tuple[str, ...] = ()
    raw_text: str = ""
    body_text: str = ""
    symbol: str = "none"
    symbol_confidence: float = 0.0
    symbol_probabilities: tuple[tuple[str, float], ...] = ()
    text_confidence: float = 0.0
    model_version: str = ""
    elapsed_ms: float = 0.0
    total_elapsed_ms: float = 0.0
    quality_flags: tuple[str, ...] = ()
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok" and bool(self.candidates)

    @property
    def refined_text(self) -> str:
        return self.candidates[0] if self.candidates else ""


class SkillNameRefiner(Protocol):
    def refine(self, request: SkillRefinementRequest) -> SkillRefinementResult:
        ...


def resolve_refined_skill(
    result: SkillRefinementResult | None,
    skill_ids_by_name: Mapping[str, str],
    skill_names_by_id: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Resolve worker candidates through exact matching and reject ambiguity."""

    if result is None or not result.ok:
        return "", ""
    normalized_ids = {
        skill_name_key(name): str(skill_id).strip()
        for name, skill_id in skill_ids_by_name.items()
        if skill_name_key(name) and str(skill_id or "").strip()
    }
    resolved: dict[str, str] = {}
    resolved_names: dict[str, str] = {}
    for candidate in result.candidates:
        key = skill_name_key(candidate)
        if not key:
            continue
        skill_id = normalized_ids.get(key)
        if skill_id:
            resolved[skill_id] = candidate
            resolved_names[skill_id] = candidate
    if len(resolved) != 1:
        return "", ""
    skill_id = next(iter(resolved))
    canonical = (skill_names_by_id or {}).get(skill_id, "").strip()
    return skill_id, canonical or resolved_names[skill_id]


def resolve_refined_skill_id(
    result: SkillRefinementResult | None,
    skill_ids_by_name: Mapping[str, str],
) -> str:
    return resolve_refined_skill(result, skill_ids_by_name)[0]


def normalized_last_character(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return unicodedata.normalize("NFKC", text[-1]).casefold()


def strip_ocr_symbol_placeholder(value: object) -> str:
    body = re.sub(r"\s+", "", str(value or "").strip())
    while body and normalized_last_character(body) in _OCR_SYMBOL_PLACEHOLDERS:
        body = body[:-1]
    return body


def assemble_refinement_candidates(
    raw_text: str,
    *,
    text_confidence: float,
    symbol: str,
    symbol_confidence: float,
    min_text_confidence: float,
    min_symbol_confidence: float,
) -> tuple[tuple[str, ...], str]:
    cleaned_raw = re.sub(r"\s+", "", str(raw_text or "").strip())
    body = strip_ocr_symbol_placeholder(cleaned_raw)
    candidates: list[str] = []

    def add(value: str) -> None:
        if value and value not in candidates:
            candidates.append(value)

    if text_confidence >= min_text_confidence:
        add(cleaned_raw)
        add(body)
    if (
        body
        and symbol in {"○", "◎", "×"}
        and text_confidence >= min_text_confidence
        and symbol_confidence >= min_symbol_confidence
    ):
        add(body + symbol)
    return tuple(candidates), body
