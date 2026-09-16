from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from paddleocr import PaddleOCR


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run local PaddleOCR over labeled game screenshots.")
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    with args.labels.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = [row for row in csv.DictReader(stream) if row["capture_validity"] == "valid_game"]
    pipeline = PaddleOCR(
        text_detection_model_name="PP-OCRv6_medium_det",
        text_detection_model_dir=str(args.model_root / "PP-OCRv6_medium_det"),
        text_recognition_model_name="PP-OCRv6_medium_rec",
        text_recognition_model_dir=str(args.model_root / "PP-OCRv6_medium_rec"),
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        device="cpu",
    )
    results = []
    durations = []
    for row in rows:
        image_path = args.dataset / row["relative_path"]
        started = time.perf_counter()
        predictions = list(pipeline.predict(str(image_path)))
        duration_ms = (time.perf_counter() - started) * 1000
        durations.append(duration_ms)
        payload = predictions[0].json["res"] if predictions else {}
        texts = [
            {"text": text, "confidence": float(score), "box": box}
            for text, score, box in zip(
                payload.get("rec_texts", []),
                payload.get("rec_scores", []),
                payload.get("rec_boxes", []),
                strict=True,
            )
            if float(score) >= 0.5
        ]
        results.append(
            {
                "sample_id": row["sample_id"],
                "label": row["label"],
                "image_path": str(image_path),
                "duration_ms": duration_ms,
                "texts": texts,
            }
        )
    report = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "inventory_only_no_text_ground_truth",
        "engine": "PaddleOCR 3.7 / PP-OCRv6 medium / CPU",
        "model_root": str(args.model_root),
        "sample_count": len(results),
        "mean_ms": float(np.mean(durations)) if durations else 0.0,
        "p95_ms": float(np.quantile(durations, 0.95)) if durations else 0.0,
        "results": results,
        "limitations": [
            "No expected-text annotations were provided, so OCR accuracy cannot be accepted yet.",
            "OCR output is evidence only; missing text cannot block CI without checkpoint-specific assertions.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("sample_count", "mean_ms", "p95_ms", "status")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
