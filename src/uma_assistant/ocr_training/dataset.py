from __future__ import annotations

import hashlib
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from uma_assistant.ocr_worker.symbol_preprocess import (
    SYMBOL_CLASSES,
    dominant_background,
    preprocess_symbol_tail,
)


def _tight_crop(image: Image.Image) -> Image.Image:
    rgb = np.asarray(image.convert("RGB"))
    background = dominant_background(rgb.astype(np.float32))
    distance = np.max(np.abs(rgb.astype(np.float32) - background), axis=2)
    mask = distance >= 12.0
    ys, xs = np.where(mask)
    if not len(xs):
        return image
    pad = 2
    left = max(0, int(xs.min()) - pad)
    right = min(image.width, int(xs.max()) + pad + 1)
    top = max(0, int(ys.min()) - pad)
    bottom = min(image.height, int(ys.max()) + pad + 1)
    return image.crop((left, top, right, bottom))


def _seed_from(value: str) -> int:
    return int.from_bytes(hashlib.sha256(value.encode("utf-8")).digest()[:8], "little")


def symbol_class_for_name(name: str) -> int:
    if name.endswith("○"):
        return 1
    if name.endswith("◎"):
        return 2
    if name.endswith("×"):
        return 3
    return 0


def render_symbol_sample(name: str, rng: random.Random, font_path: Path, *, jitter: bool = True) -> np.ndarray:
    size = rng.randint(18, 44)
    font = ImageFont.truetype(str(font_path), size=size)
    background = rng.choice(
        (
            (246, 246, 246),
            (232, 226, 220),
            (205, 205, 205),
            (132, 132, 132),
            (74, 74, 74),
            (240, 173, 91),
            (68, 104, 157),
        )
    )
    foreground = rng.choice(
        (
            (102, 53, 29),
            (87, 48, 30),
            (54, 38, 31),
            (248, 248, 248),
            (245, 215, 109),
        )
    )
    if sum(background) > 560 and sum(foreground) > 560:
        foreground = (102, 53, 29)
    if sum(background) < 360 and sum(foreground) < 360:
        foreground = (248, 248, 248)
    canvas = Image.new("RGB", (max(80, size * (len(name) + 2)), size * 3), background)
    draw = ImageDraw.Draw(canvas)
    stroke_width = 1 if jitter and rng.random() < 0.22 else 0
    stroke_fill = tuple(max(0, min(255, value - 45)) for value in foreground)
    x = size + (rng.randint(-2, 2) if jitter else 0)
    y = size + (rng.randint(-2, 2) if jitter else 0)
    draw.text(
        (x, y),
        name,
        font=font,
        fill=foreground,
        stroke_width=stroke_width,
        stroke_fill=stroke_fill,
    )
    if jitter and rng.random() < 0.35:
        shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow)
        shadow_draw.text(
            (x + rng.choice((1, 2)), y + rng.choice((1, 2))),
            name,
            font=font,
            fill=(0, 0, 0, 90),
        )
        canvas = Image.alpha_composite(canvas.convert("RGBA"), shadow).convert("RGB")
    canvas = _tight_crop(canvas)
    if jitter:
        if rng.random() < 0.5:
            target_height = rng.randint(15, 24)
            new_width = max(4, int(round(canvas.width * target_height / canvas.height)))
            canvas = canvas.resize(
                (new_width, target_height),
                Image.Resampling.BICUBIC,
            )
        if rng.random() < 0.55:
            canvas = canvas.filter(ImageFilter.GaussianBlur(rng.uniform(0.15, 0.65)))
        rgb = np.asarray(canvas).astype(np.float32)
        rgb += np.random.default_rng(rng.randrange(1 << 30)).normal(
            0.0,
            rng.uniform(0.0, 3.2),
            rgb.shape,
        )
        canvas = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))
    return np.asarray(canvas)


def build_symbol_dataset(
    names: list[str],
    font_path: str | Path,
    *,
    repeats: int = 5,
    seed: int = 20270101,
) -> tuple[np.ndarray, np.ndarray, dict[str, object]]:
    font_file = Path(font_path)
    if not font_file.is_file():
        raise FileNotFoundError(f"symbol training font not found: {font_file}")
    xs: list[np.ndarray] = []
    ys: list[int] = []
    for name in names:
        label = symbol_class_for_name(name)
        base = name[:-1] if label else name
        count = repeats if label == 0 else repeats * 3
        for index in range(count):
            rng = random.Random(_seed_from(f"{seed}:{name}:{index}"))
            rendered = base + (SYMBOL_CLASSES[label] if label and rng.random() < 0.96 else "")
            image = render_symbol_sample(rendered, rng, font_file, jitter=True)
            vector, _quality = preprocess_symbol_tail(image)
            xs.append(vector)
            ys.append(label)
    features = np.asarray(xs, dtype=np.float32)
    labels = np.asarray(ys, dtype=np.int64)
    counts = np.bincount(labels, minlength=4).astype(int).tolist()
    metadata = {
        "sample_count": int(len(labels)),
        "class_counts": dict(zip(SYMBOL_CLASSES, counts, strict=True)),
        "font_path": str(font_file),
        "repeats": int(repeats),
        "seed": int(seed),
    }
    return features, labels, metadata


def split_skill_names(names: list[str], *, validation_ratio: float = 0.12, seed: int = 20270101) -> tuple[list[str], list[str]]:
    validation_count = max(4, int(round(len(names) * max(0.0, min(0.5, validation_ratio)))))
    ordered = sorted(
        names,
        key=lambda name: hashlib.sha256(f"{seed}:{name}".encode("utf-8")).digest(),
    )
    validation = ordered[:validation_count]
    validation_set = set(validation)
    training = [name for name in names if name not in validation_set]
    return training, validation
