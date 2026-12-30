from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from uma_assistant.data.catalog import CatalogService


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

    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog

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
        normalized_query = "".join(str(query or "").casefold().split())
        candidates: list[PresetCatalogCandidate] = []
        for item in self.catalog.list_models(category):
            if not item.enabled:
                continue
            metadata = dict(item.metadata)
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
            if filters and not self._matches_filters(candidate, filters):
                continue
            candidates.append(candidate)
        candidates.sort(key=lambda item: (item.display_name.casefold(), item.internal_id))
        return candidates
