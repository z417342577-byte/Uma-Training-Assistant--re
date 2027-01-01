from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class WorkerModelSpec:
    model_id: str
    path: Path
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class SkillOcrManifest:
    schema: int
    protocol_version: int
    model_version: str
    rapid: WorkerModelSpec
    symbol: WorkerModelSpec
    symbol_classes: tuple[str, ...]
    symbol_input_size: int
    min_text_confidence: float
    min_symbol_confidence: float
    intra_op_num_threads: int
    inter_op_num_threads: int
    manifest_path: Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_model(root: Path, value: object, *, required_id: bool = False) -> WorkerModelSpec:
    if not isinstance(value, dict):
        raise ValueError("model entry must be an object")
    relative = str(value.get("path") or "").strip()
    if not relative:
        raise ValueError("model entry missing path")
    relative_path = Path(relative)
    if relative_path.is_absolute() or ".." in relative_path.parts:
        raise ValueError(f"model path must stay within the resources directory: {relative}")
    path = (root / relative_path).resolve()
    if root.resolve() not in path.parents:
        raise ValueError(f"model path escapes resources directory: {relative}")
    model_id = str(value.get("model_id") or "").strip()
    if required_id and not model_id:
        raise ValueError("model entry missing model_id")
    digest = str(value.get("sha256") or "").strip().lower()
    if len(digest) != 64:
        raise ValueError(f"invalid sha256 for model: {relative}")
    size = int(value.get("size") or 0)
    return WorkerModelSpec(model_id=model_id, path=path, sha256=digest, size=size)


def load_skill_ocr_manifest(path: str | Path, *, verify_files: bool = True) -> SkillOcrManifest:
    manifest_path = Path(path).expanduser().resolve()
    data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    schema = int(data.get("schema") or 0)
    protocol_version = int(data.get("protocol_version") or 0)
    if schema != 1 or protocol_version != 1:
        raise ValueError(
            f"unsupported skill OCR manifest schema/protocol: {schema}/{protocol_version}"
        )
    root = manifest_path.parent
    rapid = _resolve_model(root, data.get("rapid"), required_id=True)
    symbol = _resolve_model(root, data.get("symbol"), required_id=True)
    symbol_config = data.get("symbol") or {}
    classes = tuple(str(item) for item in symbol_config.get("classes", ()))
    if classes != ("none", "○", "◎", "×"):
        raise ValueError("symbol classes must be none, ○, ◎, × in that order")
    input_size = int(symbol_config.get("input_size") or 0)
    if input_size != 28:
        raise ValueError("symbol model input_size must be 28")
    runtime = data.get("runtime") or {}
    if verify_files:
        for spec in (rapid, symbol):
            if not spec.path.is_file():
                raise FileNotFoundError(f"local OCR model is missing: {spec.path}")
            actual_size = spec.path.stat().st_size
            if spec.size and actual_size != spec.size:
                raise ValueError(f"model size mismatch for {spec.path}: {actual_size}")
            actual_hash = sha256_file(spec.path)
            if actual_hash != spec.sha256:
                raise ValueError(f"model sha256 mismatch for {spec.path}")
    return SkillOcrManifest(
        schema=schema,
        protocol_version=protocol_version,
        model_version=str(data.get("model_version") or "").strip(),
        rapid=rapid,
        symbol=symbol,
        symbol_classes=classes,
        symbol_input_size=input_size,
        min_text_confidence=float(data.get("min_text_confidence", 0.35)),
        min_symbol_confidence=float(symbol_config.get("min_confidence", 0.80)),
        intra_op_num_threads=max(1, int(runtime.get("intra_op_num_threads", 2))),
        inter_op_num_threads=max(1, int(runtime.get("inter_op_num_threads", 1))),
        manifest_path=manifest_path,
    )
