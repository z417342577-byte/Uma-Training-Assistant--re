from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from uma_assistant.ocr_worker.manifest import sha256_file


@dataclass(frozen=True, slots=True)
class CatalogSyncDiff:
    added_skills: tuple[str, ...]
    removed_skills: tuple[str, ...]
    added_characters: tuple[str, ...]
    catalog_changed: bool
    font_changed: bool
    requires_vocab_expansion: bool


def load_skill_names(catalog_path: str | Path) -> tuple[str, str, list[str]]:
    path = Path(catalog_path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    names = [
        str(item.get("canonical_japanese_name") or "").strip()
        for item in data.get("items", [])
        if item.get("category") == "skill"
    ]
    names = sorted({name for name in names if name})
    return str(data.get("version") or ""), str(data.get("source") or ""), names


def build_catalog_snapshot(catalog_path: str | Path, font_path: str | Path) -> dict[str, object]:
    catalog_file = Path(catalog_path)
    font_file = Path(font_path)
    if not font_file.is_file():
        raise FileNotFoundError(f"game font not found: {font_file}")
    version, source, names = load_skill_names(catalog_file)
    characters = sorted({character for name in names for character in name})
    return {
        "schema": "uma.skill_ocr.catalog_sync.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "catalog_version": version,
        "catalog_source": source,
        "catalog_path": str(catalog_file),
        "catalog_sha256": sha256_file(catalog_file),
        "font_sha256": sha256_file(font_file),
        "skill_count": len(names),
        "character_count": len(characters),
        "skills": names,
        "characters": characters,
        "trust": "curated_catalog_and_game_font",
    }


def write_catalog_snapshot(
    catalog_path: str | Path,
    font_path: str | Path,
    output_path: str | Path,
) -> dict[str, object]:
    snapshot = build_catalog_snapshot(catalog_path, font_path)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(output)
    return snapshot


def diff_catalog_snapshots(
    previous: dict[str, object] | None,
    current: dict[str, object],
    *,
    supported_characters: set[str] | None = None,
) -> CatalogSyncDiff:
    previous_skills = {str(item) for item in (previous or {}).get("skills", ())}
    current_skills = {str(item) for item in current.get("skills", ())}
    previous_characters = {str(item) for item in (previous or {}).get("characters", ())}
    current_characters = {str(item) for item in current.get("characters", ())}
    added_characters = current_characters - previous_characters
    requires_expansion = bool(
        previous is not None
        and supported_characters is not None
        and added_characters - set(supported_characters)
    )
    catalog_changed = bool(
        previous is None
        or previous.get("catalog_sha256") != current.get("catalog_sha256")
        or previous_skills != current_skills
    )
    font_changed = bool(
        previous is None or previous.get("font_sha256") != current.get("font_sha256")
    )
    return CatalogSyncDiff(
        added_skills=tuple(sorted(current_skills - previous_skills)),
        removed_skills=tuple(sorted(previous_skills - current_skills)),
        added_characters=tuple(sorted(added_characters)),
        catalog_changed=catalog_changed,
        font_changed=font_changed,
        requires_vocab_expansion=requires_expansion,
    )


def catalog_sync_diff_dict(diff: CatalogSyncDiff) -> dict[str, object]:
    return asdict(diff)
