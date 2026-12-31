from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field


@dataclass(slots=True)
class SkillOffer:
    skill_id: str
    name: str
    hint_level: int
    price: int
    available: bool = True
    owned: bool = False
    selected: bool = False
    select_enabled: bool | None = None


@dataclass(slots=True)
class SkillRule:
    skill_id: str
    priority: int
    stage_level: int = 1
    kind: str = "purchase"  # purchase / upgrade
    upgrade_from_id: str | None = None
    reserve_first: bool = False


@dataclass(slots=True)
class PurchasePlan:
    selected: list[SkillOffer] = field(default_factory=list)
    remaining_points: int = 0
    reserved_points: int = 0
    skipped_reason: dict[str, str] = field(default_factory=dict)


def plan_retry_purchases(
    offers: list[SkillOffer],
    allowed_order: Sequence[str] | Mapping[str, int],
    available_points: int,
    *,
    prefer_hints: tuple[int, ...] = (5, 4),
) -> PurchasePlan:
    """Plan alarm-race skill purchases by priority group, then hint level.

    A mapping maps skill ids to priority levels 1-4.  Skills in the same group
    have no relative user priority; their ids only stabilize planning output.
    Lists keep the legacy explicit-order behavior for existing callers.
    """
    if available_points < 0:
        raise ValueError("available_points 不能为负数")
    by_id = {offer.skill_id: offer for offer in offers}
    remaining = available_points
    selected: list[SkillOffer] = []
    skipped: dict[str, str] = {}
    selected_ids: set[str] = set()

    if isinstance(allowed_order, Mapping):
        priority_levels = {
            str(skill_id): max(1, min(4, int(level or 1)))
            for skill_id, level in allowed_order.items()
        }
        ordered_ids: list[str] = []
        for level in range(1, 5):
            for hint in prefer_hints:
                ordered_ids.extend(
                    sorted(
                        skill_id
                        for skill_id, skill_level in priority_levels.items()
                        if skill_level == level
                        and skill_id in by_id
                        and by_id[skill_id].hint_level == hint
                    )
                )
        ordered_ids = list(dict.fromkeys(ordered_ids))
        ordered_ids_set = set(priority_levels)
        tiers = [
            [
                skill_id
                for skill_id in ordered_ids
                if priority_levels.get(skill_id) == level
            ]
            for level in range(1, 5)
        ]
    else:
        ordered_ids = list(allowed_order)
        rank = {skill_id: index for index, skill_id in enumerate(ordered_ids)}
        ordered_ids_set = set(ordered_ids)
        tiers = [
            sorted(
                [
                    skill_id
                    for skill_id in ordered_ids
                    if skill_id in by_id and by_id[skill_id].hint_level == hint
                ],
                key=lambda skill_id: rank[skill_id],
            )
            for hint in prefer_hints
        ]

    for tier_ids in tiers:
        for skill_id in tier_ids:
            offer = by_id[skill_id]
            if offer.owned or offer.selected or skill_id in selected_ids:
                skipped[skill_id] = "already_owned"
                continue
            if not offer.available:
                skipped[skill_id] = "unavailable"
                continue
            if offer.price < 0:
                raise ValueError("技能价格不能为负数")
            if offer.price <= remaining:
                selected.append(offer)
                selected_ids.add(skill_id)
                remaining -= offer.price
            else:
                skipped[skill_id] = "insufficient_points"
    for offer in offers:
        if offer.skill_id not in ordered_ids_set and offer.skill_id not in skipped:
            skipped[offer.skill_id] = "not_in_preset"
    return PurchasePlan(selected=selected, remaining_points=remaining, skipped_reason=skipped)


def plan_ending_stage(
    offers: list[SkillOffer],
    rules: list[SkillRule],
    available_points: int,
    *,
    stage_level: int,
    higher_priority_reserve: int = 0,
) -> PurchasePlan:
    """Plan one priority group while preserving points for higher groups.

    ``stage_level`` selects the 1-4 priority group.  Multiple rules may share a
    group; purchases are handled before upgrades, with skill ids used only for
    deterministic output rather than user-defined ordering.
    """
    if available_points < 0 or higher_priority_reserve < 0:
        raise ValueError("点数不能为负数")
    by_id = {offer.skill_id: offer for offer in offers}
    stage_rules = sorted(
        [rule for rule in rules if rule.stage_level == stage_level],
        key=lambda rule: (rule.priority, 0 if rule.kind == "purchase" else 1, rule.skill_id),
    )
    remaining = available_points
    protected = min(higher_priority_reserve, remaining)
    selected: list[SkillOffer] = []
    skipped: dict[str, str] = {}
    handled: set[str] = set()

    # Buy newly unlocked skills first. They create value immediately and must not lose
    # points to lower-priority upgrades that happen in the same ending stage.
    for rule in [item for item in stage_rules if item.kind == "purchase"]:
        handled.add(rule.skill_id)
        offer = by_id.get(rule.skill_id)
        if offer is None:
            skipped[rule.skill_id] = "not_visible"
            continue
        if offer.owned or offer.selected:
            skipped[rule.skill_id] = "already_owned"
            continue
        if not offer.available:
            skipped[rule.skill_id] = "unavailable"
            continue
        if offer.price > remaining:
            skipped[rule.skill_id] = "insufficient_points"
            continue
        if offer.select_enabled is False:
            skipped[rule.skill_id] = "button_disabled"
            continue
        selected.append(offer)
        remaining -= offer.price

    # Upgrades may only use points left after protecting still-unbought higher-tier skills.
    spendable_for_upgrade = max(0, remaining - min(protected, remaining))
    for rule in [item for item in stage_rules if item.kind == "upgrade"]:
        handled.add(rule.skill_id)
        source = by_id.get(rule.upgrade_from_id or "")
        target = by_id.get(rule.skill_id)
        if target is None:
            skipped[rule.skill_id] = "not_visible"
            continue
        if target.owned or target.selected:
            skipped[rule.skill_id] = "already_owned"
            continue
        visible_double_circle = str(target.name or "").strip().endswith("◎")
        if source is None and not visible_double_circle:
            skipped[rule.skill_id] = "upgrade_source_missing"
            continue
        if source is not None and not source.owned and not source.selected:
            skipped[rule.skill_id] = "upgrade_source_missing"
            continue
        if not target.available:
            skipped[rule.skill_id] = "unavailable"
            continue
        if target.price > spendable_for_upgrade:
            skipped[rule.skill_id] = "reserved_or_insufficient_points"
            continue
        if target.select_enabled is False:
            skipped[rule.skill_id] = "button_disabled"
            continue
        selected.append(target)
        remaining -= target.price
        spendable_for_upgrade = max(0, remaining - min(protected, remaining))

    for offer in offers:
        if offer.skill_id not in handled:
            skipped[offer.skill_id] = "not_in_stage"
    return PurchasePlan(
        selected=selected,
        remaining_points=remaining,
        reserved_points=min(protected, remaining),
        skipped_reason=skipped,
    )
