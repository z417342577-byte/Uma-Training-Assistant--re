from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


SCENARIO_LABELS = {
    "ura_finals": "URA",
    "aoharu": "アオハル杯",
    "climax": "クライマックス",
    "grand_live": "グランドライブ",
    "grand_masters": "グランドマスターズ",
    "project_l_arc": "プロジェクトL'Arc",
    "uaf": "U.A.F.",
    "harvest_festival": "大豊食祭",
    "mecha_uma": "メカウマ娘",
    "twinkle_legends": "TTL",
    "island": "無人島",
    "onsen": "温泉郷",
    "beyond_dreams": "Beyond Dreams",
    "tresen_ken": "トレセン軒",
    "shundai_sai": "駿大祭",
}


@dataclass(frozen=True, slots=True)
class EventSkillReferences:
    """Offline supplement for skills provided by support and scenario events."""

    version: str = ""
    source: str = ""
    scenarios: dict[str, tuple[str, ...]] = field(default_factory=dict)
    scenario_exclusive_skills: dict[str, tuple[str, ...]] = field(default_factory=dict)
    support_cards: dict[str, tuple[str, ...]] = field(default_factory=dict)
    character_owned_skills: dict[str, tuple[str, ...]] = field(default_factory=dict)
    character_event_skills: dict[str, tuple[str, ...]] = field(default_factory=dict)
    character_names: dict[str, str] = field(default_factory=dict)

    @classmethod
    def empty(cls) -> "EventSkillReferences":
        return cls()

    @classmethod
    def load(cls, path: str | Path | None) -> "EventSkillReferences":
        if path is None:
            return cls.empty()
        file_path = Path(path)
        if not file_path.is_file():
            return cls.empty()
        try:
            data = json.loads(file_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法读取事件技能参考库：{file_path}") from exc
        if not isinstance(data, dict) or data.get("schema") != "uma.event_skill_references.v1":
            raise ValueError(f"事件技能参考库格式无效：{file_path}")
        scenarios: dict[str, tuple[str, ...]] = {}
        for scenario_id, values in (data.get("scenarios") or {}).items():
            scenarios[str(scenario_id)] = tuple(
                dict.fromkeys(str(item) for item in values if str(item).strip())
            )
        scenario_exclusive_skills: dict[str, tuple[str, ...]] = {}
        for scenario_id, values in (data.get("scenario_exclusive_skills") or {}).items():
            scenario_exclusive_skills[str(scenario_id)] = tuple(
                dict.fromkeys(str(item) for item in values if str(item).strip())
            )
        for scenario_id, values in scenario_exclusive_skills.items():
            combined = list(scenarios.get(scenario_id, ()))
            for skill_id in values:
                if skill_id not in combined:
                    combined.append(skill_id)
            scenarios[scenario_id] = tuple(combined)
        support_cards: dict[str, tuple[str, ...]] = {}
        for support_id, entry in (data.get("support_cards") or {}).items():
            values: Any = entry
            if isinstance(entry, dict):
                values = entry.get("learnable_skills") or []
            support_cards[str(support_id)] = tuple(
                dict.fromkeys(str(item) for item in values if str(item).strip())
            )
        character_owned: dict[str, tuple[str, ...]] = {}
        character_events: dict[str, tuple[str, ...]] = {}
        character_names: dict[str, str] = {}
        for card_id, entry in (data.get("character_cards") or {}).items():
            if not isinstance(entry, dict):
                continue
            key = str(card_id)
            character_owned[key] = tuple(
                dict.fromkeys(
                    str(item)
                    for item in entry.get("owned_skills") or []
                    if str(item).strip()
                )
            )
            character_events[key] = tuple(
                dict.fromkeys(
                    str(item)
                    for item in entry.get("event_skills") or []
                    if str(item).strip()
                )
            )
            name = str(entry.get("name") or "").strip()
            if name:
                character_names[key] = name
        return cls(
            version=str(data.get("version") or ""),
            source=str(data.get("source") or ""),
            scenarios=scenarios,
            scenario_exclusive_skills=scenario_exclusive_skills,
            support_cards=support_cards,
            character_owned_skills=character_owned,
            character_event_skills=character_events,
            character_names=character_names,
        )

    def scenario_skills(self, scenario_id: str) -> tuple[str, ...]:
        return self.scenarios.get(str(scenario_id or "").strip(), ())

    def scenario_exclusive_skills_for(self, scenario_id: str) -> tuple[str, ...]:
        return self.scenario_exclusive_skills.get(str(scenario_id or "").strip(), ())

    def support_skills(self, support_internal_id: str) -> tuple[str, ...]:
        return self.support_cards.get(str(support_internal_id or "").strip(), ())

    def character_owned_skills_for(self, card_id: str) -> tuple[str, ...]:
        return self.character_owned_skills.get(str(card_id or "").strip(), ())

    def character_event_skills_for(self, card_id: str) -> tuple[str, ...]:
        return self.character_event_skills.get(str(card_id or "").strip(), ())

    def character_name(self, card_id: str) -> str:
        return self.character_names.get(str(card_id or "").strip(), "")

    def scenarios_for_skill(self, skill_internal_id: str) -> tuple[str, ...]:
        return tuple(
            scenario_id
            for scenario_id, skill_ids in self.scenarios.items()
            if skill_internal_id in skill_ids
        )
