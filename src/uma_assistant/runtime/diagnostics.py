from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from uma_assistant.domain.serialization import to_primitive
from uma_assistant.runtime.event_log import EventLog
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.version import VERSION


_SENSITIVE_KEY = re.compile(
    r"(api[_-]?key|authorization|password|secret|cookie|credential|access[_-]?token|refresh[_-]?token|id[_-]?token|trainer[_-]?id|trainer[_-]?name)",
    re.IGNORECASE,
)
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~-]{8,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"(?<!\d)\d{3}[ -]?\d{3}[ -]?\d{3}(?!\d)"),
)
_USER_PATH_PATTERN = re.compile(
    r"(?i)([A-Z]:[\\/](?:Users|Documents and Settings)[\\/])([^\\/\s\"']+)"
)
_CRITICAL_EVENT_MARKERS = (
    "failed",
    "failure",
    "error",
    "unexpected",
    "exception",
    "retry",
    "stop",
    "pause",
)
_FLOW_EVENT_PREFIXES = (
    "task.",
    "scan.",
    "inventory_scan.",
    "navigation.",
    "game_click.",
    "training.",
)


@dataclass(frozen=True, slots=True)
class DiagnosticProfile:
    key: str
    label: str
    description: str
    lookback_hours: int
    max_events: int
    max_screenshots: int
    max_total_mb: int
    max_image_edge: int


DIAGNOSTIC_PROFILES = {
    "minimal": DiagnosticProfile(
        key="minimal",
        label="最小错误摘要",
        description="最近 2 小时、最多 500 条事件、5 张关键截图，目标上限 10 MB",
        lookback_hours=2,
        max_events=500,
        max_screenshots=5,
        max_total_mb=10,
        max_image_edge=1024,
    ),
    "standard": DiagnosticProfile(
        key="standard",
        label="标准诊断包",
        description="最近 24 小时、最多 2000 条事件、15 张关键截图，目标上限 25 MB",
        lookback_hours=24,
        max_events=2000,
        max_screenshots=15,
        max_total_mb=25,
        max_image_edge=1280,
    ),
    "full": DiagnosticProfile(
        key="full",
        label="完整诊断包",
        description="最近 72 小时、最多 10000 条事件、50 张关键截图，目标上限 100 MB",
        lookback_hours=72,
        max_events=10000,
        max_screenshots=50,
        max_total_mb=100,
        max_image_edge=1600,
    ),
}


def redact_text(value: str) -> str:
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        if pattern.pattern == r"(?<!\d)\d{3}[ -]?\d{3}[ -]?\d{3}(?!\d)":
            text = pattern.sub("[TRAINER_ID]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    return _USER_PATH_PATTERN.sub(r"\1[USER]", text)


def sanitize_diagnostic_value(value: Any) -> Any:
    value = to_primitive(value)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY.search(str(key)):
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = sanitize_diagnostic_value(item)
        return result
    if isinstance(value, list):
        return [sanitize_diagnostic_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _image_references(value: Any, key: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for child_key, child in value.items():
            found.extend(_image_references(child, str(child_key)))
    elif isinstance(value, list):
        for child in value:
            found.extend(_image_references(child, key))
    elif isinstance(value, str):
        lower = value.casefold().split("?", 1)[0]
        if lower.endswith((".png", ".jpg", ".jpeg", ".bmp")):
            found.append((key, value))
    return found


class DiagnosticPackageBuilder:
    def __init__(self, paths: AppPaths, event_log: EventLog) -> None:
        self.paths = paths
        self.event_log = event_log

    @staticmethod
    def _event_group(kind: str) -> str:
        normalized = str(kind or "").casefold()
        if any(marker in normalized for marker in _CRITICAL_EVENT_MARKERS):
            return "critical"
        if normalized.startswith(_FLOW_EVENT_PREFIXES):
            return "flow"
        return "recent"

    def _available_screenshots(self, cutoff: datetime) -> dict[str, Path]:
        directory = self.paths.screenshots_dir
        if not directory.is_dir():
            return {}
        cutoff_timestamp = cutoff.timestamp()
        result: dict[str, Path] = {}
        for item in directory.iterdir():
            if not item.is_file() or item.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".bmp"}:
                continue
            try:
                if item.stat().st_mtime >= cutoff_timestamp:
                    result[item.resolve().as_posix().casefold()] = item
                    result.setdefault(item.name.casefold(), item)
            except OSError:
                continue
        return result

    def _select_screenshots(
        self,
        events: list[dict[str, Any]],
        available: dict[str, Path],
        limit: int,
    ) -> tuple[list[tuple[Path, str]], int]:
        if limit <= 0 or not available:
            return [], 0
        groups: dict[str, list[tuple[Path, str]]] = {"critical": [], "flow": [], "recent": []}
        seen: set[str] = set()
        for event in reversed(events):
            kind = str(event.get("kind") or "")
            group = self._event_group(kind)
            for field_name, reference in _image_references(event.get("details") or {}):
                candidate = available.get(Path(reference).resolve().as_posix().casefold()) or available.get(
                    Path(reference).name.casefold()
                )
                if candidate is None:
                    continue
                identity = str(candidate.resolve())
                if identity in seen:
                    continue
                seen.add(identity)
                groups[group].append((candidate, f"{kind}:{field_name}"))
        all_files = sorted(
            {str(path.resolve()): path for path in available.values()}.values(),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        total_candidates = len(all_files)
        for path in all_files:
            identity = str(path.resolve())
            if identity not in seen:
                seen.add(identity)
                groups["recent"].append((path, "recent"))

        critical_limit = max(1, int(round(limit * 0.6))) if limit >= 2 else limit
        selected: list[tuple[Path, str]] = []
        selected_ids: set[str] = set()

        def take(candidates: list[tuple[Path, str]], maximum: int) -> None:
            for path, reason in candidates:
                if len(selected) >= limit or maximum <= 0:
                    break
                identity = str(path.resolve())
                if identity in selected_ids:
                    continue
                selected_ids.add(identity)
                selected.append((path, reason))
                maximum -= 1

        take(groups["critical"], critical_limit)
        take(groups["flow"], limit - len(selected))
        take(groups["critical"], limit - len(selected))
        take(groups["recent"], limit - len(selected))
        return selected, total_candidates

    @staticmethod
    def _prepare_screenshot(path: Path, max_edge: int) -> tuple[bytes, str, bool]:
        with Image.open(path) as image:
            resized = max(image.size) > max_edge
            if resized:
                working = image.convert("RGB")
                working.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                working.save(buffer, format="PNG", compress_level=3)
                return buffer.getvalue(), redact_text(path.stem) + ".png", True
        return path.read_bytes(), redact_text(path.name), False

    def build(
        self,
        *,
        settings: Any,
        dashboard: dict[str, Any],
        usage_summary: dict[str, Any] | None = None,
        output_path: str | Path | None = None,
        profile: str = "standard",
        include_screenshots: bool = True,
        now: datetime | None = None,
        max_events: int | None = None,
        max_screenshots: int | None = None,
        max_total_bytes: int | None = None,
    ) -> Path:
        try:
            selected_profile = DIAGNOSTIC_PROFILES[str(profile or "standard")]
        except KeyError as exc:
            raise ValueError(f"不支持的诊断包类型：{profile}") from exc
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current = current.astimezone(timezone.utc)
        cutoff = current - timedelta(hours=selected_profile.lookback_hours)
        event_limit = selected_profile.max_events if max_events is None else max(0, int(max_events))
        screenshot_limit = selected_profile.max_screenshots if max_screenshots is None else max(0, int(max_screenshots))
        total_limit = (
            selected_profile.max_total_mb * 1024 * 1024
            if max_total_bytes is None
            else max(64 * 1024, int(max_total_bytes))
        )
        timestamp = current.strftime("%Y%m%d-%H%M%S")
        target = Path(output_path) if output_path else self.paths.exports_dir / f"uma-diagnostics-{timestamp}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)

        if hasattr(self.event_log, "tail_since_with_total"):
            raw_window_events, window_event_total = self.event_log.tail_since_with_total(cutoff, event_limit)
        else:
            raw_window_events = self.event_log.tail_since(cutoff, event_limit)
            window_event_total = len(raw_window_events)
        base_payloads: dict[str, bytes] = {
            "settings.json": json.dumps(
                sanitize_diagnostic_value(settings), ensure_ascii=False, indent=2
            ).encode("utf-8"),
            "dashboard.json": json.dumps(
                sanitize_diagnostic_value(dashboard), ensure_ascii=False, indent=2
            ).encode("utf-8"),
        }
        if usage_summary is not None:
            base_payloads["llm-usage.json"] = json.dumps(
                sanitize_diagnostic_value(usage_summary), ensure_ascii=False, indent=2
            ).encode("utf-8")

        # Keep the archive bounded even when events contain very large OCR or model snippets.
        metadata_reserve = 128 * 1024
        event_budget = max(0, total_limit - sum(len(value) for value in base_payloads.values()) - metadata_reserve)
        kept_raw_events: list[dict[str, Any]] = []
        kept_events: list[dict[str, Any]] = []
        event_chunks: list[bytes] = []
        used_event_bytes = 0
        for raw_event in reversed(raw_window_events):
            sanitized_event = sanitize_diagnostic_value(raw_event)
            chunk = (
                json.dumps(sanitized_event, ensure_ascii=False, separators=(",", ":")) + "\n"
            ).encode("utf-8")
            if used_event_bytes + len(chunk) > event_budget:
                break
            kept_raw_events.append(raw_event)
            kept_events.append(sanitized_event)
            event_chunks.append(chunk)
            used_event_bytes += len(chunk)
        kept_raw_events.reverse()
        kept_events.reverse()
        event_chunks.reverse()
        payloads: dict[str, bytes] = {
            **base_payloads,
            "events.jsonl": b"".join(event_chunks),
        }

        selected_screenshots, screenshot_candidates = self._select_screenshots(
            kept_raw_events,
            self._available_screenshots(cutoff),
            screenshot_limit if include_screenshots else 0,
        )
        used_bytes = sum(len(value) for value in payloads.values()) + metadata_reserve
        included_screenshots: list[dict[str, Any]] = []
        screenshot_payloads: list[tuple[str, bytes]] = []
        used_archive_names: set[str] = set()
        budget_truncated = False
        for path, reason in selected_screenshots:
            try:
                image_bytes, archive_name, resized = self._prepare_screenshot(path, selected_profile.max_image_edge)
            except Exception:
                continue
            if used_bytes + len(image_bytes) > total_limit:
                budget_truncated = True
                continue
            candidate_name = archive_name
            suffix = 2
            while candidate_name.casefold() in used_archive_names:
                source_path = Path(archive_name)
                candidate_name = f"{source_path.stem}-{suffix}{source_path.suffix}"
                suffix += 1
            used_archive_names.add(candidate_name.casefold())
            archive_path = f"screenshots/{candidate_name}"
            screenshot_payloads.append((archive_path, image_bytes))
            included_screenshots.append(
                {
                    "source": redact_text(path.name),
                    "archive_path": archive_path,
                    "reason": reason,
                    "original_size": path.stat().st_size,
                    "bundled_size": len(image_bytes),
                    "resized": resized,
                }
            )
            used_bytes += len(image_bytes)

        dropped_events = max(0, window_event_total - len(kept_events))
        events_truncated = dropped_events > 0
        first_timestamp = str(kept_events[0].get("timestamp") or "") if kept_events else ""
        last_timestamp = str(kept_events[-1].get("timestamp") or "") if kept_events else ""
        screenshots_truncated = screenshot_candidates > screenshot_limit if include_screenshots else False
        manifest = {
            "schema": "uma.diagnostics.bundle.v2",
            "app_version": VERSION,
            "created_at": current.isoformat(),
            "data_root": redact_text(str(self.paths.root)),
            "profile": {
                "key": selected_profile.key,
                "label": selected_profile.label,
                "description": selected_profile.description,
                "lookback_hours": selected_profile.lookback_hours,
                "max_image_edge": selected_profile.max_image_edge,
            },
            "event_window": {
                "cutoff": cutoff.isoformat(),
                "first_timestamp": first_timestamp,
                "last_timestamp": last_timestamp,
                "events": len(kept_events),
                "window_events": window_event_total,
                "limit": event_limit,
                "dropped": dropped_events,
                "truncated": events_truncated,
            },
            "screenshots": [item["archive_path"] for item in included_screenshots],
            "screenshot_details": included_screenshots,
            "screenshot_candidates": screenshot_candidates,
            "screenshot_limit": screenshot_limit if include_screenshots else 0,
            "screenshots_sent": include_screenshots,
            "screenshots_truncated": screenshots_truncated,
            "screenshots_budget_truncated": budget_truncated,
            "size_limit_bytes": total_limit,
            "redaction": (
                "API keys, authorization values, cookies, passwords, trainer IDs, Windows user paths and "
                "secret-like strings are redacted."
            ),
        }
        summary = (
            f"诊断包类型：{selected_profile.label}\n"
            f"时间范围：{cutoff.isoformat()} ～ {current.isoformat()}\n"
            f"事件：{len(kept_events)} 条（窗口内 {window_event_total} 条，上限 {event_limit}，截断：{'是' if events_truncated else '否'}）\n"
            f"截图：{len(included_screenshots)} 张／候选 {screenshot_candidates} 张"
            f"（上限 {screenshot_limit if include_screenshots else 0}）\n"
            f"大小目标上限：{total_limit / 1048576:.1f} MB\n"
        )
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        summary_bytes = summary.encode("utf-8")
        readme_bytes = (
            "Uma Training Assistant diagnostic bundle\n\n"
            f"Profile: {selected_profile.label}\n"
            "events.jsonl contains the selected time-windowed action trace, OCR excerpts, click coordinates, "
            "page classification, LLM response snippets and retry results.\n"
            "Screenshots are prioritized from error, retry and key workflow events and may be resized copies.\n"
            "API keys, credentials, trainer IDs and local user names are redacted before archiving.\n"
        ).encode("utf-8")
        temporary = target.with_name(target.name + ".tmp")
        try:
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                archive.writestr("manifest.json", manifest_bytes)
                archive.writestr("summary.txt", summary_bytes)
                archive.writestr("README.txt", readme_bytes)
                for name, payload in payloads.items():
                    archive.writestr(name, payload)
                for archive_path, payload in screenshot_payloads:
                    archive.writestr(archive_path, payload)
            temporary.replace(target)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return target

    def build_for(
        self,
        *,
        settings: Any,
        dashboard: dict[str, Any],
        usage_summary: dict[str, Any] | None,
        profile: str = "standard",
        include_screenshots: bool = True,
    ) -> Path:
        return self.build(
            settings=settings,
            dashboard=dashboard,
            usage_summary=usage_summary,
            profile=profile,
            include_screenshots=include_screenshots,
        )
