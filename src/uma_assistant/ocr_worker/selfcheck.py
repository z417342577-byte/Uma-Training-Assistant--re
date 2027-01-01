from __future__ import annotations

import argparse
import json
import time
import urllib.request

import cv2
import numpy as np


def _deny_network(*_args, **_kwargs):
    raise RuntimeError("network access is forbidden during OCR worker selfcheck")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline selfcheck for isolated OCR worker")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--crop")
    args = parser.parse_args(argv)

    import requests

    requests.get = _deny_network
    if hasattr(requests, "api"):
        requests.api.get = _deny_network
    urllib.request.urlopen = _deny_network

    from uma_assistant.ocr_worker.engine import RapidSymbolEngine
    from uma_assistant.ocr_worker.manifest import load_skill_ocr_manifest

    started = time.perf_counter()
    manifest = load_skill_ocr_manifest(args.manifest)
    engine = RapidSymbolEngine(args.manifest)
    startup_seconds = time.perf_counter() - started
    if args.crop:
        image = cv2.imread(args.crop, cv2.IMREAD_COLOR)
        if image is None:
            raise FileNotFoundError(f"unable to read selfcheck crop: {args.crop}")
    else:
        image = np.full((44, 180, 3), 238, dtype=np.uint8)
        cv2.rectangle(image, (12, 12), (132, 34), (80, 53, 35), -1)
        cv2.circle(image, (158, 22), 10, (80, 53, 35), 2)
    result = engine.recognize(image)
    required = {
        "status",
        "candidates",
        "raw_text",
        "body_text",
        "symbol",
        "symbol_confidence",
        "text_confidence",
        "model_version",
        "elapsed_ms",
    }
    missing = sorted(required - set(result))
    if missing:
        raise RuntimeError(f"worker result missing keys: {missing}")
    print(
        json.dumps(
            {
                "ok": True,
                "network_disabled": True,
                "model_version": manifest.model_version,
                "rapid_sha256": manifest.rapid.sha256,
                "symbol_sha256": manifest.symbol.sha256,
                "startup_seconds": round(startup_seconds, 4),
                "result": result,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
