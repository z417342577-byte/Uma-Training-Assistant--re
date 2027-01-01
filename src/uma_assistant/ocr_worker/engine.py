from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np

from uma_assistant.ocr_worker.manifest import load_skill_ocr_manifest
from uma_assistant.ocr_worker.symbol_preprocess import preprocess_symbol_tail
from uma_assistant.recognition.skill_refiner import assemble_refinement_candidates


class RapidSymbolEngine:
    def __init__(self, manifest_path: str | Path) -> None:
        self.manifest = load_skill_ocr_manifest(manifest_path)
        # Local paths are injected explicitly.  RapidOCR's downloader is never
        # reached because both model files exist and hashes were verified.
        from rapidocr import RapidOCR
        from rapidocr.utils.typings import EngineType, ModelType, OCRVersion
        import onnxruntime as ort

        rapid_root = self.manifest.rapid.path.parent
        params = {
            "Global.use_det": False,
            "Global.use_cls": False,
            "Global.use_rec": True,
            "Global.model_root_dir": str(rapid_root),
            "Global.log_level": "error",
            "Rec.engine_type": EngineType.ONNXRUNTIME,
            "Rec.model_type": ModelType.MOBILE,
            "Rec.ocr_version": OCRVersion.PPOCRV4,
            "Rec.lang_type": "japan",
            "Rec.model_path": str(self.manifest.rapid.path),
            "Rec.rec_batch_num": 1,
            "EngineConfig.onnxruntime.intra_op_num_threads": self.manifest.intra_op_num_threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": self.manifest.inter_op_num_threads,
            "EngineConfig.onnxruntime.enable_cpu_mem_arena": False,
        }
        self._rapid = RapidOCR(params=params)
        options = ort.SessionOptions()
        options.intra_op_num_threads = self.manifest.intra_op_num_threads
        options.inter_op_num_threads = self.manifest.inter_op_num_threads
        options.enable_cpu_mem_arena = False
        self._symbol_session = ort.InferenceSession(
            str(self.manifest.symbol.path),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self._symbol_input = self._symbol_session.get_inputs()[0].name

    def _predict_symbol(self, image: np.ndarray) -> tuple[int, np.ndarray, tuple[str, ...]]:
        features, quality = preprocess_symbol_tail(image)
        tensor = features.reshape(
            1,
            1,
            self.manifest.symbol_input_size,
            self.manifest.symbol_input_size,
        ).astype(np.float32)
        probabilities = np.asarray(
            self._symbol_session.run(None, {self._symbol_input: tensor})[0],
            dtype=np.float32,
        ).reshape(-1)
        if probabilities.shape != (4,):
            raise ValueError(f"symbol model returned unexpected shape: {probabilities.shape}")
        flags: list[str] = []
        if quality.edge_contact:
            flags.append("right_edge_contact")
        return int(probabilities.argmax()), probabilities, tuple(flags)

    def recognize(self, bgr: np.ndarray) -> dict[str, object]:
        started = time.perf_counter()
        if bgr.ndim != 3 or bgr.shape[0] < 4 or bgr.shape[1] < 4:
            raise ValueError("skill crop is empty or malformed")
        result = self._rapid(bgr, use_det=False, use_cls=False, use_rec=True)
        raw_text = "".join(str(item) for item in (result.txts or ())).strip()
        scores = [float(item) for item in (result.scores or ())]
        text_confidence = max(scores) if scores else 0.0
        symbol_index, probabilities, flags = self._predict_symbol(bgr)
        flags = list(flags)
        symbol = self.manifest.symbol_classes[symbol_index]
        symbol_confidence = float(probabilities[symbol_index])
        candidates, body_text = assemble_refinement_candidates(
            raw_text,
            text_confidence=text_confidence,
            symbol=symbol,
            symbol_confidence=symbol_confidence,
            min_text_confidence=self.manifest.min_text_confidence,
            min_symbol_confidence=self.manifest.min_symbol_confidence,
        )
        if symbol_confidence < self.manifest.min_symbol_confidence:
            flags.append("low_symbol_confidence")
        if text_confidence < self.manifest.min_text_confidence:
            flags.append("low_text_confidence")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return {
            "status": "ok" if candidates else "rejected",
            "candidates": list(candidates),
            "raw_text": raw_text,
            "body_text": body_text,
            "symbol": symbol,
            "symbol_confidence": symbol_confidence,
            "symbol_probabilities": [
                [class_name, float(probability)]
                for class_name, probability in zip(
                    self.manifest.symbol_classes,
                    probabilities,
                    strict=True,
                )
            ],
            "text_confidence": text_confidence,
            "model_version": self.manifest.model_version,
            "elapsed_ms": elapsed_ms,
            "quality_flags": flags,
            "error": "",
        }

    def recognize_png(self, payload: bytes) -> dict[str, object]:
        encoded = np.frombuffer(payload, dtype=np.uint8)
        image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("unable to decode skill crop PNG")
        return self.recognize(image)
