from __future__ import annotations

import json
import os
import re
import difflib
import time
import threading
import traceback
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from uma_assistant.data.account_library import AccountLibraryPackage, load_account_library_package
from uma_assistant.assets.ui_pack import UiPack, UiPackError, load_ui_pack
from uma_assistant.data.catalog import CatalogPackage, CatalogService, load_catalog_package
from uma_assistant.data.database import Database
from uma_assistant.data.event_skills import EventSkillReferences
from uma_assistant.data.factor_options import (
    canonical_specified_factor_id,
    specified_factor_option,
)
from uma_assistant.data.preset_catalog import CatalogPresetProvider
from uma_assistant.data.race_catalog import (
    RaceCatalogError,
    load_race_definition_package,
    race_available_in_slot,
)
from uma_assistant.data.repositories import (
    AccountPresetRepository,
    AccountRepository,
    AccountLibraryRepository,
    ConfigurationScanSnapshotRepository,
    ConfigurationScanRepository,
    DeviceProfileRepository,
    FormationRepository,
    LlmUsageRepository,
    RaceRepository,
    RunRepository,
    SettingsRepository,
    StaminaInventoryRepository,
    StaminaUsageRepository,
    TaskRepository,
    TaskSessionRepository,
    TrainerAbilityPresetRepository,
)
from uma_assistant.devices.base import DeviceBackendError, NormalizedPoint
from uma_assistant.devices.click_actions import ClickExecutionResult, GameClickExecutor
from uma_assistant.devices.registry import DeviceRegistry, build_default_registry
from uma_assistant.domain.enums import (
    BackendStatus,
    FactorType,
    RunStatus,
    SelectionMode,
    TaskEntryMode,
    TaskSessionStatus,
)
from uma_assistant.domain.layout import display_mode_label, normalize_display_mode, viewport_mode_mismatch
from uma_assistant.domain.models import (
    AlarmSkillPreset,
    AssistantSettings,
    ConfigurationScanSnapshot,
    CurrentConfigurationScan,
    DeviceDescriptor,
    DeviceProfile,
    ExecutionTarget,
    EndingSkillPreset,
    HallOfFameEntry,
    InheritanceFactorPreset,
    MultiRoundTask,
    OwnedCharacterCard,
    OwnedSupportCard,
    ScanResult,
    StaminaItemStock,
    TrainerAbilityAutoPreset,
)
from uma_assistant.engines.factors import SpecifiedFactorDecision, select_specified_factor
from uma_assistant.runtime.event_log import EventLog
from uma_assistant.runtime.artifacts import (
    SCREENSHOT_CLEANUP_INTERVAL,
    SKILL_LEARNING_CLEANUP_INTERVAL,
    SKILL_LEARNING_MAX_BYTES,
    cleanup_skill_learning_samples,
    normalize_cleanup_time,
    prune_expired_files,
)
from uma_assistant.runtime.control import ExecutionControl, RunStopped
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.runtime.resources import bundled_catalog_asset_path, bundled_catalog_package
from uma_assistant.recognition.profile import is_valid_trainer_id, normalize_trainer_id
from uma_assistant.runtime.secrets import DpapiSecretStore
from uma_assistant.workflows.stamina import StaminaWorkflow
from uma_assistant.workflows.training_preparation import build_training_preparation_plan
from uma_assistant.windowing import (
    KEEP_CURRENT_SIZE_KEY,
    SUPPORTED_CLIENT_SIZES,
    GameWindowManager,
    WindowOperationResult,
    client_size_choice_from_key,
    normalize_client_size_key,
    normalize_saved_client_size_keys,
    target_size_for_key,
)
from uma_assistant.windowing.windows import WindowsWindowAdapter


@dataclass(slots=True)
class PreflightResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    target: ExecutionTarget | None = None
    device: DeviceDescriptor | None = None
    details: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TaskRuntime:
    """Service-layer composition bundle for one multi-round background run."""

    task: MultiRoundTask
    backend: Any
    ui_pack: UiPack
    click_executor: GameClickExecutor
    ocr_engine: Any
    page_source: Any
    startup: Any
    handlers: Any
    skill_refiner: Any | None = None
    skill_learning_collector: Any | None = None

    def close(self) -> None:
        collector = self.skill_learning_collector
        if collector is not None:
            try:
                collector.close()
            except Exception:
                pass
        refiner = self.skill_refiner
        if refiner is not None:
            try:
                refiner.close()
            except Exception:
                pass


def normalize_catalog_name(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def compact_catalog_name(value: str) -> str:
    """Normalize symbols, spacing and kana diacritics for OCR-tolerant matches."""
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(
        char.casefold()
        for char in decomposed
        if not unicodedata.combining(char) and char.isalnum()
    )


SUPPORT_COMMAND_LABELS = {
    "speed": "速度",
    "stamina": "耐力",
    "power": "力量",
    "guts": "根性",
    "wisdom": "智力",
    "friend": "友人",
    "group": "团队",
}


def support_command_label(value: object) -> str:
    text = str(value or "").strip()
    return SUPPORT_COMMAND_LABELS.get(text.casefold(), text)


SUPPORT_CARD_SCAN_DISABLED_MESSAGE = (
    "支援卡库存扫描功能已取消，请在编成方案中使用 U-tools 本地离线资料库"
)


@dataclass(slots=True)
class AccountIdentityResult:
    status: str
    account_id: str | None = None
    trainer_id: str = ""
    trainer_name: str = ""
    display_name: str = ""
    requires_confirmation: bool = False
    message: str = ""


class AppService:
    def __init__(
        self,
        paths: AppPaths | None = None,
        registry: DeviceRegistry | None = None,
        bundled_catalog_path: str | Path | None = None,
        window_manager: GameWindowManager | None = None,
    ) -> None:
        self.paths = (paths or AppPaths.discover()).ensure()
        self.database = Database(self.paths.database_file)
        self.database.initialize()
        self.registry = registry or build_default_registry()
        self.event_log = EventLog(self.paths.logs_dir / "events.jsonl")
        self.window_manager = window_manager or GameWindowManager(WindowsWindowAdapter())
        self.settings_repo = SettingsRepository(self.database)
        self.accounts = AccountRepository(self.database)
        self.account_library = AccountLibraryRepository(self.database)
        self.races = RaceRepository(self.database)
        self.formations = FormationRepository(self.database)
        self.configuration_scans = ConfigurationScanRepository(self.database)
        self.configuration_scan_snapshots = ConfigurationScanSnapshotRepository(self.database)
        self.trainer_ability_presets = TrainerAbilityPresetRepository(self.database)
        self.alarm_skill_presets = AccountPresetRepository(self.database, "alarm_skill_presets", AlarmSkillPreset)
        self.ending_skill_presets = AccountPresetRepository(self.database, "ending_skill_presets", EndingSkillPreset)
        self.inheritance_factor_presets = AccountPresetRepository(
            self.database,
            "inheritance_factor_presets",
            InheritanceFactorPreset,
        )
        self.llm_usage = LlmUsageRepository(self.database)
        self.secret_store = DpapiSecretStore(self.paths.root / "secrets")
        self.device_profiles = DeviceProfileRepository(self.database)
        self.tasks = TaskRepository(self.database)
        self.runs = RunRepository(self.database)
        self.task_sessions = TaskSessionRepository(self.database)
        self.stamina_inventory = StaminaInventoryRepository(self.database)
        self.stamina_usage = StaminaUsageRepository(self.database)
        self.catalog = CatalogService(self.database)
        event_reference_path = (
            Path(bundled_catalog_path).with_name("event-skill-references.json")
            if bundled_catalog_path is not None
            else bundled_catalog_package("event-skill-references.json")
        )
        self.event_skill_references = EventSkillReferences.load(event_reference_path)
        self.preset_catalog = CatalogPresetProvider(self.catalog, self.event_skill_references)
        self.library_scanners: dict[str, Any] = {}
        self.stamina_workflow = StaminaWorkflow(self.stamina_inventory, self.stamina_usage)
        self._artifact_cleanup_lock = threading.RLock()
        self._last_screenshot_cleanup_at: datetime | None = None
        self._last_skill_learning_cleanup_at: datetime | None = None
        self._scan_control_lock = threading.RLock()
        self._character_card_catalog_cache: list[dict[str, Any]] | None = None
        self._character_avatar_matcher_cache = None
        self._scan_control: ExecutionControl | None = None
        self._last_scan_control: dict[str, Any] | None = None
        self._task_control_lock = threading.RLock()
        self._task_control: ExecutionControl | None = None
        self._task_control_task_id = ""
        self._last_task_control: dict[str, Any] | None = None
        self._task_startup_lock = threading.RLock()
        self._task_startup_thread: threading.Thread | None = None
        self._task_startup_state: dict[str, Any] = {}
        self._seed_bundled_catalog(bundled_catalog_path)
        self._seed_bundled_race_catalog(bundled_catalog_path)
        try:
            self.repair_support_card_labels()
        except Exception as exc:
            self.event_log.write("support_cards.label_repair_failed", "支援卡标签修正失败", error=str(exc))
        try:
            self.deduplicate_legacy_support_cards()
        except Exception as exc:
            self.event_log.write("support_cards.deduplication_failed", "旧支援卡重复记录清理失败", error=str(exc))
        try:
            self.cleanup_expired_artifacts()
        except Exception as exc:
            self.event_log.write("maintenance.retention_failed", "启动时自动清理过期运行产物失败", error=str(exc))
        try:
            self._migrate_legacy_configuration_scan_snapshots()
        except Exception as exc:
            self.event_log.write(
                "configuration_snapshot.migration_failed",
                "旧当前配置扫描迁移为历史快照失败",
                error=str(exc),
            )

    @staticmethod
    def configuration_scan_white_factors(scan: CurrentConfigurationScan) -> list[dict[str, Any]]:
        """Return unique white factors found in the parent and grandparent groups."""

        factors_by_id: dict[str, dict[str, Any]] = {}
        for parent_index, parent in enumerate(scan.parents, start=1):
            if not isinstance(parent, dict):
                continue
            parent_name = str(
                parent.get("display_name") or parent.get("avatar_hint") or f"亲本 {parent_index}"
            ).strip()
            groups: list[tuple[str, Any]] = [(parent_name, parent.get("factors") or [])]
            for grandparent_index, grandparent in enumerate(
                parent.get("grandparents") or [], start=1
            ):
                if not isinstance(grandparent, dict):
                    continue
                grandparent_name = str(
                    grandparent.get("display_name")
                    or grandparent.get("avatar_hint")
                    or f"祖亲 {grandparent_index}"
                ).strip()
                groups.append((grandparent_name, grandparent.get("factors") or []))
            for source_name, raw_factors in groups:
                for raw_factor in raw_factors:
                    if not isinstance(raw_factor, dict):
                        continue
                    factor_id = str(raw_factor.get("factor_id") or "").strip()
                    kind = str(raw_factor.get("kind") or "white").strip().casefold()
                    if not factor_id or kind not in {"", "white"}:
                        continue
                    name = str(raw_factor.get("name") or factor_id).strip()
                    stars = max(0, int(raw_factor.get("stars") or 0))
                    existing = factors_by_id.get(factor_id)
                    if existing is None:
                        existing = {
                            "factor_id": factor_id,
                            "name": name,
                            "stars": stars,
                            "sources": [],
                        }
                        factors_by_id[factor_id] = existing
                    else:
                        existing["stars"] = max(int(existing.get("stars") or 0), stars)
                        if not str(existing.get("name") or "").strip():
                            existing["name"] = name
                    sources = existing.setdefault("sources", [])
                    if source_name and source_name not in sources:
                        sources.append(source_name)
        return list(factors_by_id.values())

    def _default_configuration_snapshot_name(self, scan: CurrentConfigurationScan, factor_count: int) -> str:
        scanned_at = scan.scanned_at.astimezone().strftime("%Y-%m-%d %H:%M")
        parent_names = [
            str(parent.get("display_name") or parent.get("avatar_hint") or "").strip()
            for parent in scan.parents[:2]
            if isinstance(parent, dict)
        ]
        parent_names = [name for name in parent_names if name]
        parent_text = " × ".join(parent_names)
        suffix = f" · {parent_text}" if parent_text else ""
        return f"{scanned_at}{suffix} · {factor_count} 白因子"

    def save_configuration_scan_snapshot(
        self,
        scan: CurrentConfigurationScan,
        *,
        name: str = "",
        metadata: dict[str, Any] | None = None,
        emit_event: bool = True,
    ) -> ConfigurationScanSnapshot:
        if not scan.account_id or not self._account_exists(scan.account_id):
            raise ValueError("扫描快照所属账号不存在")
        factors = self.configuration_scan_white_factors(scan)
        snapshot = ConfigurationScanSnapshot(
            snapshot_id=f"scan_snapshot_{uuid.uuid4().hex[:16]}",
            account_id=scan.account_id,
            name=str(name or "").strip()
            or self._default_configuration_snapshot_name(scan, len(factors)),
            scenario_id=scan.scenario_id,
            support_cards=[dict(item) for item in scan.support_cards],
            parents=[dict(item) for item in scan.parents],
            effective_white_factor_ids=[str(item["factor_id"]) for item in factors],
            metadata={
                **dict(scan.metadata or {}),
                "white_factors": factors,
                **dict(metadata or {}),
            },
            scanned_at=scan.scanned_at,
        )
        self.configuration_scan_snapshots.save(snapshot)
        if emit_event:
            self.event_log.write(
                "configuration_snapshot.saved",
                "当前配置扫描结果已保存为历史快照",
                snapshot_id=snapshot.snapshot_id,
                account_id=snapshot.account_id,
                white_factors=len(snapshot.effective_white_factor_ids),
            )
        return snapshot

    def list_configuration_scan_snapshots(
        self,
        account_id: str,
    ) -> list[ConfigurationScanSnapshot]:
        if not account_id or not self._account_exists(account_id):
            return []
        return self.configuration_scan_snapshots.list(account_id)

    def get_configuration_scan_snapshot(
        self,
        snapshot_id: str,
    ) -> ConfigurationScanSnapshot | None:
        key = str(snapshot_id or "").strip()
        return self.configuration_scan_snapshots.get(key) if key else None

    def update_configuration_scan_snapshot(
        self,
        snapshot_id: str,
        *,
        name: str | None = None,
        white_factor_ids: list[str] | None = None,
    ) -> ConfigurationScanSnapshot:
        snapshot = self.get_configuration_scan_snapshot(snapshot_id)
        if snapshot is None:
            raise KeyError(snapshot_id)
        if name is not None:
            normalized_name = str(name or "").strip()
            if not normalized_name:
                raise ValueError("快照名称不能为空")
            snapshot.name = normalized_name
        if white_factor_ids is not None:
            valid_ids = {item.internal_id for item in self.catalog.list_models("white_factor")}
            normalized_ids: list[str] = []
            unknown_ids: list[str] = []
            for raw_factor_id in white_factor_ids:
                factor_id = str(raw_factor_id or "").strip()
                if not factor_id or factor_id in normalized_ids:
                    continue
                if factor_id not in valid_ids:
                    unknown_ids.append(factor_id)
                    continue
                normalized_ids.append(factor_id)
            if unknown_ids:
                raise ValueError(f"白因子不存在于本地资料库：{'、'.join(unknown_ids[:3])}")
            snapshot.effective_white_factor_ids = normalized_ids
        snapshot.metadata["manually_curated"] = True
        self.configuration_scan_snapshots.save(snapshot)
        self.event_log.write(
            "configuration_snapshot.updated",
            "已更新扫描快照白因子",
            snapshot_id=snapshot.snapshot_id,
            white_factors=len(snapshot.effective_white_factor_ids),
        )
        return snapshot

    def delete_configuration_scan_snapshot(self, snapshot_id: str) -> None:
        snapshot = self.get_configuration_scan_snapshot(snapshot_id)
        if snapshot is None:
            return
        self.configuration_scan_snapshots.delete(snapshot.snapshot_id)
        self.event_log.write(
            "configuration_snapshot.deleted",
            "已删除扫描快照",
            snapshot_id=snapshot.snapshot_id,
            account_id=snapshot.account_id,
        )

    def _migrate_legacy_configuration_scan_snapshots(self) -> None:
        settings = self.settings()
        if settings.configuration_snapshot_migration_done:
            return
        migrated = 0
        for scan in self.configuration_scans.list_all():
            if self.configuration_scan_snapshots.list(scan.account_id):
                continue
            self.save_configuration_scan_snapshot(
                scan,
                metadata={"migrated_from_latest_scan": True},
                emit_event=False,
            )
            migrated += 1
        settings.configuration_snapshot_migration_done = True
        self.settings_repo.save(settings)
        if migrated:
            self.event_log.write(
                "configuration_snapshot.migrated",
                "已将旧版最近一次扫描迁移为历史快照",
                accounts=migrated,
            )

    def begin_scan_control(self, scan_type: str) -> ExecutionControl:
        self._try_scheduled_artifact_cleanup()
        with self._scan_control_lock:
            if self._scan_control is not None and not self._scan_control.terminal:
                raise RuntimeError("当前已有扫描任务在运行")
            control = ExecutionControl(f"scan:{scan_type}")
            self._scan_control = control
            self.event_log.write("scan.control.started", "扫描任务进入可控制状态", scan_type=scan_type)
            return control

    def _acquire_scan_control(self, scan_type: str) -> ExecutionControl:
        with self._scan_control_lock:
            if self._scan_control is not None and not self._scan_control.terminal:
                return self._scan_control
        return self.begin_scan_control(scan_type)

    def _finish_scan_control(self, control: ExecutionControl, state: str, reason: str = "") -> dict[str, Any]:
        snapshot = control.finish(state, reason).as_dict()
        with self._scan_control_lock:
            self._last_scan_control = snapshot
            if self._scan_control is control:
                self._scan_control = None
        self.event_log.write(
            "scan.control.finished",
            "扫描任务控制状态结束",
            scan_type=control.name.removeprefix("scan:"),
            state=snapshot["state"],
            reason=snapshot["reason"],
        )
        self._try_scheduled_artifact_cleanup()
        return snapshot

    def scan_control_snapshot(self) -> dict[str, Any] | None:
        with self._scan_control_lock:
            if self._scan_control is not None:
                return self._scan_control.snapshot().as_dict()
            return dict(self._last_scan_control) if self._last_scan_control else None

    def pause_scan_control(self) -> dict[str, Any]:
        with self._scan_control_lock:
            control = self._scan_control
        if control is None or control.terminal or not control.request_pause("用户暂停扫描"):
            raise RuntimeError("当前没有可暂停的扫描任务")
        snapshot = control.snapshot().as_dict()
        self.event_log.write("scan.control.paused", "已请求暂停扫描，将在下一个检查点生效", operation=snapshot)
        return snapshot

    def resume_scan_control(self) -> dict[str, Any]:
        with self._scan_control_lock:
            control = self._scan_control
        if control is None or control.terminal or not control.request_resume():
            raise RuntimeError("当前扫描任务不在暂停状态")
        snapshot = control.snapshot().as_dict()
        self.event_log.write("scan.control.resumed", "已继续扫描任务", operation=snapshot)
        return snapshot

    def stop_scan_control(self) -> dict[str, Any]:
        with self._scan_control_lock:
            control = self._scan_control
        if control is None or control.terminal or not control.request_stop("用户停止扫描"):
            raise RuntimeError("当前没有可停止的扫描任务")
        snapshot = control.snapshot().as_dict()
        self.event_log.write("scan.control.stopping", "已请求停止扫描，将阻止后续游戏点击", operation=snapshot)
        return snapshot

    def task_control_snapshot(self) -> dict[str, Any] | None:
        with self._task_control_lock:
            if self._task_control is not None:
                return self._task_control.snapshot().as_dict()
            return dict(self._last_task_control) if self._last_task_control else None

    def task_startup_snapshot(self) -> dict[str, Any]:
        with self._task_startup_lock:
            return dict(self._task_startup_state)

    def _update_task_startup_state(self, task_id: str, **values: Any) -> dict[str, Any]:
        with self._task_startup_lock:
            current_task_id = str(self._task_startup_state.get("task_id") or "")
            if current_task_id != task_id:
                self._task_startup_state = {"task_id": task_id}
            self._task_startup_state.update(values)
            self._task_startup_state["updated_at"] = time.time()
            return dict(self._task_startup_state)

    def _mark_task_runtime_failed(
        self,
        task_id: str,
        reason: str,
        *,
        error_type: str = "",
        traceback_text: str = "",
        checkpoint: str = "",
    ) -> dict[str, Any]:
        """Close the active session and run after an unexpected worker error."""

        startup = self.task_startup_snapshot()
        session = None
        session_id = str(startup.get("session_id") or "").strip()
        if session_id:
            candidate = self.task_sessions.get(session_id)
            if candidate is not None and candidate.get("task_id") == task_id:
                session = candidate
        if session is None:
            session = self.task_sessions.latest_open(task_id)
        if session is None:
            return {"session_id": "", "run_id": ""}

        selected_session_id = str(session["session_id"])
        run_id = str(session.get("run_id") or "")
        payload = dict(session.get("payload") or {})
        payload.update(
            {
                "failure_reason": str(reason or "多轮任务后台运行失败"),
                "failure_type": str(error_type or ""),
                "failure_checkpoint": str(checkpoint or ""),
                "failure_traceback": str(traceback_text or "")[-4000:],
            }
        )
        try:
            self.task_sessions.save(
                selected_session_id,
                status=TaskSessionStatus.FAILED,
                payload=payload,
            )
            if run_id:
                self.runs.abort(run_id, f"runtime_error:{reason}")
        except Exception as exc:
            self.event_log.write(
                "task.failure_persistence_failed",
                "记录多轮任务失败状态时发生异常",
                task_id=task_id,
                session_id=selected_session_id,
                run_id=run_id,
                error=str(exc),
            )
        return {"session_id": selected_session_id, "run_id": run_id}

    def pause_task_control(self) -> dict[str, Any]:
        with self._task_control_lock:
            control = self._task_control
        if control is None or control.terminal or not control.request_pause("用户暂停育成任务"):
            raise RuntimeError("当前没有可暂停的育成任务")
        snapshot = control.snapshot().as_dict()
        self.event_log.write("task.control.paused", "已请求暂停育成任务，将在下一个检查点生效", operation=snapshot)
        return snapshot

    def resume_task_control(self) -> dict[str, Any]:
        with self._task_control_lock:
            control = self._task_control
        if control is None or control.terminal or not control.request_resume():
            raise RuntimeError("当前育成任务不在暂停状态")
        snapshot = control.snapshot().as_dict()
        self.event_log.write("task.control.resumed", "已继续育成任务", operation=snapshot)
        startup = self.task_startup_snapshot()
        if (
            startup.get("task_id") == self._task_control_task_id
            and startup.get("status") == "paused"
        ):
            mode = str(startup.get("mode") or "startup_only")
            session_id = str(startup.get("session_id") or "").strip()
            phase = str(startup.get("phase") or "").strip()
            if mode == "startup_only":
                self.launch_task_startup(self._task_control_task_id)
            elif session_id and phase not in {"startup", "account_confirmation", "return_home"}:
                self.launch_task_run(
                    self._task_control_task_id,
                    resume_session_id=session_id,
                )
            else:
                self.launch_task_run(self._task_control_task_id)
        return snapshot

    def stop_task_control(self) -> dict[str, Any]:
        with self._task_control_lock:
            control = self._task_control
        if control is None or control.terminal or not control.request_stop("用户停止育成任务"):
            raise RuntimeError("当前没有可停止的育成任务")
        task_id = control.name.removeprefix("task:")
        snapshot = control.finish("stopped", "用户停止育成任务").as_dict()
        with self._task_control_lock:
            self._last_task_control = snapshot
            self._task_control = None
            self._task_control_task_id = ""
        settings = self.settings()
        settings.active_task_id = ""
        self.save_settings(settings)
        startup = self.task_startup_snapshot()
        if startup.get("task_id") == task_id:
            self._update_task_startup_state(
                task_id,
                status="stopped",
                reason="user_stopped",
            )
        self.event_log.write("task.control.stopped", "育成任务已停止", operation=snapshot)
        self.reconcile_orphaned_task_runtime(task_id=task_id, reason="user_stopped")
        return snapshot

    def complete_training_run(
        self,
        run_id: str,
        result_payload: dict[str, Any] | None = None,
        *,
        trigger_auto_hall_scan: bool = True,
    ) -> dict[str, Any]:
        """Commit a completed training run and optionally import its new hall entry."""
        run = self.runs.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if run["status"] == RunStatus.COMMITTED.value:
            return {
                "run_id": run_id,
                "task_id": run.get("task_id", ""),
                "account_id": run.get("account_id") or "",
                "already_committed": True,
                "auto_hall_scan": {"status": "skipped", "reason": "already_committed"},
            }
        if run["status"] == RunStatus.ABORTED.value:
            return {
                "run_id": run_id,
                "task_id": run.get("task_id", ""),
                "account_id": run.get("account_id") or "",
                "already_aborted": True,
                "auto_hall_scan": {"status": "skipped", "reason": "already_aborted"},
            }
        task = self.tasks.get(run.get("task_id", ""))
        account_id = run.get("account_id") or (task.account_id if task is not None else None)
        if not account_id:
            current = self.current_account()
            if current is not None:
                account_id = current.get("account_id")
        if not self.runs.commit(run_id, dict(result_payload or {})):
            latest = self.runs.get(run_id) or run
            return {
                "run_id": run_id,
                "task_id": latest.get("task_id", ""),
                "account_id": latest.get("account_id") or "",
                "already_aborted": True,
                "auto_hall_scan": {"status": "skipped", "reason": "already_aborted"},
            }

        auto_report: dict[str, Any] = {"status": "disabled"}
        if trigger_auto_hall_scan and self.settings().auto_add_completed_hall:
            try:
                if not account_id:
                    raise RuntimeError("当前育成运行没有可用的账号，无法登记新种马")
                result = self.run_completed_training_hall_scan(account_id)
                if not result.records:
                    raise RuntimeError(f"未读取到当前育成完成种马数据：{result.stopped_reason or 'empty_result'}")
                report = self.import_inventory_scan(result, confirm=True)
                account_id = result.account_id or account_id or ""
                auto_report = {
                    "status": "completed",
                    "scan_type": "hall_of_fame",
                    "source": "training_meta_factor_detail",
                    "records": len(result.records),
                    "imported": int(report.get("imported", 0)),
                    "entry_ids": [str(item.get("entry_id", "")) for item in result.records],
                    "stopped_reason": result.stopped_reason,
                }
                self.event_log.write(
                    "training.hall_auto_imported",
                    "育成完成后已自动扫描当前元因子页面并登记新种马",
                    run_id=run_id,
                    task_id=run.get("task_id", ""),
                    account_id=account_id,
                    **auto_report,
                )
            except Exception as exc:
                auto_report = {"status": "failed", "error": str(exc)}
                self.event_log.write(
                    "training.hall_auto_scan_failed",
                    "育成完成后自动扫描种马失败，已完成结果保持提交状态",
                    run_id=run_id,
                    task_id=run.get("task_id", ""),
                    account_id=account_id or "",
                    error=str(exc),
                )

        self.event_log.write(
            "training.run.completed",
            "育成运行已完成并提交",
            run_id=run_id,
            task_id=run.get("task_id", ""),
            account_id=account_id or "",
            auto_hall_status=auto_report.get("status", ""),
        )
        return {
            "run_id": run_id,
            "task_id": run.get("task_id", ""),
            "account_id": account_id or "",
            "already_committed": False,
            "auto_hall_scan": auto_report,
        }

    def finalize_training_round(
        self,
        task_id: str,
        run_id: str,
        outcome,
        result_payload: dict[str, Any] | None = None,
        *,
        trigger_auto_hall_scan: bool = True,
    ) -> dict[str, Any]:
        from uma_assistant.workflows.rounds import decide_next_action

        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        action, reason = decide_next_action(task, outcome)
        report: dict[str, Any] = {"action": action.value, "reason": reason}
        if outcome.status == "completed" and outcome.saved_safely:
            report["run_completion"] = self.complete_training_run(
                run_id,
                result_payload if result_payload is not None else dict(outcome.details),
                trigger_auto_hall_scan=trigger_auto_hall_scan,
            )
        else:
            report["auto_hall_scan"] = {"status": "skipped", "reason": "result_not_safely_saved"}
        self._try_scheduled_artifact_cleanup()
        return report

    def _active_operation_controls(self) -> list[ExecutionControl]:
        controls: list[ExecutionControl] = []
        with self._scan_control_lock:
            if self._scan_control is not None and not self._scan_control.terminal:
                controls.append(self._scan_control)
        with self._task_control_lock:
            if self._task_control is not None and not self._task_control.terminal:
                controls.append(self._task_control)
        return controls

    def current_operation_snapshot(self) -> dict[str, Any] | None:
        controls = self._active_operation_controls()
        if controls:
            current = max(controls, key=lambda item: item.snapshot().created_at)
            return current.snapshot().as_dict()
        candidates = [item for item in (self._last_scan_control, self._last_task_control) if item]
        if not candidates:
            return None
        last = max(candidates, key=lambda item: float(item.get("updated_at", 0) or 0))
        return dict(last)

    def _current_active_operation(self) -> ExecutionControl:
        controls = self._active_operation_controls()
        if not controls:
            raise RuntimeError("当前没有运行中的扫描或育成任务")
        return max(controls, key=lambda item: item.snapshot().created_at)

    def pause_current_operation(self) -> dict[str, Any]:
        control = self._current_active_operation()
        if control.kind == "scan":
            return self.pause_scan_control()
        return self.pause_task_control()

    def resume_current_operation(self) -> dict[str, Any]:
        control = self._current_active_operation()
        if control.kind == "scan":
            return self.resume_scan_control()
        return self.resume_task_control()

    def stop_current_operation(self) -> dict[str, Any]:
        control = self._current_active_operation()
        if control.kind == "scan":
            return self.stop_scan_control()
        return self.stop_task_control()

    def ui_pack(self, display_mode: str | None = None) -> UiPack | None:
        mode = normalize_display_mode(display_mode if display_mode is not None else self.settings().display_mode)
        if not hasattr(self, "_ui_pack_cache"):
            self._ui_pack_cache: dict[str, UiPack | None] = {}
        if mode in self._ui_pack_cache:
            return self._ui_pack_cache[mode]
        selected: UiPack | None = None
        candidates = sorted(self.paths.shared_assets_dir.glob("uma-ui-*"), key=lambda item: item.name, reverse=True)
        for candidate in candidates:
            try:
                pack = load_ui_pack(candidate)
            except UiPackError:
                continue
            if pack.display_mode == mode and pack.calibrated:
                selected = pack
                break
        self._ui_pack_cache[mode] = selected
        return selected

    def require_calibrated_ui_pack(self, display_mode: str | None = None) -> UiPack:
        mode = normalize_display_mode(display_mode if display_mode is not None else self.settings().display_mode)
        pack = self.ui_pack(mode)
        if pack is None:
            raise ValueError(
                f"未找到已标定的{display_mode_label(mode)} UI 素材包；请先按该模式截图并构建素材包，或切换回已标定模式"
            )
        return pack

    def task_ui_pack(self, display_mode: str | None = None) -> UiPack | None:
        """Return the dedicated calibrated pack used only by multi-round tasks."""

        mode = normalize_display_mode(display_mode if display_mode is not None else self.settings().display_mode)
        if not hasattr(self, "_task_ui_pack_cache"):
            self._task_ui_pack_cache: dict[str, UiPack | None] = {}
        if mode in self._task_ui_pack_cache:
            return self._task_ui_pack_cache[mode]
        selected: UiPack | None = None
        candidates = sorted(
            self.paths.shared_assets_dir.glob("uma-task-ui-*"),
            key=lambda item: item.name,
            reverse=True,
        )
        for candidate in candidates:
            try:
                pack = load_ui_pack(candidate)
            except UiPackError:
                continue
            if pack.display_mode == mode and pack.calibrated:
                selected = pack
                break
        self._task_ui_pack_cache[mode] = selected
        return selected

    def require_calibrated_task_ui_pack(self, display_mode: str | None = None) -> UiPack:
        mode = normalize_display_mode(display_mode if display_mode is not None else self.settings().display_mode)
        pack = self.task_ui_pack(mode)
        if pack is None:
            raise ValueError(
                f"未找到已标定的{display_mode_label(mode)}多轮任务素材包；不能启动页面观察器"
            )
        return pack

    def visual_fingerprint_index(self):
        from uma_assistant.recognition.image_analysis import VisualFingerprintIndex

        result = VisualFingerprintIndex()
        catalog_index = self.paths.shared_icon_index_file.parent / "support-catalog.json"
        for path in (catalog_index, self.paths.shared_icon_index_file):
            if not path.is_file():
                continue
            try:
                loaded = VisualFingerprintIndex.load(path)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            result.entries.update(loaded.entries)
        return result

    def rebuild_library_fingerprint_index(self, account_id: str | None = None) -> dict[str, int]:
        from uma_assistant.recognition.image_analysis import VisualFingerprintIndex

        existing = VisualFingerprintIndex()
        if account_id and self.paths.shared_icon_index_file.is_file():
            try:
                existing = VisualFingerprintIndex.load(self.paths.shared_icon_index_file)
            except (OSError, ValueError, json.JSONDecodeError):
                existing = VisualFingerprintIndex()
            if account_id:
                existing.entries = {
                    key: entry
                    for key, entry in existing.entries.items()
                    if not (
                        str((entry.metadata or {}).get("account_id") or "") == account_id
                        or (len(key.split(":", 2)) >= 3 and key.split(":", 2)[1] == account_id)
                    )
                }
        accounts = self.accounts.list()
        if account_id:
            accounts = [item for item in accounts if item["account_id"] == account_id]
        counts = {"support_cards": 0, "characters": 0, "hall_of_fame": 0}
        for account in accounts:
            identifier = account["account_id"]
            for card in self.account_library.list_support_cards(identifier):
                if not card.fingerprint:
                    continue
                existing.add_fingerprint(
                    f"support:{identifier}:{card.card_id}",
                    card.fingerprint,
                    label=card.display_name,
                    metadata={
                        "kind": "support_card",
                        "account_id": identifier,
                        "card_id": card.card_id,
                        "display_name": card.display_name,
                        "rarity": card.rarity,
                        "card_type": card.card_type,
                        "level": card.level,
                        "limit_break": card.limit_break,
                    },
                )
                counts["support_cards"] += 1
            for character in self.account_library.list_characters(identifier):
                if not character.fingerprint:
                    continue
                existing.add_fingerprint(
                    f"character:{identifier}:{character.item_id}",
                    character.fingerprint,
                    label=character.display_name,
                    metadata={
                        "kind": "character_card",
                        "account_id": identifier,
                        "item_id": character.item_id,
                        "display_name": character.display_name,
                        "rarity": character.rarity,
                        "variant": character.variant,
                        "limit_break": character.limit_break,
                    },
                )
                counts["characters"] += 1
            for entry in self.account_library.list_hall_of_fame(identifier):
                if not entry.fingerprint:
                    continue
                existing.add_fingerprint(
                    f"hall:{identifier}:{entry.entry_id}",
                    entry.fingerprint,
                    label=entry.display_name,
                    metadata={
                        "kind": "hall_of_fame",
                        "account_id": identifier,
                        "entry_id": entry.entry_id,
                        "display_name": entry.display_name,
                        "variant": entry.variant,
                        "rank": entry.rank,
                        "rating": entry.rating,
                    },
                )
                counts["hall_of_fame"] += 1
        path = existing.save(self.paths.shared_icon_index_file)
        report = {"total": len(existing.entries), **counts, "path": str(path)}
        self.event_log.write("visual_index.rebuilt", "已重建本地图像指纹索引", **report)
        return report

    def task_click_executor(self, task: MultiRoundTask | None = None, *, settle_seconds: float = 0.25) -> GameClickExecutor:
        task = task or self.active_task()
        if task is None:
            raise ValueError("当前没有运行中的任务")
        target, errors = self.resolve_target(task)
        if errors:
            raise DeviceBackendError("；".join(errors))
        backend = self.registry.get(target.backend_id)
        backend.connect(target.device_id)
        return GameClickExecutor(
            backend,
            self.paths.screenshots_dir,
            event_log=self.event_log,
            task_id=task.task_id,
            settle_seconds=settle_seconds,
            control=self._task_control if self._task_control_task_id == task.task_id else None,
        )

    def clear_account_characters(self, account_id: str) -> dict[str, Any]:
        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        deleted = self.account_library.clear_characters(account_id)
        index_report = self.rebuild_library_fingerprint_index(account_id)
        report = {
            "account_id": account_id,
            "deleted": deleted,
            "fingerprint_entries": index_report.get("total", 0),
        }
        self.event_log.write(
            "account.characters_cleared",
            "已清理当前账号马娘库",
            **report,
        )
        return report

    def execute_task_click(self, action_id: str, point: NormalizedPoint, *, label: str = "") -> ClickExecutionResult:
        executor = self.task_click_executor()
        return executor.click(point, action_id=action_id, label=label or action_id)

    def _seed_bundled_catalog(self, explicit_path: str | Path | None) -> None:
        path = Path(explicit_path) if explicit_path is not None else bundled_catalog_package()
        if path is None or not path.is_file():
            return
        try:
            package = load_catalog_package(path)
            active = self.catalog.active_version()
            if active is not None:
                info = self.catalog.version_info(active)
                built_in_sources = {"bundled_seed", "utools+pure_db"}
                if active == package.version or not info or info.get("source") not in built_in_sources:
                    return
            self.catalog.import_package(package, confirm=True)
            self._catalog_lookup_cache = None
            self._support_catalog_fuzzy_cache = None
            self._support_catalog_items_cache = None
            self._support_catalog_title_cache = None
            self._support_catalog_by_id_cache = None
            self.preset_catalog.invalidate_cache()
            self._white_common_factor_lookup_cache = None
            action = "catalog.updated" if active is not None else "catalog.seeded"
            self.event_log.write(action, "已更新随应用分发的基础目录", version=package.version, items=len(package.items))
        except Exception as exc:
            self.event_log.write("catalog.seed_failed", "基础目录导入失败", error=str(exc), path=str(path))

    def _seed_bundled_race_catalog(self, explicit_catalog_path: str | Path | None) -> None:
        if explicit_catalog_path is not None:
            candidate = Path(explicit_catalog_path).with_name("race-definitions.json")
            path = candidate if candidate.is_file() else None
        else:
            path = bundled_catalog_package("race-definitions.json")
        if path is None or not path.is_file():
            return
        try:
            package = load_race_definition_package(path)
            settings = self.settings()
            if settings.bundled_race_catalog_version == package.version:
                return
            imported = self.races.upsert_definitions(package.races)
            settings.bundled_race_catalog_version = package.version
            self.settings_repo.save(settings)
            self.event_log.write(
                "race_catalog.seeded",
                "已导入随应用分发的比赛离线库",
                version=package.version,
                races=imported,
                programs=package.counts.get("race_program", 0),
            )
        except (RaceCatalogError, OSError, ValueError) as exc:
            self.event_log.write("race_catalog.seed_failed", "比赛离线库导入失败", error=str(exc), path=str(path))

    def bookable_races_for_slot(self, career_year: int, month: int, half: str):
        return [
            race
            for race in self.races.list_definitions()
            if race_available_in_slot(race, int(career_year), int(month), str(half))
        ]

    def support_card_catalog_items(self) -> list[Any]:
        cached = getattr(self, "_support_catalog_items_cache", None)
        if cached is None:
            cached = self.catalog.list_models("support_card")
            self._support_catalog_items_cache = cached
        return cached

    def support_card_catalog_lookup(self) -> dict[str, Any]:
        cached = getattr(self, "_catalog_lookup_cache", None)
        if cached is not None:
            return cached
        lookup: dict[str, Any] = {}
        for item in self.support_card_catalog_items():
            metadata = item.metadata
            keys = [
                item.canonical_name,
                f"{metadata.get('title', '')}{metadata.get('character_name', '')}",
            ]
            for alias in item.aliases:
                keys.append(alias)
            for key in keys:
                normalized = normalize_catalog_name(key)
                if normalized:
                    lookup.setdefault(normalized, item)
        self._catalog_lookup_cache = lookup
        return lookup

    def _support_card_fuzzy_candidates(self) -> list[tuple[str, Any]]:
        cached = getattr(self, "_support_catalog_fuzzy_cache", None)
        if cached is not None:
            return cached
        candidates: list[tuple[str, Any]] = []
        for item in self.support_card_catalog_items():
            metadata = item.metadata
            raw_values = [
                item.canonical_name,
                f"{metadata.get('title', '')}{metadata.get('character_name', '')}",
            ]
            seen: set[str] = set()
            for raw_value in raw_values:
                compact = compact_catalog_name(raw_value)
                if compact and compact not in seen:
                    candidates.append((compact, item))
                    seen.add(compact)
        self._support_catalog_fuzzy_cache = candidates
        return candidates

    def _support_card_title_lookup(self) -> dict[str, list[Any]]:
        cached = getattr(self, "_support_catalog_title_cache", None)
        if cached is not None:
            return cached
        lookup: dict[str, list[Any]] = {}
        for item in self.support_card_catalog_items():
            title = compact_catalog_name(item.metadata.get("title") or "")
            if title:
                lookup.setdefault(title, []).append(item)
        self._support_catalog_title_cache = lookup
        return lookup

    def _support_card_by_id_lookup(self) -> dict[str, Any]:
        cached = getattr(self, "_support_catalog_by_id_cache", None)
        if cached is None:
            cached = {item.internal_id: item for item in self.support_card_catalog_items()}
            self._support_catalog_by_id_cache = cached
        return cached

    def match_support_card_catalog(self, display_name: str):
        """Return an exact or uniquely high-scoring catalog/title match."""
        exact = self.support_card_catalog_lookup().get(normalize_catalog_name(display_name))
        if exact is not None:
            return exact
        title_match = re.match(r"\s*([\[【][^\]】]+[\]】])", str(display_name or ""))
        if title_match:
            title_key = compact_catalog_name(title_match.group(1))
            candidates = self._support_card_title_lookup().get(title_key, [])
            if len(candidates) == 1:
                return candidates[0]
        query = compact_catalog_name(display_name)
        if not query:
            return None
        scores: dict[str, tuple[float, Any]] = {}
        for candidate, item in self._support_card_fuzzy_candidates():
            if candidate == query:
                score = 1.0
            else:
                score = difflib.SequenceMatcher(None, query, candidate).ratio()
            previous = scores.get(item.internal_id)
            if previous is None or score > previous[0]:
                scores[item.internal_id] = (score, item)
        ranked = sorted(scores.values(), key=lambda entry: entry[0], reverse=True)
        if not ranked or ranked[0][0] < 0.82:
            return None
        if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.12:
            return None
        return ranked[0][1]

    def resolve_support_card_catalog(self, card: OwnedSupportCard):
        metadata = card.metadata if isinstance(card.metadata, dict) else {}
        catalog_card_id = str(metadata.get("catalog_card_id") or "").strip()
        if catalog_card_id:
            item = self._support_card_by_id_lookup().get(catalog_card_id)
            if item is not None:
                return item, "stored_catalog_id"
        item = self.match_support_card_catalog(card.display_name)
        if item is not None:
            return item, "name_or_title"
        return None, ""

    def canonicalize_support_card_fields(
        self,
        display_name: str,
        rarity: str = "",
        card_type: str = "",
    ) -> tuple[str, str, str]:
        """Use the catalog as the source of truth for known support cards."""
        item = self.match_support_card_catalog(display_name)
        if item is None:
            return display_name, str(rarity or "").upper(), support_command_label(card_type)
        metadata = item.metadata
        canonical_rarity = str(metadata.get("rarity") or rarity or "").upper()
        canonical_type = support_command_label(metadata.get("command") or card_type)
        return item.canonical_name, canonical_rarity, canonical_type

    def repair_support_card_labels(self, account_id: str | None = None) -> int:
        accounts = self.accounts.list()
        if account_id:
            accounts = [account for account in accounts if account["account_id"] == account_id]
        updated = 0
        for account in accounts:
            identifier = account["account_id"]
            for card in self.account_library.list_support_cards(identifier):
                item, match_method = self.resolve_support_card_catalog(card)
                if item is not None:
                    metadata = item.metadata
                    display_name = item.canonical_name
                    rarity = str(metadata.get("rarity") or card.rarity or "").upper()
                    card_type = support_command_label(metadata.get("command") or card.card_type)
                else:
                    display_name, rarity, card_type = self.canonicalize_support_card_fields(
                        card.display_name,
                        card.rarity,
                        card.card_type,
                    )
                linked_metadata = dict(card.metadata if isinstance(card.metadata, dict) else {})
                if item is not None:
                    linked_metadata.update(
                        {
                            "catalog_card_id": item.internal_id,
                            "u_tools_id": item.metadata.get("u_tools_id"),
                            "local_image": item.metadata.get("local_image") or "",
                            "image_url": item.metadata.get("image_url") or "",
                            "catalog_match_method": match_method,
                        }
                    )
                if (
                    display_name == card.display_name
                    and rarity == str(card.rarity or "").upper()
                    and card_type == support_command_label(card.card_type)
                    and linked_metadata == (card.metadata if isinstance(card.metadata, dict) else {})
                ):
                    continue
                card.display_name = display_name
                card.rarity = rarity
                card.card_type = card_type
                card.metadata = linked_metadata
                self.account_library.upsert_support_card(card)
                updated += 1
        if updated:
            self.event_log.write(
                "support_cards.labels_repaired",
                "已按目录修正支援卡名称、标签并回填卡面关联",
                updated=updated,
            )
        return updated

    def bind_support_card_to_catalog(
        self,
        account_id: str,
        card_id: str,
        catalog_card_id: str,
    ) -> OwnedSupportCard:
        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        item = self._support_card_by_id_lookup().get(str(catalog_card_id or "").strip())
        if item is None:
            raise ValueError("支援卡目录项不存在")
        card = next(
            (
                entry
                for entry in self.account_library.list_support_cards(account_id)
                if entry.card_id == card_id
            ),
            None,
        )
        if card is None:
            raise ValueError("当前账号没有这张支援卡")
        metadata = item.metadata
        card.display_name = item.canonical_name
        card.rarity = str(metadata.get("rarity") or card.rarity or "").upper()
        card.card_type = support_command_label(metadata.get("command") or card.card_type)
        linked_metadata = dict(card.metadata if isinstance(card.metadata, dict) else {})
        linked_metadata.update(
            {
                "catalog_card_id": item.internal_id,
                "u_tools_id": metadata.get("u_tools_id"),
                "local_image": metadata.get("local_image") or "",
                "image_url": metadata.get("image_url") or "",
                "catalog_match_method": "manual_binding",
            }
        )
        card.metadata = linked_metadata
        self.account_library.upsert_support_card(card)
        self.event_log.write(
            "support_cards.manual_catalog_binding",
            "已手动绑定支援卡目录与卡面",
            account_id=account_id,
            card_id=card_id,
            catalog_card_id=catalog_card_id,
        )
        return card

    def deduplicate_legacy_support_cards(self, account_id: str | None = None) -> int:
        """Remove old fingerprintless auto-scan rows superseded by fingerprinted rows."""
        accounts = self.accounts.list()
        if account_id:
            accounts = [account for account in accounts if account["account_id"] == account_id]
        removed = 0
        changed_accounts: list[str] = []
        for account in accounts:
            identifier = account["account_id"]
            cards = self.account_library.list_support_cards(identifier)
            fingerprint_keys = {
                (
                    normalize_catalog_name(card.display_name),
                    normalize_catalog_name(card.rarity),
                    normalize_catalog_name(support_command_label(card.card_type)),
                )
                for card in cards
                if card.fingerprint
            }
            account_removed = 0
            for card in cards:
                if card.fingerprint:
                    continue
                metadata = card.metadata if isinstance(card.metadata, dict) else {}
                if str(metadata.get("source") or "") != "vision_inventory_scan":
                    continue
                key = (
                    normalize_catalog_name(card.display_name),
                    normalize_catalog_name(card.rarity),
                    normalize_catalog_name(support_command_label(card.card_type)),
                )
                if key not in fingerprint_keys:
                    continue
                self.account_library.delete_support_card(identifier, card.card_id)
                account_removed += 1
            if account_removed:
                removed += account_removed
                changed_accounts.append(identifier)
        for identifier in changed_accounts:
            self.rebuild_library_fingerprint_index(identifier)
        if removed:
            self.event_log.write(
                "support_cards.legacy_duplicates_removed",
                "已清理被带指纹记录取代的旧支援卡重复项",
                removed=removed,
                accounts=len(changed_accounts),
            )
        return removed

    def character_card_catalog(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_character_card_catalog_cache", None)
        if cached is not None:
            return cached
        path = bundled_catalog_package("character-cards.json")
        items: list[dict[str, Any]] = []
        if path is not None and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                raw_items = data.get("items", []) if isinstance(data, dict) else []
                items = [dict(item) for item in raw_items if isinstance(item, dict)]
            except (OSError, json.JSONDecodeError):
                items = []
        self._character_card_catalog_cache = items
        return items

    def character_card_local_image(self, item: dict[str, Any]) -> Path | None:
        relative = str(item.get("local_image") or "").strip()
        if not relative:
            return None
        candidate = self.paths.root / relative
        if candidate.is_file():
            return candidate
        return bundled_catalog_asset_path(relative)

    def character_avatar_matcher(self):
        cached = getattr(self, "_character_avatar_matcher_cache", None)
        if cached is not None:
            return cached
        from uma_assistant.recognition.character_avatars import CharacterAvatarMatcher

        matcher = CharacterAvatarMatcher(
            self.character_card_catalog(),
            self.paths.root,
            asset_resolver=bundled_catalog_asset_path,
        )
        self._character_avatar_matcher_cache = matcher
        return matcher

    def match_character_card_catalog(
        self,
        display_name: str,
        variant: str = "",
        item_id: str = "",
    ) -> dict[str, Any] | None:
        """Match a scanned Uma name/skin pair to the bundled local avatar catalog."""
        catalog = self.character_card_catalog()
        if not catalog:
            return None
        raw_id = str(item_id or "").strip()
        if raw_id:
            for item in catalog:
                if raw_id in {str(item.get("card_id", "")), str(item.get("dress_id", ""))}:
                    return item

        display = str(display_name or "").strip()
        skin = str(variant or "").strip()
        display_compact = compact_catalog_name(display)
        skin_compact = compact_catalog_name(skin)
        query_compacts = [
            compact_catalog_name(f"{display}{skin}"),
            compact_catalog_name(f"{skin}{display}"),
        ]
        query_compacts = [value for value in dict.fromkeys(query_compacts) if value]
        if not query_compacts:
            return None

        def item_names(item: dict[str, Any]) -> set[str]:
            values = {
                compact_catalog_name(item.get("canonical_name", "")),
                compact_catalog_name(
                    f"{item.get('character_name', '')}{item.get('title', '')}"
                ),
            }
            return {value for value in values if value}

        for query in query_compacts:
            matches = [item for item in catalog if query in item_names(item)]
            unique = {str(item.get("card_id", "")): item for item in matches}
            if len(unique) == 1:
                return next(iter(unique.values()))

        character_matches = [
            item
            for item in catalog
            if display_compact and compact_catalog_name(item.get("character_name", "")) == display_compact
        ]
        if character_matches and skin_compact:
            by_common_name = [
                item
                for item in character_matches
                if compact_catalog_name(item.get("common_name", "")) == skin_compact
            ]
            if len(by_common_name) == 1:
                return by_common_name[0]
        base_markers = {"", "通常", "默认", "原皮", "原版"}
        if character_matches and (not skin or skin in base_markers):
            return min(
                character_matches,
                key=lambda item: (
                    str(item.get("published_at") or ""),
                    str(item.get("card_id") or ""),
                ),
            )

        best_item: dict[str, Any] | None = None
        best_score = 0.0
        second_score = 0.0
        for item in catalog:
            names = item_names(item)
            if not names:
                continue
            score = max(
                difflib.SequenceMatcher(None, query, candidate).ratio()
                for query in query_compacts
                for candidate in names
            )
            if score > best_score:
                second_score = best_score
                best_score = score
                best_item = item
            elif score > second_score:
                second_score = score
        if best_item is not None and best_score >= 0.86 and best_score - second_score >= 0.08:
            return best_item
        return None

    def catalog_local_image(self, metadata: dict[str, Any]) -> Path | None:
        relative = str(metadata.get("local_image") or "").strip()
        if not relative:
            return None
        candidate = self.paths.root / relative
        if candidate.is_file():
            return candidate
        return bundled_catalog_asset_path(relative)

    def settings(self) -> AssistantSettings:
        return self.settings_repo.get()

    def save_settings(self, settings: AssistantSettings) -> None:
        normalized_saved_sizes = normalize_saved_client_size_keys(settings.saved_game_client_sizes)
        target = target_size_for_key(settings.target_game_client_size, saved_keys=normalized_saved_sizes)
        settings.saved_game_client_sizes = normalized_saved_sizes
        settings.target_game_client_size = target.key if target is not None else KEEP_CURRENT_SIZE_KEY
        skill_ocr_mode = str(settings.skill_ocr_refinement_mode or "").strip().casefold()
        if skill_ocr_mode not in {"disabled", "shadow", "enabled"}:
            raise ValueError("技能 OCR 细化模式必须为 disabled、shadow 或 enabled")
        settings.skill_ocr_refinement_mode = skill_ocr_mode
        if settings.startup_backend_id:
            backend = self.registry.get(settings.startup_backend_id)
            if settings.startup_device_id and backend.descriptor.backend_status is not BackendStatus.AVAILABLE:
                raise ValueError("预留或停用的后端不能保存为启动设备")
        self.settings_repo.save(settings)
        if settings.startup_device_id:
            profile = self.device_profiles.get(settings.startup_device_id)
            if profile is not None:
                profile.orientation = normalize_display_mode(settings.display_mode)
                self.device_profiles.save(profile)
        try:
            self.cleanup_expired_artifacts()
        except Exception as exc:
            self.event_log.write("maintenance.retention_failed", "保存设置后清理过期日志或截图失败", error=str(exc))
        self.event_log.write("settings.saved", "已保存助手设置", backend_id=settings.startup_backend_id)

    def list_backends(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for descriptor in self.registry.descriptors():
            result.append(
                {
                    "backend_id": descriptor.backend_id,
                    "display_name": descriptor.display_name,
                    "family": descriptor.family.value,
                    "scope_status": descriptor.scope_status.value,
                    "backend_status": descriptor.backend_status.value,
                    "transport_summary": descriptor.transport_summary,
                    "implementation_version": descriptor.implementation_version,
                    "capabilities": descriptor.capabilities,
                }
            )
        return result

    def refresh_devices(self, backend_id: str) -> list[DeviceDescriptor]:
        backend = self.registry.get(backend_id)
        return backend.list_devices()

    def use_device(self, backend_id: str, device: DeviceDescriptor) -> AssistantSettings:
        descriptor = self.registry.get(backend_id).descriptor
        if descriptor.backend_status is not BackendStatus.AVAILABLE:
            raise ValueError("该平台尚未接入，不能设为启动设备")
        settings = self.settings()
        settings.startup_backend_id = backend_id
        settings.startup_device_id = device.device_id
        self.save_settings(settings)
        profile = DeviceProfile(
            device_id=device.device_id,
            backend_id=backend_id,
            display_name=device.display_name,
            instance_reference=device.serial_reference,
            resolution=device.resolution,
            orientation=normalize_display_mode(self.settings().display_mode),
            metadata=dict(device.details),
        )
        self.device_profiles.save(profile)
        self.event_log.write("device.selected", "已选择启动设备", backend_id=backend_id, device_id=device.device_id)
        return settings

    def _sync_connected_device(self, backend_id: str, requested_id: str, device: DeviceDescriptor) -> None:
        profile = DeviceProfile(
            device_id=device.device_id,
            backend_id=backend_id,
            display_name=device.display_name,
            instance_reference=device.serial_reference,
            resolution=device.resolution,
            orientation=normalize_display_mode(self.settings().display_mode),
            metadata=dict(device.details),
        )
        self.device_profiles.save(profile)
        if device.device_id == requested_id:
            return
        settings = self.settings()
        if settings.startup_backend_id == backend_id and settings.startup_device_id == requested_id:
            settings.startup_device_id = device.device_id
            self.save_settings(settings)
        self.event_log.write(
            "device.rediscovered",
            "游戏窗口已重启，自动改用当前主窗口",
            backend_id=backend_id,
            previous_device_id=requested_id,
            device_id=device.device_id,
            hwnd=device.details.get("hwnd"),
            pid=device.details.get("pid"),
        )

    def connect_startup_backend(self):
        settings = self.settings()
        if not settings.startup_backend_id or not settings.startup_device_id:
            raise ValueError("请先在设备连接页选择启动平台和设备")
        backend = self.registry.get(settings.startup_backend_id)
        device = backend.connect(settings.startup_device_id)
        self._sync_connected_device(settings.startup_backend_id, settings.startup_device_id, device)
        return backend, device

    @staticmethod
    def _window_operation_payload(result: WindowOperationResult) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": result.ok,
            "changed": result.changed,
            "message": result.message,
            "already_target": result.already_target,
            "restored": result.restored,
        }
        if result.target is not None:
            payload["target"] = f"{result.target.width}x{result.target.height}"
        if result.state is not None:
            state = result.state
            payload["actual"] = f"{state.client_width}x{state.client_height}"
            payload["geometry"] = {
                "width": state.client_width,
                "height": state.client_height,
                "offset_x": state.client_x,
                "offset_y": state.client_y,
                "dpi_scale": state.dpi_scale,
            }
            payload["work_area"] = [state.work_area.width, state.work_area.height]
            payload["minimized"] = state.minimized
            payload["maximized"] = state.maximized
        return payload

    def _log_window_operation(self, kind: str, result: WindowOperationResult) -> dict[str, Any]:
        payload = self._window_operation_payload(result)
        event_details = dict(payload)
        message = str(event_details.pop("message", result.message))
        self.event_log.write(kind, message, **event_details)
        return payload

    def _require_game_window_operation_idle(self) -> None:
        if self._active_operation_controls():
            raise RuntimeError("当前正在扫描、执行多轮任务或处于任务启动流程，不能调整游戏窗口")

    def game_window_status(self) -> dict[str, Any]:
        settings = self.settings()
        return {
            "target_size": settings.target_game_client_size or KEEP_CURRENT_SIZE_KEY,
            "has_saved_state": self.window_manager.has_saved_state,
            "can_restore": self.window_manager.has_saved_state,
            "active_hwnd": self.window_manager.active_hwnd or 0,
        }

    def game_window_size_choices(self) -> list[dict[str, str]]:
        settings = self.settings()
        choices = [
            {"key": KEEP_CURRENT_SIZE_KEY, "label": "保持当前窗口尺寸（不调整）"},
            *({"key": item.key, "label": item.label} for item in SUPPORTED_CLIENT_SIZES),
        ]
        for key in normalize_saved_client_size_keys(settings.saved_game_client_sizes):
            choice = client_size_choice_from_key(key)
            if choice is not None:
                choices.append({"key": choice.key, "label": choice.label})
        return choices

    def save_current_game_window_size(self) -> dict[str, Any]:
        backend, _device = self.connect_startup_backend()
        geometry = backend.get_viewport_geometry()
        width = int(geometry.width)
        height = int(geometry.height)
        if width <= 0 or height <= 0:
            raise RuntimeError("当前游戏客户区尺寸无效，无法保存")
        key = normalize_client_size_key(f"{width}x{height}")
        choice = client_size_choice_from_key(key)
        if choice is None:
            raise RuntimeError("无法保存当前游戏客户区尺寸")
        settings = self.settings()
        saved_sizes = normalize_saved_client_size_keys(settings.saved_game_client_sizes)
        built_in_keys = {item.key for item in SUPPORTED_CLIENT_SIZES}
        added = key not in built_in_keys and key not in saved_sizes
        if added:
            saved_sizes.append(key)
        settings.saved_game_client_sizes = saved_sizes
        settings.target_game_client_size = key
        self.save_settings(settings)
        payload = {
            "ok": True,
            "size_key": key,
            "size": f"{width}x{height}",
            "label": choice.label,
            "added": added,
        }
        self.event_log.write(
            "game_window.size_saved",
            f"已保存当前游戏客户区尺寸 {width}×{height}",
            **payload,
        )
        return payload

    def apply_game_window_size(self, size_key: str | None = None) -> dict[str, Any]:
        self._require_game_window_operation_idle()
        if size_key is not None:
            settings = self.settings()
            parsed = target_size_for_key(size_key, saved_keys=settings.saved_game_client_sizes)
            settings.target_game_client_size = parsed.key if parsed is not None else KEEP_CURRENT_SIZE_KEY
            self.save_settings(settings)
        settings = self.settings()
        target = target_size_for_key(
            settings.target_game_client_size,
            saved_keys=settings.saved_game_client_sizes,
        )
        if target is None:
            raise RuntimeError("当前设置为保持用户窗口尺寸，请先选择目标游戏客户区尺寸")
        _backend, device = self.connect_startup_backend()
        hwnd = int(device.details.get("hwnd") or 0)
        if hwnd <= 0:
            raise RuntimeError("当前设备没有可供调整的窗口句柄")
        result = self.window_manager.apply(hwnd, target)
        payload = self._log_window_operation(
            "game_window.resize.completed" if result.ok else "game_window.resize.failed",
            result,
        )
        return payload

    def restore_game_window_size(self) -> dict[str, Any]:
        self._require_game_window_operation_idle()
        result = self.window_manager.restore()
        payload = self._log_window_operation(
            "game_window.resize.restored" if result.ok else "game_window.resize.restore_failed",
            result,
        )
        return payload

    def reconcile_orphaned_task_runtime(
        self,
        *,
        task_id: str | None = None,
        reason: str = "application_started",
    ) -> dict[str, Any]:
        """Close task sessions and pending runs that no live worker owns."""

        open_sessions: list[dict[str, Any]] = []
        for status in (TaskSessionStatus.RUNNING, TaskSessionStatus.PAUSED):
            open_sessions.extend(self.task_sessions.list(task_id=task_id, status=status))
        reconciled_session_ids: list[str] = []
        seen_sessions: set[str] = set()
        for session in open_sessions:
            session_id = str(session.get("session_id") or "")
            if not session_id or session_id in seen_sessions:
                continue
            seen_sessions.add(session_id)
            payload = dict(session.get("payload") or {})
            payload["runtime_reconciliation_reason"] = reason
            payload["stop_reason"] = reason
            self.task_sessions.save(
                session_id,
                status=TaskSessionStatus.STOPPED,
                phase="stopped",
                payload=payload,
            )
            reconciled_session_ids.append(session_id)

        aborted_run_ids: list[str] = []
        for run in self.runs.pending(task_id):
            run_id = str(run.get("run_id") or "")
            if not run_id:
                continue
            self.runs.abort(run_id, f"runtime_reconciled:{reason}")
            aborted_run_ids.append(run_id)

        result = {
            "reason": reason,
            "sessions_stopped": reconciled_session_ids,
            "runs_aborted": aborted_run_ids,
        }
        if reconciled_session_ids or aborted_run_ids:
            self.event_log.write(
                "task.runtime.reconciled",
                "已收尾没有活动工作线程的任务会话和运行记录",
                task_id=task_id or "",
                **result,
            )
        return result

    def close(self) -> None:
        with self._task_control_lock:
            control = self._task_control
        if control is not None and not control.terminal:
            control.request_stop("应用关闭")
        with self._task_startup_lock:
            thread = self._task_startup_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self.reconcile_orphaned_task_runtime(reason="application_closed")
        for result in self.window_manager.restore_all():
            self._log_window_operation(
                "game_window.resize.closed_restore" if result.ok else "game_window.resize.closed_restore_failed",
                result,
            )

    def test_device(self, backend_id: str, device_id: str) -> PreflightResult:
        backend = self.registry.get(backend_id)
        errors: list[str] = []
        if backend.descriptor.backend_status is not BackendStatus.AVAILABLE:
            errors.append(f"{backend.descriptor.display_name} 接口待接入")
            return PreflightResult(False, errors)
        try:
            device = backend.connect(device_id)
            self._sync_connected_device(backend_id, device_id, device)
            geometry = backend.get_viewport_geometry()
            capture = backend.capture_game_viewport()
            settings_mode = normalize_display_mode(self.settings().display_mode)
            actual_mode = viewport_mode_mismatch(settings_mode, geometry.width, geometry.height)
            warnings = [actual_mode] if actual_mode else []
            if capture.width <= 0 or capture.height <= 0 or len(capture.data) < capture.stride * capture.height:
                errors.append("截图像素数据不完整")
            if not backend.health_check():
                errors.append("设备健康检查失败")
            details = {
                "viewport": f"{geometry.width}x{geometry.height}",
                "offset": [geometry.offset_x, geometry.offset_y],
                "dpi_scale": geometry.dpi_scale,
                "capture_format": capture.pixel_format,
                "expected_display_mode": settings_mode,
                "actual_display_mode": "portrait" if geometry.height > geometry.width else "landscape",
            }
            self.event_log.write("device.health", "设备连接测试完成", ok=not errors, backend_id=backend_id, device_id=device.device_id)
            return PreflightResult(not errors, errors, device=device, details=details, warnings=warnings)
        except (DeviceBackendError, OSError, RuntimeError, ValueError) as exc:
            errors.append(str(exc))
            self.event_log.write("device.health_failed", "设备连接测试失败", backend_id=backend_id, device_id=device_id, error=str(exc))
            return PreflightResult(False, errors)

    def resolve_target(self, task: MultiRoundTask) -> tuple[ExecutionTarget, list[str]]:
        errors: list[str] = []
        target = replace(task.execution_target)
        if target.selection_mode is SelectionMode.FOLLOW_STARTUP or (not target.backend_id and not target.device_id):
            settings = self.settings()
            target.backend_id = settings.startup_backend_id
            target.device_id = settings.startup_device_id
            target.display_mode = normalize_display_mode(settings.display_mode)
        else:
            target.display_mode = normalize_display_mode(target.display_mode or self.settings().display_mode)
        if not target.backend_id:
            errors.append("未选择育成平台")
            return target, errors
        try:
            backend = self.registry.get(target.backend_id)
        except DeviceBackendError as exc:
            errors.append(str(exc))
            return target, errors
        descriptor = backend.descriptor
        target.backend_display_name_snapshot = descriptor.display_name
        target.device_profile_version = 1
        if descriptor.backend_status is not BackendStatus.AVAILABLE:
            errors.append(f"{descriptor.display_name} 接口待接入，当前不能启动任务")
        if not target.device_id:
            errors.append("未选择设备")
            profile = self.device_profiles.get(target.device_id) if target.device_id else None
            target.device_profile_id = target.device_id
            target.viewport_profile_id = profile.viewport_profile_id if profile else "default"
            return target, errors
        if descriptor.backend_status is BackendStatus.AVAILABLE:
            try:
                device = backend.connect(target.device_id)
                self._sync_connected_device(target.backend_id, target.device_id, device)
                target.device_id = device.device_id
                target.device_display_name_snapshot = device.display_name
            except (DeviceBackendError, OSError, RuntimeError, ValueError) as exc:
                errors.append(str(exc))
        profile = self.device_profiles.get(target.device_id)
        target.device_profile_id = target.device_id
        target.viewport_profile_id = profile.viewport_profile_id if profile else "default"
        return target, errors

    def validate_trainer_ability_preset(self, preset: TrainerAbilityAutoPreset) -> list[str]:
        from uma_assistant.domain.trainer_abilities import trainer_ability_definition

        errors: list[str] = []
        seen: set[str] = set()
        required_points = 0
        for rule in preset.selected_abilities:
            ability_id = str(rule.ability_id or "").strip()
            definition = trainer_ability_definition(ability_id)
            if definition is None:
                errors.append(f"未知训练员能力：{ability_id or '空'}")
                continue
            if ability_id in seen:
                errors.append(f"训练员能力重复：{definition.display_name}")
                continue
            seen.add(ability_id)
            required_points += definition.required_points
        if preset.enabled and not seen:
            errors.append("已启用训练员能力自动发动但未选择任何能力")
        if required_points != int(preset.required_total_points or 0):
            errors.append("训练员能力预设所需点数合计不一致")
        if int(preset.duration_minutes or 0) < 10 or int(preset.duration_minutes or 0) > 240:
            errors.append("训练员能力持续时间必须在 10～240 分钟之间")
        if preset.insufficient_points_policy not in {"pause", "disable_auto"}:
            errors.append("训练员能力点数不足策略无效")
        return errors

    def trainer_ability_preset_for_task(self, task: MultiRoundTask) -> TrainerAbilityAutoPreset | None:
        preset_id = str(task.trainer_ability_preset_id or "").strip()
        return self.trainer_ability_presets.get(preset_id) if preset_id else None

    def _validate_skill_preset_rules(self, rules, *, ending: bool) -> list[str]:
        errors: list[str] = []
        seen: set[str] = set()
        skill_models = {
            item.internal_id: item for item in self.catalog.list_models("skill")
        } if ending else {}
        for index, rule in enumerate(rules, start=1):
            skill_id = str(rule.skill_id or "").strip()
            if not skill_id:
                errors.append(f"第 {index} 条技能规则缺少技能 ID")
                continue
            if skill_id in seen:
                errors.append(f"技能规则重复：{skill_id}")
                continue
            seen.add(skill_id)
            if int(rule.priority or 0) not in range(1, 5):
                errors.append(f"技能规则优先级别必须在 1～4 之间：{skill_id}")
            if not ending:
                continue
            if int(rule.stage_level or 0) not in range(1, 5):
                errors.append(f"结局技能阶段必须在 1～4 之间：{skill_id}")
            if rule.kind not in {"purchase", "upgrade"}:
                errors.append(f"结局技能规则类型无效：{skill_id}")
            if rule.kind == "upgrade":
                source_id = str(rule.upgrade_from_id or "").strip()
                if not source_id:
                    errors.append(f"技能进阶规则缺少原技能 ID：{skill_id}")
                    continue
                target = skill_models.get(skill_id)
                source = skill_models.get(source_id)
                if target is None:
                    errors.append(f"进阶目标技能不存在：{skill_id}")
                    continue
                if source is None:
                    errors.append(f"进阶原技能不存在：{source_id}")
                    continue
                target_name = str(target.canonical_name or "").strip()
                source_name = str(source.canonical_name or "").strip()
                if not target_name.endswith("◎"):
                    errors.append(f"进阶目标必须是双圈◎技能：{skill_id}")
                    continue
                if not source_name.endswith(("○", "〇")):
                    errors.append(f"进阶原技能必须是单圈○技能：{source_id}")
                    continue
                if target_name[:-1].strip() != source_name[:-1].strip():
                    errors.append(f"进阶原技能与目标技能不匹配：{source_id} → {skill_id}")
                    continue
                target_group = str(target.metadata.get("group_id") or "").strip()
                source_group = str(source.metadata.get("group_id") or "").strip()
                if target_group and source_group and target_group != source_group:
                    errors.append(f"进阶原技能与目标技能不是同一组：{source_id} → {skill_id}")
        return errors

    def validate_alarm_skill_preset(self, preset: AlarmSkillPreset) -> list[str]:
        errors: list[str] = []
        if not str(preset.name or "").strip():
            errors.append("闹钟技能方案名称不能为空")
        errors.extend(self._validate_skill_preset_rules(preset.rules, ending=False))
        if preset.enabled and not preset.rules:
            errors.append("已启用闹钟技能方案但未添加任何技能")
        if preset.no_match_policy not in {"pause", "continue_retry"}:
            errors.append("闹钟技能无可学习项时的策略无效")
        levels = [int(level) for level in preset.preferred_hint_levels]
        if any(level not in range(1, 6) for level in levels):
            errors.append("提示等级优先级必须在 1～5 之间")
        return errors

    def validate_ending_skill_preset(self, preset: EndingSkillPreset) -> list[str]:
        errors: list[str] = []
        if not str(preset.name or "").strip():
            errors.append("结局技能方案名称不能为空")
        errors.extend(self._validate_skill_preset_rules(preset.rules, ending=True))
        if preset.enabled and not preset.rules:
            errors.append("已启用结局技能方案但未添加任何技能")
        return errors

    def paired_circle_skill_id(self, skill_id: str) -> str:
        """Return the ○/◎ counterpart from the same skill group when available."""

        key = str(skill_id or "").strip()
        if not key:
            return ""
        models = self.catalog.list_models("skill")
        by_id = {item.internal_id: item for item in models}
        item = by_id.get(key)
        if item is None:
            return ""
        name = str(item.canonical_name or "").strip()
        if name.endswith("◎"):
            wanted_suffix = ("○", "〇")
        elif name.endswith(("○", "〇")):
            wanted_suffix = ("◎",)
        else:
            return ""
        stem = name[:-1].strip()
        group_id = str(item.metadata.get("group_id") or "").strip()
        for candidate in models:
            candidate_name = str(candidate.canonical_name or "").strip()
            if not candidate_name.endswith(wanted_suffix):
                continue
            if candidate_name[:-1].strip() != stem:
                continue
            candidate_group = str(candidate.metadata.get("group_id") or "").strip()
            if group_id and candidate_group and candidate_group != group_id:
                continue
            return candidate.internal_id
        return ""

    def validate_inheritance_factor_preset(self, preset: InheritanceFactorPreset) -> list[str]:
        errors: list[str] = []
        if not str(preset.name or "").strip():
            errors.append("继承因子预设名称不能为空")
        seen_targets: set[str] = set()
        for index, target in enumerate(preset.targets, start=1):
            factor_id = str(target.factor_id or "").strip()
            if not factor_id:
                errors.append(f"第 {index} 条因子目标缺少因子 ID")
                continue
            if factor_id in seen_targets:
                errors.append(f"因子目标重复：{factor_id}")
                continue
            seen_targets.add(factor_id)
            if int(target.priority or 0) not in range(1, 5):
                errors.append(f"因子目标优先级必须在 1～4 之间：{factor_id}")
            if int(target.min_count or 0) < 1:
                errors.append(f"因子目标最低数量必须大于 0：{factor_id}")
            if int(target.min_level or 0) not in range(1, 6):
                errors.append(f"因子目标最低等级必须在 1～5 之间：{factor_id}")
        for requirement in preset.star_requirements:
            if requirement.factor_type not in {FactorType.BLUE, FactorType.PINK, FactorType.GREEN}:
                errors.append(f"星级要求不支持该因子类型：{requirement.factor_type.value}")
            if int(requirement.min_stars or 0) < 0:
                errors.append("星级要求不能为负数")
        if preset.completion_mode not in {"closest", "exact"}:
            errors.append("继承因子完成策略无效")
        specified_slots = (
            (
                "第一顺位指定因子",
                str(preset.specified_factor_type or "").strip(),
                str(preset.specified_factor_id or "").strip(),
            ),
            (
                "第二顺位指定因子",
                str(preset.specified_factor_type_secondary or "").strip(),
                str(preset.specified_factor_id_secondary or "").strip(),
            ),
        )
        for label, factor_type, factor_id in specified_slots:
            if factor_type not in {"", "blue", "pink"}:
                errors.append(f"{label}类型只能为蓝色或粉色")
            if factor_type and not factor_id:
                errors.append(f"已选择{label}类型但未选择具体因子")
            if factor_id and not factor_type:
                errors.append(f"已选择{label}但缺少因子类型")
            option = specified_factor_option(factor_id)
            if option is not None and factor_type and factor_type != option.factor_type.value:
                errors.append(f"{label}类型与具体因子不一致：{factor_id}")
        if str(preset.specified_factor_id_secondary or "").strip() and not str(
            preset.specified_factor_id or ""
        ).strip():
            errors.append("设置第二顺位指定因子时必须先选择第一顺位指定因子")
        primary_key = canonical_specified_factor_id(preset.specified_factor_id)
        secondary_key = canonical_specified_factor_id(preset.specified_factor_id_secondary)
        if primary_key and secondary_key and primary_key == secondary_key:
            errors.append("第一顺位和第二顺位指定因子不能选择相同因子")
        if (
            preset.enabled
            and not preset.targets
            and not preset.star_requirements
            and not preset.specified_factor_type
            and not preset.specified_factor_id
        ):
            errors.append("已启用继承因子预设但没有任何目标或条件")
        return errors

    def alarm_skill_preset_for_task(self, task: MultiRoundTask) -> AlarmSkillPreset | None:
        preset_id = str(task.alarm_skill_preset_id or "").strip()
        return self.alarm_skill_presets.get(preset_id) if preset_id else None

    def ending_skill_preset_for_task(self, task: MultiRoundTask) -> EndingSkillPreset | None:
        preset_id = str(task.ending_skill_preset_id or "").strip()
        return self.ending_skill_presets.get(preset_id) if preset_id else None

    def inheritance_factor_preset_for_task(self, task: MultiRoundTask) -> InheritanceFactorPreset | None:
        preset_id = str(task.inheritance_factor_preset_id or "").strip()
        return self.inheritance_factor_presets.get(preset_id) if preset_id else None

    def resolve_specified_factor_for_preset(
        self,
        preset: InheritanceFactorPreset | None,
        aptitude_grades: Mapping[str, object] | None = None,
    ) -> SpecifiedFactorDecision:
        if preset is None:
            return select_specified_factor("", "")
        return select_specified_factor(
            preset.specified_factor_id,
            preset.specified_factor_id_secondary,
            primary_factor_type=preset.specified_factor_type,
            secondary_factor_type=preset.specified_factor_type_secondary,
            aptitude_grades=aptitude_grades,
        )

    def resolve_specified_factor_for_task(
        self,
        task: MultiRoundTask,
        aptitude_grades: Mapping[str, object] | None = None,
    ) -> SpecifiedFactorDecision:
        return self.resolve_specified_factor_for_preset(
            self.inheritance_factor_preset_for_task(task),
            aptitude_grades,
        )

    def training_preparation_plan(self, task: MultiRoundTask) -> list[dict[str, Any]]:
        return [step.as_dict() for step in build_training_preparation_plan(task)]

    def preflight(self, task: MultiRoundTask) -> PreflightResult:
        errors: list[str] = []
        entry_mode = str(
            getattr(task, "entry_mode", TaskEntryMode.NEW_TRAINING.value)
            or TaskEntryMode.NEW_TRAINING.value
        ).strip()
        attach_ongoing = entry_mode == TaskEntryMode.ATTACH_ONGOING_TRAINING.value
        if attach_ongoing and task.max_rounds == 1:
            if self.current_account() is None:
                errors.append("接续游戏内育成前需要先在助手中确认当前运行账号")
        else:
            if not task.character_id:
                errors.append("未选择育成马娘")
            if not task.scenario_id:
                errors.append("未选择育成剧本")
            if not task.game_support_preset_ready:
                errors.append("请先确认支援卡编成已手动完成")
        if task.trainer_ability_preset_id:
            preset = self.trainer_ability_presets.get(task.trainer_ability_preset_id)
            if preset is None:
                errors.append("训练员能力自动发动预设不存在")
            else:
                ability_errors = self.validate_trainer_ability_preset(preset)
                errors.extend(ability_errors)
        for preset_id, repository, validator, label in (
            (task.alarm_skill_preset_id, self.alarm_skill_presets, self.validate_alarm_skill_preset, "闹钟技能方案"),
            (task.ending_skill_preset_id, self.ending_skill_presets, self.validate_ending_skill_preset, "结局技能方案"),
            (task.inheritance_factor_preset_id, self.inheritance_factor_presets, self.validate_inheritance_factor_preset, "继承因子预设"),
        ):
            if not preset_id:
                continue
            preset = repository.get(preset_id)
            if preset is None:
                errors.append(f"{label}不存在")
                continue
            errors.extend(validator(preset))
        if task.max_rounds < 1:
            errors.append("最大轮数必须大于 0")
        if (
            task.ending_skill_preset_group_enabled
            and int(task.ending_skill_preset_group) not in range(1, 11)
        ):
            errors.append("结局技能预设组栏位必须在 1～10 之间")
        target, target_errors = self.resolve_target(task)
        errors.extend(target_errors)
        device: DeviceDescriptor | None = None
        details: dict[str, Any] = {
            "account_status": "not_required",
            "entry_mode": entry_mode,
        }
        if not errors:
            backend = self.registry.get(target.backend_id)
            try:
                device = backend.connect(target.device_id)
                geometry = backend.get_viewport_geometry()
                details.update({
                    "viewport": f"{geometry.width}x{geometry.height}",
                    "dpi_scale": geometry.dpi_scale,
                    "display_mode": target.display_mode,
                })
                mismatch = viewport_mode_mismatch(target.display_mode, geometry.width, geometry.height)
                if mismatch:
                    errors.append(mismatch)
                if target.display_mode == "portrait" and self.ui_pack("portrait") is None:
                    errors.append("未找到已标定的竖屏 UI 素材包，竖屏任务暂不能启动")
            except (DeviceBackendError, OSError, RuntimeError, ValueError) as exc:
                errors.append(str(exc))
        details["preparation_plan"] = self.training_preparation_plan(task)
        result = PreflightResult(not errors, errors, target=target, device=device, details=details)
        self.event_log.write("task.preflight", "任务预检完成", ok=result.ok, errors=errors, task_id=task.task_id)
        return result

    def create_task(self, name: str = "育成任务", account_id: str | None = None, **values: Any) -> MultiRoundTask:
        identifier = values.pop("task_id", None) or f"task_{uuid.uuid4().hex[:16]}"
        task = MultiRoundTask(task_id=identifier, name=name.strip() or "未命名任务", account_id=account_id, **values)
        self.tasks.save(task)
        self.event_log.write("task.saved", "已保存多轮任务", task_id=task.task_id, account_id=account_id)
        return task

    def identify_account_by_trainer_id(
        self,
        trainer_id: str,
        observed_trainer_name: str = "",
        *,
        confirmed_display_name: str = "",
        create_if_missing: bool = True,
    ) -> AccountIdentityResult:
        """Resolve an account exclusively from a valid nine-digit trainer ID."""

        normalized_id = normalize_trainer_id(trainer_id)
        observed_name = str(observed_trainer_name or "").strip()
        if not normalized_id:
            message = "训练员 ID 为空或格式无效，无法确认账号"
            self.event_log.write(
                "account.identity_paused",
                message,
                trainer_id=str(trainer_id or ""),
                observed_trainer_name=observed_name,
            )
            return AccountIdentityResult(
                "paused",
                trainer_id="",
                trainer_name=observed_name,
                message=message,
            )

        existing = self.accounts.find_by_trainer_id(normalized_id)
        if existing is not None:
            stored_name = str(existing.get("trainer_name") or existing["display_name"] or "")
            display_name = str(existing["display_name"] or stored_name)
            self.set_current_account(existing["account_id"])
            nickname_differs = bool(
                observed_name and observed_name not in {stored_name, display_name}
            )
            if nickname_differs:
                self.event_log.write(
                    "account.task_identity_matched",
                    "训练员 ID 已唯一匹配，忽略昵称差异并沿用已登记账号",
                    account_id=existing["account_id"],
                    trainer_id=normalized_id,
                    stored_trainer_name=stored_name,
                    observed_trainer_name=observed_name,
                    nickname_retained=True,
                )
                message = "训练员 ID 匹配；昵称差异已忽略并保留已登记显示信息"
            else:
                self.event_log.write(
                    "account.identified",
                    "已仅通过训练员 ID 确认账号",
                    account_id=existing["account_id"],
                    trainer_id=normalized_id,
                    observed_trainer_name=observed_name,
                    nickname_retained=True,
                )
                message = "训练员 ID 匹配成功"
            return AccountIdentityResult(
                "matched",
                existing["account_id"],
                normalized_id,
                stored_name,
                display_name,
                False,
                message,
            )

        if not create_if_missing:
            message = "训练员 ID 尚未登记，当前操作不允许自动创建账号"
            self.event_log.write(
                "account.identity_paused",
                message,
                trainer_id=normalized_id,
                observed_trainer_name=observed_name,
            )
            return AccountIdentityResult(
                "paused",
                trainer_id=normalized_id,
                trainer_name=observed_name,
                message=message,
            )

        confirmed_name = str(confirmed_display_name or "").strip()
        base_display_name = confirmed_name or f"训练员 {normalized_id[-4:]}"
        display_name = self._unique_account_display_name(base_display_name, normalized_id)
        account_id = self.accounts.create(
            display_name=display_name,
            account_id=f"trainer_{normalized_id}",
            trainer_id=normalized_id,
            trainer_name=confirmed_name,
            platform_hint=self.settings().startup_backend_id,
        )
        self.set_current_account(account_id)
        stored_name = str(self.accounts.find_by_trainer_id(normalized_id).get("trainer_name") or "")
        self.event_log.write(
            "account.created",
            "已仅根据训练员 ID 创建账号",
            account_id=account_id,
            trainer_id=normalized_id,
            display_name=display_name,
            observed_trainer_name=observed_name,
            confirmed_display_name=confirmed_name,
        )
        return AccountIdentityResult(
            "created",
            account_id,
            normalized_id,
            stored_name,
            display_name,
            False,
            "已根据训练员 ID 创建并设为当前账号",
        )

    def _unique_account_display_name(self, base: str, trainer_id: str) -> str:
        existing_names = {str(item["display_name"]) for item in self.accounts.list()}
        if base not in existing_names:
            return base
        candidate = f"{base} ({trainer_id})"
        if candidate not in existing_names:
            return candidate
        index = 2
        while f"{candidate} {index}" in existing_names:
            index += 1
        return f"{candidate} {index}"

    def identify_account(
        self,
        trainer_id: str,
        trainer_name: str = "",
        *,
        confirm_mismatch: bool = False,
        confirmed_display_name: str = "",
    ) -> AccountIdentityResult:
        """Compatibility wrapper for the unified ID-only account strategy."""

        del confirm_mismatch
        return self.identify_account_by_trainer_id(
            trainer_id,
            trainer_name,
            confirmed_display_name=confirmed_display_name,
        )

    def identify_and_bind_task(
        self,
        task_id: str,
        trainer_id: str,
        trainer_name: str = "",
        *,
        confirm_mismatch: bool = False,
    ) -> tuple[AccountIdentityResult, MultiRoundTask | None]:
        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        result = self.identify_account(
            trainer_id,
            trainer_name,
            confirm_mismatch=confirm_mismatch,
        )
        if result.account_id and result.status in {"matched", "created"}:
            task.account_id = result.account_id
            self.tasks.save(task)
            self.event_log.write("task.account_bound", "任务已绑定识别到的账号", task_id=task_id, account_id=result.account_id)
        return result, task

    def identify_and_register_account(
        self,
        trainer_id: str,
        trainer_name: str = "",
        *,
        confirm_mismatch: bool = False,
        confirmed_display_name: str = "",
    ) -> AccountIdentityResult:
        result = self.identify_account_by_trainer_id(
            trainer_id,
            trainer_name,
            confirmed_display_name=confirmed_display_name,
        )
        del confirm_mismatch
        if result.account_id and result.status in {"matched", "created"}:
            self.event_log.write("account.registered", "当前账号已登记", account_id=result.account_id, trainer_id=result.trainer_id)
        return result

    def identify_task_runtime_account(
        self,
        trainer_id: str,
        trainer_name: str = "",
    ) -> AccountIdentityResult:
        """Resolve a task runtime account through the unified ID-only strategy."""

        return self.identify_account_by_trainer_id(trainer_id, trainer_name)

    def save_task(self, task: MultiRoundTask) -> None:
        if not task.task_id:
            task.task_id = f"task_{uuid.uuid4().hex[:16]}"
        self.tasks.save(task)
        self.event_log.write("task.saved", "已保存多轮任务", task_id=task.task_id)

    def rename_task(self, task_id: str, name: str) -> MultiRoundTask:
        normalized = " ".join(str(name or "").split())
        if not normalized:
            raise ValueError("任务名称不能为空")
        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        task.name = normalized
        task.task_version += 1
        self.tasks.save(task)
        self.event_log.write(
            "task.renamed",
            "已重命名多轮任务",
            task_id=task.task_id,
            name=task.name,
        )
        return task

    def delete_task(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        with self._task_control_lock:
            control = self._task_control
            if (
                control is not None
                and not control.terminal
                and self._task_control_task_id == task_id
            ):
                raise RuntimeError("任务正在运行或暂停，请先停止任务再删除")
        self.tasks.delete(task_id)
        settings = self.settings()
        if settings.active_task_id == task_id:
            settings.active_task_id = ""
            self.save_settings(settings)
        self.event_log.write(
            "task.deleted",
            "已删除多轮任务",
            task_id=task_id,
            name=task.name,
        )

    def start_task(self, task_id: str) -> PreflightResult:
        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        result = self.preflight(task)
        if not result.ok:
            return result
        settings = self.settings()
        settings.active_task_id = task.task_id
        self.save_settings(settings)
        with self._task_startup_lock:
            self._task_startup_state = {}
            self._task_startup_thread = None
        previous_task_id = ""
        with self._task_control_lock:
            previous = self._task_control
            if previous is not None and not previous.terminal:
                previous_task_id = self._task_control_task_id
                previous.request_stop("新任务启动")
                self._last_task_control = previous.finish("stopped", "新任务启动").as_dict()
            elif self._task_control_task_id:
                previous_task_id = self._task_control_task_id
            control = ExecutionControl(f"task:{task.task_id}")
            self._task_control = control
            self._task_control_task_id = task.task_id
            self._last_task_control = control.snapshot().as_dict()
        for stale_task_id in {previous_task_id, task.task_id} - {""}:
            self.reconcile_orphaned_task_runtime(task_id=stale_task_id, reason="task_replaced")
        self.event_log.write("task.control.started", "育成任务进入可暂停/停止状态", task_id=task.task_id)
        self.event_log.write(
            "task.preparation_plan",
            "已生成育成准备跳过计划",
            task_id=task.task_id,
            plan=self.training_preparation_plan(task),
        )
        self.event_log.write(
            "task.started",
            "任务已启动，不要求绑定账号",
            task_id=task.task_id,
            account_status="not_required",
        )
        return result

    def _task_skill_ids_by_name(self, task: MultiRoundTask) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for preset in (
            self.alarm_skill_preset_for_task(task),
            self.ending_skill_preset_for_task(task),
        ):
            if preset is None:
                continue
            for rule in preset.rules:
                skill_id = str(rule.skill_id or "").strip()
                display_name = str(rule.display_name_snapshot or "").strip()
                if skill_id and display_name:
                    mapping[display_name] = skill_id
        try:
            skill_models = self.catalog.list_models("skill")
        except Exception:
            skill_models = []
        for item in skill_models:
            for value in (item.canonical_name, *item.aliases, item.internal_id):
                key = str(value or "").strip()
                if key:
                    mapping.setdefault(key, str(item.internal_id))
        return mapping

    def _task_factor_ids_by_name(self, task: MultiRoundTask) -> dict[str, str]:
        from uma_assistant.data.factor_options import SPECIFIED_FACTOR_OPTIONS

        mapping: dict[str, str] = {}
        for option in SPECIFIED_FACTOR_OPTIONS:
            for value in (option.name, option.factor_id, *option.aliases):
                key = str(value or "").strip()
                if key:
                    mapping.setdefault(key, option.factor_id)
        preset = self.inheritance_factor_preset_for_task(task)
        if preset is not None:
            for target in preset.targets:
                factor_id = str(target.factor_id or "").strip()
                display_name = str(target.display_name_snapshot or "").strip()
                if factor_id and display_name:
                    mapping[display_name] = factor_id
        try:
            factor_models = self.catalog.list_models("factor")
        except Exception:
            factor_models = []
        for item in factor_models:
            for value in (item.canonical_name, *item.aliases, item.internal_id):
                key = str(value or "").strip()
                if key:
                    mapping.setdefault(key, str(item.internal_id))
        return mapping

    def _task_tp_recovery_item(self, task: MultiRoundTask) -> str:
        preset = task.stamina_recovery_preset
        if preset is not None and bool(preset.enabled):
            for item in preset.items:
                label = str(item.display_name_snapshot or item.item_id or "").strip()
                if label:
                    return label
        return "タフネス30"

    def build_task_runtime(self, task: MultiRoundTask, control: ExecutionControl | None = None) -> TaskRuntime:
        """Assemble the service-owned runtime for one multi-round task run."""

        from uma_assistant.recognition.windows_ocr import WindowsOcrEngine
        from uma_assistant.workflows.game_navigation import GamePageNavigator
        from uma_assistant.workflows.hot_spring_event import HotSpringEventHandler
        from uma_assistant.workflows.task_orchestrator import TaskDispatcherHandlers
        from uma_assistant.workflows.task_page_source import ObservedTaskPageSource
        from uma_assistant.workflows.task_startup import (
            TaskAttachContextStartup,
            TaskStartupWorkflow,
        )

        target, errors = self.resolve_target(task)
        if errors:
            raise DeviceBackendError("；".join(errors))
        display_mode = normalize_display_mode(target.display_mode or self.settings().display_mode)
        backend = self.registry.get(target.backend_id)
        device = backend.connect(target.device_id)
        self._sync_connected_device(target.backend_id, target.device_id, device)
        geometry = backend.get_viewport_geometry()
        mismatch = viewport_mode_mismatch(display_mode, geometry.width, geometry.height)
        if mismatch:
            raise RuntimeError(mismatch)

        ui_pack = self.require_calibrated_task_ui_pack(display_mode)
        navigation_pack = self.ui_pack(display_mode)
        settings = self.settings()
        ocr_engine = WindowsOcrEngine()
        from uma_assistant.recognition.skill_learning import LearningCollector
        from uma_assistant.recognition.skill_refiner_client import create_skill_name_refiner

        refinement_mode = os.environ.get(
            "UMA_SKILL_OCR_MODE",
            str(getattr(settings, "skill_ocr_refinement_mode", "shadow") or "shadow"),
        ).strip().casefold()
        if refinement_mode not in {"disabled", "shadow", "enabled"}:
            refinement_mode = "shadow"
        skill_refiner = None
        if refinement_mode != "disabled":
            try:
                skill_refiner = create_skill_name_refiner(self.paths)
            except Exception as exc:
                self.event_log.write(
                    "task.skill_refiner.initialization_failed",
                    "技能名称 OCR Worker 初始化失败，将保持严格匹配",
                    error=str(exc) or type(exc).__name__,
                )
        skill_learning_collector = None
        if bool(getattr(settings, "skill_ocr_learning_enabled", True)):
            try:
                skill_learning_collector = LearningCollector(
                    self.paths.skill_ocr_learning_dir
                )
            except Exception as exc:
                self.event_log.write(
                    "task.skill_learning.initialization_failed",
                    "技能 OCR 学习样本采集器初始化失败",
                    error=str(exc) or type(exc).__name__,
                )
        settle_seconds = min(max(0.1, settings.scan_wait_seconds * 0.25), 0.5)
        click_executor = GameClickExecutor(
            backend,
            self.paths.screenshots_dir,
            event_log=self.event_log,
            task_id=task.task_id,
            settle_seconds=settle_seconds,
            control=control,
        )
        skill_ids_by_name = self._task_skill_ids_by_name(task)
        factor_ids_by_name = self._task_factor_ids_by_name(task)
        page_source = ObservedTaskPageSource(
            backend,
            ui_pack,
            click_executor,
            screenshots_dir=self.paths.screenshots_dir,
            ocr_engine=ocr_engine,
            probe_interval_seconds=3.0,
            loading_timeout_seconds=settings.max_wait_seconds,
            unknown_page_timeout_seconds=settings.max_wait_seconds,
            skill_ids_by_name=skill_ids_by_name,
            factor_ids_by_name=factor_ids_by_name,
            name_refiner=skill_refiner,
            name_refiner_shadow=refinement_mode == "shadow",
            learning_collector=skill_learning_collector,
            control=control,
            event_log=self.event_log,
        )
        entry_mode = str(
            getattr(task, "entry_mode", TaskEntryMode.NEW_TRAINING.value)
            or TaskEntryMode.NEW_TRAINING.value
        ).strip()
        if entry_mode == TaskEntryMode.ATTACH_ONGOING_TRAINING.value:
            startup = TaskAttachContextStartup(
                self.current_account,
                control=control,
                event_log=self.event_log,
            )
        else:
            navigator = GamePageNavigator(
                backend,
                click_executor,
                ocr_engine,
                self.paths.screenshots_dir,
                ui_pack=navigation_pack,
                display_mode=display_mode,
                event_log=self.event_log,
                settle_seconds=min(max(0.3, settings.scan_wait_seconds * 0.75), 3.0),
                loading_timeout_seconds=settings.max_wait_seconds,
                max_unknown_probes=settings.scan_navigation_probes,
                max_action_attempts=settings.scan_navigation_retries,
                control=control,
            )
            startup = TaskStartupWorkflow(
                navigator,
                self.account_profile_reader(),
                self.identify_account_by_trainer_id,
                control=control,
                event_log=self.event_log,
            )
        trainer_preset = self.trainer_ability_preset_for_task(task)
        handlers = TaskDispatcherHandlers.from_task(
            task,
            ending_skill_preset=self.ending_skill_preset_for_task(task),
            alarm_skill_preset=self.alarm_skill_preset_for_task(task),
            inheritance_factor_preset=self.inheritance_factor_preset_for_task(task),
            # The handler only verifies ON/OFF and confirms game defaults. A task
            # without a trainer-ability preset still uses this default behavior;
            # only an explicitly present, disabled preset turns it off.
            trainer_ability_enabled=bool(trainer_preset is None or trainer_preset.enabled),
            tp_recovery_item=self._task_tp_recovery_item(task),
            hot_spring_event_handler=HotSpringEventHandler(
                control=control,
                event_log=self.event_log,
            ),
            control=control,
            event_log=self.event_log,
        )
        return TaskRuntime(
            task=task,
            backend=backend,
            ui_pack=ui_pack,
            click_executor=click_executor,
            ocr_engine=ocr_engine,
            page_source=page_source,
            startup=startup,
            handlers=handlers,
            skill_refiner=skill_refiner,
            skill_learning_collector=skill_learning_collector,
        )

    def run_task_startup(
        self,
        task_id: str,
        *,
        control: ExecutionControl | None = None,
        navigator=None,
        profile_reader=None,
    ):
        """Confirm the active game account once and return to the home screen."""

        from uma_assistant.recognition.windows_ocr import WindowsOcrEngine
        from uma_assistant.workflows.game_navigation import GamePageNavigator
        from uma_assistant.workflows.task_startup import (
            TaskAttachContextStartup,
            TaskStartupWorkflow,
        )

        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        if control is None:
            with self._task_control_lock:
                if self._task_control_task_id == task_id:
                    control = self._task_control
        if str(getattr(task, "entry_mode", TaskEntryMode.NEW_TRAINING.value)) == TaskEntryMode.ATTACH_ONGOING_TRAINING.value:
            return TaskAttachContextStartup(
                self.current_account,
                control=control,
                event_log=self.event_log,
            ).run()
        executor = None
        try:
            if navigator is None:
                settings = self.settings()
                backend, _device = self.connect_startup_backend()
                display_mode = normalize_display_mode(settings.display_mode)
                geometry = backend.get_viewport_geometry()
                mismatch = viewport_mode_mismatch(display_mode, geometry.width, geometry.height)
                if mismatch:
                    raise RuntimeError(mismatch)
                pack = self.ui_pack(display_mode)
                if display_mode == "portrait" and pack is None:
                    raise RuntimeError("竖屏模式缺少已标定的竖屏 UI 素材包，已取消任务账号确认")
                executor = GameClickExecutor(
                    backend,
                    self.paths.screenshots_dir,
                    event_log=self.event_log,
                    task_id=task_id,
                    settle_seconds=min(max(0.1, settings.scan_wait_seconds * 0.25), 0.5),
                    control=control,
                )
                navigator = GamePageNavigator(
                    backend,
                    executor,
                    WindowsOcrEngine(),
                    self.paths.screenshots_dir,
                    ui_pack=pack,
                    display_mode=display_mode,
                    event_log=self.event_log,
                    settle_seconds=min(max(0.3, settings.scan_wait_seconds * 0.75), 3.0),
                    loading_timeout_seconds=settings.max_wait_seconds,
                    max_unknown_probes=settings.scan_navigation_probes,
                    max_action_attempts=settings.scan_navigation_retries,
                    control=control,
                )
            if profile_reader is None:
                profile_reader = self.account_profile_reader()
            workflow = TaskStartupWorkflow(
                navigator,
                profile_reader,
                self.identify_account_by_trainer_id,
                control=control,
                event_log=self.event_log,
            )
            return workflow.run()
        finally:
            if executor is not None:
                executor.restore_window_position()

    def launch_task_startup(self, task_id: str) -> bool:
        """Run task startup account confirmation in a background thread."""

        with self._task_control_lock:
            control = self._task_control
            if (
                control is None
                or control.terminal
                or self._task_control_task_id != task_id
            ):
                raise RuntimeError("当前任务没有可用的运行控制状态")
        with self._task_startup_lock:
            thread = self._task_startup_thread
            current_state = dict(self._task_startup_state)
            if (
                current_state.get("task_id") == task_id
                and current_state.get("status") == "ready"
            ):
                return False
            if (
                thread is not None
                and thread.is_alive()
                and current_state.get("task_id") == task_id
            ):
                return False
            self._task_startup_state = {
                "task_id": task_id,
                "mode": "startup_only",
                "status": "running",
                "phase": "return_home",
                "updated_at": time.time(),
            }

            def worker() -> None:
                try:
                    result = self.run_task_startup(task_id, control=control)
                    if self._task_control_task_id != task_id:
                        return
                    if control.stop_requested or control.terminal:
                        self._update_task_startup_state(
                            task_id,
                            status="stopped",
                            reason="user_stopped",
                        )
                        return
                    if result.completed:
                        self._update_task_startup_state(
                            task_id,
                            status="ready",
                            phase="account_confirmed_home",
                            reason=result.reason,
                            account_id=result.account_id,
                            trainer_id=result.trainer_id,
                            trainer_name=result.trainer_name,
                            display_name=result.display_name,
                            steps=list(result.steps),
                        )
                        self.event_log.write(
                            "task.startup.completed",
                            "任务启动账号确认完成并已返回主页",
                            task_id=task_id,
                            account_id=result.account_id,
                            trainer_id=result.trainer_id,
                            trainer_name=result.trainer_name,
                            steps=list(result.steps),
                        )
                        return
                    reason = result.reason or "账号确认失败"
                    self._update_task_startup_state(
                        task_id,
                        status="paused",
                        phase="account_confirmation",
                        reason=reason,
                        account_id=result.account_id,
                        trainer_id=result.trainer_id,
                        trainer_name=result.trainer_name,
                        steps=list(result.steps),
                    )
                    control.request_pause(reason)
                    self.event_log.write(
                        "task.startup.paused",
                        "任务启动账号确认未通过，任务已暂停",
                        task_id=task_id,
                        reason=reason,
                        steps=list(result.steps),
                    )
                except RunStopped as exc:
                    if self._task_control_task_id != task_id:
                        return
                    self._update_task_startup_state(
                        task_id,
                        status="stopped",
                        phase="stopped",
                        reason=exc.reason,
                    )
                except Exception as exc:
                    if self._task_control_task_id != task_id:
                        return
                    reason = str(exc) or "任务启动账号确认失败"
                    error_type = type(exc).__name__
                    traceback_text = traceback.format_exc()
                    checkpoint = control.snapshot().checkpoint
                    if control.terminal:
                        snapshot = control.snapshot().as_dict()
                    else:
                        snapshot = control.finish("failed", reason).as_dict()
                    with self._task_control_lock:
                        if self._task_control is control:
                            self._task_control = None
                            self._task_control_task_id = ""
                        self._last_task_control = snapshot
                    self._update_task_startup_state(
                        task_id,
                        status="failed",
                        phase="runtime_error",
                        reason=reason,
                        error_type=error_type,
                    )
                    self.event_log.write(
                        "task.startup.failed",
                        "任务启动账号确认发生未预期异常",
                        task_id=task_id,
                        error=reason,
                        error_type=error_type,
                        checkpoint=checkpoint,
                        terminal=True,
                        traceback=traceback_text[-4000:],
                    )

            self._task_startup_thread = threading.Thread(
                target=worker,
                name=f"uma-task-startup-{task_id[-8:]}",
                daemon=True,
            )
            self._task_startup_thread.start()
        return True

    def run_task_loop(
        self,
        task_id: str,
        *,
        control: ExecutionControl | None = None,
        runtime: TaskRuntime | None = None,
        resume_session_id: str | None = None,
    ):
        """Run the single multi-round orchestrator to a terminal or paused state."""

        from uma_assistant.workflows.task_orchestrator import MultiRoundTaskOrchestrator

        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        if control is None:
            with self._task_control_lock:
                if self._task_control_task_id == task_id:
                    control = self._task_control
        runtime = runtime or self.build_task_runtime(task, control)

        def startup_runner():
            result = runtime.startup.run()
            if bool(getattr(result, "completed", False)):
                self._update_task_startup_state(
                    task_id,
                    status="running",
                    phase=(
                        "attaching_training"
                        if str(getattr(task, "entry_mode", TaskEntryMode.NEW_TRAINING.value))
                        == TaskEntryMode.ATTACH_ONGOING_TRAINING.value
                        else "main_loop"
                    ),
                    account_id=str(getattr(result, "account_id", "") or ""),
                    trainer_id=str(getattr(result, "trainer_id", "") or ""),
                    trainer_name=str(getattr(result, "trainer_name", "") or ""),
                    display_name=str(getattr(result, "display_name", "") or ""),
                    steps=list(getattr(result, "steps", []) or []),
                )
            return result

        def publish_phase(phase: str) -> None:
            with self._task_control_lock:
                current_task_id = self._task_control_task_id
            if current_task_id == task_id:
                self._update_task_startup_state(task_id, phase=phase)

        orchestrator = MultiRoundTaskOrchestrator(
            task,
            runtime.page_source,
            startup_runner if not resume_session_id else None,
            sessions=self.task_sessions,
            runs=self.runs,
            handlers=runtime.handlers,
            finalize_round=lambda run_id, outcome: self.finalize_training_round(
                task.task_id,
                run_id,
                outcome,
            ),
            resume_session_id=resume_session_id,
            phase_callback=publish_phase,
            control=control,
            event_log=self.event_log,
        )
        try:
            result = orchestrator.run()
        finally:
            runtime.click_executor.restore_window_position()
            close_runtime = getattr(runtime, "close", None)
            if callable(close_runtime):
                close_runtime()
            self._try_scheduled_artifact_cleanup()

        details = dict(getattr(result, "details", {}) or {})
        status = str(getattr(result, "status", "paused") or "paused")
        reason = str(getattr(result, "reason", "") or "")
        session_id = str(details.get("session_id") or resume_session_id or "")
        phase = str(details.get("phase") or "")
        if status == "completed":
            if control is not None and not control.terminal:
                snapshot = control.finish("completed", reason or "多轮任务已完成").as_dict()
                with self._task_control_lock:
                    if self._task_control is control:
                        self._task_control = None
                        self._task_control_task_id = ""
                    self._last_task_control = snapshot
            settings = self.settings()
            if settings.active_task_id == task_id:
                settings.active_task_id = ""
                self.save_settings(settings)
            self._update_task_startup_state(
                task_id,
                status="completed",
                phase=phase or "completed",
                reason=reason,
                session_id=session_id,
            )
        elif status == "paused":
            self._update_task_startup_state(
                task_id,
                status="paused",
                phase=phase or "main_loop",
                reason=reason,
                session_id=session_id,
            )
        return result

    def launch_task_run(
        self,
        task_id: str,
        *,
        resume_session_id: str | None = None,
    ) -> bool:
        """Start one background worker that owns startup and the orchestrator loop."""

        with self._task_control_lock:
            control = self._task_control
            if (
                control is None
                or control.terminal
                or self._task_control_task_id != task_id
            ):
                raise RuntimeError("当前任务没有可用的运行控制状态")
        with self._task_startup_lock:
            thread = self._task_startup_thread
            current_state = dict(self._task_startup_state)
            if thread is not None and thread.is_alive() and current_state.get("task_id") == task_id:
                return False
            self._task_startup_state = {
                "task_id": task_id,
                "mode": "orchestrator",
                "status": "running",
                "phase": "runtime_initialization",
                "resume_session_id": str(resume_session_id or ""),
                "updated_at": time.time(),
            }

            def worker() -> None:
                try:
                    self.run_task_loop(
                        task_id,
                        control=control,
                        resume_session_id=resume_session_id,
                    )
                except RunStopped as exc:
                    if self._task_control_task_id == task_id:
                        self._update_task_startup_state(
                            task_id,
                            status="stopped",
                            phase="stopped",
                            reason=exc.reason,
                        )
                except Exception as exc:
                    if self._task_control_task_id != task_id:
                        return
                    reason = str(exc) or "多轮任务后台运行失败"
                    error_type = type(exc).__name__
                    traceback_text = traceback.format_exc()
                    checkpoint = control.snapshot().checkpoint
                    failure = self._mark_task_runtime_failed(
                        task_id,
                        reason,
                        error_type=error_type,
                        traceback_text=traceback_text,
                        checkpoint=checkpoint,
                    )
                    if control.terminal:
                        snapshot = control.snapshot().as_dict()
                    else:
                        snapshot = control.finish("failed", reason).as_dict()
                    with self._task_control_lock:
                        if self._task_control is control:
                            self._task_control = None
                            self._task_control_task_id = ""
                        self._last_task_control = snapshot
                    self._update_task_startup_state(
                        task_id,
                        status="failed",
                        phase="runtime_error",
                        reason=reason,
                        session_id=str(failure.get("session_id") or ""),
                        run_id=str(failure.get("run_id") or ""),
                        error_type=error_type,
                    )
                    self.event_log.write(
                        "task.background.failed",
                        "多轮任务后台运行失败",
                        task_id=task_id,
                        error=reason,
                        error_type=error_type,
                        checkpoint=checkpoint,
                        session_id=str(failure.get("session_id") or ""),
                        run_id=str(failure.get("run_id") or ""),
                        terminal=True,
                        traceback=traceback_text[-4000:],
                    )

            self._task_startup_thread = threading.Thread(
                target=worker,
                name=f"uma-task-run-{task_id[-8:]}",
                daemon=True,
            )
            self._task_startup_thread.start()
        return True

    def active_task(self) -> MultiRoundTask | None:
        task_id = self.settings().active_task_id
        return self.tasks.get(task_id) if task_id else None

    def current_account(self) -> dict | None:
        settings = self.settings()
        accounts = self.accounts.list()
        if settings.current_account_id:
            account = next((item for item in accounts if item["account_id"] == settings.current_account_id), None)
            if account:
                return account
        if len(accounts) == 1:
            return accounts[0]
        return None

    def set_current_account(self, account_id: str) -> None:
        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        settings = self.settings()
        settings.current_account_id = account_id
        self.save_settings(settings)

    def account_profile_reader(self):
        from uma_assistant.recognition.llm import VisionLlmClient
        from uma_assistant.recognition.profile import ProfileOcrReader, VisionProfileInterpreter
        from uma_assistant.recognition.windows_ocr import WindowsOcrEngine

        settings = self.settings()
        interpreter = None
        if settings.llm_scan_enabled and settings.llm_use_account_identify:
            interpreter = VisionProfileInterpreter(
                self.create_llm_client(purpose="account_identify")
            )
        return ProfileOcrReader(WindowsOcrEngine(), interpreter)

    def open_profile_and_read(self):
        from uma_assistant.workflows.account_identification import AccountIdentificationWorkflow

        settings = self.settings()
        display_mode = normalize_display_mode(settings.display_mode)
        backend, _device = self.connect_startup_backend()
        geometry = backend.get_viewport_geometry()
        mismatch = viewport_mode_mismatch(display_mode, geometry.width, geometry.height)
        if mismatch:
            raise ValueError(mismatch)
        pack = self.ui_pack(display_mode)
        if display_mode == "portrait" and pack is None:
            raise ValueError("竖屏模式缺少已标定的竖屏 UI 素材包，已取消资料页自动点击")
        fallback = (0.79, 0.145)
        if pack is not None and ("home.profile_button" in pack.points or display_mode != "portrait"):
            profile_point = NormalizedPoint(*pack.point("home.profile_button", fallback))
        elif display_mode == "portrait":
            raise ValueError("竖屏 UI 素材包缺少点位：home.profile_button")
        else:
            profile_point = NormalizedPoint(*fallback)
        executor = GameClickExecutor(
            backend,
            self.paths.screenshots_dir,
            event_log=self.event_log,
            task_id="",
            settle_seconds=0.25,
        )
        workflow = AccountIdentificationWorkflow(
            self.account_profile_reader(),
            click_executor=executor,
            profile_button=profile_point,
        )
        try:
            return workflow.read_current_or_open_profile(backend, self.paths.screenshots_dir)
        finally:
            executor.restore_window_position()

    def save_llm_api_key(self, api_key: str) -> None:
        self.secret_store.set("llm_api_key", api_key.strip())
        self.event_log.write("llm.key_saved", "已保存或清除模型 API Key", saved=bool(api_key.strip()))

    def llm_api_key(self) -> str:
        try:
            return self.secret_store.get("llm_api_key")
        except Exception:
            return ""

    def create_llm_client(self, *, purpose: str = "scan"):
        from uma_assistant.recognition.llm import VisionLlmClient

        settings = self.settings()
        return VisionLlmClient(
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            api_key_env=settings.llm_api_key_env,
            timeout_seconds=settings.llm_timeout_seconds,
            api_key=self.llm_api_key(),
            usage_callback=lambda item: self.llm_usage.record(**item),
            trace_callback=lambda item: self.event_log.write("llm.trace", "视觉模型调用记录", **item),
            purpose=purpose,
            provider=settings.llm_provider,
        )

    def test_llm_connection(self) -> list[str]:
        return self.create_llm_client(purpose="connection_test").test_connection()

    def add_stamina_item(self, item: StaminaItemStock) -> None:
        self.stamina_inventory.upsert(item)

    def _account_exists(self, account_id: str) -> bool:
        return any(item["account_id"] == account_id for item in self.accounts.list())

    def preview_account_library(self, account_id: str, path: str | Path) -> dict[str, Any]:
        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        package = load_account_library_package(path, account_id)
        return {
            "package_version": package.package_version,
            "incoming": package.counts(),
            "existing": {
                "characters": len(self.account_library.list_characters(account_id)),
                "support_cards": len(self.account_library.list_support_cards(account_id)),
                "hall_of_fame": len(self.account_library.list_hall_of_fame(account_id)),
                "race_definitions": len(self.races.list_definitions()),
                "race_schedules": len(self.races.list_schedules()),
            },
        }

    def import_account_library(self, account_id: str, path: str | Path, *, confirm: bool = False) -> dict[str, Any]:
        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        package = load_account_library_package(path, account_id)
        if not confirm:
            raise ValueError("账号资料包必须先预览并确认导入")
        for item in package.characters:
            self.account_library.upsert_character(item)
        for item in package.support_cards:
            display_name, rarity, card_type = self.canonicalize_support_card_fields(
                item.display_name,
                item.rarity,
                item.card_type,
            )
            item.display_name = display_name
            item.rarity = rarity
            item.card_type = card_type
            self.account_library.upsert_support_card(item)
        for item in package.hall_of_fame:
            self.account_library.upsert_hall_of_fame(item)
        for race in package.race_definitions:
            self.races.upsert_definition(race)
        for schedule in package.race_schedules:
            self.races.save_schedule(schedule)
        report = {"account_id": account_id, "package_version": package.package_version, **package.counts()}
        self.event_log.write("account_library.imported", "账号资料包已导入", **report)
        return report

    def scan_account_library(self, scan_type: str, account_id: str) -> ScanResult:
        supported_types = {"characters", "support_cards", "race_schedule"}
        if scan_type not in supported_types:
            raise ValueError(f"不支持的账号资料扫描类型：{scan_type}")
        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        settings = self.settings()
        errors: list[str] = []
        if not settings.startup_backend_id:
            errors.append("未配置启动平台")
        else:
            descriptor = self.registry.get(settings.startup_backend_id).descriptor
            if descriptor.backend_status is not BackendStatus.AVAILABLE:
                errors.append(f"{descriptor.display_name} 接口待接入")
        if not settings.startup_device_id:
            errors.append("未选择启动设备")
        scanner = self.library_scanners.get(scan_type)
        if scanner is None:
            if settings.llm_scan_enabled and settings.llm_use_library_scan:
                errors.append("该页面扫描导航适配器尚未标定；视觉大模型只负责低置信度页面解析，不能替代翻页、滚动和确认流程")
            else:
                errors.append("该页面扫描适配器与识别模板尚未标定，且未启用视觉大模型辅助扫描")
        if errors:
            result = ScanResult(scan_type, "paused", "扫描已暂停，未执行任何游戏点击", errors)
        else:
            value = scanner(account_id=account_id, backend_id=settings.startup_backend_id, device_id=settings.startup_device_id)
            result = value if isinstance(value, ScanResult) else ScanResult(scan_type, "completed", "扫描完成")
        self.event_log.write(
            "account_library.scan",
            result.message,
            account_id=account_id,
            scan_type=scan_type,
            status=result.status,
            errors=result.errors,
        )
        return result

    def latest_configuration_scan(self, account_id: str) -> CurrentConfigurationScan | None:
        if not account_id or not self._account_exists(account_id):
            return None
        return self.configuration_scans.get(account_id)

    def resolve_task_character_catalog(self, account_id: str, character_id: str) -> dict[str, Any] | None:
        """Resolve a task's library item id to the bundled character/skin card."""

        key = str(character_id or "").strip()
        if not key:
            return None
        item = self.match_character_card_catalog("", "", key)
        if item is not None:
            return item
        if not account_id or not self._account_exists(account_id):
            return None
        for card in self.account_library.list_characters(account_id):
            if card.item_id != key:
                continue
            metadata = card.metadata if isinstance(card.metadata, dict) else {}
            catalog_id = str(metadata.get("catalog_card_id") or card.item_id)
            return self.match_character_card_catalog(
                card.display_name,
                card.variant,
                catalog_id,
            )
        return None

    def configuration_learnable_scope(
        self,
        account_id: str,
        *,
        scenario_id: str = "",
        character_id: str = "",
        support_preset_id: str = "",
        white_factor_snapshot_id: str = "",
    ) -> dict[str, Any] | None:
        scan = self.latest_configuration_scan(account_id)
        selected_character = str(character_id or "").strip()
        selected_scenario = str(scenario_id or "").strip()
        selected_support_preset = str(support_preset_id or "").strip()
        requested_snapshot_id = str(white_factor_snapshot_id or "").strip()
        selected_snapshot = self.get_configuration_scan_snapshot(requested_snapshot_id)
        if selected_snapshot is not None and selected_snapshot.account_id != account_id:
            selected_snapshot = None
        if (
            scan is None
            and selected_snapshot is None
            and not selected_character
            and not selected_scenario
            and not selected_support_preset
            and not requested_snapshot_id
        ):
            return None
        support_ids: list[str] = []
        support_card_count = 0
        support_source = ""
        resolved_support_preset_id = ""
        if selected_support_preset:
            support_records, support_meta = self._saved_support_formation_records(
                account_id,
                selected_support_preset,
            )
            support_card_count = len(support_records)
            resolved_support_preset_id = str(support_meta.get("preset_id") or "")
            support_source = "saved_support_formation"
            for item in support_records:
                support_id = str(item.get("catalog_card_id") or "").strip()
                if support_id and support_id not in support_ids:
                    support_ids.append(support_id)
        elif scan is not None:
            support_card_count = len(scan.support_cards)
            resolved_support_preset_id = str(
                (scan.metadata or {}).get("support_preset_id") or ""
            ).strip()
            support_source = str(
                (scan.metadata or {}).get("support_source") or "current_configuration"
            ).strip()
            for item in scan.support_cards:
                support_id = str(item.get("catalog_card_id") or "").strip()
                if support_id and support_id not in support_ids:
                    support_ids.append(support_id)
        white_factor_ids: list[str] = []
        white_factor_source = ""
        if selected_snapshot is not None:
            white_factor_ids = list(selected_snapshot.effective_white_factor_ids)
            white_factor_source = "saved_snapshot"
        elif scan is not None:
            for parent in scan.parents:
                factor_groups = [parent.get("factors") or []]
                for grandparent in parent.get("grandparents") or []:
                    if isinstance(grandparent, dict):
                        factor_groups.append(grandparent.get("factors") or [])
                for factors in factor_groups:
                    for factor in factors:
                        if not isinstance(factor, dict):
                            continue
                        factor_id = str(factor.get("factor_id") or "").strip()
                        if factor_id and factor_id not in white_factor_ids:
                            white_factor_ids.append(factor_id)
            white_factor_source = (
                "missing_snapshot" if requested_snapshot_id else "current_configuration"
            )
        elif requested_snapshot_id:
            white_factor_source = "missing_snapshot"
        character_item = self.resolve_task_character_catalog(account_id, selected_character)
        character_card_id = (
            str(character_item.get("card_id") or "").strip()
            if isinstance(character_item, dict)
            else selected_character
        )
        character_name = (
            str(character_item.get("canonical_name") or "").strip()
            if isinstance(character_item, dict)
            else ""
        ) or self.event_skill_references.character_name(character_card_id)
        return {
            "character_card_id": character_card_id,
            "character_name": character_name,
            "support_card_ids": support_ids,
            "support_card_count": support_card_count,
            "support_preset_id": resolved_support_preset_id,
            "support_source": support_source,
            "white_factor_ids": white_factor_ids,
            "white_factor_source": white_factor_source,
            "white_factor_snapshot_id": (
                selected_snapshot.snapshot_id if selected_snapshot is not None else ""
            ),
            "white_factor_snapshot_name": (
                selected_snapshot.name if selected_snapshot is not None else ""
            ),
            "white_factor_snapshot_requested_id": requested_snapshot_id,
            "scenario_id": selected_scenario
            or str(scan.scenario_id if scan is not None else "").strip()
            or str(selected_snapshot.scenario_id if selected_snapshot is not None else "").strip(),
            "scanned": scan is not None or selected_snapshot is not None,
        }

    def _white_common_factor_lookup(self) -> dict[str, Any]:
        cached = getattr(self, "_white_common_factor_lookup_cache", None)
        if cached is not None:
            return cached
        lookup: dict[str, Any] = {}
        for item in self.catalog.list_models("white_factor"):
            metadata = item.metadata if isinstance(item.metadata, dict) else {}
            if metadata.get("factor_type") != "common_skill":
                continue
            if not str(metadata.get("related_skill_internal_id") or "").strip():
                continue
            for value in (item.canonical_name, *item.aliases):
                for key in (normalize_catalog_name(value), compact_catalog_name(value)):
                    if key:
                        lookup.setdefault(key, item)
        self._white_common_factor_lookup_cache = lookup
        return lookup

    def _saved_support_formation_records(
        self,
        account_id: str,
        preset_id: str,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Read support cards from the assistant's saved formation, not the game page."""

        presets = self.formations.list_support(account_id)
        selected = next(
            (item for item in presets if item.preset_id == str(preset_id or "").strip()),
            None,
        )
        if selected is None and not preset_id and len(presets) == 1:
            selected = presets[0]
        if selected is None:
            return [], {
                "preset_id": "",
                "preset_name": "",
                "warning": "未找到已保存的支援卡编成方案，本次未加入支援卡携带技能",
            }

        owned_cards = {
            card.card_id: card for card in self.account_library.list_support_cards(account_id)
        }
        catalog_by_id = self._support_card_by_id_lookup()
        preset_metadata = selected.metadata if isinstance(selected.metadata, dict) else {}
        own_fallback = {
            str(item.get("card_id") or ""): item
            for item in preset_metadata.get("own_cards") or []
            if isinstance(item, dict) and str(item.get("card_id") or "").strip()
        }
        records: list[dict[str, Any]] = []

        def append_card(card_id: str, fallback: dict[str, Any] | None = None) -> None:
            fallback = dict(fallback or {})
            catalog_item = catalog_by_id.get(card_id)
            if catalog_item is None and card_id in owned_cards:
                catalog_item, _match_method = self.resolve_support_card_catalog(owned_cards[card_id])
            if catalog_item is not None:
                metadata = catalog_item.metadata
                records.append(
                    {
                        "catalog_card_id": catalog_item.internal_id,
                        "display_name": catalog_item.canonical_name,
                        "rarity": str(metadata.get("rarity") or "").upper(),
                        "card_type": str(metadata.get("command") or ""),
                        "position": len(records) + 1,
                        "metadata": {
                            "match_source": "saved_support_formation",
                            "formation_preset_id": selected.preset_id,
                        },
                    }
                )
                return
            display_name = str(fallback.get("display_name") or card_id).strip()
            if display_name:
                records.append(
                    {
                        "catalog_card_id": str(
                            fallback.get("catalog_card_id")
                            or (card_id if card_id.startswith("support_card_") else "")
                        ),
                        "display_name": display_name,
                        "rarity": str(fallback.get("rarity") or "").upper(),
                        "card_type": str(fallback.get("card_type") or ""),
                        "position": len(records) + 1,
                        "metadata": {
                            "match_source": "saved_support_formation_metadata",
                            "formation_preset_id": selected.preset_id,
                        },
                    }
                )

        for card_id in selected.own_card_ids[:5]:
            append_card(str(card_id), own_fallback.get(str(card_id)))
        if selected.friend_card_id:
            friend_meta = (
                dict(preset_metadata.get("friend_card") or {})
                if isinstance(preset_metadata.get("friend_card"), dict)
                else {}
            )
            append_card(str(selected.friend_card_id), friend_meta)
        return records, {
            "preset_id": selected.preset_id,
            "preset_name": selected.name,
            "warning": "",
        }

    def _persist_current_configuration_parents(
        self,
        account_id: str,
        parents: list[dict[str, Any]],
    ) -> None:
        """Upsert scanned parents as selectable hall entries for this account."""

        existing = self.account_library.list_hall_of_fame(account_id)
        for entry in existing:
            if (entry.metadata or {}).get("source") == "current_configuration_scan":
                self.account_library.delete_hall_of_fame(account_id, entry.entry_id)
        for fallback_index, parent in enumerate(parents, start=1):
            slot = int(parent.get("parent_index") or fallback_index)
            entry_id = f"scan_parent_{slot}"
            metadata = dict(parent.get("metadata") or {})
            metadata.update(
                {
                    "source": "current_configuration_scan",
                    "scan_slot": slot,
                    "avatar_hint": str(parent.get("avatar_hint") or ""),
                }
            )
            display_name = str(
                parent.get("display_name")
                or parent.get("avatar_hint")
                or f"{slot}人目亲本"
            ).strip()
            entry = HallOfFameEntry(
                account_id=account_id,
                entry_id=entry_id,
                display_name=display_name,
                variant=str(parent.get("variant") or ""),
                scenario="当前配置扫描",
                factors=[dict(item) for item in parent.get("factors") or []],
                metadata=metadata,
            )
            self.account_library.upsert_hall_of_fame(entry)
            parent.setdefault("metadata", {})["hall_entry_id"] = entry_id

    def _enrich_current_configuration_records(
        self,
        *,
        support_records: list[dict[str, Any]],
        parent_records: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        support_catalog = self._support_card_by_id_lookup()
        enriched_supports: list[dict[str, Any]] = []
        seen_support_ids: set[str] = set()
        for raw in support_records:
            record = dict(raw)
            catalog_id = str(record.get("catalog_card_id") or "").strip()
            item = support_catalog.get(catalog_id)
            if item is None:
                item = self.match_support_card_catalog(
                    str(record.get("display_name") or record.get("name") or "")
                )
            if item is None or item.internal_id in seen_support_ids:
                continue
            seen_support_ids.add(item.internal_id)
            metadata = item.metadata
            record.update(
                {
                    "catalog_card_id": item.internal_id,
                    "display_name": item.canonical_name,
                    "rarity": str(metadata.get("rarity") or record.get("rarity") or "").upper(),
                    "card_type": support_command_label(
                        metadata.get("command") or record.get("card_type") or ""
                    ),
                    "learnable_skill_ids": list(
                        self.preset_catalog.support_learnable_skill_ids(item.internal_id)
                    ),
                }
            )
            enriched_supports.append(record)

        factor_lookup = self._white_common_factor_lookup()

        def enrich_factors(raw_factors: Any) -> list[dict[str, Any]]:
            normalized_factors: list[dict[str, Any]] = []
            for raw_factor in raw_factors or []:
                if not isinstance(raw_factor, dict):
                    continue
                factor = dict(raw_factor)
                name = str(factor.get("name") or "").strip()
                if not name:
                    continue
                item = factor_lookup.get(compact_catalog_name(name)) or factor_lookup.get(
                    normalize_catalog_name(name)
                )
                if item is not None:
                    metadata = item.metadata
                    factor.update(
                        {
                            "kind": "white",
                            "factor_id": item.internal_id,
                            "related_skill_internal_id": str(
                                metadata.get("related_skill_internal_id") or ""
                            ),
                        }
                    )
                normalized_factors.append(factor)
            return normalized_factors

        enriched_parents: list[dict[str, Any]] = []
        for parent_index, raw in enumerate(parent_records, start=1):
            record = dict(raw)
            record["parent_index"] = int(record.get("parent_index") or parent_index)
            record["factors"] = enrich_factors(record.get("factors"))
            grandparents: list[dict[str, Any]] = []
            for grandparent_index, raw_grandparent in enumerate(
                record.get("grandparents") or [], start=1
            ):
                if not isinstance(raw_grandparent, dict):
                    continue
                grandparent = dict(raw_grandparent)
                grandparent["slot"] = int(grandparent.get("slot") or grandparent_index)
                grandparent["factors"] = enrich_factors(grandparent.get("factors"))
                grandparents.append(grandparent)
                if len(grandparents) >= 2:
                    break
            record["grandparents"] = grandparents
            enriched_parents.append(record)
        return enriched_supports, enriched_parents

    def run_current_configuration_scan(
        self,
        *,
        scenario_id: str = "",
        expected_account_id: str | None = None,
        support_preset_id: str = "",
    ) -> CurrentConfigurationScan:
        """Navigate home → profile → home → training preparation and read both decks."""

        from uma_assistant.recognition.inventory_scanner import InventoryScanError, VisionInventoryScanner
        from uma_assistant.recognition.windows_ocr import WindowsOcrEngine
        from uma_assistant.workflows.game_navigation import (
            GamePageNavigator,
            NavigationError,
            has_persistent_side_menu,
        )

        control = self._acquire_scan_control("current_configuration")
        executor = None
        try:
            control.checkpoint("current_configuration:start")
            settings = self.settings()
            if not settings.llm_scan_enabled or not settings.llm_use_library_scan:
                raise InventoryScanError("当前配置扫描需要先在“助手设置 → AI 模型”启用“资料库与库存扫描”")
            if not settings.llm_base_url or not settings.llm_model:
                raise InventoryScanError("请先配置视觉模型地址和模型名称")
            backend, _device = self.connect_startup_backend()
            display_mode = normalize_display_mode(settings.display_mode)
            geometry = backend.get_viewport_geometry()
            mismatch = viewport_mode_mismatch(display_mode, geometry.width, geometry.height)
            if mismatch:
                raise InventoryScanError(mismatch)
            pack = self.ui_pack(display_mode)
            if display_mode == "portrait" and pack is None:
                raise InventoryScanError("竖屏模式缺少已标定的竖屏 UI 素材包，已取消当前配置扫描")
            executor = GameClickExecutor(
                backend,
                self.paths.screenshots_dir,
                event_log=self.event_log,
                task_id="",
                settle_seconds=min(max(0.1, settings.scan_wait_seconds * 0.25), 0.5),
                control=control,
            )
            ocr_engine = WindowsOcrEngine()
            navigator = GamePageNavigator(
                backend,
                executor,
                ocr_engine,
                self.paths.screenshots_dir,
                ui_pack=pack,
                display_mode=display_mode,
                event_log=self.event_log,
                settle_seconds=min(max(0.3, settings.scan_wait_seconds * 0.75), 3.0),
                max_unknown_probes=settings.scan_navigation_probes,
                max_action_attempts=settings.scan_navigation_retries,
                control=control,
            )
            self.event_log.write(
                "current_configuration.scan_started",
                "开始扫描当前编成：根据当前页面返回主页并确认账号",
                expected_account_id=expected_account_id or "",
                display_mode=display_mode,
            )
            try:
                home_page = navigator.goto_home()
                persistent_side_menu = has_persistent_side_menu(
                    display_mode,
                    geometry.width,
                    geometry.height,
                    page=home_page.page,
                )
                self.event_log.write(
                    "current_configuration.home_resolved",
                    "已确认主页与右侧菜单状态",
                    page=home_page.page,
                    persistent_side_menu=persistent_side_menu,
                )
                profile_page = navigator.goto_profile()
            except NavigationError as exc:
                raise InventoryScanError(f"无法进入个人资料页：{exc}") from exc
            control.checkpoint("current_configuration:profile_read")
            reader = self.account_profile_reader()
            read = reader.read(profile_page.image_path)
            for attempt in range(2):
                if read.page == "profile" and is_valid_trainer_id(read.trainer_id):
                    break
                time.sleep(0.7)
                try:
                    profile_page = navigator.goto_profile()
                except NavigationError as exc:
                    raise InventoryScanError(f"无法重新进入个人资料页：{exc}") from exc
                read = reader.read(profile_page.image_path)
            if read.page != "profile" or not is_valid_trainer_id(read.trainer_id):
                raise InventoryScanError("已打开个人资料页，但未能读取有效训练员 ID")
            identity = self.identify_account_by_trainer_id(read.trainer_id, read.trainer_name)
            if identity.status not in {"matched", "created"} or not identity.account_id:
                raise InventoryScanError(identity.message or "无法确认当前账号")
            account_id = identity.account_id
            if expected_account_id and account_id != expected_account_id:
                raise InventoryScanError("当前游戏登录账号与当前选择的账号不一致，已停止扫描")
            self.event_log.write(
                "current_configuration.account_confirmed",
                "已仅通过训练员 ID 确认当前账号",
                account_id=account_id,
                trainer_id=identity.trainer_id,
                observed_trainer_name=read.trainer_name,
                stored_trainer_name=identity.trainer_name,
                nickname_retained=identity.status == "matched",
            )
            try:
                navigator.goto_home()
                navigator.goto_inheritance_formation()
            except NavigationError as exc:
                raise InventoryScanError(f"无法进入育成准备与种马编成阶段：{exc}") from exc
            control.checkpoint("current_configuration:inheritance_formation")
            client = self.create_llm_client(purpose="current_configuration_scan")
            scanner = VisionInventoryScanner(
                client,
                max_screens=1,
                settle_seconds=max(0.3, float(settings.scan_wait_seconds)),
                model_name=settings.llm_model,
                ocr_engine=ocr_engine,
                ui_pack=pack,
                click_executor=executor,
                parse_attempts=settings.scan_parse_attempts,
                page_retries=settings.scan_page_retries,
                max_consecutive_failures=settings.scan_consecutive_failures,
                event_log=self.event_log,
                control=control,
                display_mode=display_mode,
                max_tokens=settings.scan_max_tokens,
                support_card_matcher=self.match_support_card_catalog,
                character_avatar_matcher=self.character_avatar_matcher(),
            )
            inheritance_result = scanner.scan_inheritance_formation(
                account_id,
                backend,
                self.paths.screenshots_dir,
                open_page=False,
            )
            raw_support_records, support_formation = self._saved_support_formation_records(
                account_id,
                support_preset_id,
            )
            support_records, parent_records = self._enrich_current_configuration_records(
                support_records=raw_support_records,
                parent_records=list(inheritance_result.records),
            )
            warnings = list(inheritance_result.warnings)
            if support_formation.get("warning"):
                warnings.append(support_formation["warning"])
            resolved_scenario_id = str(scenario_id or "").strip()
            scan = CurrentConfigurationScan(
                account_id=account_id,
                scenario_id=resolved_scenario_id,
                support_cards=support_records,
                parents=parent_records,
                metadata={
                    "source": "current_configuration",
                    "support_screens": 0,
                    "support_source": "saved_support_formation",
                    "support_preset_id": support_formation.get("preset_id", ""),
                    "support_preset_name": support_formation.get("preset_name", ""),
                    "inheritance_screens": inheritance_result.screens,
                    "warnings": warnings,
                    "support_stopped_reason": "",
                    "inheritance_stopped_reason": inheritance_result.stopped_reason,
                },
            )
            self.configuration_scans.save(scan)
            self.save_configuration_scan_snapshot(scan)
            self.event_log.write(
                "current_configuration.scan_completed",
                "当前编成扫描完成",
                account_id=account_id,
                scenario_id=resolved_scenario_id,
                support_cards=len(support_records),
                parents=len(parent_records),
                warnings=warnings[:10],
            )
            self._finish_scan_control(control, "completed", "当前配置扫描完成")
            return scan
        except RunStopped as exc:
            self._finish_scan_control(control, "stopped", str(exc))
            self.event_log.write("current_configuration.scan_stopped", "当前配置扫描已停止", reason=str(exc))
            raise
        except Exception as exc:
            self._finish_scan_control(control, "failed", str(exc))
            self.event_log.write("current_configuration.scan_failed", "当前配置扫描失败", error=str(exc))
            raise
        finally:
            if executor is not None:
                executor.restore_window_position()

    def run_inventory_scan(self, scan_type: str, account_id: str, *, max_screens: int = 30):
        from uma_assistant.recognition.inventory_scanner import InventoryScanError, VisionInventoryScanner
        from uma_assistant.recognition.windows_ocr import WindowsOcrEngine

        if scan_type == "support_cards":
            raise ValueError(SUPPORT_CARD_SCAN_DISABLED_MESSAGE)
        if scan_type != "characters":
            raise ValueError(f"不支持的库存扫描类型：{scan_type}")
        control = self._acquire_scan_control(scan_type)
        executor = None
        try:
            control.checkpoint("inventory_scan:start")
            if not self._account_exists(account_id):
                raise ValueError("账号不存在")
            settings = self.settings()
            if not settings.llm_scan_enabled or not settings.llm_use_library_scan:
                raise InventoryScanError("库存扫描需要先在“助手设置 → AI 模型”中启用“资料库与库存扫描”")
            if not settings.llm_base_url or not settings.llm_model:
                raise InventoryScanError("请先配置视觉模型地址和模型名称")
            backend, _device = self.connect_startup_backend()
            display_mode = normalize_display_mode(settings.display_mode)
            geometry = backend.get_viewport_geometry()
            mismatch = viewport_mode_mismatch(display_mode, geometry.width, geometry.height)
            if mismatch:
                raise InventoryScanError(mismatch)
            pack = self.ui_pack(display_mode)
            if display_mode == "portrait" and pack is None:
                raise InventoryScanError("竖屏模式缺少已标定的竖屏 UI 素材包，已取消扫描")
            client = self.create_llm_client(purpose=f"library_scan_{scan_type}")
            effective_max_screens = max_screens
            executor = GameClickExecutor(
                backend,
                self.paths.screenshots_dir,
                event_log=self.event_log,
                task_id="",
                settle_seconds=min(max(0.1, settings.scan_wait_seconds * 0.25), 0.5),
                control=control,
            )
            scanner = VisionInventoryScanner(
                client,
                max_screens=effective_max_screens,
                settle_seconds=settings.scan_wait_seconds,
                model_name=settings.llm_model,
                ocr_engine=WindowsOcrEngine(),
                ui_pack=pack,
                click_executor=executor,
                parse_attempts=settings.scan_parse_attempts,
                page_retries=settings.scan_page_retries,
                max_consecutive_failures=settings.scan_consecutive_failures,
                event_log=self.event_log,
                control=control,
                fingerprint_index=self.visual_fingerprint_index(),
                character_avatar_matcher=self.character_avatar_matcher() if scan_type == "characters" else None,
                display_mode=display_mode,
                max_tokens=settings.scan_max_tokens,
            )
            self.event_log.write(
                "inventory_scan.started",
                "库存只读扫描开始",
                scan_type=scan_type,
                account_id=account_id,
                display_mode=display_mode,
                max_tokens=settings.scan_max_tokens,
            )
            result = scanner.scan(scan_type, account_id, backend, self.paths.screenshots_dir)
            self.event_log.write(
                "inventory_scan.completed",
                "库存只读扫描完成",
                scan_type=scan_type,
                account_id=account_id,
                screens=result.screens,
                records=len(result.records),
                reused_existing=len(getattr(result, "reused_existing", [])),
                stopped_reason=result.stopped_reason,
                warnings=result.warnings[:10],
            )
            self._finish_scan_control(control, "completed", "扫描完成")
            return result
        except RunStopped as exc:
            self._finish_scan_control(control, "stopped", str(exc))
            self.event_log.write("inventory_scan.stopped", "库存扫描已被用户停止", scan_type=scan_type, reason=str(exc))
            raise
        except Exception as exc:
            self._finish_scan_control(control, "failed", str(exc))
            raise
        finally:
            if executor is not None:
                executor.restore_window_position()

    def run_automatic_library_scan(
        self,
        scan_type: str = "characters",
        *,
        max_screens: int = 600,
        expected_account_id: str | None = None,
    ):
        from uma_assistant.recognition.inventory_scanner import InventoryScanError, VisionInventoryScanner
        from uma_assistant.recognition.windows_ocr import WindowsOcrEngine
        from uma_assistant.workflows.game_navigation import GamePageNavigator, NavigationError

        if scan_type == "support_cards":
            raise ValueError(SUPPORT_CARD_SCAN_DISABLED_MESSAGE)
        if scan_type != "characters":
            raise ValueError(f"不支持的自动库存扫描类型：{scan_type}")
        scan_labels = {"characters": "育成马娘"}
        scan_label = scan_labels[scan_type]
        control = self._acquire_scan_control(scan_type)
        executor = None
        try:
            control.checkpoint(f"{scan_type}_scan:start")
            settings = self.settings()
            requires_llm = False
            if requires_llm and (not settings.llm_scan_enabled or not settings.llm_use_library_scan):
                raise InventoryScanError("库存扫描需要先在“助手设置 → AI 模型”中启用“资料库与库存扫描”")
            if requires_llm and (not settings.llm_base_url or not settings.llm_model):
                raise InventoryScanError("请先配置视觉模型地址和模型名称")
            backend, _device = self.connect_startup_backend()
            display_mode = normalize_display_mode(settings.display_mode)
            geometry = backend.get_viewport_geometry()
            mismatch = viewport_mode_mismatch(display_mode, geometry.width, geometry.height)
            if mismatch:
                raise InventoryScanError(mismatch)
            pack = self.ui_pack(display_mode)
            if display_mode == "portrait" and pack is None:
                raise InventoryScanError("竖屏模式缺少已标定的竖屏 UI 素材包，已取消扫描")
            character_matcher = self.character_avatar_matcher() if scan_type == "characters" else None
            if scan_type == "characters" and (character_matcher is None or character_matcher.available_count <= 0):
                raise InventoryScanError(
                    "本地育成马娘头像目录不可用，请先运行 scripts/fetch_character_cards.py 下载头像"
                )
            executor = GameClickExecutor(
                backend,
                self.paths.screenshots_dir,
                event_log=self.event_log,
                task_id="",
                settle_seconds=min(max(0.1, settings.scan_wait_seconds * 0.25), 0.5),
                control=control,
            )
            ocr_engine = WindowsOcrEngine()
            navigator = GamePageNavigator(
                backend,
                executor,
                ocr_engine,
                self.paths.screenshots_dir,
                ui_pack=pack,
                display_mode=display_mode,
                event_log=self.event_log,
                settle_seconds=min(max(0.3, settings.scan_wait_seconds * 0.75), 3.0),
                max_unknown_probes=settings.scan_navigation_probes,
                max_action_attempts=settings.scan_navigation_retries,
                control=control,
            )
            self.event_log.write(
                "inventory_scan.automatic_started",
                f"开始自动扫描{scan_label}：先确认账号，再导航到目标列表",
                scan_type=scan_type,
                display_mode=display_mode,
            )
            try:
                profile_page = navigator.goto_profile()
            except NavigationError as exc:
                raise InventoryScanError(f"无法自动进入游戏个人资料页：{exc}") from exc
            control.checkpoint(f"{scan_type}_scan:profile_read")
            reader = self.account_profile_reader()
            read = reader.read(profile_page.image_path)
            for attempt in range(2):
                if read.page == "profile" and is_valid_trainer_id(read.trainer_id):
                    break
                time.sleep(0.7)
                control.checkpoint(f"{scan_type}_scan:retry_profile_read")
                try:
                    profile_page = navigator.goto_profile()
                except NavigationError as exc:
                    raise InventoryScanError(f"无法自动进入游戏个人资料页：{exc}") from exc
                read = reader.read(profile_page.image_path)
            if read.page != "profile" or not is_valid_trainer_id(read.trainer_id):
                raise InventoryScanError("已打开个人资料页，但未能读取有效训练员 ID；已重试后停止")
            identity = self.identify_account_by_trainer_id(read.trainer_id, read.trainer_name)
            if identity.status not in {"matched", "created"} or not identity.account_id:
                raise InventoryScanError(identity.message or "无法确认当前账号")
            account_id = identity.account_id
            if expected_account_id and account_id != expected_account_id:
                raise InventoryScanError(
                    "当前游戏资料页确认的账号与所选账号不一致，已停止扫描"
                )
            self.event_log.write(
                "inventory_scan.account_confirmed",
                "已仅通过训练员 ID 确认当前账号",
                account_id=account_id,
                trainer_id=identity.trainer_id,
                observed_trainer_name=read.trainer_name,
                stored_trainer_name=identity.trainer_name,
                nickname_retained=identity.status == "matched",
                status=identity.status,
            )
            navigation_methods = {
                "characters": ("goto_character_list", "育成马娘一览"),
            }
            navigation_method, target_label = navigation_methods[scan_type]
            try:
                getattr(navigator, navigation_method)()
            except NavigationError as exc:
                raise InventoryScanError(f"无法自动进入{target_label}：{exc}") from exc
            self.event_log.write(
                "inventory_scan.navigation_completed",
                f"已进入{target_label}，开始扫描",
                scan_type=scan_type,
                account_id=account_id,
            )
            control.checkpoint(f"{scan_type}_scan:run")
            client = self.create_llm_client(purpose=f"library_scan_{scan_type}") if requires_llm else None
            scanner = VisionInventoryScanner(
                client,
                max_screens=max(1, int(max_screens)),
                settle_seconds=settings.scan_wait_seconds,
                model_name=settings.llm_model,
                ocr_engine=ocr_engine,
                ui_pack=pack,
                click_executor=executor,
                parse_attempts=settings.scan_parse_attempts,
                page_retries=settings.scan_page_retries,
                max_consecutive_failures=settings.scan_consecutive_failures,
                event_log=self.event_log,
                control=control,
                fingerprint_index=self.visual_fingerprint_index(),
                character_avatar_matcher=character_matcher,
                display_mode=display_mode,
                max_tokens=settings.scan_max_tokens,
            )
            result = scanner.scan(scan_type, account_id, backend, self.paths.screenshots_dir)
            self.event_log.write(
                "inventory_scan.completed",
                f"{scan_label}自动扫描结束",
                scan_type=scan_type,
                account_id=account_id,
                screens=result.screens,
                records=len(result.records),
                reused_existing=len(getattr(result, "reused_existing", [])),
                stopped_reason=result.stopped_reason,
                warnings=result.warnings[:10],
                display_mode=display_mode,
            )
            self._finish_scan_control(control, "completed", f"{scan_label}扫描完成")
            return result
        except RunStopped as exc:
            self._finish_scan_control(control, "stopped", str(exc))
            self.event_log.write(
                "inventory_scan.stopped",
                f"{scan_label}扫描已被用户停止",
                scan_type=scan_type,
                reason=str(exc),
            )
            raise
        except Exception as exc:
            self._finish_scan_control(control, "failed", str(exc))
            raise
        finally:
            if executor is not None:
                executor.restore_window_position()

    def run_completed_training_hall_scan(self, account_id: str):
        """Scan the just-finished Uma directly on the training completion screen."""
        from uma_assistant.recognition.inventory_scanner import InventoryScanError, VisionInventoryScanner
        from uma_assistant.recognition.windows_ocr import WindowsOcrEngine

        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        control = self._acquire_scan_control("hall_of_fame")
        executor = None
        try:
            control.checkpoint("completed_hall_scan:start")
            settings = self.settings()
            if not settings.llm_scan_enabled or not settings.llm_use_library_scan:
                raise InventoryScanError("殿堂因子自动扫描需要先在“助手设置 → AI 模型”启用资料库扫描")
            if not settings.llm_base_url or not settings.llm_model:
                raise InventoryScanError("请先配置视觉模型地址和模型名称")
            backend, _device = self.connect_startup_backend()
            display_mode = normalize_display_mode(settings.display_mode)
            geometry = backend.get_viewport_geometry()
            mismatch = viewport_mode_mismatch(display_mode, geometry.width, geometry.height)
            if mismatch:
                raise InventoryScanError(mismatch)
            pack = self.ui_pack(display_mode)
            if display_mode == "portrait" and pack is None:
                raise InventoryScanError("竖屏模式缺少已标定的竖屏 UI 素材包，已取消殿堂因子扫描")
            client = self.create_llm_client(purpose="library_scan_completed_uma")
            executor = GameClickExecutor(
                backend,
                self.paths.screenshots_dir,
                event_log=self.event_log,
                task_id="",
                settle_seconds=min(max(0.1, settings.scan_wait_seconds * 0.25), 0.5),
                control=control,
            )
            scanner = VisionInventoryScanner(
                client,
                max_screens=1,
                settle_seconds=max(0.3, float(settings.scan_wait_seconds)),
                model_name=settings.llm_model,
                ocr_engine=WindowsOcrEngine(),
                ui_pack=pack,
                click_executor=executor,
                parse_attempts=settings.scan_parse_attempts,
                page_retries=max(3, settings.scan_page_retries),
                max_consecutive_failures=settings.scan_consecutive_failures,
                event_log=self.event_log,
                control=control,
                fingerprint_index=self.visual_fingerprint_index(),
                display_mode=display_mode,
                max_tokens=settings.scan_max_tokens,
            )
            result = scanner.scan_completed_training_horse(account_id, backend, self.paths.screenshots_dir)
            self.event_log.write(
                "inventory_scan.completed",
                "元因子选择后的当前种马因子扫描完成",
                scan_type="hall_of_fame",
                account_id=account_id,
                screens=result.screens,
                records=len(result.records),
                stopped_reason=result.stopped_reason,
                warnings=result.warnings[:10],
                detail_source="training_meta_factor_detail",
            )
            self._finish_scan_control(control, "completed", "育成完成种马扫描完成")
            return result
        except RunStopped as exc:
            self._finish_scan_control(control, "stopped", str(exc))
            self.event_log.write("inventory_scan.stopped", "育成完成种马扫描已被用户停止", reason=str(exc))
            raise
        except Exception as exc:
            self._finish_scan_control(control, "failed", str(exc))
            raise
        finally:
            if executor is not None:
                executor.restore_window_position()

    def import_inventory_scan(self, result, *, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise ValueError("扫描结果必须先预览并确认导入")
        account_id = result.account_id
        if not self._account_exists(account_id):
            raise ValueError("账号不存在")
        count = 0
        if result.scan_type == "support_cards":
            for item in result.records:
                display_name, rarity, card_type = self.canonicalize_support_card_fields(
                    item["display_name"],
                    item.get("rarity", ""),
                    item.get("card_type", ""),
                )
                self.account_library.upsert_support_card(
                    OwnedSupportCard(
                        account_id=account_id,
                        card_id=item["card_id"],
                        display_name=display_name,
                        rarity=rarity,
                        card_type=card_type,
                        level=item.get("level", 0),
                        limit_break=item.get("limit_break", 0),
                        fingerprint=item.get("fingerprint", ""),
                        metadata=dict(item.get("metadata", {})),
                    )
                )
                count += 1
        elif result.scan_type == "characters":
            for item in result.records:
                self.account_library.upsert_character(
                    OwnedCharacterCard(
                        account_id=account_id,
                        item_id=item["item_id"],
                        display_name=item["display_name"],
                        rarity=item.get("rarity", ""),
                        variant=item.get("variant", ""),
                        limit_break=item.get("limit_break", 0),
                        fingerprint=item.get("fingerprint", ""),
                        metadata=dict(item.get("metadata", {})),
                    )
                )
                count += 1
        elif result.scan_type == "hall_of_fame":
            for item in result.records:
                self.account_library.upsert_hall_of_fame(
                    HallOfFameEntry(
                        account_id=account_id,
                        entry_id=item["entry_id"],
                        display_name=item["display_name"],
                        variant=item.get("variant", ""),
                        rank=item.get("rank", ""),
                        rating=item.get("rating", 0),
                        scenario=item.get("scenario", ""),
                        factors=list(item.get("factors") or []),
                        fingerprint=item.get("fingerprint", ""),
                        metadata=dict(item.get("metadata", {})),
                    )
                )
                count += 1
        else:
            raise ValueError(f"不支持的扫描类型：{result.scan_type}")
        report = {"scan_type": result.scan_type, "account_id": account_id, "imported": count, "screens": result.screens}
        if result.scan_type in {"support_cards", "characters", "hall_of_fame"}:
            self.rebuild_library_fingerprint_index(account_id)
        self.event_log.write("inventory_scan.imported", "扫描结果已导入账号库存", **report)
        return report

    def import_catalog_package(self, path: str | Path, *, confirm: bool = False):
        package: CatalogPackage = load_catalog_package(path)
        diff = self.catalog.import_package(package, confirm=confirm)
        self.event_log.write("catalog.imported", "目录数据包已导入", version=package.version, confirm=confirm)
        self._catalog_lookup_cache = None
        self._support_catalog_fuzzy_cache = None
        self._support_catalog_items_cache = None
        self._support_catalog_title_cache = None
        self._support_catalog_by_id_cache = None
        self._white_common_factor_lookup_cache = None
        self.preset_catalog.invalidate_cache()
        try:
            self.repair_support_card_labels()
        except Exception as exc:
            self.event_log.write("support_cards.label_repair_failed", "支援卡标签修正失败", error=str(exc))
        return diff

    def dashboard(self) -> dict[str, Any]:
        return {
            "accounts": len(self.accounts.list()),
            "tasks": len(self.tasks.list()),
            "pending_runs": self.runs.recoverable_count(),
            "catalog_version": self.catalog.active_version(),
            "catalog_counts": self.catalog.counts(),
            "data_dir": str(self.paths.root),
        }

    def cleanup_expired_artifacts(self, *, now: datetime | None = None) -> dict[str, int]:
        """Force all independent retention policies to run immediately."""

        current = normalize_cleanup_time(now)
        with self._artifact_cleanup_lock:
            return self._run_artifact_cleanup(
                current,
                screenshots_due=True,
                learning_due=True,
            )

    def maybe_cleanup_expired_artifacts(self, *, now: datetime | None = None) -> dict[str, int]:
        """Run only policies whose independent throttle interval has elapsed."""

        current = normalize_cleanup_time(now)
        with self._artifact_cleanup_lock:
            screenshots_due = self._cleanup_due(
                self._last_screenshot_cleanup_at,
                current,
                SCREENSHOT_CLEANUP_INTERVAL,
            )
            learning_due = self._cleanup_due(
                self._last_skill_learning_cleanup_at,
                current,
                SKILL_LEARNING_CLEANUP_INTERVAL,
            )
            if not screenshots_due and not learning_due:
                return self._empty_cleanup_result()
            return self._run_artifact_cleanup(
                current,
                screenshots_due=screenshots_due,
                learning_due=learning_due,
            )

    @staticmethod
    def _cleanup_due(
        last_run: datetime | None,
        current: datetime,
        interval: timedelta,
    ) -> bool:
        if last_run is None:
            return True
        elapsed = current - last_run
        return elapsed < timedelta(0) or elapsed >= interval

    @staticmethod
    def _empty_cleanup_result() -> dict[str, int]:
        return {
            "screenshots_removed": 0,
            "log_events_removed": 0,
            "skill_learning_images_removed": 0,
            "skill_learning_records_removed": 0,
        }

    def _run_artifact_cleanup(
        self,
        current: datetime,
        *,
        screenshots_due: bool,
        learning_due: bool,
    ) -> dict[str, int]:
        settings = self.settings()
        result = self._empty_cleanup_result()
        if screenshots_due:
            result["screenshots_removed"] = prune_expired_files(
                self.paths.screenshots_dir,
                retention_days=settings.screenshot_retention_days,
                now=current,
            )
            log_cutoff = current - timedelta(days=max(1, int(settings.log_retention_days)))
            result["log_events_removed"] = self.event_log.prune_before(log_cutoff)
            self._last_screenshot_cleanup_at = current
        if learning_due:
            learning_result = cleanup_skill_learning_samples(
                self.paths.skill_ocr_learning_dir,
                retention_days=settings.skill_learning_retention_days,
                max_total_bytes=SKILL_LEARNING_MAX_BYTES,
                now=current,
            )
            result["skill_learning_images_removed"] = learning_result["images_removed"]
            result["skill_learning_records_removed"] = learning_result["records_removed"]
            self._last_skill_learning_cleanup_at = current
        if any(result.values()):
            self.event_log.write(
                "maintenance.retention_cleanup",
                "过期运行产物清理完成",
                **result,
                screenshot_retention_days=max(1, int(settings.screenshot_retention_days)),
                log_retention_days=max(1, int(settings.log_retention_days)),
                skill_learning_retention_days=max(1, int(settings.skill_learning_retention_days)),
                skill_learning_max_bytes=SKILL_LEARNING_MAX_BYTES,
                screenshot_policy_seconds=int(SCREENSHOT_CLEANUP_INTERVAL.total_seconds()),
                skill_learning_policy_seconds=int(SKILL_LEARNING_CLEANUP_INTERVAL.total_seconds()),
            )
        return result

    def _try_scheduled_artifact_cleanup(self) -> None:
        try:
            self.maybe_cleanup_expired_artifacts()
        except Exception as exc:
            self.event_log.write(
                "maintenance.scheduled_retention_failed",
                "后台运行产物定时清理失败",
                error=str(exc) or type(exc).__name__,
            )

    def export_diagnostic_bundle(
        self,
        *,
        profile: str = "standard",
        include_screenshots: bool = True,
    ) -> Path:
        from uma_assistant.runtime.diagnostics import DiagnosticPackageBuilder

        builder = DiagnosticPackageBuilder(self.paths, self.event_log)
        target = builder.build(
            settings=self.settings(),
            dashboard=self.dashboard(),
            usage_summary=self.llm_usage.summary(),
            profile=profile,
            include_screenshots=include_screenshots,
        )
        self.event_log.write(
            "diagnostics.exported",
            "已导出脱敏诊断包",
            path=str(target),
            profile=profile,
            include_screenshots=include_screenshots,
            size_bytes=target.stat().st_size if target.is_file() else 0,
        )
        return target

    def replay_page_directory(self, directory: str | Path) -> tuple[dict[str, Any], Path]:
        from uma_assistant.replay.offline import replay_page_classification

        timestamp = time.strftime("%Y%m%d-%H%M%S")
        output = self.paths.exports_dir / f"replay-pages-{timestamp}.json"
        report = replay_page_classification(directory, ui_pack=self.ui_pack(), output_path=output)
        self.event_log.write(
            "replay.pages.completed",
            "离线页面回放完成",
            directory=str(Path(directory).resolve()),
            frames=len(report["frames"]),
            report=str(output),
        )
        return report, output

    def replay_task_page_directory(self, directory: str | Path) -> tuple[dict[str, Any], Path]:
        from uma_assistant.replay.offline import replay_task_page_classification

        timestamp = time.strftime("%Y%m%d-%H%M%S")
        output = self.paths.exports_dir / f"replay-task-pages-{timestamp}.json"
        report = replay_task_page_classification(
            directory,
            ui_pack=self.require_calibrated_task_ui_pack(),
            output_path=output,
        )
        self.event_log.write(
            "replay.task_pages.completed",
            "多轮任务离线页面回放完成",
            directory=str(Path(directory).resolve()),
            frames=report["summary"]["frames"],
            matched=report["summary"]["matched"],
            mismatched=report["summary"]["mismatched"],
            report=str(output),
        )
        return report, output

    def replay_support_detail_directory(self, directory: str | Path) -> tuple[dict[str, Any], Path]:
        from uma_assistant.replay.offline import replay_support_detail_recognition

        settings = self.settings()
        if not settings.llm_base_url or not settings.llm_model:
            raise ValueError("尚未配置视觉模型地址和模型名称")
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        output = self.paths.exports_dir / f"replay-support-details-{timestamp}.json"
        report = replay_support_detail_recognition(
            directory,
            self.create_llm_client(purpose="offline_support_detail_replay"),
            ui_pack=self.ui_pack(),
            display_mode=settings.display_mode,
            max_tokens=settings.scan_max_tokens,
            output_path=output,
            parse_attempts=settings.scan_parse_attempts,
        )
        self.event_log.write(
            "replay.support_details.completed",
            "离线支援卡详情回放完成",
            directory=str(Path(directory).resolve()),
            frames=report["frames"],
            parsed=report["parsed"],
            failed=report["failed"],
            report=str(output),
        )
        return report, output
