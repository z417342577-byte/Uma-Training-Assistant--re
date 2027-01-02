from __future__ import annotations

import os
import shutil
import time
import unittest
import uuid
from pathlib import Path

from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService


@unittest.skipUnless(os.name == "nt", "desktop smoke test targets Windows")
class DesktopSmokeTests(unittest.TestCase):
    def test_all_pages_instantiate_and_refresh(self) -> None:
        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            from uma_assistant.ui import DesktopApp

            app = DesktopApp(AppService(AppPaths(temp_path)))
            app.withdraw()
            try:
                app.update_idletasks()
                expected = {"home", "tasks", "formations", "devices", "stamina", "library", "runtime", "usage", "storage", "logs", "settings"}
                self.assertEqual(set(app.pages), expected)
                for page_id in expected:
                    app.show_page(page_id)
                    app.update_idletasks()
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_all_pages_remain_accessible_at_minimum_window_size(self) -> None:
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            app = DesktopApp(AppService(AppPaths(temp_path)))
            app.attributes("-alpha", 0.0)
            app.geometry("1100x700+0+0")
            try:
                app.update()
                for page_id, page in app.pages.items():
                    app.show_page(page_id)
                    app.update()
                    viewport = app.page_viewports[page_id]
                    self.assertFalse(
                        viewport.h_scroll.winfo_ismapped(),
                        f"{page_id} 在最小窗口下仍需要横向滚动",
                    )
                    self.assertLessEqual(page.winfo_reqwidth(), viewport.canvas.winfo_width() + 1)
                    if page.winfo_reqheight() > viewport.canvas.winfo_height() + 1:
                        self.assertTrue(
                            viewport.v_scroll.winfo_ismapped(),
                            f"{page_id} 内容超出窗口但纵向滚动条未显示",
                        )
                app.show_page("settings")
                app.update()
                viewport = app.page_viewports["settings"]
                viewport.canvas.yview_moveto(1.0)
                app.update()
                self.assertGreaterEqual(viewport.canvas.yview()[1], 0.99)
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_support_card_grid_paginates_filters_and_caches_thumbnail(self) -> None:
        import tkinter as tk

        from PIL import Image

        from uma_assistant.ui.card_grid import CardGridView, CardViewItem

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            source = temp_path / "card.png"
            Image.new("RGBA", (300, 400), (120, 60, 20, 255)).save(source)
            root = tk.Tk()
            root.withdraw()
            try:
                grid = CardGridView(root, temp_path / "cache", page_size=2, columns=2)
                grid.set_items(
                    [
                        CardViewItem("a", "[卡一] 速度", "SSR · 速度", "SSR", source, metadata={"rarity": "SSR", "command": "速度"}),
                        CardViewItem("b", "[卡二] 耐力", "SR · 耐力", "SR", source, metadata={"rarity": "SR", "command": "耐力"}),
                        CardViewItem("c", "[卡三] 力量", "R · 力量", "R", source, metadata={"rarity": "R", "command": "力量"}),
                    ]
                )
                grid.update_idletasks()
                frame_ids = [card.frame.winfo_id() for card in grid._pool.cards]
                self.assertEqual(len(grid._cards), 2)
                self.assertEqual(grid.page_label.cget("text"), "1 / 2")
                grid._change_page(1)
                self.assertEqual(list(grid._cards), ["c"])
                self.assertEqual(frame_ids, [card.frame.winfo_id() for card in grid._pool.cards])
                grid.search_var.set("速度")
                grid._apply_filter()
                self.assertEqual([item.key for item in grid._filtered], ["a"])
                grid.clear_selection()
                grid._toggle("a")
                self.assertEqual([item.key for item in grid.selected_items()], ["a"])
                deadline = time.time() + 5
                while time.time() < deadline and not (temp_path / "cache" / "support_cards" / "a.png").is_file():
                    root.update()
                    time.sleep(0.05)
                self.assertTrue((temp_path / "cache" / "support_cards" / "a.png").is_file())
            finally:
                root.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_paged_thumbnail_service_prefetches_and_bounds_memory_cache(self) -> None:
        import tkinter as tk

        from PIL import Image

        from uma_assistant.ui.card_grid import CardViewItem, PagedThumbnailService

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        root = tk.Tk()
        root.withdraw()
        try:
            source = temp_path / "source.png"
            Image.new("RGB", (96, 96), (40, 80, 140)).save(source)
            items = [
                CardViewItem(f"item_{index:03d}", f"图像 {index}", "", image_path=source)
                for index in range(72)
            ]
            service = PagedThumbnailService(
                root,
                temp_path / "cache",
                size=(24, 24),
                cache_subdir="paged",
                max_memory_items=20,
                prefetch_delay_ms=30,
            )
            try:
                seen: set[str] = set()
                service.load_page(items, 0, 12, lambda item, _photo: seen.add(item.key))
                deadline = time.time() + 5
                while time.time() < deadline and len(seen) < 12:
                    root.update()
                    time.sleep(0.01)
                self.assertEqual(len(seen), 12)

                deadline = time.time() + 5
                next_page_files = [temp_path / "cache" / "paged" / f"item_{index:03d}.png" for index in range(12, 24)]
                while time.time() < deadline and not all(path.is_file() for path in next_page_files):
                    root.update()
                    time.sleep(0.01)
                self.assertTrue(all(path.is_file() for path in next_page_files))

                for page in range(1, 6):
                    page_seen: set[str] = set()
                    service.load_page(items, page, 12, lambda item, _photo, bucket=page_seen: bucket.add(item.key))
                    deadline = time.time() + 5
                    while time.time() < deadline and len(page_seen) < 12:
                        root.update()
                        time.sleep(0.01)
                    self.assertEqual(len(page_seen), 12)
                    self.assertLessEqual(len(service._memory), 20)
            finally:
                service.destroy()
        finally:
            root.destroy()
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_support_card_list_attaches_visible_row_thumbnails_lazily(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        from PIL import Image

        from uma_assistant.ui.card_grid import CardViewItem, TreeThumbnailLoader
        from uma_assistant.ui.theme import configure_styles

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            source = temp_path / "card.png"
            Image.new("RGBA", (300, 400), (120, 60, 20, 255)).save(source)
            root = tk.Tk()
            root.withdraw()
            configure_styles(root)
            try:
                tree = ttk.Treeview(
                    root,
                    columns=("name",),
                    show=("tree", "headings"),
                    height=6,
                    style="SupportCard.Treeview",
                )
                tree.heading("#0", text="卡面")
                tree.heading("name", text="卡名")
                tree.pack()
                tree.insert("", "end", iid="0", values=("[卡一] 速度",))
                tree.insert("", "end", iid="1", values=("[卡二] 耐力",))
                loader = TreeThumbnailLoader(tree, temp_path / "cache")
                loader.set_items(
                    [
                        CardViewItem("a", "[卡一] 速度", "SSR · 速度", "SSR", source),
                        CardViewItem("b", "[卡二] 耐力", "SR · 耐力", "SR", source),
                    ]
                )
                deadline = time.time() + 5
                while time.time() < deadline:
                    root.update()
                    if loader._images.get("0") is not None and loader._images.get("1") is not None:
                        break
                    time.sleep(0.05)
                self.assertTrue((temp_path / "cache" / "support_cards_list" / "a.png").is_file())
                self.assertTrue((temp_path / "cache" / "support_cards_list" / "b.png").is_file())
                self.assertTrue(tree.item("0", "image"))
                self.assertTrue(tree.item("1", "image"))
                loader.destroy()
            finally:
                root.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_support_deck_uses_offline_catalog_type_filters_and_round_trip(self) -> None:
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            account_id = service.accounts.create("编成测试")
            catalog_models = service.catalog.list_models("support_card")
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            try:
                app.show_page("formations")
                app.update_idletasks()
                page = app.pages["formations"]
                self.assertEqual(len(page.support_deck._frames), 6)
                self.assertEqual(page.support_library_mode, "own")
                self.assertEqual(len(page.support_grid._items), 575)
                self.assertTrue(
                    all(
                        item.metadata.get("library_source") == "catalog"
                        for item in page.support_grid._items
                    )
                )

                widget_texts: list[str] = []

                def collect_texts(widget) -> None:
                    for child in widget.winfo_children():
                        try:
                            value = str(child.cget("text"))
                        except Exception:
                            value = ""
                        if value:
                            widget_texts.append(value)
                        collect_texts(child)

                collect_texts(page)
                self.assertNotIn("扫描支援卡", widget_texts)
                self.assertEqual(
                    list(page.support_type_buttons),
                    ["全部", "力量", "速度", "耐力", "友人", "智力", "根性"],
                )

                app.geometry("1100x700+0+0")
                app.show_page("formations")
                page.notebook.select(page.tab_skill_presets)
                for _ in range(4):
                    app.update_idletasks()
                    app.update()
                viewport = app.page_viewports["formations"]
                self.assertFalse(viewport.h_scroll.winfo_ismapped())
                adaptive_buttons = [
                    *page.support_type_buttons.values(),
                    *page.support_rarity_buttons.values(),
                    *page.support_view_buttons.values(),
                ]
                for button in adaptive_buttons:
                    self.assertGreater(button.winfo_reqwidth(), 1)
                adaptive_rows = {
                    button.master for button in adaptive_buttons
                }
                for row in adaptive_rows:
                    self.assertLessEqual(
                        row.winfo_reqwidth(),
                        viewport.canvas.winfo_width() + 1,
                    )
                app.geometry("1240x800+0+0")
                for _ in range(4):
                    app.update_idletasks()
                    app.update()

                for index in range(5):
                    page._activate_support_picker_item(page.support_grid._items[index])
                self.assertEqual(len(page.support_deck.own_choices()), 5)

                page._set_support_library_mode("friend")
                self.assertEqual(len(page.support_grid._items), 575)
                rarity_counts: dict[str, int] = {}
                for rarity in ("SSR", "SR", "R"):
                    page._set_support_rarity_filter(rarity)
                    rarity_counts[rarity] = len(page.support_grid._items)
                    self.assertTrue(all(item.badge == rarity for item in page.support_grid._items))
                self.assertEqual(sum(rarity_counts.values()), 575)
                self.assertEqual(rarity_counts, {"SSR": 325, "SR": 102, "R": 148})
                page._set_support_rarity_filter("全部")

                expected_type_commands = {
                    "力量": "power",
                    "速度": "speed",
                    "耐力": "stamina",
                    "友人": "friend",
                    "智力": "wisdom",
                    "根性": "guts",
                }
                for label, command in expected_type_commands.items():
                    page._set_support_type_filter(label)
                    self.assertEqual(
                        len(page.support_grid._items),
                        sum(
                            1
                            for model in catalog_models
                            if model.metadata.get("command") == command
                        ),
                    )
                    self.assertTrue(
                        all(
                            item.metadata.get("command_label") == label
                            for item in page.support_grid._items
                        )
                    )
                page._set_support_type_filter("力量")
                page._set_support_rarity_filter("SSR")
                self.assertTrue(
                    all(
                        item.badge == "SSR" and item.metadata.get("command_label") == "力量"
                        for item in page.support_grid._items
                    )
                )
                page._set_support_rarity_filter("全部")
                page._set_support_type_filter("全部")
                own_names = {choice.display_name for choice in page.support_deck.own_choices()}
                friend_item = next(item for item in page.support_grid._items if item.title not in own_names)
                page._activate_support_picker_item(friend_item)
                self.assertIsNotNone(page.support_deck.friend_choice())

                page._save_support_formation()
                presets = service.formations.list_support(account_id)
                self.assertEqual(len(presets), 1)
                self.assertEqual(presets[0].metadata.get("schema"), "uma.support_formation.v2")
                self.assertEqual(len(presets[0].own_card_ids), 5)
                self.assertTrue(
                    all(card_id.startswith("support_card_") for card_id in presets[0].own_card_ids)
                )

                page._clear_support_deck()
                page.support_formation_combo.set(next(iter(page._support_formation_map)))
                page._load_selected_support_formation()
                self.assertEqual(len(page.support_deck.own_choices()), 5)
                self.assertIsNotNone(page.support_deck.friend_choice())
                self.assertEqual(page.support_type_filter, "全部")
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_support_binding_dialog_uses_complete_catalog(self) -> None:
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.app import SupportCardCatalogDialog

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("920x620+0+0")
            try:
                chosen: list[str] = []
                dialog = SupportCardCatalogDialog(
                    app,
                    service,
                    "[巫女]西野花",
                    lambda catalog_id: chosen.append(catalog_id),
                )
                try:
                    self.assertEqual(len(dialog.grid._items), 575)
                    dialog.grid._toggle("support_card_10149")
                    self.assertEqual(chosen, ["support_card_10149"])
                finally:
                    dialog._close()
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_runtime_preview_follows_detected_landscape_and_portrait_orientation(self) -> None:
        from uma_assistant.devices.base import CapturedViewport
        from uma_assistant.ui import DesktopApp

        class FakeBackend:
            def __init__(self, width: int, height: int) -> None:
                self.width = width
                self.height = height

            def capture_game_viewport(self):
                return CapturedViewport(
                    self.width,
                    self.height,
                    self.width * 4,
                    "bgra",
                    bytes([255, 0, 0, 255]) * (self.width * self.height),
                )

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("1240x800+0+0")
            try:
                app.show_page("runtime")
                app.update()
                page = app.pages["runtime"]

                service.connect_startup_backend = lambda: (FakeBackend(640, 360), None)
                page._refresh_screen()
                app.update()
                self.assertEqual(page.detected_display_mode, "landscape")
                self.assertEqual(int(page.preview_panel.cget("width")), 360)
                self.assertIn("横屏", page.screen_status.cget("text"))
                self.assertGreater(page.preview_image.width(), page.preview_image.height())
                self.assertLessEqual(page.preview_image.width(), page.preview_label.winfo_width())

                service.connect_startup_backend = lambda: (FakeBackend(360, 640), None)
                page._refresh_screen()
                app.update()
                self.assertEqual(page.detected_display_mode, "portrait")
                self.assertEqual(int(page.preview_panel.cget("width")), 260)
                self.assertIn("竖屏", page.screen_status.cget("text"))
                self.assertGreater(page.preview_image.height(), page.preview_image.width())
                self.assertLessEqual(page.preview_image.height(), page.preview_label.winfo_height())
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_task_page_dropdowns_select_character_skin_and_scenario(self) -> None:
        from PIL import Image

        from uma_assistant.domain.models import OwnedCharacterCard
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            account_id = service.accounts.create("任务选择测试")
            service.set_current_account(account_id)
            service.account_library.upsert_character(
                OwnedCharacterCard(
                    account_id=account_id,
                    item_id="char_special",
                    display_name="スペシャルウィーク",
                    rarity="3",
                    variant="[スペシャルドリーマー]",
                )
            )
            service.account_library.upsert_character(
                OwnedCharacterCard(
                    account_id=account_id,
                    item_id="char_verxina",
                    display_name="[青藍なるアネモネ] ヴィルシーナ",
                    rarity="3",
                    variant="",
                )
            )
            avatar_dir = temp_path / "catalog-assets" / "character-cards"
            avatar_dir.mkdir(parents=True, exist_ok=True)
            Image.new("RGBA", (128, 160), (180, 90, 120, 255)).save(avatar_dir / "100101.png")
            Image.new("RGBA", (128, 160), (90, 130, 180, 255)).save(avatar_dir / "109010.png")

            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("1240x800+0+0")
            try:
                app.show_page("tasks")
                app.update()
                page = app.pages["tasks"]
                self.assertEqual(len(page.character_dropdown.options), 2)
                self.assertEqual(len(page.scenario_dropdown.options), 15)

                page.scenario_dropdown.open_popup()
                app.update()
                tree = page.scenario_dropdown._popup_tree
                self.assertIsNotNone(tree)
                index = next(
                    index
                    for index, option in enumerate(page.scenario_dropdown._popup_filtered)
                    if option.value == "grand_masters"
                )
                tree.selection_set(str(index))
                app.update()
                self.assertEqual(page.vars["scenario_id"].get(), "grand_masters")
                self.assertIn("グランドマスターズ", page.scenario_dropdown.button.cget("text"))

                page.character_dropdown.open_popup()
                app.update()
                tree = page.character_dropdown._popup_tree
                self.assertIsNotNone(tree)
                deadline = time.time() + 4
                while time.time() < deadline:
                    app.update()
                    if page.character_dropdown._popup_loader is None or len(page.character_dropdown._popup_loader._images) >= 2:
                        break
                    time.sleep(0.05)
                self.assertEqual(len(page.character_dropdown._popup_filtered), 2)
                self.assertEqual(len(page.character_dropdown._popup_loader._images), 2)
                self.assertEqual(page.character_dropdown._popup_loader.size, (64, 64))
                index = next(
                    index
                    for index, option in enumerate(page.character_dropdown._popup_filtered)
                    if option.value == "char_special"
                )
                selected_option = page.character_dropdown._popup_filtered[index]
                tree.selection_set(str(index))
                app.update()
                self.assertEqual(page.vars["character_id"].get(), "char_special")
                self.assertIn("スペシャルウィーク", selected_option.title)
                self.assertIn("スペシャルドリーマー", selected_option.subtitle)
                self.assertEqual(page.character_dropdown.button.cget("text"), "")
                self.assertTrue(page.character_dropdown.button.cget("image"))

                page.scenario_dropdown.open_popup()
                app.update()
                self.assertIsNotNone(page.scenario_dropdown._popup_close_button)
                page.scenario_dropdown._popup_close_button.invoke()
                app.update()
                self.assertIsNone(page.scenario_dropdown._popup)

                page.character_dropdown.open_popup()
                app.update()
                self.assertIsNotNone(page.character_dropdown._popup)
                app.event_generate("<ButtonPress-1>", x=5, y=5)
                app.update()
                self.assertIsNone(page.character_dropdown._popup)
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_race_calendar_year_tabs_half_month_slots_and_booking_dialog(self) -> None:
        from uma_assistant.domain.models import RaceDefinition, RaceSchedulePreset, ScheduleEntry
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.app import RaceBookingDialog

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            service.races.upsert_definition(
                RaceDefinition(
                    "race_summer",
                    "宝塚記念",
                    "GⅠ",
                    "阪神",
                    "草地",
                    2200,
                    "右",
                    120000,
                )
            )
            service.races.save_schedule(
                RaceSchedulePreset(
                    "existing_schedule",
                    "已有日程",
                    [ScheduleEntry(2, 6, "first", "race_summer")],
                    3,
                )
            )
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("1240x800+0+0")
            try:
                app.show_page("formations")
                page = app.pages["formations"]
                page.notebook.select(page.tab_races)
                app.update()

                self.assertEqual(
                    [button.cget("text") for button in page.race_year_buttons.values()],
                    ["第一年", "第二年", "第三年"],
                )
                expected_slots = {
                    (year, month, half)
                    for year in (1, 2, 3)
                    for month in range(1, 13)
                    for half in ("first", "second")
                }
                page._set_race_year(2)
                app.update()
                self.assertEqual(set(page.race_month_buttons), {key for key in expected_slots if key[0] == 2})
                self.assertIn("宝塚記念", page.race_month_buttons[(2, 6, "first")].cget("text"))
                self.assertIn("预约比赛", page.race_month_buttons[(2, 6, "second")].cget("text"))

                dialog = RaceBookingDialog(
                    page,
                    service.bookable_races_for_slot(2, 4, "first"),
                    career_year=2,
                    month=4,
                    half="first",
                    selected_race_id="race_summer",
                )
                dialog.withdraw()
                try:
                    dialog_names = {race.display_name for race in dialog._races}
                    self.assertIn("桜花賞", dialog_names)
                    self.assertNotIn("有馬記念", dialog_names)
                    self.assertIn("race_summer", {race.race_id for race in dialog._races})
                    self.assertGreater(len(dialog.tree.get_children()), 1)
                    self.assertTrue(dialog.tree.selection())
                    dialog._search_var.set("不存在的比赛")
                    dialog._populate()
                    self.assertEqual(dialog.tree.get_children(), ("empty",))
                finally:
                    dialog.destroy()

                page._new_race_schedule()
                page.schedule_name.set("新日历")
                page.schedule_slot.set("2")
                page._apply_race_booking(3, 12, "second", "race_summer")
                page._save_schedule()
                app.update()
                preset_id = page._current_schedule_preset_id
                self.assertTrue(preset_id)
                saved = service.races.get_schedule(preset_id)
                self.assertEqual(saved.name, "新日历")
                self.assertEqual(saved.game_binding_slot, 2)
                self.assertEqual(
                    [(entry.career_year, entry.month, entry.half, entry.race_id) for entry in saved.entries],
                    [(3, 12, "second", "race_summer")],
                )
                page._set_race_year(3)
                app.update()
                self.assertIn("宝塚記念", page.race_month_buttons[(3, 12, "second")].cget("text"))
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_task_page_removes_legacy_formation_fields_and_persists_limits(self) -> None:
        from tkinter import ttk

        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("1240x800+0+0")
            try:
                app.show_page("tasks")
                app.update()
                page = app.pages["tasks"]
                self.assertIn("game_support", page.vars)
                self.assertIn("ending_skill_group_enabled", page.vars)
                self.assertEqual(page.vars["ending_skill_group_slot"].get(), "1")
                self.assertIn("当前：1号", page.ending_skill_group_button.cget("text"))
                self.assertNotIn("support_loadout_id", page.vars)
                self.assertNotIn("inheritance_mode", page.vars)
                self.assertNotIn("inheritance_set_index", page.vars)
                self.assertNotIn("inheritance_slot_index", page.vars)
                self.assertNotIn("support_loadout_id", page.entries)
                self.assertNotIn("inheritance_set_index", page.number_entries)
                self.assertNotIn("inheritance_slot_index", page.number_entries)
                self.assertEqual(page.vars["max_rounds"].get(), "1")
                self.assertEqual(page.vars["max_alarm_per_run"].get(), "5")
                self.assertIsInstance(page.number_entries["max_rounds"], ttk.Spinbox)
                self.assertIsInstance(page.number_entries["max_alarm_per_run"], ttk.Spinbox)
                self.assertEqual(str(page.number_entries["max_rounds"].cget("state")), "normal")
                self.assertEqual(str(page.number_entries["max_alarm_per_run"].cget("state")), "normal")
                page.number_entries["max_rounds"].delete(0, "end")
                page.number_entries["max_rounds"].insert(0, "3")
                page.number_entries["max_alarm_per_run"].delete(0, "end")
                page.number_entries["max_alarm_per_run"].insert(0, "2")
                app.update()
                self.assertEqual(page.vars["max_rounds"].get(), "3")
                self.assertEqual(page.vars["max_alarm_per_run"].get(), "2")
                page.vars["game_support"].set(True)
                page.vars["ending_skill_group_enabled"].set(True)
                page._confirm_ending_skill_group_choice(7)
                task = page._task_from_form()
                service.save_task(task)
                loaded = service.tasks.get(task.task_id)
                self.assertTrue(loaded.game_support_preset_ready)
                self.assertTrue(loaded.ending_skill_preset_group_enabled)
                self.assertEqual(loaded.ending_skill_preset_group, 7)
                self.assertEqual(loaded.max_rounds, 3)
                self.assertEqual(loaded.max_alarm_per_run, 2)

                page._new_task()
                self.assertFalse(page.vars["game_support"].get())
                self.assertFalse(page.vars["ending_skill_group_enabled"].get())
                self.assertEqual(page.vars["ending_skill_group_slot"].get(), "1")
                self.assertEqual(page.vars["max_rounds"].get(), "1")
                self.assertEqual(page.vars["max_alarm_per_run"].get(), "5")
                page._load_task(loaded)
                self.assertTrue(page.vars["game_support"].get())
                self.assertTrue(page.vars["ending_skill_group_enabled"].get())
                self.assertEqual(page.vars["ending_skill_group_slot"].get(), "7")
                self.assertIn("当前：7号", page.ending_skill_group_button.cget("text"))
                self.assertEqual(page.vars["max_rounds"].get(), "3")
                self.assertEqual(page.vars["max_alarm_per_run"].get(), "2")
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_task_name_dialog_and_rename_sync_task_views(self) -> None:
        from unittest.mock import patch

        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            try:
                app.show_page("tasks")
                app.update()
                page = app.pages["tasks"]
                page.vars["game_support"].set(True)
                page.vars["max_rounds"].set("2")
                with (
                    patch(
                        "uma_assistant.ui.app.simpledialog.askstring",
                        return_value="自定义任务",
                    ) as ask_name,
                    patch("uma_assistant.ui.app.messagebox.showinfo"),
                ):
                    page._save_task()
                self.assertEqual(ask_name.call_args.kwargs["initialvalue"], "育成任务")
                saved = service.tasks.list()
                self.assertEqual(len(saved), 1)
                task_id = saved[0].task_id
                self.assertEqual(saved[0].name, "自定义任务")
                self.assertIn("自定义任务", page.task_list.get(0))

                formations = app.pages["formations"]
                formations._refresh_data()
                self.assertEqual(formations.preset_task_map[formations.preset_task_combo.get()], task_id)

                with patch(
                    "uma_assistant.ui.app.simpledialog.askstring",
                    return_value="  改名后的任务  ",
                ):
                    page._rename_task()
                renamed = service.tasks.get(task_id)
                self.assertEqual(renamed.name, "改名后的任务")
                self.assertEqual(renamed.task_version, 2)
                self.assertEqual(len(service.tasks.list()), 1)
                self.assertIn("改名后的任务", page.task_list.get(0))
                self.assertEqual(
                    formations.preset_task_map[formations.preset_task_combo.get()],
                    task_id,
                )
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_task_delete_cleans_history_and_action_buttons_fit(self) -> None:
        from unittest.mock import patch

        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            account_id = service.accounts.create("删除测试账号")
            task = service.create_task("待删除任务", account_id=account_id)
            run_id = service.runs.create_pending(task, 1, {}, account_id=account_id)
            service.task_sessions.create(
                task.task_id,
                account_id=account_id,
                status="completed",
                phase="completed",
                round_number=1,
                run_id=run_id,
            )
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            try:
                app.show_page("tasks")
                app.update()
                page = app.pages["tasks"]
                page._load_task(task)
                app.update()
                for button in (page.rename_task_button, page.delete_task_button):
                    self.assertTrue(button.winfo_ismapped())
                    self.assertGreater(button.winfo_width(), 30)
                    self.assertLessEqual(
                        button.winfo_x() + button.winfo_width(),
                        button.master.winfo_width() + 1,
                    )
                with patch("uma_assistant.ui.app.messagebox.askyesno", return_value=True):
                    page._delete_task()
                app.update()
                self.assertIsNone(service.tasks.get(task.task_id))
                self.assertIsNone(service.runs.get(run_id))
                self.assertIsNone(page.current_task)
                self.assertEqual(page.task_list.size(), 0)
                self.assertEqual(str(page.delete_task_button.cget("state")), "disabled")
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_saved_task_attach_reuses_id_and_keeps_three_presets(self) -> None:
        from unittest.mock import patch

        from uma_assistant.domain.models import MultiRoundTask
        from uma_assistant.service import PreflightResult
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            original = MultiRoundTask(
                task_id="task_saved_attach",
                name="接续复用任务",
                alarm_skill_preset_id="alarm_bound",
                ending_skill_preset_id="ending_bound",
                inheritance_factor_preset_id="factor_bound",
                game_support_preset_ready=True,
                max_alarm_per_run=3,
            )
            service.save_task(original)
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            try:
                app.show_page("tasks")
                app.update()
                page = app.pages["tasks"]
                page._load_task(service.tasks.get(original.task_id))
                with (
                    patch.object(service, "start_task", return_value=PreflightResult(True)) as start,
                    patch.object(service, "launch_task_run", return_value=True) as launch,
                ):
                    page._start_saved_task_attach()

                start.assert_called_once_with(original.task_id)
                launch.assert_called_once_with(original.task_id)
                tasks = service.tasks.list()
                self.assertEqual(len(tasks), 1)
                loaded = service.tasks.get(original.task_id)
                self.assertEqual(loaded.entry_mode, "attach_ongoing_training")
                self.assertEqual(loaded.alarm_skill_preset_id, "alarm_bound")
                self.assertEqual(loaded.ending_skill_preset_id, "ending_bound")
                self.assertEqual(loaded.inheritance_factor_preset_id, "factor_bound")
                self.assertEqual(loaded.max_alarm_per_run, 3)
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_character_dropdown_shows_avatar_only_after_popup_selection(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        from PIL import Image

        from uma_assistant.ui.app import DropdownOption, SelectionDropdown
        from uma_assistant.ui.theme import configure_styles

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        root = tk.Tk()
        root.withdraw()
        configure_styles(root)
        try:
            avatar = temp_path / "avatar.png"
            Image.new("RGBA", (128, 128), (180, 90, 60, 255)).save(avatar)
            dropdown = SelectionDropdown(
                root,
                "选择育成马娘",
                cache_dir=temp_path / "cache",
                show_images=True,
                selected_image_only=True,
            )
            dropdown.pack()
            dropdown.set_options(
                [
                    DropdownOption(
                        value="horse_1",
                        title="测试马娘",
                        subtitle="[测试皮肤]",
                        image_path=avatar,
                    )
                ]
            )
            root.update_idletasks()
            self.assertEqual(dropdown.button.pack_info()["fill"], "x")
            dropdown.open_popup()
            root.update_idletasks()
            tree = dropdown._popup_tree
            self.assertIsNotNone(tree)
            self.assertEqual(dropdown._popup_size, (640, 520))
            self.assertEqual(dropdown._popup_loader.size, (64, 64))
            self.assertEqual(int(tree.column("#0", "width")), 88)
            self.assertEqual(int(ttk.Style(root).lookup("Selection.Treeview", "rowheight")), 80)
            self.assertEqual(tree.item("0", "values"), ("测试马娘", "[测试皮肤]"))
            tree.selection_set("0")
            dropdown._select_popup_item()
            root.update_idletasks()
            self.assertEqual(dropdown.button.cget("text"), "")
            self.assertTrue(dropdown.button.cget("image"))
            self.assertIsNotNone(dropdown._selected_image_photo)
            self.assertEqual(
                (dropdown._selected_image_photo.width(), dropdown._selected_image_photo.height()),
                (64, 64),
            )
            self.assertEqual(dropdown.button.pack_info()["fill"], "none")
            self.assertGreaterEqual(dropdown.button.winfo_reqwidth(), 64)
            self.assertLessEqual(dropdown.button.winfo_reqwidth(), 76)
            self.assertGreaterEqual(dropdown.button.winfo_reqheight(), 64)
            self.assertLessEqual(dropdown.button.winfo_reqheight(), 76)
            dropdown.set_value("")
            root.update_idletasks()
            self.assertEqual(dropdown.button.pack_info()["fill"], "x")
            self.assertEqual(dropdown.button.cget("text"), "点击选择")
        finally:
            root.destroy()
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_formation_presets_tab_fits_window_and_scrolls_actions_at_minimum_size(self) -> None:
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            app = DesktopApp(AppService(AppPaths(temp_path)))
            app.attributes("-alpha", 0.0)
            try:
                app.geometry("1243x831+0+0")
                app.show_page("formations")
                app.update()
                page = app.pages["formations"]
                page.notebook.select(page.tab_presets)
                for _ in range(6):
                    app.update_idletasks()
                    app.update()
                viewport = app.page_viewports["formations"]
                self.assertFalse(viewport.h_scroll.winfo_ismapped())
                self.assertFalse(viewport.v_scroll.winfo_ismapped())

                app.geometry("1100x700+0+0")
                for _ in range(6):
                    app.update_idletasks()
                    app.update()
                self.assertFalse(viewport.h_scroll.winfo_ismapped())
                self.assertTrue(viewport.v_scroll.winfo_ismapped())
                region = [float(value) for value in str(viewport.canvas.cget("scrollregion")).split()]
                self.assertGreaterEqual(region[3], page.winfo_reqheight() - 1)

                viewport.canvas.yview_moveto(1.0)
                app.update()
                canvas_bottom = viewport.canvas.winfo_rooty() + viewport.canvas.winfo_height()
                for button in (page.preset_save_button, page.preset_manage_button):
                    button_bottom = button.winfo_rooty() + button.winfo_height()
                    self.assertGreaterEqual(button.winfo_rooty(), viewport.canvas.winfo_rooty())
                    self.assertLessEqual(button_bottom, canvas_bottom + 2)
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_character_library_one_click_clear_only_removes_current_account(self) -> None:
        from unittest.mock import patch

        from uma_assistant.domain.models import OwnedCharacterCard
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            account_id = service.accounts.create("待清理账号")
            other_account = service.accounts.create("其他账号")
            service.set_current_account(account_id)
            for item_id, display_name in (("wrong_1", "误识别一"), ("wrong_2", "误识别二")):
                service.account_library.upsert_character(
                    OwnedCharacterCard(account_id, item_id, display_name, "SSR", "[测试]", 0, "")
                )
            service.account_library.upsert_character(
                OwnedCharacterCard(other_account, "other", "其他账号马娘", "SSR", "", 0, "")
            )
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("1240x800+0+0")
            try:
                app.show_page("formations")
                app.update()
                page = app.pages["formations"]
                page.notebook.select(page.tab_characters)
                app.update()
                self.assertEqual(str(page.clear_character_button.cget("text")), "一键清理库数据")
                self.assertEqual(len(page.trees["characters"].get_children()), 2)

                with patch("uma_assistant.ui.app.messagebox.askyesno", return_value=True) as confirm, patch(
                    "uma_assistant.ui.app.messagebox.showinfo"
                ):
                    page._clear_character_library()
                    app.update()
                confirm.assert_called_once()
                self.assertEqual(service.account_library.list_characters(account_id), [])
                self.assertEqual(len(service.account_library.list_characters(other_account)), 1)
                self.assertEqual(page.trees["characters"].get_children(), ())
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_general_settings_auto_completed_hall_toggle_persists(self) -> None:
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            app = DesktopApp(service)
            app.withdraw()
            try:
                app.show_page("settings")
                app.update_idletasks()
                page = app.pages["settings"]
                self.assertFalse(page.auto_add_completed_hall.get())
                page.auto_add_completed_hall.set(True)
                page._save_settings("general", show_message=False)
                self.assertTrue(service.settings().auto_add_completed_hall)
                page.auto_add_completed_hall.set(False)
                page._save_settings("general", show_message=False)
                self.assertFalse(service.settings().auto_add_completed_hall)
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_skill_ocr_settings_live_in_general_tab_and_save_from_general(self) -> None:
        from uma_assistant.ui import DesktopApp

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            app = DesktopApp(service)
            app.withdraw()
            try:
                app.show_page("settings")
                app.update_idletasks()
                page = app.pages["settings"]

                self.assertEqual(
                    page.skill_ocr_mode_combo.master.master.master._w,
                    page.tab_general._w,
                )
                self.assertEqual(
                    page.skill_ocr_learning_check.master.master.master._w,
                    page.tab_general._w,
                )
                self.assertEqual(
                    page.skill_learning_retention_entry.master.master.master._w,
                    page.tab_general._w,
                )

                page.vars["skill_ocr_mode"].set("启用本地细化（灰度通过后）")
                page.skill_ocr_learning_enabled.set(False)
                page.vars["skill_learning_retention"].set("240")
                page._save_settings("general", show_message=False)

                saved = service.settings()
                self.assertEqual(saved.skill_ocr_refinement_mode, "enabled")
                self.assertFalse(saved.skill_ocr_learning_enabled)
                self.assertEqual(saved.skill_learning_retention_days, 240)

                page.vars["skill_ocr_mode"].set("仅严格匹配（关闭细化）")
                page.skill_ocr_learning_enabled.set(True)
                page._save_settings("ai", show_message=False)
                after_ai_save = service.settings()
                self.assertEqual(after_ai_save.skill_ocr_refinement_mode, "enabled")
                self.assertFalse(after_ai_save.skill_ocr_learning_enabled)
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_trainer_ability_dialog_saves_and_formation_combo_lists_preset(self) -> None:
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.app import TrainerAbilityPresetDialog

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            account_id = service.accounts.create("能力预设账号")
            service.set_current_account(account_id)
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("1240x800+0+0")
            try:
                app.update()
                changed: list[str] = []
                dialog = TrainerAbilityPresetDialog(app, service, account_id, on_changed=lambda: changed.append("changed"))
                try:
                    dialog.name_var.set("自动能力组合")
                    dialog.enabled_var.set(True)
                    dialog.duration_var.set("90")
                    for ability_id in (
                        "compatibility_bonus",
                        "general_factor_lottery",
                        "acquired_factor_boost",
                        "race_retry_increase",
                    ):
                        dialog._ability_vars[ability_id].set(True)
                    dialog._save()
                finally:
                    dialog._close()
                presets = service.trainer_ability_presets.list(account_id)
                self.assertEqual(len(presets), 1)
                self.assertEqual(presets[0].name, "自动能力组合")
                self.assertEqual(presets[0].required_total_points, 11)
                self.assertEqual(presets[0].duration_minutes, 90)
                self.assertEqual(changed, ["changed"])

                app.show_page("formations")
                app.update()
                page = app.pages["formations"]
                page._refresh_data()
                self.assertIn(presets[0].preset_id, page._trainer_ability_preset_map.values())
                self.assertTrue(page.preset_trainer_ability_combo.cget("values"))
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_skill_and_factor_editors_save_and_bind_to_task_combos(self) -> None:
        from PIL import Image
        from uma_assistant.domain.enums import FactorType
        from uma_assistant.domain.models import (
            InheritanceFactorTarget,
            InheritanceStarRequirement,
            MultiRoundTask,
            SkillPresetRule,
            utc_now,
        )
        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.training_presets import (
            AlarmSkillPresetDialog,
            EndingSkillPresetDialog,
            InheritanceFactorPresetDialog,
            PresetCatalogPickerDialog,
        )

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            account_id = service.accounts.create("技能因子预设账号")
            service.set_current_account(account_id)
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.geometry("1240x800+0+0")
            try:
                app.show_page("formations")
                app.update()
                page = app.pages["formations"]
                changes: list[str] = []

                alarm = AlarmSkillPresetDialog(app, service, account_id, on_changed=lambda: changes.append("alarm"))
                try:
                    alarm.name_var.set("闹钟顺序")
                    alarm.enabled_var.set(True)
                    alarm._rules = [SkillPresetRule("skill_1001", "右回り○", priority=1)]
                    alarm._save()
                finally:
                    alarm._close()

                ending = EndingSkillPresetDialog(app, service, account_id, on_changed=lambda: changes.append("ending"))
                try:
                    ending.name_var.set("结局顺序")
                    ending.enabled_var.set(True)
                    ending._rules = [
                        SkillPresetRule("skill_2001", "春ウマ娘", priority=1, stage_level=2, kind="purchase")
                    ]
                    ending._save()
                finally:
                    ending._close()

                factors = InheritanceFactorPresetDialog(
                    app,
                    service,
                    account_id,
                    on_changed=lambda: changes.append("factor"),
                )
                try:
                    factors.name_var.set("因子目标")
                    factors.enabled_var.set(True)
                    factors._targets = [
                        InheritanceFactorTarget("white_factor_race_1", "右回り○", priority=1, min_count=2, min_level=4)
                    ]
                    factors._star_requirements = [InheritanceStarRequirement(FactorType.PINK, 2)]
                    factors._save()
                finally:
                    factors._close()

                self.assertEqual(changes, ["alarm", "ending", "factor"])
                alarm_preset = service.alarm_skill_presets.list(account_id)[0]
                ending_preset = service.ending_skill_presets.list(account_id)[0]
                factor_preset = service.inheritance_factor_presets.list(account_id)[0]

                icon_candidate = service.preset_catalog.list_candidates(
                    "alarm_skill",
                    query="スプリントターボ",
                )[0]
                icon_relative = str((icon_candidate.metadata or {}).get("local_image") or "")
                icon_path = temp_path / icon_relative
                icon_path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (96, 96), (240, 150, 40, 255)).save(icon_path, format="WEBP")

                picker = PresetCatalogPickerDialog(app, service, "alarm_skill", "选择技能")
                try:
                    self.assertEqual(len(picker._card_frames), 30)
                    frame_ids = [cell.frame.winfo_id() for cell in picker._card_pool.cards]
                    picker._change_page(1)
                    self.assertEqual(len(picker._card_frames), 30)
                    self.assertEqual(frame_ids, [cell.frame.winfo_id() for cell in picker._card_pool.cards])
                    picker.search_var.set("スプリントターボ")
                    picker._populate()
                    self.assertTrue(picker._filtered)
                    self.assertIsNone(picker.tree)
                    self.assertTrue(picker._card_frames)
                    effect, restrictions = picker._skill_effect_and_restrictions(picker._filtered[0].metadata)
                    self.assertIn("加速力が上がる", effect)
                    self.assertEqual(restrictions, "限制条件：距离：短距離")
                    _, compound = picker._skill_effect_and_restrictions(
                        {"description": "加速力が上がる＜先行・長距離＞"}
                    )
                    self.assertEqual(compound, "限制条件：复合限制（作战：先行；距离：長距離）")
                    first_id = picker._filtered[0].internal_id
                    deadline = time.time() + 5
                    while time.time() < deadline:
                        visible_cell = picker._visible_cells.get(first_id)
                        if visible_cell is not None and visible_cell._photo is not None:
                            break
                        app.update()
                        time.sleep(0.01)
                    visible_cell = picker._visible_cells[first_id]
                    self.assertIsNotNone(visible_cell._photo)
                    image_box = visible_cell.frame.bbox(visible_cell.image_item)
                    self.assertIsNotNone(image_box)
                    self.assertEqual((image_box[2] - image_box[0], image_box[3] - image_box[1]), (52, 52))
                    self.assertEqual(str(visible_cell.frame.itemcget(visible_cell.image_item, "state")), "normal")
                    picker._toggle_selection(first_id)
                    self.assertIn(first_id, picker._selected_ids)
                    self.assertIn("✓", visible_cell.frame.itemcget(visible_cell.price_item, "text"))
                    picker._toggle_selection(first_id)
                    self.assertNotIn(first_id, picker._selected_ids)
                finally:
                    picker._cancel()

                page._refresh_data()
                self.assertIn(alarm_preset.preset_id, page._alarm_skill_preset_map.values())
                self.assertIn(ending_preset.preset_id, page._ending_skill_preset_map.values())
                self.assertIn(factor_preset.preset_id, page._inheritance_factor_preset_map.values())
                self.assertEqual(str(page.preset_alarm_skill_combo.cget("state")), "readonly")
                self.assertEqual(str(page.preset_ending_skill_combo.cget("state")), "readonly")
                self.assertEqual(str(page.preset_inheritance_factor_combo.cget("state")), "readonly")

                task = MultiRoundTask(
                    task_id="task_dialog_presets",
                    name="预设绑定",
                    account_id=account_id,
                    alarm_skill_preset_id=alarm_preset.preset_id,
                    ending_skill_preset_id=ending_preset.preset_id,
                    inheritance_factor_preset_id=factor_preset.preset_id,
                    updated_at=utc_now(),
                )
                service.save_task(task)
                page._refresh_data()
                self.assertEqual(
                    page.preset_vars["alarm_skill_preset_id"].get(),
                    page._alarm_skill_label_by_id[alarm_preset.preset_id],
                )
                self.assertEqual(
                    page.preset_vars["ending_skill_preset_id"].get(),
                    page._ending_skill_label_by_id[ending_preset.preset_id],
                )
                self.assertEqual(
                    page.preset_vars["inheritance_factor_preset_id"].get(),
                    page._inheritance_factor_label_by_id[factor_preset.preset_id],
                )
            finally:
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)

    def test_global_checkbutton_theme_uses_checkmark_icons(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        from PIL import ImageTk

        from uma_assistant.ui.theme import configure_styles

        root = tk.Tk()
        root.withdraw()
        try:
            configure_styles(root)
            style = ttk.Style(root)
            layout = str(style.layout("TCheckbutton"))
            self.assertIn("Warm.Checkbutton.indicator", layout)
            self.assertEqual(len(root._uma_checkbox_icons), 4)
            unchecked = ImageTk.getimage(root._uma_checkbox_icons[0]).convert("RGBA")
            checked = ImageTk.getimage(root._uma_checkbox_icons[1]).convert("RGBA")
            self.assertNotEqual(unchecked.tobytes(), checked.tobytes())
            # Selected indicator is accent-colored with a light check mark.
            colors = {color for _count, color in checked.getcolors(maxcolors=100000) or []}
            self.assertTrue(any(red > 180 and green < 140 and blue < 120 and alpha > 200 for red, green, blue, alpha in colors))
            self.assertTrue(any(red > 220 and green > 220 and blue > 220 and alpha > 200 for red, green, blue, alpha in colors))
        finally:
            root.destroy()

    def test_diagnostic_export_dialog_defaults_to_standard_and_exports_selected_profile(self) -> None:
        import json
        import zipfile

        from uma_assistant.ui import DesktopApp
        from uma_assistant.ui.app import DiagnosticExportDialog

        temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        temp_path.mkdir(parents=True)
        try:
            service = AppService(AppPaths(temp_path))
            app = DesktopApp(service)
            app.attributes("-alpha", 0.0)
            app.update()
            dialog = DiagnosticExportDialog(app.pages["logs"], service)
            dialog.attributes("-alpha", 0.0)
            try:
                dialog.update_idletasks()
                self.assertLessEqual(dialog.winfo_reqheight(), dialog.winfo_height() + 1)
                self.assertEqual(dialog.profile_var.get(), "standard")
                self.assertTrue(dialog.include_screenshots.get())
                dialog.profile_var.set("minimal")
                dialog.include_screenshots.set(False)
                dialog._export()
                dialog.update_idletasks()
                self.assertIsNotNone(dialog.result_path)
                self.assertTrue(dialog.result_path.is_file())
                with zipfile.ZipFile(dialog.result_path) as archive:
                    manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                self.assertEqual(manifest["profile"]["key"], "minimal")
                self.assertFalse(manifest["screenshots_sent"])
                self.assertEqual(str(dialog.export_button.cget("text")), "再次生成")
                self.assertEqual(str(dialog.open_dir_button.cget("state")), "normal")
            finally:
                dialog._close()
                app.destroy()
        finally:
            shutil.rmtree(temp_path, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
