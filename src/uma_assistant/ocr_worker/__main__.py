from __future__ import annotations

import argparse
import base64
import json
import os
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated RapidOCR + symbol worker")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()

    threads = max(1, min(4, int(args.threads)))
    for variable in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[variable] = str(threads)

    from uma_assistant.ocr_worker.engine import RapidSymbolEngine

    try:
        engine = RapidSymbolEngine(args.manifest)
    except Exception as exc:
        print(
            json.dumps(
                {"event": "startup_error", "error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 2
    print(
        json.dumps(
            {
                "event": "ready",
                "protocol_version": 1,
                "model_version": engine.manifest.model_version,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )

    for raw_line in sys.stdin:
        if not raw_line.strip():
            continue
        request_id = ""
        try:
            message = json.loads(raw_line)
            request_id = str(message.get("id") or "")
            request = message.get("request") or {}
            payload = base64.b64decode(str(request.get("crop_png_b64") or ""), validate=True)
            result = engine.recognize_png(payload)
            response = {"id": request_id, "ok": True, "result": result}
        except Exception as exc:
            response = {
                "id": request_id,
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        print(json.dumps(response, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
