from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from uma_assistant.data.catalog import CatalogService
from uma_assistant.data.event_skills import EventSkillReferences, SCENARIO_LABELS


PRESET_CATALOG_CATEGORIES = {
    "alarm_skill": "skill",
    "ending_skill": "skill",
    "inheritance_factor": "white_factor",
}


@dataclass(frozen=True, slots=True)
class PresetCatalogCandidate:
    internal_id: str
    display_name: str
    category: str
    detail: str = ""
    aliases: tuple[str, ...] = ()
    metadata: dict[str, Any] | None = None


class PresetCatalogSource(Protocol):
    """Database-to-editor boundary for future complex preset filtering."""

    def list_candidates(
        self,
        preset_kind: str,
        *,
        query: str = "",
        filters: dict[str, Any] | None = None,
    ) -> list[PresetCatalogCandidate]: ...


class CatalogPresetProvider:
    """Expose the local catalog without coupling editors to filter implementation."""

    def __init__(
        self,
        catalog: CatalogService,
        event_references: EventSkillReferences | None = None,
    ) -> None:
        self.catalog = catalog
        self.event_references = event_references or EventSkillReferences.empty()
        self._support_skill_index: dict[str, tuple[str, ...]] | None = None

    def invalidate_cache(self) -> None:
        self._support_skill_index = None

    def support_learnable_skill_ids(self, support_internal_id: str) -> tuple[str, ...]:
        support_key = str(support_internal_id or "").strip()
        if not support_key:
            return ()
        values = set(self._catalog_support_skill_index().get(support_key, ()))
        values.update(self.event_references.support_skills(support_key))
        return tuple(sorted(values))

    @staticmethod
    def _matches_filters(candidate: PresetCatalogCandidate, filters: dict[str, Any]) -> bool:
        metadata = candidate.metadata or {}
        for key, expected in filters.items():
            actual = metadata.get(key)
            if isinstance(expected, (list, tuple, set, frozenset)):
                if actual not in expected:
                    return False
            elif actual != expected:
                return False
        return True

    def list_candidates(
        self,
        preset_kind: str,
        *,
        query: str = "",
        filters: dict[str, Any] | None = None,
    ) -> list[PresetCatalogCandidate]:
        try:
            category = PRESET_CATALOG_CATEGORIES[preset_kind]
        except KeyError as exc:
            raise ValueError(f"不支持的预设数据来源：{preset_kind}") from exc
        generic_filters = dict(filters or {})
        availability: dict[str, dict[str, list[str]]] = {}
        requested_sources: set[str] | None = None
        if "learnable_scope" in generic_filters:
            scope = generic_filters.pop("learnable_scope") or {}
            if category == "skill":
                raw_sources = scope.get("sources")
                if isinstance(raw_sources, (list, tuple, set, frozenset)):
                    requested_sources = {str(item) for item in raw_sources}
                availability = self._availability_for_scope(
                    scope,
                    requested_sources=requested_sources,
                )
        normalized_query = "".join(str(query or "").casefold().split())
        candidates: list[PresetCatalogCandidate] = []
        for item in self.catalog.list_models(category):
            if not item.enabled:
                continue
            metadata = dict(item.metadata)
            if category == "skill" and requested_sources is not None:
                source_labels = availability.get(item.internal_id)
                if not source_labels:
                    continue
                metadata["learnable_sources"] = sorted(source_labels)
                metadata["learnable_source_labels"] = [
                    label
                    for labels in source_labels.values()
                    for label in labels
                ]
            elif category == "skill" and availability:
                source_labels = availability.get(item.internal_id)
                if not source_labels:
                    continue
                metadata["learnable_sources"] = sorted(source_labels)
                metadata["learnable_source_labels"] = [
                    label
                    for labels in source_labels.values()
                    for label in labels
                ]
            if category == "white_factor":
                detail = str(metadata.get("factor_type") or "白色因子")
            else:
                detail = str(metadata.get("skill_name_kana") or metadata.get("skill_category_id") or "技能")
            candidate = PresetCatalogCandidate(
                internal_id=item.internal_id,
                display_name=item.canonical_name,
                category=category,
                detail=detail,
                aliases=tuple(item.aliases),
                metadata=metadata,
            )
            haystack = "".join(
                [candidate.internal_id, candidate.display_name, candidate.detail, *candidate.aliases]
            ).casefold().replace(" ", "")
            if normalized_query and normalized_query not in haystack:
                continue
            if generic_filters and not self._matches_filters(candidate, generic_filters):
                continue
            candidates.append(candidate)
        candidates.sort(key=lambda item: (item.display_name.casefold(), item.internal_id))
        return candidates

    def _catalog_support_skill_index(self) -> dict[str, tuple[str, ...]]:
        if self._support_skill_index is not None:
            return self._support_skill_index
        index: dict[str, set[str]] = {}
        for item in self.catalog.list_models("skill"):
            raw_values = item.metadata.get("support_card_ids")
            if isinstance(raw_values, str):
                numeric_ids = [part.strip() for part in raw_values.split(",") if part.strip()]
            elif isinstance(raw_values, (list, tuple, set, frozenset)):
                numeric_ids = [str(part).strip() for part in raw_values if str(part).strip()]
            else:
                numeric_ids = []
            for numeric_id in numeric_ids:
                support_id = f"support_card_{numeric_id.removeprefix('support_card_')}"
                index.setdefault(support_id, set()).add(item.internal_id)
        self._support_skill_index = {
            support_id: tuple(sorted(skill_ids))
            for support_id, skill_ids in index.items()
        }
        return self._support_skill_index

    def _availability_for_scope(
        self,
        scope: dict[str, Any],
        *,
        requested_sources: set[str] | None = None,
    ) -> dict[str, dict[str, list[str]]]:
        """Map skill id to source labels for one scanned game configuration."""

        active_sources = (
            {
                "character_owned",
                "character_event",
                "support_card",
                "white_factor",
                "scenario_event",
            }
            if requested_sources is None
            else requested_sources
        )
        availability: dict[str, dict[str, list[str]]] = {}

        def add(skill_id: str, source: str, label: str) -> None:
            if not skill_id:
                return
            source_map = availability.setdefault(skill_id, {})
            labels = source_map.setdefault(source, [])
            if label and label not in labels:
                labels.append(label)

        support_models = {item.internal_id: item for item in self.catalog.list_models("support_card")}
        catalog_support_skills = self._catalog_support_skill_index()
        character_card_id = str(scope.get("character_card_id") or "").strip()
        character_label = (
            str(scope.get("character_name") or "").strip()
            or self.event_references.character_name(character_card_id)
            or character_card_id
            or "未选择"
        )
        if character_card_id and "character_owned" in active_sources:
            for skill_id in self.event_references.character_owned_skills_for(character_card_id):
                add(skill_id, "character_owned", f"育成马娘自带：{character_label}")
        if character_card_id and "character_event" in active_sources:
            for skill_id in self.event_references.character_event_skills_for(character_card_id):
                add(skill_id, "character_event", f"育成马娘事件：{character_label}")

        if "support_card" in active_sources:
            for support_id in scope.get("support_card_ids") or []:
                support_key = str(support_id or "").strip()
                if not support_key:
                    continue
                model = support_models.get(support_key)
                label = f"支援卡：{model.canonical_name}" if model is not None else f"支援卡：{support_key}"
                skill_ids = set(catalog_support_skills.get(support_key, ()))
                skill_ids.update(self.event_references.support_skills(support_key))
                for skill_id in skill_ids:
                    add(skill_id, "support_card", label)

        if "white_factor" in active_sources:
            factor_models = {
                item.internal_id: item for item in self.catalog.list_models("white_factor")
            }
            for factor_id in scope.get("white_factor_ids") or []:
                factor_key = str(factor_id or "").strip()
                factor = factor_models.get(factor_key)
                if factor is None:
                    continue
                related_skill = str(factor.metadata.get("related_skill_internal_id") or "").strip()
                if related_skill:
                    add(related_skill, "white_factor", f"白色因子：{factor.canonical_name}")

        if "scenario_event" in active_sources:
            scenario_id = str(scope.get("scenario_id") or "").strip()
            scenario_label = SCENARIO_LABELS.get(scenario_id, scenario_id or "未选择")
            for skill_id in self.event_references.scenario_skills(scenario_id):
                add(skill_id, "scenario_event", f"剧本提供：{scenario_label}")

        return availability
