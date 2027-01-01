from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


SYMBOL_INPUT_SIZE = 28
SYMBOL_CLASSES = ("none", "○", "◎", "×")


@dataclass(frozen=True, slots=True)
class SymbolCropQuality:
    edge_contact: bool
    ink_height: int
    ink_width: int


def dominant_background(pixels: np.ndarray) -> np.ndarray:
    """Estimate the dominant flat background color without relying on borders."""

    quantized = np.clip((pixels // 8).astype(np.int32), 0, 31)
    keys = (
        (quantized[:, :, 0] << 10)
        | (quantized[:, :, 1] << 5)
        | quantized[:, :, 2]
    )
    counts = np.bincount(keys.ravel())
    mode_key = int(counts.argmax())
    return np.median(pixels[keys == mode_key], axis=0)


def preprocess_symbol_tail(image: np.ndarray) -> tuple[np.ndarray, SymbolCropQuality]:
    """Normalize the rightmost glyph of a skill-name row for ONNX inference.

    The preprocessing is intentionally limited to deterministic background
    separation, unrelated UI-bar removal and gaps that are much larger than
    character spacing.  It never uses OCR text or target-skill information.
    """

    array = np.asarray(image)
    if array.size == 0:
        empty = np.zeros(SYMBOL_INPUT_SIZE * SYMBOL_INPUT_SIZE, dtype=np.float32)
        return empty, SymbolCropQuality(False, 0, 0)
    if array.ndim == 2:
        rgb = np.repeat(array[:, :, None], 3, axis=2)
    else:
        rgb = array[:, :, :3]
    pixels = rgb.astype(np.float32)
    background = dominant_background(pixels)
    distance = np.max(np.abs(pixels - background), axis=2)
    peak = float(np.percentile(distance, 99.5))
    empty = np.zeros(SYMBOL_INPUT_SIZE * SYMBOL_INPUT_SIZE, dtype=np.float32)
    if peak < 8.0:
        return empty, SymbolCropQuality(False, 0, 0)

    normalized = np.clip(
        (distance - 3.0) / max(peak - 3.0, 1.0),
        0.0,
        1.0,
    )
    mask = normalized >= 0.28
    # Horizontal UI borders can occupy nearly a full row.  They are unrelated
    # to the skill text and must not expand the glyph bounding box.
    full_width_rows = mask.mean(axis=1) >= 0.72
    if full_width_rows.any():
        mask[full_width_rows] = False
        normalized[full_width_rows] = 0.0

    # Sparkles or unrelated glyphs far to the right are separated from the
    # name by a gap much wider than normal Japanese character spacing.
    column_has_ink = mask.any(axis=0)
    width = len(column_has_ink)
    minimum_gap = max(10, int(round(width * 0.08)))
    run_start = 0
    while run_start < width:
        while run_start < width and column_has_ink[run_start]:
            run_start += 1
        gap_end = run_start
        while gap_end < width and not column_has_ink[gap_end]:
            gap_end += 1
        if (
            gap_end - run_start >= minimum_gap
            and run_start > 0
            and gap_end < width
        ):
            left_ink = int(mask[:, :run_start].sum())
            right_ink = int(mask[:, gap_end:].sum())
            if left_ink >= 4 and left_ink >= right_ink * 2:
                mask[:, gap_end:] = False
                normalized[:, gap_end:] = 0.0
                break
        run_start = gap_end

    ys, xs = np.where(mask)
    if len(xs) < 4:
        return empty, SymbolCropQuality(False, 0, 0)
    left, right = int(xs.min()), int(xs.max())
    top, bottom = int(ys.min()), int(ys.max())
    ink_height = max(1, bottom - top + 1)
    ink_width = max(1, right - left + 1)
    edge_contact = bool(right >= array.shape[1] - 1 and mask[:, -1].sum() >= 2)
    tail_width = max(4, int(round(ink_height * 1.35)))
    tail_left = max(left, right - tail_width + 1)
    tail = normalized[top : bottom + 1, tail_left : right + 1]
    side = max(ink_height, tail.shape[1])
    canvas = np.zeros((side, side), dtype=np.float32)
    x_offset = side - tail.shape[1]
    canvas[: tail.shape[0], x_offset : x_offset + tail.shape[1]] = tail
    interpolation = (
        cv2.INTER_AREA
        if canvas.shape[0] > SYMBOL_INPUT_SIZE
        else cv2.INTER_CUBIC
    )
    resized = cv2.resize(
        canvas,
        (SYMBOL_INPUT_SIZE, SYMBOL_INPUT_SIZE),
        interpolation=interpolation,
    )
    vector = np.clip(resized, 0.0, 1.0).reshape(-1).astype(np.float32)
    return vector, SymbolCropQuality(edge_contact, ink_height, ink_width)
