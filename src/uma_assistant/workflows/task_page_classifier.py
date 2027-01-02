from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from uma_assistant.recognition.uma_text_rules import (
    is_profile_page_text,
    is_training_character_select_fallback_text,
)
from uma_assistant.workflows.page_contracts import PageKind
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


TASK_PAGE_KINDS = {
    value
    for name, value in vars(PageKind).items()
    if name.isupper() and isinstance(value, str)
}


@dataclass(frozen=True, slots=True)
class PageClassification:
    page_kind: str
    confidence: float = 0.0
    source: str = "unknown"
    evidence: tuple[str, ...] = ()
    substate: str = ""

    @property
    def known(self) -> bool:
        return self.page_kind in TASK_PAGE_KINDS

    @property
    def stabilized_page_kind(self) -> str:
        return self.page_kind if self.known else ""


def match_key(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    for dash in ("‐", "‑", "‒", "–", "—", "―", "−", "-"):
        text = text.replace(dash, "ー")
    return re.sub(r"[\s_・,，。、:：;；!?！？()（）「」『』【】\[\]/\\]+", "", text)


def is_hot_spring_event_text(value: object) -> bool:
    key = match_key(value)
    return "温泉旅行" in key and "skip" in key


def hot_spring_ocr_confirmed(observation: Any) -> bool:
    """Require the hot-spring title and SKIP control in OCR, not only a template."""

    parts = [str(getattr(observation, "ocr_text", "") or "")]
    ocr = getattr(observation, "ocr", None)
    lines = getattr(ocr, "lines", ()) if ocr is not None else ()
    for line in lines or ():
        parts.append(str(getattr(line, "text", "") or ""))
    return is_hot_spring_event_text("".join(parts))


class TaskPageClassifier:
    """Map one typed screen observation to a stable multi-round page kind."""

    MIN_VISUAL_PAGE_SCORE = 0.80

    def classify(self, observation: TaskScreenObservation) -> PageClassification:
        anchor_kind = observation.anchor_page_kind
        if anchor_kind:
            hit = observation.anchor_hit
            score = float(hit.match.score) if hit is not None else 0.0
            return PageClassification(
                anchor_kind,
                confidence=score,
                source="anchor",
                evidence=(
                    f"anchor:{hit.anchor.key}" if hit is not None else "anchor",
                ),
            )

        hint = str(observation.ocr_page_hint or "").strip()
        hint_map = {
            "home": PageKind.HOME,
            "home_menu": PageKind.HOME_MENU,
            "scenario_select": PageKind.SCENARIO_SELECT,
            "training_character_select": PageKind.TRAINING_CHARACTER_SELECT,
            "inheritance_formation": PageKind.INHERITANCE_FORMATION,
            "training_preparation": PageKind.TRAINING_PREPARATION,
        }
        key = match_key(observation.ocr_text)
        ocr_classified = self._classify_ocr(key)
        profile_like = hint == "profile" or is_profile_page_text(key)
        if profile_like:
            # Profile is a navigation-only page, not a TaskPageKind. Returning
            # unknown prevents the persistent side-menu template from turning
            # it into a false HOME_MENU observation.
            return PageClassification("", 0.0, "unknown")

        visual_page = str(getattr(observation.visual, "page", "") or "")
        if visual_page in TASK_PAGE_KINDS:
            score = float(getattr(observation.visual, "score", 0.0) or 0.0)
            if score >= self.MIN_VISUAL_PAGE_SCORE:
                alternative = ocr_classified
                if (
                    alternative is None
                    and hint in hint_map
                    and hint not in {"home", "home_menu"}
                ):
                    alternative = PageClassification(
                        hint_map[hint],
                        confidence=0.5,
                        source="ocr_hint",
                        evidence=(f"ocr_hint:{hint}",),
                    )
                # The persistent right-side menu makes the profile and training
                # character screens visually match home_menu. Prefer explicit
                # OCR evidence over that ambiguous home_menu visual match.
                if not (
                    visual_page == PageKind.HOME_MENU
                    and alternative is not None
                    and alternative.page_kind != PageKind.HOME_MENU
                ):
                    substate = (
                        "story"
                        if visual_page == PageKind.TRAINING_OPENING_SKIP
                        else ""
                    )
                    return PageClassification(
                        visual_page,
                        confidence=score,
                        source="visual",
                        evidence=(f"visual:{visual_page}",),
                        substate=substate,
                    )

        if ocr_classified is not None:
            return ocr_classified
        if hint in hint_map:
            return PageClassification(
                hint_map[hint],
                confidence=0.5,
                source="ocr_hint",
                evidence=(f"ocr_hint:{hint}",),
            )
        return PageClassification("", 0.0, "unknown")

    @staticmethod
    def _result(
        page_kind: str,
        *evidence: str,
        substate: str = "",
        confidence: float = 0.82,
    ) -> PageClassification:
        return PageClassification(
            page_kind,
            confidence=confidence,
            source="ocr",
            evidence=tuple(evidence),
            substate=substate,
        )

    def _classify_ocr(self, key: str) -> PageClassification | None:
        if not key:
            return None

        if is_hot_spring_event_text(key):
            return self._result(
                PageKind.HOT_SPRING_EVENT,
                "温泉旅行",
                "skip_control",
            )

        if ("もう" in key and "育成する" in key) or (
            "ホームへ" in key and "育成完了" in key
        ):
            return self._result(
                PageKind.COMPLETION_POPUP,
                "もう度育成する",
                "ホムへ",
            )

        if "tap" in key and "スキ" in key:
            return self._result(
                PageKind.EVOLUTION_RESULT_ANIMATION,
                "tap",
                "スキル",
            )

        if "イベント" in key and "追加報酬" in key:
            return self._result(
                PageKind.EVENT_REWARD,
                "イベント追加報酬",
                substate="reward_popup",
            )
        if "イベント報" in key and "報酬" in key:
            return self._result(
                PageKind.EVENT_REWARD,
                "イベント報酬",
                substate=(
                    "event_points"
                    if "獲得イベントpt" in key or "すべての報酬" in key
                    else "reward_popup"
                ),
            )
        if "獲得イベントpt" in key or (
            "イベント" in key and "報酬" in key and "報酬一覧" in key
        ):
            return self._result(
                PageKind.EVENT_REWARD,
                "獲得イベントpt",
                substate="event_points",
            )

        if "ウマ娘詳細" in key:
            return self._result(PageKind.UMA_DETAIL, "ウマ娘詳細")
        if "獲得二つ名" in key or "獲得ニつ名" in key or (
            "つ名" in key and "今後このポップアップ" in key
        ):
            return self._result(PageKind.TITLE_POPUP, "獲得二つ名")

        if (
            "親愛度ランク" in key
            or "総獲得ファン数" in key
            or "獲得アイテム" in key
            or "クラシック三冠" in key
            or ("評価点" in key and "rank" in key)
            or ("評価点" in key and "主な優勝" in key)
        ):
            if "親愛度ランク" in key or "総獲得ファン数" in key:
                substate = "fans"
            elif "獲得アイテム" in key:
                substate = "items"
            elif (
                "クラシック三冠" in key
                or "シニア三冠" in key
                or "主な優勝" in key
            ):
                substate = "summary"
            elif "評価点" in key and "rank" in key:
                substate = "rank_reveal"
            else:
                substate = ""
            return self._result(
                PageKind.RESULT_REWARD,
                "result_reward",
                substate=substate,
            )

        if "育成を完了してよろしいですか" in key or "因子を指定して完了" in key:
            return self._result(
                PageKind.COMPLETION_CONFIRM,
                "育成を完了してよろしいですか",
                substate="choice",
            )
        if "育成完了確認" in key:
            return self._result(
                PageKind.COMPLETION_CONFIRM,
                "育成完了確認",
                substate="main",
            )

        if "まし時計を使用して" in key or "コンティニューはあと" in key:
            return self._result(PageKind.ALARM_DIALOG, "コンティニュー確認")
        if "発動ス" in key and "人気" in key:
            return self._result(PageKind.ALARM_FAILURE, "レース結果")

        if "自動発動設定" in key and "対象ア" in key:
            return self._result(
                PageKind.TRAINER_ABILITY_SETTINGS,
                "自動発動設定",
                "対象アビリティ",
            )
        if "最終確認" in key and (
            ("トレーナー" in key and ("自動設定" in key or "育成開始" in key))
            or "育成開始" in key
        ):
            return self._result(PageKind.FINAL_CONFIRM, "最終確認")

        if "おまかせ育成" in key and "プランを選" in key:
            return self._result(PageKind.AUTO_PLAN_DIALOG, "おまかせ育成プラン")
        if (
            "おまかせ中" in key
            or "おかせ中" in key
            or "おまかせ育成を開始" in key
            or "呼び止める" in key
        ) and "育成" in key:
            return self._result(
                PageKind.TRAINING_MAIN,
                "おまかせ中",
                substate="auto_running",
            )
        if "おまかせ" in key and ("トレーニング" in key or "ジュニア級" in key):
            return self._result(
                PageKind.TRAINING_MAIN,
                "おまかせ",
                "トレーニング",
                substate="before_auto",
            )

        if "特定のイベントを短縮" in key or "すべてのイベントを短縮" in key:
            return self._result(
                PageKind.TRAINING_OPENING_SKIP,
                "イベント短縮",
                substate="event_shortening",
            )
        if (
            ("マイローテ呼び出し確認" in key or "このマイローテを呼び出" in key)
        ):
            return self._result(
                PageKind.RACE_SCHEDULE_RECALL_CONFIRM,
                "マイローテ呼び出し確認",
                substate="confirm",
            )
        if "マイローテを呼び出しました" in key or (
            "レース予約完了" in key and "閉じる" in key
        ):
            return self._result(
                PageKind.RACE_SCHEDULE_RECALL_CONFIRM,
                "マイローテを呼び出しました",
                substate="complete",
            )

        if "シナリオ選択" in key:
            return self._result(PageKind.SCENARIO_SELECT, "シナリオ選択")
        if re.search(r"育成ウマ.{0,2}選", key):
            return self._result(PageKind.TRAINING_CHARACTER_SELECT, "育成ウマ娘選択")
        if "サポート編成" in key:
            return self._result(PageKind.SUPPORT_CONFIRMATION, "サポート編成")
        if (
            "継承ウマ娘選" in key
            or "編成保存呼び出し" in key
            or "前回育成時の編成" in key
        ):
            return self._result(PageKind.INHERITANCE_FORMATION, "継承ウマ娘選択")
        if is_training_character_select_fallback_text(key):
            return self._result(
                PageKind.TRAINING_CHARACTER_SELECT,
                "育成ウマ娘選択",
                "育成情報/詳細/絞り込み",
            )

        if "因子指定確認" in key:
            return self._result(PageKind.FACTOR_CONFIRM, "因子指定確認")
        if "指定したい因子" in key or (
            "基礎能力因子" in key and "適性因子" in key
        ):
            return self._result(PageKind.FACTOR_SELECTION, "因子選択")

        if "スキル進化確認" in key or "スキルの進化を決定してよろしいですか" in key:
            return self._result(PageKind.AWAKENING_CONFIRM, "スキル進化確認")
        if "シナリオスキル進化" in key and "選" in key:
            return self._result(
                PageKind.AWAKENING_SELECTION,
                "シナリオスキル進化選択",
                substate="scenario",
            )
        if "覚醒スキル進化" in key and "選" in key:
            return self._result(
                PageKind.AWAKENING_SELECTION,
                "覚醒スキル進化選択",
                substate="character",
            )
        if "スキルの進化を選択してください" in key:
            return self._result(
                PageKind.AWAKENING_SELECTION,
                "スキルの進化を選択してください",
            )

        if (
            "再獲得因子" in key
            or "獲得する因子を選択してください" in key
            or "因子選択確認" in key
        ):
            substate = (
                "confirm"
                if "因子選択確認" in key or "この因子で確定してよろしいですか" in key
                else "selection"
            )
            return self._result(
                PageKind.REGAINED_FACTOR_SELECTION,
                "再獲得因子",
                substate=substate,
            )

        if "一括獲得確認" in key or (
            "一括獲得" in key and "獲得スキルを変更できます" in key
        ):
            return self._result(PageKind.SKILL_SET_ACQUIRE_CONFIRM, "一括獲得確認")
        if "獲得スキルセット選択" in key or "一括獲得するスキルセットを選択してください" in key:
            return self._result(PageKind.SKILL_SET_SELECTION, "獲得スキルセット選択")
        if "スキル獲得確認" in key or "以上のスキルを獲得しますか" in key:
            return self._result(PageKind.SKILL_ACQUIRE_CONFIRM, "スキル獲得確認")
        if "スキル獲得完了" in key or "スキルを獲得しました" in key:
            return self._result(PageKind.SKILL_ACQUIRE_COMPLETE, "スキル獲得完了")
        if "説明省略" in key or (
            "スキル獲得" in key and "スキルフィルター" in key and "スキルpt" in key
        ):
            return self._result(PageKind.SKILL_SELECTION, "スキル獲得")

        if "tpが10足りません" in key or "イベントブーストを使用する場合は" in key:
            return self._result(PageKind.TP_SHORTAGE_PROMPT, "TP不足")
        if "飲んで元気を取り戻" in key:
            return self._result(PageKind.TP_QUANTITY_CONFIRM, "TP回復数量確認")
        if "tp回復" in key and "タフネス30" in key and "所持数" in key:
            return self._result(PageKind.TP_RECOVERY_LIST, "TP回復一覧")

        if (
            ("いらっしゃ" in key or "らっしゃ" in key)
            and ("トレセン軒" in key or "トレセン野" in key)
            and "リクエスト" in key
        ):
            return self._result(
                PageKind.TRAINING_OPENING_SKIP,
                "育成開始剧情",
                substate="story",
            )
        return None
