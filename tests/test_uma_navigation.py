from __future__ import annotations

import unittest

from uma_assistant.recognition.uma_pages import classify_uma_page, is_support_detail_text
from uma_assistant.workflows.game_navigation import GamePageNavigator, NavigationError, ObservedPage


class FakeNavigationExecutor:
    def __init__(self) -> None:
        self.clicks: list[tuple[str, str]] = []

    def click(self, point, *, action_id, label, expected_page):
        self.clicks.append((action_id, expected_page))


class UmaPageClassifierTests(unittest.TestCase):
    def test_classifies_real_ocr_variants(self) -> None:
        self.assertEqual(
            classify_uma_page("ウマ持数389/575絞り込み:OFFサホートカードー覧"),
            "support_card_list",
        )
        self.assertEqual(
            classify_uma_page("固有ホーナス サポト効果 解放結贔交換 閉じる"),
            "support_card_detail",
        )
        self.assertTrue(is_support_detail_text("固有ホーナス サポト効果 閉じる"))
        self.assertEqual(
            classify_uma_page("プロフィール トレーナーID 123 456 789"),
            "profile",
        )
        self.assertEqual(classify_uma_page("ウマ娘名鑑 1コマ 全国興行 強化編成"), "home_menu")
        self.assertEqual(classify_uma_page("サホートカード 継承専用ウマ娘 育成ウマ娘"), "training_menu")
        self.assertEqual(classify_uma_page("サホートカード 強編成 保管室 一覧"), "support_menu")
        self.assertEqual(classify_uma_page("表示設定 絞り込み ソート 因子"), "display_settings")
        self.assertEqual(classify_uma_page("持ち物/変換 消費アイテム タフネス30"), "items")
        self.assertEqual(
            classify_uma_page("サポートカードー覧 レアリティー 疑順"),
            "support_card_list",
        )
        self.assertEqual(
            classify_uma_page("育成ウマ娘 才能開花 覚醒 ピース保管室 一覧・解放"),
            "training_uma_menu",
        )
        self.assertEqual(
            classify_uma_page("育成ウマ娘一覧・解放 絞り込み:OFF 入手順 降順"),
            "character_list",
        )
        self.assertEqual(
            classify_uma_page("殿堂入りウマ娘 チーム編成 特別移籍"),
            "hall_menu",
        )
        self.assertEqual(
            classify_uma_page("殿堂入りウマ娘一覧 登録数 396/540 RANK"),
            "hall_list",
        )
        self.assertEqual(
            classify_uma_page("ウマ娘詳細 スキル 継承 育成情報 閉じる"),
            "uma_detail",
        )
        self.assertEqual(
            classify_uma_page("育成準備 シナリオ選択 育成開始"),
            "training_preparation",
        )
        self.assertEqual(
            classify_uma_page("シナリオ選択 シナリオ一覧 次へ 戻る"),
            "scenario_select",
        )
        self.assertEqual(
            classify_uma_page(
                "シナリオレコード シナリオ選駅 14/15 シナリオ-覧 次を 戻る ウマ娘名鑑 アイテムリクエスト"
            ),
            "scenario_select",
        )
        self.assertEqual(
            classify_uma_page("育成ウマ娘選択 育成情報 詳細 絞り込み:OFF 次へ"),
            "training_character_select",
        )
        self.assertEqual(
            classify_uma_page("育成ウマ娘選駅 育成情報 詳細 絞り込み:OFF 次を 戻る"),
            "training_character_select",
        )
        self.assertEqual(
            classify_uma_page(
                "育成ウマ観選択 [Celestial Road] ナリタトップロード 超おすすめ "
                "絞り込み:OFF 育成情報 詳細 ウマ娘名鑑 アイテムリクエスト"
            ),
            "training_character_select",
        )
        self.assertEqual(
            classify_uma_page(
                "持ち物/変換 育成情報 詳細 校り込み:OFF 降順 戻る "
                "プロフィール/トレーナー名刺 ウマ娘名鑑 アイテムリクエスト"
            ),
            "training_character_select",
        )
        self.assertEqual(
            classify_uma_page(
                "プロフィール 雲の早くオタク 1148082 トレーナー名刺 所サークル "
                "名ELv 156 進行状況 コメント 7289801480 さいぶちの宿 "
                "プロフィール/トレーナー名刺 持ち物/変換 ウマ娘名鑑 アイテムリクエスト"
            ),
            "profile",
        )
        self.assertEqual(
            classify_uma_page(
                "持ち物/変換 プロフィール/トレーナー名刺 トレーニングパス "
                "ウマ娘名鑑 1コマ アイテムリクエスト ジュエル/その他購入"
            ),
            "home_menu",
        )
        self.assertEqual(
            classify_uma_page(
                "継承ウマ娘選択 1人目 2人目 因子一覧 絞り込み:OFF おすすめ 詳細 次へ"
            ),
            "inheritance_formation",
        )
        self.assertEqual(
            classify_uma_page(
                "育成ウマ娘選析1ナリタトップロード おすすめ シナリオリンク "
                "絞り込み:OFF オプション 育成プランシート トレーナーアビリティ "
                "ウマ娘名鑑 アイテムリクエスト 強化編成 ストーリー ホーム レース ガチャ"
            ),
            "training_character_select",
        )
        self.assertEqual(
            classify_uma_page(
                "育成ウマ娘選析1ナリタトップロード おすすめ 絞り込み:OFF "
                "114808263,470,050 プロフィール/トレーナー名刺 "
                "トレーニングバス ウマ娘名鑑 ストーリー ホーム レース ガチャ"
            ),
            "training_character_select",
        )
        self.assertEqual(
            classify_uma_page(
                "シナリオ選択 シナリオレコード 114808263,470,050 "
                "プロフィール/トレーナー名刺 シナリオ一覧 次へ 戻る"
            ),
            "scenario_select",
        )
        self.assertEqual(
            classify_uma_page("継承ウマ娘選択 1人目 2人目 因子一覧 次へ"),
            "inheritance_formation",
        )
        self.assertEqual(
            classify_uma_page("継承ウマ娘選駅 1人目 2人目 因子一覧 次を 戻る"),
            "inheritance_formation",
        )


class GamePageNavigatorTests(unittest.TestCase):
    def test_persistent_side_menu_is_detected_only_for_landscape_geometry(self) -> None:
        self.assertTrue(GamePageNavigator.has_persistent_side_menu("landscape", 1881, 1058))
        self.assertFalse(GamePageNavigator.has_persistent_side_menu("portrait", 1058, 1881))
        self.assertFalse(GamePageNavigator.has_persistent_side_menu("landscape", 1058, 1881))
        self.assertFalse(
            GamePageNavigator.has_persistent_side_menu(
                "landscape",
                1881,
                1058,
                page="inheritance_formation",
            )
        )

    def test_visual_template_evidence_corrects_ocr_misclassification(self) -> None:
        self.assertEqual(
            GamePageNavigator.combine_page_evidence("support_menu", "support_card_list", 0.98),
            "support_card_list",
        )
        self.assertEqual(
            GamePageNavigator.combine_page_evidence("unknown", "profile", 0.80),
            "profile",
        )
        self.assertEqual(
            GamePageNavigator.combine_page_evidence("home", "support_menu", 0.60),
            "home",
        )
        self.assertEqual(
            GamePageNavigator.combine_page_evidence("profile", "home_menu", 0.9774),
            "profile",
        )
        self.assertEqual(
            GamePageNavigator.combine_page_evidence("character_list", "home_menu", 0.98),
            "character_list",
        )
        self.assertEqual(
            GamePageNavigator.combine_page_evidence(
                "training_character_select",
                "home_menu",
                0.9486,
            ),
            "training_character_select",
        )

    def _navigator(self, pages: list[str], clicks: FakeNavigationExecutor):
        iterator = iter(pages)
        return GamePageNavigator(
            backend=None,
            click_executor=clicks,
            ocr_engine=None,
            screenshots_dir="unused",
            max_unknown_probes=3,
            observer=lambda: ObservedPage(next(iterator), "", ""),
            sleep=lambda _seconds: None,
        )

    def test_navigation_to_profile_closes_detail_and_menu_layers(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(
            ["support_card_detail", "support_card_list", "support_menu", "home", "home_menu", "profile"],
            clicks,
        )
        result = navigator.goto_profile()
        self.assertEqual(result.page, "profile")
        self.assertEqual(
            [action for action, _page in clicks.clicks],
            [
                "navigation.detail.close",
                "navigation.support_list.back",
                "navigation.support_menu.home",
                "navigation.home.open_menu",
                "navigation.menu.open_profile",
            ],
        )

    def test_navigation_waits_for_explicit_loading_page_before_acting(self) -> None:
        clicks = FakeNavigationExecutor()
        observations = iter(
            [
                ObservedPage("home_menu", "NOWLoading..", "loading.png"),
                ObservedPage("home_menu", "ホーム メニュー 育成", "ready.png"),
            ]
        )
        sleeps: list[float] = []
        navigator = GamePageNavigator(
            backend=None,
            click_executor=clicks,
            ocr_engine=None,
            screenshots_dir="unused",
            observer=lambda: next(observations),
            sleep=sleeps.append,
            loading_timeout_seconds=1.0,
            loading_poll_interval_seconds=0.0,
        )

        result = navigator.goto_home()

        self.assertEqual(result.image_path, "ready.png")
        self.assertEqual(sleeps, [0.0])
        self.assertEqual(clicks.clicks, [])

    def test_navigation_runs_scenario_then_default_character_to_inheritance_page(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(
            [
                "training_preparation",
                "home_menu",
                "home_menu",
                "scenario_select",
                "training_character_select",
                "inheritance_formation",
            ],
            clicks,
        )
        self.assertEqual(navigator.goto_home().page, "home_menu")
        self.assertEqual(navigator.goto_inheritance_formation().page, "inheritance_formation")
        self.assertEqual(
            [action for action, _page in clicks.clicks],
            [
                "navigation.training_preparation.home",
                "navigation.home_menu.open_training",
                "navigation.scenario_select.next",
                "navigation.training_character_select.next",
            ],
        )

    def test_navigation_home_accepts_open_side_menu_as_home_without_extra_click(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(["home_menu"], clicks)
        self.assertEqual(navigator.goto_home().page, "home_menu")
        self.assertEqual(clicks.clicks, [])

    def test_navigation_home_from_profile_clicks_bottom_home_button(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(["profile", "home_menu"], clicks)

        self.assertEqual(navigator.goto_home().page, "home_menu")
        self.assertEqual(
            clicks.clicks,
            [("navigation.profile.home", "profile")],
        )

    def test_navigation_home_leaves_inheritance_formation_when_factor_panel_hides_menu(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(["inheritance_formation", "home_menu"], clicks)
        self.assertEqual(navigator.goto_home().page, "home_menu")
        self.assertEqual(
            clicks.clicks,
            [("navigation.inheritance_formation.home", "inheritance_formation")],
        )

    def test_navigation_to_support_list_uses_formation_route(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(
            ["profile", "home_menu", "training_menu", "support_menu", "support_card_list"],
            clicks,
        )
        self.assertEqual(navigator.goto_support_list().page, "support_card_list")
        self.assertEqual(
            [action for action, _page in clicks.clicks],
            [
                "navigation.profile.home",
                "navigation.home_menu.open_formation",
                "navigation.training.open_support",
                "navigation.support.open_list",
            ],
        )

    def test_navigation_to_character_list_uses_uma_list_route(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(
            ["profile", "home_menu", "training_menu", "training_uma_menu", "character_list"],
            clicks,
        )
        self.assertEqual(navigator.goto_character_list().page, "character_list")
        self.assertEqual(
            [action for action, _page in clicks.clicks],
            [
                "navigation.profile.home",
                "navigation.home_menu.open_formation",
                "navigation.training.open_uma",
                "navigation.training_uma.open_list",
            ],
        )

    def test_navigation_to_hall_list_uses_hall_menu_route(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(
            ["profile", "home_menu", "training_menu", "hall_menu", "hall_list"],
            clicks,
        )
        self.assertEqual(navigator.goto_hall_list().page, "hall_list")
        self.assertEqual(
            [action for action, _page in clicks.clicks],
            [
                "navigation.profile.home",
                "navigation.home_menu.open_formation",
                "navigation.training.open_hall",
                "navigation.hall_menu.open_list",
            ],
        )

    def test_unknown_page_is_retried_before_stopping(self) -> None:
        clicks = FakeNavigationExecutor()
        navigator = self._navigator(["unknown", "unknown", "unknown"], clicks)
        with self.assertRaisesRegex(NavigationError, "连续 3 次无法识别"):
            navigator.goto_profile()
        self.assertEqual(clicks.clicks, [])


if __name__ == "__main__":
    unittest.main()
