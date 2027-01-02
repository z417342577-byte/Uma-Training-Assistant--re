from __future__ import annotations

import unittest
from types import SimpleNamespace

from uma_assistant.devices.base import CapturedViewport
from uma_assistant.workflows.page_contracts import PageKind
from uma_assistant.workflows.task_page_classifier import (
    TaskPageClassifier,
    hot_spring_ocr_confirmed,
    is_hot_spring_event_text,
)
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


def _observation(
    text: str,
    *,
    anchor_kind: str = "",
    visual_page: str = "",
    visual_score: float = 0.95,
    ocr_page_hint: str = "",
) -> TaskScreenObservation:
    anchor_hit = None
    if anchor_kind:
        anchor_hit = SimpleNamespace(
            anchor=SimpleNamespace(key=anchor_kind, page_kind=anchor_kind),
            match=SimpleNamespace(score=0.98),
        )
    visual = (
        SimpleNamespace(page=visual_page, score=visual_score)
        if visual_page
        else None
    )
    return TaskScreenObservation(
        captured=CapturedViewport(16, 9, 64, "BGRA", bytes(16 * 9 * 4)),
        bgr=None,
        image_path="",
        ocr=None,
        ocr_text=text,
        ocr_page_hint=ocr_page_hint,
        ocr_error="",
        visual=visual,
        anchor_hit=anchor_hit,
        retained_image=False,
        duration_ms=0,
    )


class TaskPageClassifierTests(unittest.TestCase):
    def test_anchor_hit_has_priority(self) -> None:
        result = TaskPageClassifier().classify(
            _observation(
                "任意の OCR テキスト",
                anchor_kind=PageKind.ALARM_FAILURE,
            )
        )
        self.assertEqual(result.page_kind, PageKind.ALARM_FAILURE)
        self.assertEqual(result.source, "anchor")
        self.assertEqual(result.confidence, 0.98)

    def test_visual_hint_is_used_before_ocr(self) -> None:
        result = TaskPageClassifier().classify(
            _observation("", visual_page=PageKind.UMA_DETAIL)
        )
        self.assertEqual(result.page_kind, PageKind.UMA_DETAIL)
        self.assertEqual(result.source, "visual")

    def test_low_confidence_visual_page_falls_back_to_ocr(self) -> None:
        result = TaskPageClassifier().classify(
            _observation(
                "獲得二つ名 今後このポップアップを表示しない",
                visual_page=PageKind.TRAINING_MAIN,
                visual_score=0.6267,
            )
        )

        self.assertEqual(result.page_kind, PageKind.TITLE_POPUP)
        self.assertEqual(result.source, "ocr")

    def test_profile_ocr_is_not_misclassified_as_home_menu(self) -> None:
        result = TaskPageClassifier().classify(
            _observation(
                "プロフィール 雲の早くオタク トレーナー名刺 進行状況 コメント "
                "7289801480 さいぶちの宿 プロフィール/トレーナー名刺 持ち物/変換",
                visual_page=PageKind.HOME_MENU,
                visual_score=0.9767,
            )
        )
        self.assertFalse(result.known)
        self.assertEqual(result.page_kind, "")

    def test_profile_hint_is_not_misclassified_as_home_menu(self) -> None:
        result = TaskPageClassifier().classify(
            _observation(
                "",
                visual_page=PageKind.HOME_MENU,
                visual_score=0.9767,
                ocr_page_hint="profile",
            )
        )
        self.assertFalse(result.known)
        self.assertEqual(result.page_kind, "")

    def test_training_character_select_ocr_wins_over_home_menu_visual(self) -> None:
        result = TaskPageClassifier().classify(
            _observation(
                "育成ウマ観選択 育成情報 詳細 校り込み:OFF 降順 おすすめ "
                "プロフィール/トレーナー名刺 ウマ娘名鑑 アイテムリクエスト",
                visual_page=PageKind.HOME_MENU,
                visual_score=0.9767,
            )
        )
        self.assertEqual(result.page_kind, PageKind.TRAINING_CHARACTER_SELECT)
        self.assertEqual(result.source, "ocr")

    def test_visual_score_above_threshold_is_still_accepted(self) -> None:
        result = TaskPageClassifier().classify(
            _observation(
                "",
                visual_page=PageKind.TRAINING_MAIN,
                visual_score=0.8134,
            )
        )

        self.assertEqual(result.page_kind, PageKind.TRAINING_MAIN)
        self.assertEqual(result.source, "visual")

    def test_hot_spring_ocr_confirmation_requires_title_and_skip(self) -> None:
        self.assertTrue(
            hot_spring_ocr_confirmed(
                _observation("挑戦終了温泉旅行SKIPOFF温泉旅行")
            )
        )
        self.assertTrue(is_hot_spring_event_text("温泉旅行 SKIP ON"))
        self.assertFalse(
            hot_spring_ocr_confirmed(
                _observation("育成ウマ娘イベント武者震いおまかせ中呼び止める")
            )
        )
        self.assertFalse(hot_spring_ocr_confirmed(_observation("温泉旅行")))

    def test_opening_fast_forward_visual_anchor_maps_to_story_substate(self) -> None:
        result = TaskPageClassifier().classify(
            _observation("", visual_page=PageKind.TRAINING_OPENING_SKIP)
        )
        self.assertEqual(result.page_kind, PageKind.TRAINING_OPENING_SKIP)
        self.assertEqual(result.source, "visual")
        self.assertEqual(result.substate, "story")

    def test_representative_ocr_pages(self) -> None:
        cases = [
            ("シナリオ選択次へ", PageKind.SCENARIO_SELECT),
            ("育成ウマ娘選析次へ", PageKind.TRAINING_CHARACTER_SELECT),
            ("育成ウマ観選択次へ", PageKind.TRAINING_CHARACTER_SELECT),
            (
                "持ち物変換育成情報詳細校り込みOFF降順戻るウマ娘名鑑アイテムリクエスト",
                PageKind.TRAINING_CHARACTER_SELECT,
            ),
            (
                "サポート編成育成情報詳細絞り込みおすすめ",
                PageKind.SUPPORT_CONFIRMATION,
            ),
            (
                "継承ウマ娘選択1人目2人目因子一覧絞り込みおすすめ詳細次へ",
                PageKind.INHERITANCE_FORMATION,
            ),
            ("サポート編成育成開始", PageKind.SUPPORT_CONFIRMATION),
            ("継承ウマ娘選析前回育成時の編成", PageKind.INHERITANCE_FORMATION),
            ("最終確認トレーナーアビリティ自動設定OFF", PageKind.FINAL_CONFIRM),
            ("最終確認トレーナーアビリティ発動自動設定ON", PageKind.FINAL_CONFIRM),
            ("自動発動設定対象アヒリティ時間設定", PageKind.TRAINER_ABILITY_SETTINGS),
            ("TPが10足りません回復しますか回復する", PageKind.TP_SHORTAGE_PROMPT),
            ("TP回復タフネス30所持数1197TP回復量30", PageKind.TP_RECOVERY_LIST),
            ("TP回復タフネス30飲んで元気を取り戻そう", PageKind.TP_QUANTITY_CONFIRM),
            ("まし時計を使用してコンティニューしますか", PageKind.ALARM_DIALOG),
            ("育成を完了してよろしいですか因子を指定して完了", PageKind.COMPLETION_CONFIRM),
            ("育成完了確認スキル育成完了", PageKind.COMPLETION_CONFIRM),
            ("因子指定確認指定した因子を確定で獲得します", PageKind.FACTOR_CONFIRM),
            ("因子選択指定したい因子基礎能力因子適性因子", PageKind.FACTOR_SELECTION),
            ("覚醒スキル進化選択スキルの進化を選択してください", PageKind.AWAKENING_SELECTION),
            ("シナリオスキル進化選択スキルの進化を選択してください", PageKind.AWAKENING_SELECTION),
            ("スキル進化確認スキルの進化を決定してよろしいですか", PageKind.AWAKENING_CONFIRM),
            ("因子選択確認再獲得因子6この因子で確定してよろしいですか", PageKind.REGAINED_FACTOR_SELECTION),
            ("スキル獲得説明省略OFFスキルPt792", PageKind.SKILL_SELECTION),
            (
                "獲得スキルセット選択一括獲得するスキルセットを選択してくださいスキルセット1一括獲得",
                PageKind.SKILL_SET_SELECTION,
            ),
            (
                "一括獲得確認獲得スキルを変更できますスキルPt400決定",
                PageKind.SKILL_SET_ACQUIRE_CONFIRM,
            ),
            ("スキル獲得確認以上のスキルを獲得しますか", PageKind.SKILL_ACQUIRE_CONFIRM),
            ("スキル獲得完了スキルを獲得しました閉じる", PageKind.SKILL_ACQUIRE_COMPLETE),
            ("ウマ娘詳細ステータス", PageKind.UMA_DETAIL),
            ("獲得ニつ名今後このポップアップを表示しない", PageKind.TITLE_POPUP),
            ("育成ランク評価点50,701RANK", PageKind.RESULT_REWARD),
            ("主な優勝評価点50701次へ", PageKind.RESULT_REWARD),
            ("親愛度ランク総獲得ファン数", PageKind.RESULT_REWARD),
            ("獲得イベントPtイベント報酬", PageKind.EVENT_REWARD),
            ("イベント追加報酬x525次へ", PageKind.EVENT_REWARD),
            ("ホームへ育成完了もうー度育成する", PageKind.COMPLETION_POPUP),
            ("特定のイベントを短縮しますかすべてのイベントを短縮", PageKind.TRAINING_OPENING_SKIP),
            ("マイローテ呼び出し確認このマイローテを呼び出します", PageKind.RACE_SCHEDULE_RECALL_CONFIRM),
            ("マイローテを呼び出しました閉じる", PageKind.RACE_SCHEDULE_RECALL_CONFIRM),
            ("おまかせ育成プランを選択してください開始", PageKind.AUTO_PLAN_DIALOG),
            ("ジュニア級おまかせトレーニング", PageKind.TRAINING_MAIN),
            ("おかせ中育成呼び止める", PageKind.TRAINING_MAIN),
            ("スキル進化TAP育成", PageKind.EVOLUTION_RESULT_ANIMATION),
            ("挑戦終了温泉旅行SKIPOFF温泉旅行", PageKind.HOT_SPRING_EVENT),
        ]
        classifier = TaskPageClassifier()
        for text, expected in cases:
            with self.subTest(text=text):
                result = classifier.classify(_observation(text))
                self.assertTrue(result.known)
                self.assertEqual(result.page_kind, expected)

    def test_substates_are_preserved(self) -> None:
        classifier = TaskPageClassifier()
        self.assertEqual(
            classifier.classify(
                _observation("特定のイベントを短縮しますか")
            ).substate,
            "event_shortening",
        )
        self.assertEqual(
            classifier.classify(
                _observation("おまかせ中育成呼び止める")
            ).substate,
            "auto_running",
        )
        self.assertEqual(
            classifier.classify(
                _observation("因子選択確認再獲得因子6")
            ).substate,
            "confirm",
        )
        self.assertEqual(
            classifier.classify(
                _observation("シナリオスキル進化選択")
            ).substate,
            "scenario",
        )
        self.assertEqual(
            classifier.classify(
                _observation("覚醒スキル進化選択")
            ).substate,
            "character",
        )

    def test_reward_pages_get_distinct_substates_for_sequential_advance(self) -> None:
        classifier = TaskPageClassifier()
        cases = [
            ("育成ランク評価点50,701RANK", PageKind.RESULT_REWARD, "rank_reveal"),
            ("主な優勝評価点50701次へ", PageKind.RESULT_REWARD, "summary"),
            ("親愛度ランク総獲得ファン数", PageKind.RESULT_REWARD, "fans"),
            ("獲得アイテム次へ", PageKind.RESULT_REWARD, "items"),
            ("獲得イベントPt報酬すべての報酬を獲得しました", PageKind.EVENT_REWARD, "event_points"),
            ("イベント追加報酬x525次へ", PageKind.EVENT_REWARD, "reward_popup"),
        ]
        for text, expected_kind, expected_substate in cases:
            with self.subTest(text=text):
                result = classifier.classify(_observation(text))
                self.assertEqual(result.page_kind, expected_kind)
                self.assertEqual(result.substate, expected_substate)

    def test_unknown_page_is_not_guessed(self) -> None:
        result = TaskPageClassifier().classify(_observation("未知の画面"))
        self.assertFalse(result.known)
        self.assertEqual(result.source, "unknown")


if __name__ == "__main__":
    unittest.main()
