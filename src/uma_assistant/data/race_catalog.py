from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from uma_assistant.domain.models import RaceDefinition


class RaceCatalogError(ValueError):
    pass


@dataclass(slots=True)
class RaceDefinitionPackage:
    version: str
    source: str = "utools"
    notes: str = ""
    sources: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    races: list[RaceDefinition] = field(default_factory=list)


def _normalized_program_slots(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    slots: list[dict[str, Any]] = []
    raw_slots = metadata.get("program_slots")
    if not isinstance(raw_slots, list):
        return slots
    for raw in raw_slots:
        if not isinstance(raw, dict):
            continue
        try:
            career_year = int(raw.get("career_year"))
            month = int(raw.get("month"))
        except (TypeError, ValueError):
            continue
        half = str(raw.get("half") or "").strip()
        if career_year not in {1, 2, 3} or month not in range(1, 13) or half not in {"first", "second"}:
            continue
        slots.append(
            {
                "career_year": career_year,
                "month": month,
                "half": half,
                "permission": int(raw.get("permission") or 0),
                "required_fans": int(raw.get("required_fans") or 0),
            }
        )
    return slots


def race_program_slots(race: RaceDefinition) -> list[dict[str, Any]]:
    return _normalized_program_slots(race.metadata)


def race_available_in_slot(race: RaceDefinition, career_year: int, month: int, half: str) -> bool:
    slots = race_program_slots(race)
    if not slots:
        # Manually added definitions have no schedule metadata and remain selectable everywhere.
        return True
    return any(
        slot["career_year"] == int(career_year)
        and slot["month"] == int(month)
        and slot["half"] == str(half)
        for slot in slots
    )


def load_race_definition_package(path: str | Path) -> RaceDefinitionPackage:
    source_path = Path(path)
    try:
        data = json.loads(source_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RaceCatalogError(f"无法读取比赛离线库：{source_path}：{exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != "uma.race-definitions.v1":
        raise RaceCatalogError("比赛离线库格式无效")
    raw_races = data.get("races")
    if not isinstance(raw_races, list) or not raw_races:
        raise RaceCatalogError("比赛离线库没有比赛条目")
    races: list[RaceDefinition] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_races):
        if not isinstance(raw, dict):
            raise RaceCatalogError(f"races[{index}] 不是对象")
        race_id = str(raw.get("race_id") or "").strip()
        display_name = str(raw.get("display_name") or "").strip()
        if not race_id or not display_name:
            raise RaceCatalogError(f"races[{index}] 缺少 race_id 或 display_name")
        if race_id in seen:
            raise RaceCatalogError(f"比赛 ID 重复：{race_id}")
        seen.add(race_id)
        metadata = dict(raw.get("metadata") or {}) if isinstance(raw.get("metadata"), dict) else {}
        races.append(
            RaceDefinition(
                race_id=race_id,
                display_name=display_name,
                grade=str(raw.get("grade") or "").strip(),
                venue=str(raw.get("venue") or "").strip(),
                surface=str(raw.get("surface") or "").strip(),
                distance=int(raw.get("distance") or 0),
                direction=str(raw.get("direction") or "").strip(),
                fan_count=int(raw.get("fan_count") or 0),
                aptitudes=[str(item) for item in raw.get("aptitudes") or [] if str(item).strip()],
                metadata=metadata,
            )
        )
    return RaceDefinitionPackage(
        version=str(data.get("version") or "unknown"),
        source=str(data.get("source") or "utools"),
        notes=str(data.get("notes") or ""),
        sources=dict(data.get("sources") or {}) if isinstance(data.get("sources"), dict) else {},
        counts={key: int(value) for key, value in (data.get("counts") or {}).items()},
        races=races,
    )
