from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from uma_assistant.data.factor_options import (
    aptitude_grade_for_factor,
    aptitude_meets_a,
    specified_factor_option,
)
from uma_assistant.domain.enums import FactorType


@dataclass(slots=True)
class FactorValue:
    factor_id: str
    name: str
    factor_type: FactorType
    level: int = 1
    stars: int = 0
    source: str = "current"


@dataclass(slots=True)
class FactorCandidate:
    candidate_id: str
    factors: list[FactorValue]
    parent_factors: list[FactorValue] = field(default_factory=list)


@dataclass(slots=True)
class FactorTarget:
    factor_id: str
    name: str
    priority: int
    factor_type: FactorType = FactorType.WHITE
    min_count: int = 1
    min_level: int = 1


@dataclass(slots=True)
class StarRequirement:
    factor_type: FactorType
    min_stars: int = 0
    factor_id: str | None = None


@dataclass(slots=True)
class FactorEvaluation:
    candidate_id: str
    eligible: bool
    meets_target: bool
    score: tuple[int, ...]
    misses: list[str]
    matched_white_count: int
    white_priority_score: int
    pink_stars: int
    green_stars: int


@dataclass(slots=True)
class SpecifiedFactorDecision:
    primary_factor_id: str
    secondary_factor_id: str = ""
    selected_factor_id: str = ""
    selected_name: str = ""
    selected_factor_type: str = ""
    selected_priority: int = 0
    fallback_used: bool = False
    skipped_reasons: list[str] = field(default_factory=list)

    @property
    def has_selection(self) -> bool:
        return bool(self.selected_factor_id)

    def as_dict(self) -> dict[str, object]:
        return {
            "primary_factor_id": self.primary_factor_id,
            "secondary_factor_id": self.secondary_factor_id,
            "selected_factor_id": self.selected_factor_id,
            "selected_name": self.selected_name,
            "selected_factor_type": self.selected_factor_type,
            "selected_priority": self.selected_priority,
            "fallback_used": self.fallback_used,
            "skipped_reasons": list(self.skipped_reasons),
        }


def _declared_factor_type(value: object) -> FactorType | None:
    try:
        return FactorType(str(value or "").strip().casefold())
    except ValueError:
        return None


def select_specified_factor(
    primary_factor_id: object,
    secondary_factor_id: object = "",
    *,
    primary_factor_type: object = "",
    secondary_factor_type: object = "",
    aptitude_grades: Mapping[str, object] | None = None,
) -> SpecifiedFactorDecision:
    """Choose the first selectable completion factor with second-choice fallback.

    Blue factors are always selectable. Pink factors are selectable only when
    the matching aptitude is A or S; otherwise the second choice is attempted.
    """

    primary_raw = str(primary_factor_id or "").strip()
    secondary_raw = str(secondary_factor_id or "").strip()
    decision = SpecifiedFactorDecision(
        primary_factor_id=primary_raw,
        secondary_factor_id=secondary_raw,
    )
    if not primary_raw:
        if secondary_raw:
            decision.skipped_reasons.append("primary_missing")
        return decision

    candidates = (
        (1, primary_raw, primary_factor_type),
        (2, secondary_raw, secondary_factor_type),
    )
    grades = aptitude_grades or {}
    for priority, raw_id, declared_type in candidates:
        if not raw_id:
            continue
        option = specified_factor_option(raw_id)
        factor_type = option.factor_type if option is not None else _declared_factor_type(declared_type)
        if factor_type is None:
            decision.skipped_reasons.append(
                f"priority_{priority}:unknown_factor:{raw_id}"
            )
            continue
        if factor_type is FactorType.BLUE:
            decision.selected_factor_id = option.factor_id if option is not None else raw_id
            decision.selected_name = option.name if option is not None else raw_id
            decision.selected_factor_type = factor_type.value
            decision.selected_priority = priority
            decision.fallback_used = priority == 2
            return decision
        if factor_type is FactorType.PINK:
            grade = aptitude_grade_for_factor(raw_id, grades)
            if aptitude_meets_a(grade):
                decision.selected_factor_id = option.factor_id if option is not None else raw_id
                decision.selected_name = option.name if option is not None else raw_id
                decision.selected_factor_type = factor_type.value
                decision.selected_priority = priority
                decision.fallback_used = priority == 2
                return decision
            decision.skipped_reasons.append(
                f"priority_{priority}:aptitude_below_a:{option.name if option is not None else raw_id}:{grade or 'unknown'}"
            )
            continue
        decision.skipped_reasons.append(
            f"priority_{priority}:not_specifiable_type:{factor_type.value}"
        )
    return decision


def _current_only(factors: list[FactorValue]) -> list[FactorValue]:
    return [factor for factor in factors if factor.source == "current"]


def evaluate_factor_candidates(
    candidates: list[FactorCandidate],
    white_targets: list[FactorTarget],
    *,
    star_requirements: list[StarRequirement] | None = None,
) -> list[FactorEvaluation]:
    star_requirements = star_requirements or []
    results: list[FactorEvaluation] = []
    for candidate in candidates:
        # Parent factors are never allowed to satisfy current-run targets.
        factors = _current_only(candidate.factors)
        white = [item for item in factors if item.factor_type is FactorType.WHITE]
        by_white_id: dict[str, list[FactorValue]] = {}
        for item in white:
            by_white_id.setdefault(item.factor_id, []).append(item)
        misses: list[str] = []
        matched_count = 0
        priority_score = 0
        for target in sorted(white_targets, key=lambda item: (item.priority, item.factor_id)):
            matches = [item for item in by_white_id.get(target.factor_id, []) if item.level >= target.min_level]
            if len(matches) < target.min_count:
                misses.append(f"white:{target.factor_id}")
            else:
                matched_count += 1
                priority_score += 1000 // max(target.priority, 1)

        # The current-run factor screen contains at most one blue, one pink and
        # one green factor. Multiple entries of the same color indicate a scan
        # inconsistency and invalidate the candidate instead of summing stars.
        colored_by_type: dict[FactorType, FactorValue] = {}
        duplicate_colors: set[FactorType] = set()
        for item in factors:
            if item.factor_type not in {FactorType.BLUE, FactorType.PINK, FactorType.GREEN}:
                continue
            if item.factor_type in colored_by_type:
                duplicate_colors.add(item.factor_type)
            else:
                colored_by_type[item.factor_type] = item

        pink_factor = colored_by_type.get(FactorType.PINK)
        green_factor = colored_by_type.get(FactorType.GREEN)
        pink_stars = int(pink_factor.stars) if pink_factor is not None else 0
        green_stars = int(green_factor.stars) if green_factor is not None else 0
        eligible = True
        for factor_type in sorted(duplicate_colors, key=lambda value: value.value):
            eligible = False
            misses.append(f"duplicate_color:{factor_type.value}")

        for requirement in star_requirements:
            factor = colored_by_type.get(requirement.factor_type)
            required_id = str(requirement.factor_id or "").strip()
            if factor is None:
                if requirement.min_stars > 0:
                    eligible = False
                    misses.append(f"stars:{requirement.factor_type.value}")
                elif required_id:
                    eligible = False
                    misses.append(f"factor:{requirement.factor_type.value}:{required_id}")
                continue
            if factor.stars < requirement.min_stars:
                eligible = False
                misses.append(f"stars:{requirement.factor_type.value}")
            if required_id and factor.factor_id != required_id:
                eligible = False
                misses.append(f"factor:{requirement.factor_type.value}:{required_id}")
        white_quality = sum(min(item.level, 5) for item in white)
        score = (
            1 if eligible else 0,
            len(white_targets) - sum(1 for item in misses if item.startswith("white:")),
            priority_score,
            matched_count,
            white_quality,
            pink_stars,
            green_stars,
        )
        meets_target = eligible and not any(item.startswith("white:") for item in misses)
        results.append(
            FactorEvaluation(
                candidate_id=candidate.candidate_id,
                eligible=eligible,
                meets_target=meets_target,
                score=score,
                misses=misses,
                matched_white_count=matched_count,
                white_priority_score=priority_score,
                pink_stars=pink_stars,
                green_stars=green_stars,
            )
        )
    results.sort(key=lambda item: (item.score, item.candidate_id), reverse=True)
    return results


def select_best_factor_candidate(
    candidates: list[FactorCandidate],
    white_targets: list[FactorTarget],
    *,
    star_requirements: list[StarRequirement] | None = None,
) -> tuple[FactorEvaluation | None, bool]:
    evaluations = evaluate_factor_candidates(candidates, white_targets, star_requirements=star_requirements)
    eligible = [item for item in evaluations if item.eligible]
    if not eligible:
        return None, False
    best = eligible[0]
    return best, best.meets_target
