from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable


def compact_ocr_text(lines: Iterable[str]) -> str:
    text = "".join(unicodedata.normalize("NFKC", str(line)) for line in lines)
    return re.sub(r"\s+", "", text)


def normalize_ocr_marks(text: str) -> str:
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    for dash in ("‐", "‑", "‒", "–", "—", "―", "−", "-"):
        compact = compact.replace(dash, "ー")
    return compact


def is_profile_page_text(text: str) -> bool:
    """Recognize the trainer profile page despite a noisy/glued trainer ID."""

    normalized = normalize_ocr_marks(text)
    if "プロフィール" not in normalized:
        return False
    folded = normalized.casefold()
    if any(
        mark in folded
        for mark in (
            "トレーナーid",
            "トレーナー1d",
            "所属サークル",
            "所サークル",
            "進行状況",
            "名鑑lv",
            "名elv",
            "代表ウマ娘",
            "育成サポート",
            "コメント",
        )
    ):
        return True
    return bool(re.search(r"(?<!\d)\d{9}(?!\d)", normalized))


def is_training_character_select_fallback_text(text: str) -> bool:
    """Recognize the uma selection screen when its animated title is obscured."""

    normalized = normalize_ocr_marks(text)
    if "サポート編成" in normalized or "継承ウマ娘選" in normalized:
        return False
    return (
        "育成情報" in normalized
        and "詳細" in normalized
        and any(mark in normalized for mark in ("絞り込み", "校り込み", "り込み"))
        and any(
            mark in normalized
            for mark in ("降順", "昇順", "デフォルト", "超おすすめ", "おすすめ", "シナリオリンク")
        )
    )
