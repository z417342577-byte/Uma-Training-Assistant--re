from __future__ import annotations

import re
import unicodedata


LOADING_MARKERS = (
    "nowloading",
    "loading",
    "connecting",
    "接続中",
    "通信中",
    "読み込み中",
    "読み込中",
    "ローディング",
)


def _compact_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s_・.,，。:：;；!?！？()（）「」『』【】\[\]/\\-]+", "", text)


def is_loading_text(value: object) -> bool:
    """Return whether OCR text describes a transient game loading screen."""

    compact = _compact_text(value)
    return any(marker in compact for marker in LOADING_MARKERS)
