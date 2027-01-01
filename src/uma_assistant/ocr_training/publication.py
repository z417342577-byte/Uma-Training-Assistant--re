from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any


def build_worker_manifest(
    base_manifest: dict[str, Any],
    *,
    version: str,
    model_relative_path: str,
    model_sha256: str,
    model_size: int,
) -> dict[str, Any]:
    """Return a manifest that points the Worker at one immutable published model."""

    normalized_version = str(version or "").strip()
    if not normalized_version:
        raise ValueError("model version is required")
    relative = str(model_relative_path or "").replace("\\", "/").strip()
    relative_path = Path(relative)
    if not relative or relative_path.is_absolute() or ".." in relative_path.parts:
        raise ValueError(f"invalid published model relative path: {model_relative_path}")
    manifest = copy.deepcopy(base_manifest)
    rapid = manifest.get("rapid") or {}
    rapid_id = str(rapid.get("model_id") or "rapid").strip()
    manifest["model_version"] = f"{normalized_version}+rapid-{rapid_id}"
    symbol = manifest.setdefault("symbol", {})
    if not isinstance(symbol, dict):
        raise ValueError("manifest symbol entry must be an object")
    symbol["model_id"] = normalized_version
    symbol["path"] = relative
    symbol["sha256"] = str(model_sha256).lower()
    symbol["size"] = int(model_size)
    return manifest


def serialize_manifest(manifest: dict[str, Any]) -> bytes:
    return (
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")


def relative_model_path(manifest_path: Path, model_path: Path) -> str:
    manifest_root = manifest_path.resolve().parent
    target = model_path.resolve()
    try:
        relative = target.relative_to(manifest_root)
    except ValueError as exc:
        raise ValueError(
            f"published model must stay within manifest directory: {target}"
        ) from exc
    return relative.as_posix()


def read_manifest(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError(f"manifest must be an object: {path}")
    return payload


def atomic_write_bytes(path: str | Path, payload: bytes) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(
        f".{target.name}.{os.getpid()}.{id(payload)}.tmp"
    )
    try:
        temporary.write_bytes(payload)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def restore_file(path: str | Path, previous: bytes | None) -> None:
    target = Path(path)
    if previous is None:
        target.unlink(missing_ok=True)
        return
    atomic_write_bytes(target, previous)
