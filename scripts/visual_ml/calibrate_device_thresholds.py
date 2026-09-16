from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SAMPLE_PATTERN = re.compile(r"visual-\d{4}")


def best_f1(rows: list[dict[str, Any]]) -> tuple[float | None, dict[str, float]]:
    if not any(row["label"] == "normal" for row in rows) or not any(row["label"] == "anomaly" for row in rows):
        return None, {}
    best = (-1.0, 0.0, {})
    for threshold in sorted({row["score"] for row in rows}):
        tp = sum(row["label"] == "anomaly" and row["score"] >= threshold for row in rows)
        fp = sum(row["label"] == "normal" and row["score"] >= threshold for row in rows)
        tn = sum(row["label"] == "normal" and row["score"] < threshold for row in rows)
        fn = sum(row["label"] == "anomaly" and row["score"] < threshold for row in rows)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        metrics = {"precision": precision, "recall": recall, "false_positive_rate": fp / (fp + tn) if fp + tn else 0.0}
        best = max(best, (f1, threshold, metrics), key=lambda item: (item[0], item[1]))
    return best[1], best[2]


def main() -> int:
    parser = argparse.ArgumentParser(description="Calibrate provisional PatchCore thresholds by device/build domain.")
    parser.add_argument("--training-manifest", type=Path, required=True)
    parser.add_argument("--patchcore-report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    training = json.loads(args.training_manifest.read_text(encoding="utf-8"))
    experiment = json.loads(args.patchcore_report.read_text(encoding="utf-8"))
    metadata = {item["sample_id"]: item for item in training["samples"]}
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for prediction in experiment["predictions"]:
        if prediction["split"] != "validation":
            continue
        match = SAMPLE_PATTERN.search(Path(prediction["path"]).name)
        if not match:
            continue
        item = metadata[match.group(0)]
        key = f"{item.get('device_id') or 'unknown'}|{item.get('build_id') or 'unknown'}"
        grouped[key].append(prediction)
    domains = []
    for key, rows in sorted(grouped.items()):
        normal = sum(row["label"] == "normal" for row in rows)
        anomaly = sum(row["label"] == "anomaly" for row in rows)
        threshold, metrics = best_f1(rows)
        domains.append(
            {
                "domain": key,
                "normal": normal,
                "anomaly": anomaly,
                "threshold": threshold,
                "metrics": metrics,
                "status": "provisional" if normal >= 20 and anomaly >= 10 else "insufficient_data",
            }
        )
    report = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "not_ready_for_real_device_gate",
        "minimum_per_domain": {"normal": 20, "anomaly": 10},
        "domains": domains,
        "notes": [
            "Thresholds are calibrated only when both normal and anomaly validation samples exist in the same device/build domain.",
            "Historical build_id is unknown, so no cross-build threshold can be approved.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "domains": domains}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
