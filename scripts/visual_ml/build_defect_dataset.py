from __future__ import annotations

import argparse
import csv
import json
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a traceable real-defect image catalog from reviewed labels.")
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with args.labels.open("r", encoding="utf-8-sig", newline="") as stream:
        defects = [row for row in csv.DictReader(stream) if row["label"] == "anomaly"]
    items = []
    for row in defects:
        source = args.dataset / row["relative_path"]
        defect_type = row["defect_type"] or "unclassified"
        destination = args.output / "images" / defect_type / f"{row['sample_id']}_{source.name}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            shutil.copy2(source, destination)
        items.append(
            {
                "sample_id": row["sample_id"],
                "defect_type": defect_type,
                "severity": row["severity"],
                "notes": row["notes"],
                "case_id": row["case_id"],
                "run_id": row["run_id"],
                "device_id": row["device_id"],
                "build_id": row["build_id"],
                "image": destination.relative_to(args.output).as_posix(),
                "source": str(source),
                "provenance": "historical_replay_user_reviewed",
            }
        )
    counts = Counter(item["defect_type"] for item in items)
    manifest = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "seed_dataset_not_formal_acceptance_set",
        "count": len(items),
        "counts_by_type": dict(counts),
        "items": items,
        "gaps": [
            "No confirmed black-screen, HUD-missing, HUD-misaligned, popup, or material defect samples yet.",
            "Four of five anomalies are replay viewpoint deviations; this is not representative coverage.",
            "Build identifiers are absent from historical evidence.",
        ],
    }
    (args.output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"count": len(items), "counts_by_type": dict(counts)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
