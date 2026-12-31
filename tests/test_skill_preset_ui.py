from __future__ import annotations

import os
import shutil
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService


@unittest.skipUnless(os.name == "nt", "desktop test targets Windows")
class SkillPresetUiTests(unittest.TestCase):
    def test_skill_and_factor_dialogs_keep_actions_visible_on_small_screens(self) -> None:
        from unittest.mock import patch

        from uma_assistant.domain.enums import FactorType
        from uma_assistant.domain.models import (
            InheritanceFactorTarget,
            InheritanceStarRequirement,
            SkillPresetRule,
        )
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import (
            AlarmSkillPresetDialog,
            EndingSkillPresetDialog,
            FactorTargetEditDialog,
            InheritanceFactorPresetDialog,
            PresetCatalogPickerDialog,
            SkillRuleEditDialog,
            StarRequirementEditDialog,
            _center_dialog,
        )

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        try:
            service = AppService(AppPaths(root))
            account_id = service.accounts.create("弹窗适配账号")
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            try:
                app.update()

                def fit(dialog, width: int, height: int, screen: tuple[int, int]) -> None:
                    with (
                        patch.object(dialog, "winfo_screenwidth", return_value=screen[0]),
                        patch.object(dialog, "winfo_screenheight", return_value=screen[1]),
                    ):
                        _center_dialog(dialog, app, width, height)
                    dialog.update()

                def assert_footer_visible(dialog, button) -> None:
                    dialog.update()
                    dialog_top = dialog.winfo_rooty()
                    button_bottom = button.winfo_rooty() - dialog_top + button.winfo_height()
                    self.assertLessEqual(button_bottom, dialog.winfo_height())
                    self.assertLessEqual(dialog.minsize()[1], dialog.winfo_height())

                alarm = AlarmSkillPresetDialog(app, service, account_id)
                try:
                    fit(alarm, 860, 630, (1024, 700))
                    self.assertLessEqual(alarm.winfo_height(), 604)
                    assert_footer_visible(alarm, alarm.save_button)
                    self.assertTrue(alarm.detail_scroll.scrollbar.winfo_ismapped())
                finally:
                    alarm._close()

                ending = EndingSkillPresetDialog(app, service, account_id)
                try:
                    fit(ending, 920, 630, (1024, 700))
                    self.assertLessEqual(ending.winfo_height(), 604)
                    assert_footer_visible(ending, ending.save_button)
                finally:
                    ending._close()

                factor = InheritanceFactorPresetDialog(app, service, account_id)
                try:
                    fit(factor, 980, 760, (1024, 700))
                    self.assertLessEqual(factor.winfo_width(), 992)
                    self.assertLessEqual(factor.winfo_height(), 604)
                    assert_footer_visible(factor, factor.save_button)
                    self.assertTrue(factor.detail_scroll.scrollbar.winfo_ismapped())
                    factor.detail_scroll.canvas.yview_moveto(1.0)
                    factor.update()
                    self.assertGreaterEqual(factor.detail_scroll.canvas.yview()[1], 0.99)
                finally:
                    factor._close()

                picker = PresetCatalogPickerDialog(
                    app,
                    service,
                    "alarm_skill",
                    "选择技能",
                )
                try:
                    fit(picker, 940, 700, (1024, 700))
                    self.assertLessEqual(picker.winfo_height(), 604)
                    assert_footer_visible(picker, picker._confirm_button)
                finally:
                    picker._cancel()

                edit_dialogs = (
                    (
                        SkillRuleEditDialog(
                            app,
                            SkillPresetRule("skill_1", "技能一", priority=1),
                            ending=True,
                        ),
                        520,
                        330,
                    ),
                    (
                        FactorTargetEditDialog(
                            app,
                            InheritanceFactorTarget("factor_1", "因子一"),
                        ),
                        480,
                        320,
                    ),
                    (
                        StarRequirementEditDialog(
                            app,
                            InheritanceStarRequirement(FactorType.PINK, 2),
                        ),
                        480,
                        260,
                    ),
                )
                for dialog, width, height in edit_dialogs:
                    try:
                        fit(dialog, width, height, (800, 480))
                        confirm = next(
                            child
                            for child in dialog.winfo_children()[-1].winfo_children()
                            if child.cget("text") == "确定"
                        )
                        assert_footer_visible(dialog, confirm)
                        self.assertLessEqual(dialog.winfo_height(), 384)
                    finally:
                        dialog._cancel()
            finally:
                app.destroy()
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_training_character_and_scenario_selectors_drive_scope_before_scan(self) -> None:
        from uma_assistant.ui import DesktopApp

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        account_id = service.accounts.create("筛选范围账号")
        service.set_current_account(account_id)
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            page = app.pages["formations"]
            page.notebook.select(page.tab_skill_presets)
            app.update()
            self.assertFalse(app.page_viewports["formations"].h_scroll.winfo_ismapped())

            character_options = {
                option.value: option for option in page.skill_character_dropdown.options
            }
            scenario_options = {
                option.value: option for option in page.skill_scenario_dropdown.options
            }
            self.assertIn("100101", character_options)
            self.assertEqual(character_options["100101"].title, "スペシャルウィーク")
            self.assertIn("onsen", scenario_options)

            page.skill_character_dropdown.set_value("100101", notify=True)
            page.skill_scenario_dropdown.set_value("onsen", notify=True)
            app.update()
            status = page.skill_scope_status_label.cget("text")
            self.assertIn("スペシャルウィーク", status)
            self.assertIn("温泉郷", status)
            self.assertNotIn("马娘「未选择」", status)
            self.assertNotIn("剧本「未选择」", status)

            scenario_id, scope = page._current_skill_scope(account_id)
            self.assertEqual(scenario_id, "onsen")
            self.assertIsNotNone(scope)
            assert scope is not None
            self.assertEqual(scope["character_card_id"], "100101")
            self.assertEqual(scope["scenario_id"], "onsen")
            self.assertFalse(scope["scanned"])
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_skill_picker_disables_existing_skill_cards(self) -> None:
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import PresetCatalogPickerDialog

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        candidates = service.preset_catalog.list_candidates("alarm_skill")
        disabled_candidate, enabled_candidate = candidates[:2]
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            dialog = PresetCatalogPickerDialog(
                app,
                service,
                "alarm_skill",
                "测试已添加技能",
                existing_skill_ids={disabled_candidate.internal_id},
            )
            try:
                dialog.search_var.set(disabled_candidate.internal_id)
                dialog._populate()
                app.update()
                disabled_cell = dialog._visible_cells[disabled_candidate.internal_id]
                self.assertTrue(disabled_cell._disabled)
                self.assertEqual(disabled_cell.frame.cget("bg"), "#E9E6E3")
                self.assertEqual(disabled_cell.frame.cget("cursor"), "arrow")
                self.assertEqual(
                    disabled_cell.frame.itemcget(disabled_cell.price_item, "text"),
                    "已添加",
                )
                self.assertEqual(
                    disabled_cell.frame.itemcget(disabled_cell.placeholder_item, "text"),
                    "已",
                )
                dialog._toggle_selection(disabled_candidate.internal_id)
                self.assertNotIn(disabled_candidate.internal_id, dialog._selected_ids)

                dialog.search_var.set(enabled_candidate.internal_id)
                dialog._populate()
                app.update()
                enabled_cell = dialog._visible_cells[enabled_candidate.internal_id]
                self.assertFalse(enabled_cell._disabled)
                self.assertEqual(enabled_cell.frame.cget("cursor"), "hand2")
                dialog._toggle_selection(enabled_candidate.internal_id)
                self.assertIn(enabled_candidate.internal_id, dialog._selected_ids)
            finally:
                dialog._cancel()
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_task_start_and_runtime_do_not_require_or_bind_account(self) -> None:
        from unittest.mock import patch

        from uma_assistant.domain.models import MultiRoundTask
        from uma_assistant.service import PreflightResult
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.app import TASK_ENTRY_MODES

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        task = MultiRoundTask(task_id="task_independent", name="独立任务")
        service.save_task(task)
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            with patch.object(service, "preflight", return_value=PreflightResult(True)):
                self.assertTrue(service.start_task(task.task_id).ok)
            app.show_page("runtime")
            app.update()
            runtime = app.pages["runtime"]
            self.assertNotIn("等待识别账号", runtime.current_title.cget("text"))
            self.assertNotIn("已绑定账号", runtime.current_title.cget("text"))
            self.assertNotIn("绑定", runtime.current_subtitle.cget("text"))
            self.assertIn("不影响任务启动", runtime.task_summary.cget("text"))

            runtime.trainer_id_var.set("123456789")
            runtime.trainer_name_var.set("测试训练员")
            with (
                patch("uma_assistant.ui.app.messagebox.showinfo"),
                patch(
                    "uma_assistant.ui.app.messagebox.askyesno",
                    side_effect=AssertionError("昵称不同不应弹出确认框"),
                ),
            ):
                runtime._bind_account()
                runtime.trainer_name_var.set("另一个昵称")
                runtime._bind_account()
            loaded = service.tasks.get(task.task_id)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertIsNone(loaded.account_id)
            current = service.current_account()
            self.assertIsNotNone(current)
            assert current is not None
            self.assertEqual(current["trainer_name"], "测试训练员")
            self.assertEqual(len(service.accounts.list()), 1)
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_task_start_button_launches_startup_flow_and_opens_runtime(self) -> None:
        from unittest.mock import patch

        from uma_assistant.domain.models import MultiRoundTask
        from uma_assistant.service import PreflightResult
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.app import TASK_ENTRY_MODES

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("tasks")
            app.update()
            page = app.pages["tasks"]
            task = MultiRoundTask(
                task_id="task_startup_ui",
                name="启动接入任务",
                character_id="100101",
                scenario_id="ura_finals",
                game_support_preset_ready=True,
                max_rounds=1,
            )
            page._load_task(task)
            page.vars["entry_mode"].set(TASK_ENTRY_MODES[1][0])
            with (
                patch.object(service, "start_task", return_value=PreflightResult(True)),
                patch.object(service, "launch_task_run", return_value=True) as launch_run,
                patch("uma_assistant.ui.app.messagebox.showinfo") as showinfo,
            ):
                page._start_task()
            launch_run.assert_called_once_with(task.task_id)
            showinfo.assert_not_called()
            self.assertEqual(
                service.tasks.get(task.task_id).entry_mode,
                "attach_ongoing_training",
            )
            self.assertEqual(app.current_page_id, "runtime")
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_loaded_support_formation_replaces_stale_zero_card_scope_status(self) -> None:
        from uma_assistant.domain.models import CurrentConfigurationScan, SupportFormationPreset
        from uma_assistant.ui import DesktopApp

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        account_id = service.accounts.create("支援卡显示账号")
        service.set_current_account(account_id)
        service.configuration_scans.save(
            CurrentConfigurationScan(
                account_id=account_id,
                support_cards=[],
                metadata={"support_source": "saved_support_formation"},
            )
        )
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            page = app.pages["formations"]
            page.notebook.select(page.tab_skill_presets)
            app.update()
            self.assertIn("卡 0/6", page.configuration_scan_status_label.cget("text"))
            self.assertIn("支援卡 0 张", page.skill_scope_status_label.cget("text"))

            support_models = service.catalog.list_models("support_card")
            carrying = next(
                item for item in support_models if item.internal_id == "support_card_30241"
            )
            others = [
                item.internal_id
                for item in support_models
                if item.internal_id != carrying.internal_id
            ][:5]
            preset = SupportFormationPreset(
                preset_id="support_after_scan",
                account_id=account_id,
                name="扫描后载入",
                own_card_ids=[carrying.internal_id, *others[:4]],
                friend_card_id=others[4],
            )
            service.formations.save_support(preset)
            page._refresh_data()
            page._load_selected_support_formation()
            app.update()

            self.assertIn("卡 6/6", page.configuration_scan_status_label.cget("text"))
            self.assertIn("支援卡 6 张", page.skill_scope_status_label.cget("text"))
            _, scope = page._current_skill_scope(account_id)
            self.assertIsNotNone(scope)
            assert scope is not None
            self.assertEqual(scope["support_card_count"], 6)
            self.assertEqual(scope["support_preset_id"], preset.preset_id)
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_alarm_and_ending_editors_use_four_priority_levels(self) -> None:
        from uma_assistant.data.preset_catalog import PresetCatalogCandidate
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import (
            AlarmSkillPresetDialog,
            EndingSkillPresetDialog,
        )

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        account_id = service.accounts.create("优先级别账号")
        service.set_current_account(account_id)
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            candidates = [
                PresetCatalogCandidate("skill_b", "技能 B", "skill"),
                PresetCatalogCandidate("skill_a", "技能 A", "skill"),
            ]

            alarm = AlarmSkillPresetDialog(app, service, account_id)
            try:
                alarm.name_var.set("四级闹钟方案")
                alarm.add_priority_var.set("第二级")
                alarm._add_candidates(candidates)
                self.assertEqual([rule.priority for rule in alarm._rules], [2, 2])
                self.assertEqual(
                    alarm.rules_tree.item("0", "values")[0],
                    "第二级",
                )
                index = next(
                    index for index, rule in enumerate(alarm._rules) if rule.skill_id == "skill_b"
                )
                alarm.rules_tree.selection_set(str(index))
                alarm._change_selected_priority(-1)
                self.assertEqual(
                    sorted((rule.skill_id, rule.priority) for rule in alarm._rules),
                    [("skill_a", 2), ("skill_b", 1)],
                )
                alarm._save()
            finally:
                alarm._close()

            ending = EndingSkillPresetDialog(app, service, account_id)
            try:
                ending.name_var.set("四级结局方案")
                ending.add_priority_var.set("第三级")
                ending._add_candidates(candidates)
                self.assertEqual([rule.priority for rule in ending._rules], [3, 3])
                self.assertEqual([rule.stage_level for rule in ending._rules], [3, 3])
                self.assertEqual(
                    tuple(ending.rules_tree.cget("columns")),
                    ("level", "kind", "name", "upgrade", "reserve"),
                )
                self.assertEqual(
                    ending.rules_tree.item("0", "values")[0],
                    "第三级",
                )
                ending._save()
            finally:
                ending._close()

            saved_alarm = service.alarm_skill_presets.list(account_id)[0]
            saved_ending = service.ending_skill_presets.list(account_id)[0]
            self.assertEqual(
                {rule.priority for rule in saved_alarm.rules},
                {1, 2},
            )
            self.assertEqual(
                {(rule.priority, rule.stage_level) for rule in saved_ending.rules},
                {(3, 3)},
            )
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_ending_editor_generates_and_matches_double_circle_upgrade_pair(self) -> None:
        from uma_assistant.data.preset_catalog import PresetCatalogCandidate
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import (
            EndingSkillPresetDialog,
            SkillRuleEditDialog,
        )

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        account_id = service.accounts.create("双圈配对账号")
        service.set_current_account(account_id)
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            dialog = EndingSkillPresetDialog(app, service, account_id)
            try:
                dialog.name_var.set("双圈方案")
                dialog.enabled_var.set(True)
                dialog.add_priority_var.set("第二级")
                dialog._add_candidates(
                    [
                        PresetCatalogCandidate(
                            "skill_200202",
                            "冬ウマ娘○",
                            "skill",
                        )
                    ]
                )
                dialog._generate_upgrade_rules()
                by_id = {rule.skill_id: rule for rule in dialog._rules}
                self.assertEqual(set(by_id), {"skill_200202", "skill_200201"})
                upgrade = by_id["skill_200201"]
                self.assertEqual(upgrade.kind, "upgrade")
                self.assertEqual(upgrade.upgrade_from_id, "skill_200202")
                self.assertEqual(upgrade.priority, 2)

                editor = SkillRuleEditDialog(dialog, upgrade, ending=True)
                try:
                    editor.kind_var.set("从已有技能进阶")
                    editor.upgrade_from_var.set("")
                    editor._match_upgrade_source()
                    self.assertEqual(editor.upgrade_from_var.get(), "skill_200202")
                    editor._confirm()
                finally:
                    if editor.result is None:
                        editor._cancel()
                self.assertEqual(editor.result.upgrade_from_id, "skill_200202")
                dialog._save()
            finally:
                dialog._close()

            saved = service.ending_skill_presets.list(account_id)[0]
            self.assertEqual(
                {
                    (rule.skill_id, rule.kind, rule.upgrade_from_id)
                    for rule in saved.rules
                },
                {
                    ("skill_200202", "purchase", ""),
                    ("skill_200201", "upgrade", "skill_200202"),
                },
            )
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_inheritance_editor_uses_two_dropdowns_for_blue_and_pink_factors(self) -> None:
        from uma_assistant.data.factor_options import SPECIFIED_FACTOR_OPTIONS
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import InheritanceFactorPresetDialog

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        account_id = service.accounts.create("指定因子账号")
        service.set_current_account(account_id)
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            dialog = InheritanceFactorPresetDialog(app, service, account_id)
            try:
                labels = tuple(dialog.specified_combo.cget("values"))
                self.assertEqual(labels[0], "不指定")
                expected_labels = tuple(
                    option.display_label for option in SPECIFIED_FACTOR_OPTIONS
                )
                self.assertEqual(labels[1:], expected_labels)
                self.assertEqual(
                    sum(label.startswith("蓝色因子 · ") for label in labels),
                    5,
                )
                self.assertEqual(
                    sum(label.startswith("粉色因子 · ") for label in labels),
                    10,
                )
                self.assertEqual(
                    tuple(dialog.specified_secondary_combo.cget("values")),
                    labels,
                )

                dialog.name_var.set("双顺位指定因子")
                dialog.specified_id_var.set("粉色因子 · 芝")
                dialog.specified_id_secondary_var.set("蓝色因子 · スタミナ")
                dialog._save()
            finally:
                dialog._close()

            saved = service.inheritance_factor_presets.list(account_id)[0]
            self.assertEqual(saved.specified_factor_type, "pink")
            self.assertEqual(saved.specified_factor_id, "pink_turf")
            self.assertEqual(saved.specified_factor_type_secondary, "blue")
            self.assertEqual(saved.specified_factor_id_secondary, "blue_stamina")

            reopened = InheritanceFactorPresetDialog(app, service, account_id)
            try:
                self.assertEqual(reopened.specified_id_var.get(), "粉色因子 · 芝")
                self.assertEqual(
                    reopened.specified_id_secondary_var.get(),
                    "蓝色因子 · スタミナ",
                )
            finally:
                reopened._close()
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_configuration_scan_snapshot_dialog_curates_and_applies_white_factors(self) -> None:
        from uma_assistant.domain.models import CurrentConfigurationScan
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import ConfigurationScanSnapshotDialog

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        account_id = service.accounts.create("白因子快照账号")
        service.set_current_account(account_id)
        factors = [
            item
            for item in service.catalog.list_models("white_factor")
            if item.metadata.get("factor_type") == "common_skill"
            and item.metadata.get("related_skill_internal_id")
        ][:3]
        scan = CurrentConfigurationScan(
            account_id=account_id,
            scenario_id="onsen",
            parents=[
                {
                    "display_name": "亲本甲",
                    "factors": [
                        {
                            "factor_id": factors[0].internal_id,
                            "name": factors[0].canonical_name,
                            "kind": "white",
                            "stars": 3,
                        },
                        {
                            "factor_id": factors[1].internal_id,
                            "name": factors[1].canonical_name,
                            "kind": "white",
                            "stars": 2,
                        },
                    ],
                }
            ],
        )
        snapshot = service.save_configuration_scan_snapshot(scan)
        task = service.create_task(
            "快照绑定任务",
            account_id=account_id,
            character_id="100101",
            scenario_id="onsen",
        )
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            page = app.pages["formations"]
            dialog = ConfigurationScanSnapshotDialog(
                page,
                service,
                account_id,
                selected_id=snapshot.snapshot_id,
            )
            try:
                self.assertEqual(dialog._loaded_id, snapshot.snapshot_id)
                self.assertEqual(
                    dialog._factor_ids,
                    [factors[0].internal_id, factors[1].internal_id],
                )
                dialog.name_var.set("修正后的白因子快照")
                dialog.factor_tree.selection_set("0")
                dialog._remove_selected_factor()
                dialog._factor_ids.append(factors[2].internal_id)
                dialog._refresh_factor_tree()
                dialog._apply_selected()
                self.assertEqual(dialog.result, snapshot.snapshot_id)
            finally:
                if dialog.result is None:
                    dialog._close()

            updated = service.get_configuration_scan_snapshot(snapshot.snapshot_id)
            assert updated is not None
            self.assertEqual(updated.name, "修正后的白因子快照")
            self.assertEqual(
                updated.effective_white_factor_ids,
                [factors[1].internal_id, factors[2].internal_id],
            )
            page._refresh_white_factor_snapshots(
                account_id,
                preferred_id=updated.snapshot_id,
            )
            page._update_skill_scope_status(account_id)
            self.assertEqual(page._selected_white_factor_snapshot_id, updated.snapshot_id)
            self.assertIn("修正后的白因子快照", page.skill_scope_status_label.cget("text"))
            from unittest.mock import patch

            with patch("uma_assistant.ui.app.messagebox.showinfo"):
                page._save_advanced_preset()
            stored_task = service.tasks.get(task.task_id)
            self.assertEqual(stored_task.white_factor_snapshot_id, updated.snapshot_id)
            page._selected_white_factor_snapshot_id = ""
            page._load_advanced_preset(task=stored_task)
            self.assertEqual(page._selected_white_factor_snapshot_id, updated.snapshot_id)
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)

    def test_new_tab_merges_formation_editors_and_picker_filters_learnable_scope(self) -> None:
        from uma_assistant.domain.models import CurrentConfigurationScan
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import PresetCatalogPickerDialog

        root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        root.mkdir(parents=True)
        service = AppService(AppPaths(root))
        account_id = service.accounts.create("预设界面账号")
        service.set_current_account(account_id)
        factor, grandparent_factor = [
            item
            for item in service.catalog.list_models("white_factor")
            if item.metadata.get("factor_type") == "common_skill"
            and item.metadata.get("related_skill_internal_id")
        ][:2]
        service.configuration_scans.save(
            CurrentConfigurationScan(
                account_id=account_id,
                scenario_id="onsen",
                support_cards=[
                    {
                        "catalog_card_id": "support_card_30241",
                        "display_name": "[導きの光] 伝説の体現者",
                    }
                ],
                parents=[
                    {
                        "parent_index": 1,
                        "display_name": "メジロラモーヌ",
                        "variant": "[Untouchable Eden]",
                        "metadata": {"hall_entry_id": "scan_parent_1"},
                        "factors": [
                            {
                                "name": factor.canonical_name,
                                "stars": 3,
                                "kind": "white",
                                "factor_id": factor.internal_id,
                                "related_skill_internal_id": factor.metadata[
                                    "related_skill_internal_id"
                                ],
                            }
                        ],
                        "grandparents": [
                            {
                                "slot": 1,
                                "display_name": "祖亲一",
                                "factors": [
                                    {
                                        "name": grandparent_factor.canonical_name,
                                        "stars": 2,
                                        "kind": "white",
                                        "factor_id": grandparent_factor.internal_id,
                                        "related_skill_internal_id": grandparent_factor.metadata[
                                            "related_skill_internal_id"
                                        ],
                                    }
                                ],
                            },
                            {
                                "slot": 2,
                                "display_name": "祖亲二",
                                "factors": [],
                            },
                        ],
                    }
                ],
            )
        )
        snapshot = service.save_configuration_scan_snapshot(
            service.latest_configuration_scan(account_id)
        )
        service.create_task(
            "马娘技能范围",
            account_id=account_id,
            character_id="100101",
            scenario_id="onsen",
        )
        app = DesktopApp(service)
        app.attributes("-alpha", 0.0)
        try:
            app.show_page("formations")
            app.update()
            page = app.pages["formations"]
            tab_texts = [page.notebook.tab(tab_id, "text") for tab_id in page.notebook.tabs()]
            self.assertIn("技能与继承因子预设", tab_texts)
            self.assertNotIn("支援卡编成", tab_texts)
            self.assertNotIn("种马编成", tab_texts)
            page.notebook.select(page.tab_skill_presets)
            app.update()
            self.assertEqual(page.scan_configuration_button.cget("text"), "扫描当前配置")
            self.assertEqual(len(page.support_deck._frames), 6)
            self.assertFalse(hasattr(page, "tab_inheritance"))
            self.assertFalse(hasattr(page, "inherit_parent_avatar_frames"))
            self.assertIn("白因子快照", page.white_factor_snapshot_button.cget("text"))
            self.assertEqual(page._selected_white_factor_snapshot_id, snapshot.snapshot_id)
            self.assertIn("剧本", page.skill_scope_status_label.cget("text"))
            self.assertIn("白因子 2 个", page.skill_scope_status_label.cget("text"))
            self.assertIn(snapshot.name, page.skill_scope_status_label.cget("text"))
            self.assertIn("スペシャルウィーク", page.skill_scope_status_label.cget("text"))

            scope = service.configuration_learnable_scope(
                account_id,
                scenario_id="onsen",
                character_id="100101",
                white_factor_snapshot_id=snapshot.snapshot_id,
            )
            dialog = PresetCatalogPickerDialog(
                app,
                service,
                "alarm_skill",
                "仅显示当前配置可学技能",
                scenario_id="onsen",
                learnable_scope=scope,
            )
            try:
                main_before = app.page_viewports["formations"].canvas.yview()
                self.assertEqual(
                    app._route_mousewheel(SimpleNamespace(widget=dialog._canvas)),
                    "break",
                )
                self.assertEqual(
                    dialog._on_mousewheel(SimpleNamespace(delta=-120)),
                    "break",
                )
                app.update()
                self.assertEqual(app.page_viewports["formations"].canvas.yview(), main_before)

                ids = {candidate.internal_id for candidate in dialog._all_candidates}
                self.assertIn("skill_203501", ids)
                self.assertIn("skill_200371", ids)
                self.assertIn("skill_200511", ids)
                self.assertIn("skill_200472", ids)
                self.assertIn(factor.metadata["related_skill_internal_id"], ids)
                self.assertIn(grandparent_factor.metadata["related_skill_internal_id"], ids)
                self.assertNotIn("skill_200501", ids)

                dialog.scenario_source_var.set(False)
                dialog._reload_candidates()
                ids_without_scenario = {
                    candidate.internal_id for candidate in dialog._all_candidates
                }
                self.assertNotIn("skill_200371", ids_without_scenario)
                self.assertIn("skill_203501", ids_without_scenario)
                self.assertIn("skill_200511", ids_without_scenario)

                dialog.character_event_source_var.set(False)
                dialog._reload_candidates()
                ids_without_character_event = {
                    candidate.internal_id for candidate in dialog._all_candidates
                }
                self.assertNotIn("skill_200472", ids_without_character_event)
                self.assertIn("skill_200511", ids_without_character_event)

                dialog.only_learnable_var.set(False)
                dialog._reload_candidates()
                self.assertGreater(len(dialog._all_candidates), len(ids))
            finally:
                dialog._cancel()
        finally:
            app.destroy()
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
