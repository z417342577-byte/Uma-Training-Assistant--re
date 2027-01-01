from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def build_smoke_image() -> np.ndarray:
    font_candidates = [
        Path(r'C:\Windows\Fonts\YuGothB.ttc'),
        Path(r'C:\Windows\Fonts\meiryo.ttc'),
        Path(r'C:\Windows\Fonts\msgothic.ttc'),
    ]
    font_path = next((path for path in font_candidates if path.is_file()), None)
    if font_path is None:
        raise FileNotFoundError('No Japanese Windows font was found for the OCR smoke image')

    canvas = Image.new('RGB', (560, 96), (19, 25, 40))
    font = ImageFont.truetype(str(font_path), 40)
    ImageDraw.Draw(canvas).text(
        (24, 22),
        '阿吽の呼吸 憂いなし',
        font=font,
        fill=(245, 245, 245),
    )
    rgb = np.asarray(canvas)
    return np.ascontiguousarray(rgb[:, :, ::-1])


def warm_rapid(cache_root: Path) -> dict[str, object]:
    from rapidocr import RapidOCR
    from rapidocr.utils.typings import EngineType, ModelType, OCRVersion

    model_root = cache_root / 'rapid'
    model_root.mkdir(parents=True, exist_ok=True)
    params = {
        'Global.use_det': False,
        'Global.use_cls': False,
        'Global.use_rec': True,
        'Global.model_root_dir': str(model_root),
        'Global.log_level': 'warning',
        'Rec.engine_type': EngineType.ONNXRUNTIME,
        'Rec.model_type': ModelType.MOBILE,
        'Rec.ocr_version': OCRVersion.PPOCRV4,
        'Rec.lang_type': 'japan',
        'Rec.rec_batch_num': 1,
        'EngineConfig.onnxruntime.intra_op_num_threads': 2,
        'EngineConfig.onnxruntime.inter_op_num_threads': 1,
    }

    started = time.perf_counter()
    engine = RapidOCR(params=params)
    started_inference = time.perf_counter()
    result = engine(build_smoke_image(), use_det=False, use_cls=False, use_rec=True)
    return {
        'engine': 'rapidocr',
        'model': 'japan_PP-OCRv4_rec_mobile',
        'model_root': str(model_root),
        'startup_seconds': round(started_inference - started, 4),
        'inference_seconds': round(time.perf_counter() - started_inference, 4),
        'txts': list(result.txts or ()),
        'scores': [float(score) for score in (result.scores or [])],
    }


def warm_paddle(cache_root: Path) -> dict[str, object]:
    paddlex_cache = cache_root / 'paddlex'
    paddlex_cache.mkdir(parents=True, exist_ok=True)
    os.environ['PADDLE_PDX_CACHE_HOME'] = str(paddlex_cache)
    os.environ['PADDLE_PDX_MODEL_SOURCE'] = 'bos'
    os.environ['PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK'] = 'True'

    from paddleocr import TextRecognition

    started = time.perf_counter()
    engine = TextRecognition(
        model_name='japan_PP-OCRv3_mobile_rec',
        device='cpu',
    )
    started_inference = time.perf_counter()
    results = list(engine.predict(build_smoke_image()))
    rec_texts: list[str] = []
    rec_scores: list[float] = []
    for item in results:
        payload = getattr(item, 'json', None) or {}
        rec_result = payload.get('res', payload)
        rec_text = rec_result.get('rec_text')
        if rec_text is not None:
            rec_texts.append(str(rec_text))
        rec_score = rec_result.get('rec_score')
        if rec_score is not None:
            rec_scores.append(float(rec_score))

    return {
        'engine': 'paddleocr',
        'model': 'japan_PP-OCRv3_mobile_rec',
        'model_root': str(paddlex_cache),
        'startup_seconds': round(started_inference - started, 4),
        'inference_seconds': round(time.perf_counter() - started_inference, 4),
        'txts': rec_texts,
        'scores': rec_scores,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='Warm up local Japanese OCR models.')
    parser.add_argument('engine', choices=('rapid', 'paddle'))
    parser.add_argument(
        '--cache-root',
        type=Path,
        default=Path(__file__).resolve().parents[1] / 'runtime' / 'ocr-bench' / 'cache',
    )
    args = parser.parse_args()

    cache_root = args.cache_root.expanduser().resolve()
    cache_root.mkdir(parents=True, exist_ok=True)
    if args.engine == 'rapid':
        result = warm_rapid(cache_root)
    else:
        result = warm_paddle(cache_root)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result['txts']:
        raise RuntimeError(f'{args.engine} returned no OCR text during warmup')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
