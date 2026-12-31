from __future__ import annotations

import argparse
import json
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


GAMETORA_BASE = "https://gametora.com"
GAMETORA_MANIFEST = f"{GAMETORA_BASE}/data/manifests/umamusume.json"
USER_AGENT = "UmaTrainingAssistantDataBot/0.1 (+https://github.com/z417342577-byte/uma-training-assistant)"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCENARIO_EXCLUSIVE_SKILLS_PATH = (
    ROOT / "resources" / "catalog" / "scenario-exclusive-skills.json"
)

# GameTora uses internal scenario ids; the app uses stable task scenario ids.
SCENARIO_ID_MAP = {
    1: "ura_finals",
    2: "aoharu",
    4: "climax",
    3: "grand_live",
    5: "grand_masters",
    6: "project_l_arc",
    7: "uaf",
    8: "harvest_festival",
    9: "mecha_uma",
    10: "twinkle_legends",
    11: "island",
    12: "onsen",
    13: "beyond_dreams",
    14: "tresen_ken",
    15: "shundai_sai",
}


def _urlopen_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8-sig"))


def _data_url(manifest: dict[str, str], key: str) -> str:
    version = manifest.get(key)
    if not version:
        raise ValueError(f"GameTora 数据清单缺少 {key}")
    return f"{GAMETORA_BASE}/data/umamusume/{key}.{version}.json"


def _skill_internal_id(value: Any) -> str:
    return f"skill_{int(value)}"


def load_scenario_exclusive_mapping(path: str | Path) -> dict[str, list[str]]:
    """Load manually reviewed scenario-exclusive skills from the bundled mapping."""

    file_path = Path(path)
    data = json.loads(file_path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema") != "uma.scenario_exclusive_skills.v1":
        raise ValueError(f"剧本专属技能映射格式无效：{file_path}")
    raw_scenarios = data.get("scenarios")
    if not isinstance(raw_scenarios, dict):
        raise ValueError("剧本专属技能映射缺少 scenarios 对象")
    result: dict[str, list[str]] = {}
    for raw_scenario_id, raw_entries in raw_scenarios.items():
        scenario_id = str(raw_scenario_id or "").strip()
        if not scenario_id or not isinstance(raw_entries, list):
            raise ValueError(f"剧本专属技能映射无效：{raw_scenario_id}")
        skills: list[str] = []
        for index, entry in enumerate(raw_entries):
            if isinstance(entry, dict):
                skill_id = str(entry.get("skill_id") or "").strip()
            else:
                skill_id = str(entry or "").strip()
            if not skill_id:
                raise ValueError(f"{scenario_id} 的第 {index + 1} 条专属技能缺少 skill_id")
            if skill_id in skills:
                raise ValueError(f"{scenario_id} 的专属技能重复：{skill_id}")
            skills.append(skill_id)
        result[scenario_id] = skills
    return result


def _validate_scenario_exclusive_skills(
    scenario_exclusive_skills: dict[str, list[str]],
    skills: list[dict[str, Any]],
) -> None:
    row_by_id = {
        int(row["id"]): row
        for row in skills
        if isinstance(row, dict) and row.get("id") is not None
    }
    valid_scenarios = set(SCENARIO_ID_MAP.values())
    for scenario_id, skill_ids in scenario_exclusive_skills.items():
        if scenario_id not in valid_scenarios:
            raise ValueError(f"剧本专属技能映射包含未知剧本：{scenario_id}")
        for internal_id in skill_ids:
            text = str(internal_id or "").strip()
            if not text.startswith("skill_") or not text[6:].isdigit():
                raise ValueError(f"剧本专属技能 ID 无效：{text}")
            numeric_id = int(text[6:])
            row = row_by_id.get(numeric_id)
            if row is None:
                raise ValueError(f"剧本专属技能不存在于技能表：{text}")


def _decode_scenario_skills(
    scenario_events: list[Any],
    reward_dictionary: list[Any],
    known_skill_ids: set[int],
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for entry in scenario_events:
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        scenario_id = SCENARIO_ID_MAP.get(int(entry[0]))
        if not scenario_id:
            continue
        found: set[int] = set()

        def walk(value: Any) -> None:
            if isinstance(value, list):
                for part in value:
                    if (
                        isinstance(part, int)
                        and 0 <= part < len(reward_dictionary)
                        and isinstance(reward_dictionary[part], list)
                        and reward_dictionary[part]
                        and reward_dictionary[part][0] == "sk"
                        and len(reward_dictionary[part]) >= 3
                    ):
                        skill_id = int(reward_dictionary[part][2])
                        if skill_id in known_skill_ids:
                            found.add(skill_id)
                    elif isinstance(part, list):
                        walk(part)

        walk(entry[1])
        result[scenario_id] = sorted(_skill_internal_id(value) for value in found)
    return result


def _decode_event_tree(
    value: Any,
    reward_dictionary: list[Any],
    known_skill_ids: set[int],
    output: set[int],
) -> None:
    """Collect skill rewards from GameTora training-event result branches."""

    if not isinstance(value, list):
        return
    if (
        len(value) >= 2
        and isinstance(value[0], int)
        and isinstance(value[1], list)
        and value[1]
        and isinstance(value[1][0], list)
        and len(value[1][0]) >= 2
        and isinstance(value[1][0][0], int)
        and isinstance(value[1][0][1], list)
    ):
        for result_row in value[1]:
            if not isinstance(result_row, list) or len(result_row) < 2:
                continue
            reward_indices = result_row[1]
            if not isinstance(reward_indices, list):
                continue
            for index in reward_indices:
                if (
                    isinstance(index, int)
                    and 0 <= index < len(reward_dictionary)
                    and isinstance(reward_dictionary[index], list)
                    and reward_dictionary[index]
                    and reward_dictionary[index][0] == "sk"
                    and len(reward_dictionary[index]) >= 3
                    and int(reward_dictionary[index][2]) in known_skill_ids
                ):
                    output.add(int(reward_dictionary[index][2]))
        for extra in value[2:]:
            _decode_event_tree(extra, reward_dictionary, known_skill_ids, output)
        return
    for item in value:
        _decode_event_tree(item, reward_dictionary, known_skill_ids, output)


def _event_skill_index(
    rows: list[Any],
    reward_dictionary: list[Any],
    known_skill_ids: set[int],
    *,
    payload_as_rest: bool,
) -> dict[int, set[int]]:
    result: dict[int, set[int]] = {}
    for entry in rows:
        if not isinstance(entry, list) or not entry or not isinstance(entry[0], int):
            continue
        output: set[int] = set()
        payload = entry[1:] if payload_as_rest else entry[1]
        _decode_event_tree(payload, reward_dictionary, known_skill_ids, output)
        result.setdefault(int(entry[0]), set()).update(output)
    return result


def build_reference_package(
    *,
    scenario_events: list[Any],
    reward_dictionary: list[Any],
    support_cards: list[dict[str, Any]],
    character_cards: list[dict[str, Any]],
    character_events: list[Any],
    character_card_events: list[Any],
    skills: list[dict[str, Any]],
    version: str,
    scenario_exclusive_skills: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    known_skill_ids = {int(item["id"]) for item in skills if item.get("id") is not None}
    event_scenarios = {
        scenario_id: [] for scenario_id in SCENARIO_ID_MAP.values()
    }
    event_scenarios.update(
        _decode_scenario_skills(scenario_events, reward_dictionary, known_skill_ids)
    )
    exclusive_scenarios = {
        scenario_id: list(skill_ids)
        for scenario_id, skill_ids in (scenario_exclusive_skills or {}).items()
    }
    _validate_scenario_exclusive_skills(exclusive_scenarios, skills)
    scenarios = {
        scenario_id: sorted(
            set(event_scenarios.get(scenario_id, ()))
            | set(exclusive_scenarios.get(scenario_id, ()))
        )
        for scenario_id in SCENARIO_ID_MAP.values()
    }
    supports: dict[str, dict[str, list[str]]] = {}
    for card in support_cards:
        support_id = int(card["support_id"])
        hints = {
            int(value)
            for value in ((card.get("hints") or {}).get("hint_skills") or [])
            if int(value) in known_skill_ids
        }
        events = {
            int(value)
            for value in (card.get("event_skills") or [])
            if int(value) in known_skill_ids
        }
        supports[f"support_card_{support_id}"] = {
            "hint_skills": sorted(_skill_internal_id(value) for value in hints),
            "event_skills": sorted(_skill_internal_id(value) for value in events),
            "learnable_skills": sorted(_skill_internal_id(value) for value in hints | events),
        }
    character_event_index = _event_skill_index(
        character_events,
        reward_dictionary,
        known_skill_ids,
        payload_as_rest=True,
    )
    card_event_index = _event_skill_index(
        character_card_events,
        reward_dictionary,
        known_skill_ids,
        payload_as_rest=False,
    )
    characters: dict[str, dict[str, Any]] = {}
    for card in character_cards:
        card_id = int(card["card_id"])
        char_id = int(card["char_id"])
        owned = {
            int(value)
            for field in ("skills_innate", "skills_awakening", "skills_unique")
            for value in (card.get(field) or [])
            if int(value) in known_skill_ids
        }
        event_skills = {
            int(value)
            for value in (card.get("skills_event") or [])
            if int(value) in known_skill_ids
        }
        event_skills.update(character_event_index.get(char_id, set()))
        event_skills.update(card_event_index.get(card_id, set()))
        characters[str(card_id)] = {
            "character_id": char_id,
            "name": str(card.get("name_jp") or ""),
            "owned_skills": sorted(_skill_internal_id(value) for value in owned),
            "event_skills": sorted(_skill_internal_id(value) for value in event_skills),
            "learnable_skills": sorted(
                _skill_internal_id(value) for value in owned | event_skills
            ),
        }
    return {
        "schema": "uma.event_skill_references.v1",
        "version": version,
        "source": "gametora.com+umamusume.wikiru.jp",
        "notes": (
            "离线补充支援卡练习提示/事件技能，以及各育成剧本事件和剧本专属技能。"
            "GameTora 数据由 scripts/fetch_event_skill_references.py 抓取，剧本专属技能"
            "由 resources/catalog/scenario-exclusive-skills.json 人工核验并合并。"
        ),
        "scenario_id_map": {str(key): value for key, value in SCENARIO_ID_MAP.items()},
        "scenario_event_skills": event_scenarios,
        "scenario_exclusive_skills": exclusive_scenarios,
        "scenarios": scenarios,
        "support_cards": supports,
        "character_cards": characters,
        "counts": {
            "scenario": len([value for value in scenarios.values() if value]),
            "scenario_skill_link": sum(len(value) for value in scenarios.values()),
            "scenario_event_skill_link": sum(len(value) for value in event_scenarios.values()),
            "scenario_exclusive_skill_link": sum(
                len(value) for value in exclusive_scenarios.values()
            ),
            "support_card": len(supports),
            "support_skill_link": sum(
                len(item["learnable_skills"]) for item in supports.values()
            ),
            "character_card": len(characters),
            "character_owned_skill_link": sum(
                len(item["owned_skills"]) for item in characters.values()
            ),
            "character_event_skill_link": sum(
                len(item["event_skills"]) for item in characters.values()
            ),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成支援卡与剧本事件技能离线参考库")
    parser.add_argument(
        "--output",
        default="resources/catalog/event-skill-references.json",
    )
    parser.add_argument(
        "--scenario-exclusive",
        default=str(DEFAULT_SCENARIO_EXCLUSIVE_SKILLS_PATH),
    )
    parser.add_argument("--version", default=datetime.now(timezone.utc).strftime("%Y.%m.%d.1"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manifest = _urlopen_json(GAMETORA_MANIFEST)
    scenario_events = _urlopen_json(_data_url(manifest, "training_events/scenario"))
    reward_dictionary = _urlopen_json(_data_url(manifest, "dict/evrew"))
    support_cards = _urlopen_json(_data_url(manifest, "support-cards"))
    character_cards = _urlopen_json(_data_url(manifest, "character-cards"))
    character_events = _urlopen_json(_data_url(manifest, "training_events/char"))
    character_card_events = _urlopen_json(_data_url(manifest, "training_events/char_card"))
    skills = _urlopen_json(_data_url(manifest, "skills"))
    scenario_exclusive_skills = load_scenario_exclusive_mapping(args.scenario_exclusive)
    package = build_reference_package(
        scenario_events=scenario_events,
        reward_dictionary=reward_dictionary,
        support_cards=support_cards,
        character_cards=character_cards,
        character_events=character_events,
        character_card_events=character_card_events,
        skills=skills,
        version=args.version,
        scenario_exclusive_skills=scenario_exclusive_skills,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "counts": package["counts"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
