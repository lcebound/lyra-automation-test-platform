from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


VALID_CAPTURE_VALUES = {
    "valid_game",
    "wrong_app_or_desktop",
    "loading_or_transition",
    "uncertain",
}
VALID_LABELS = {"normal", "anomaly", "uncertain"}
VALID_DEFECT_TYPES = {
    "black_screen",
    "hud_missing",
    "hud_misaligned",
    "unexpected_popup",
    "material_error",
    "other",
}
VALID_SEVERITIES = {"blocker", "major", "minor"}


@dataclass(frozen=True)
class PreparedSample:
    row: dict[str, str]
    source: Path
    split: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate visual labels and prepare a leakage-safe PatchCore experiment manifest."
    )
    parser.add_argument("--dataset", type=Path, required=True, help="Curated labeling batch directory.")
    parser.add_argument("--labels", type=Path, default=None, help="CSV exported from the labeling workbook.")
    parser.add_argument("--output", type=Path, default=None, help="Output manifest path.")
    parser.add_argument(
        "--materialize",
        type=Path,
        default=None,
        help="Optional new directory in which to copy split images. It must not already exist.",
    )
    parser.add_argument("--require-complete", action="store_true", help="Return an error while labels are incomplete.")
    return parser.parse_args()


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return [{key: (value or "").strip() for key, value in row.items()} for row in csv.DictReader(stream)]


def group_key(row: dict[str, str]) -> str:
    # A run is the strongest identity available in historical evidence. Build and
    # device are included so the manifest makes those isolation boundaries explicit.
    return "|".join(
        (
            row.get("build_id") or "unknown-build",
            row.get("device_id") or "unknown-device",
            row.get("run_id") or row.get("case_id") or row["sample_id"],
        )
    )


def stable_bucket(value: str, modulo: int = 100) -> int:
    return int(hashlib.sha256(value.encode("utf-8")).hexdigest()[:8], 16) % modulo


def choose_splits(rows: list[dict[str, str]]) -> dict[str, str]:
    groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        groups[group_key(row)].append(row)

    assignments: dict[str, str] = {}
    for key, members in sorted(groups.items()):
        bucket = stable_bucket(key)
        contains_anomaly = any(row["label"] == "anomaly" for row in members)
        if contains_anomaly:
            # PatchCore learns only from normal examples. Keep the whole run out of
            # training if any screenshot in it is anomalous.
            assignments[key] = "validation" if bucket % 2 == 0 else "test"
        elif bucket < 60:
            assignments[key] = "train"
        elif bucket < 80:
            assignments[key] = "validation"
        else:
            assignments[key] = "test"
    return assignments


def validate_row(row: dict[str, str], dataset: Path) -> tuple[list[str], bool]:
    errors: list[str] = []
    sample_id = row.get("sample_id") or "<missing sample_id>"
    capture = row.get("capture_validity", "")
    label = row.get("label", "")
    if capture and capture not in VALID_CAPTURE_VALUES:
        errors.append(f"{sample_id}: invalid capture_validity={capture!r}")
    if label and label not in VALID_LABELS:
        errors.append(f"{sample_id}: invalid label={label!r}")
    if capture != "valid_game" and label in {"normal", "anomaly"}:
        errors.append(f"{sample_id}: only valid_game screenshots may be labeled {label}")
    if label == "anomaly":
        if row.get("defect_type") not in VALID_DEFECT_TYPES:
            errors.append(f"{sample_id}: anomaly requires a valid defect_type")
        if row.get("severity") not in VALID_SEVERITIES:
            errors.append(f"{sample_id}: anomaly requires a valid severity")
    for key in ("roi_x", "roi_y", "roi_width", "roi_height"):
        value = row.get(key, "")
        if value:
            try:
                number = float(value)
            except ValueError:
                errors.append(f"{sample_id}: {key} must be a number from 0 to 1")
            else:
                if not 0 <= number <= 1:
                    errors.append(f"{sample_id}: {key} must be from 0 to 1")
    relative = row.get("relative_path", "")
    if not relative or not (dataset / relative).is_file():
        errors.append(f"{sample_id}: image not found: {relative!r}")
    complete = bool(capture) and (capture != "valid_game" or bool(label))
    return errors, complete


def prepare(dataset: Path, rows: list[dict[str, str]]) -> dict[str, Any]:
    errors: list[str] = []
    incomplete: list[str] = []
    eligible: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for row in rows:
        sample_id = row.get("sample_id", "")
        if not sample_id:
            errors.append("a row is missing sample_id")
        elif sample_id in seen_ids:
            errors.append(f"duplicate sample_id: {sample_id}")
        seen_ids.add(sample_id)
        row_errors, complete = validate_row(row, dataset)
        errors.extend(row_errors)
        if not complete:
            incomplete.append(sample_id or "<missing sample_id>")
        if row.get("capture_validity") == "valid_game" and row.get("label") in {"normal", "anomaly"}:
            eligible.append(row)

    assignments = choose_splits(eligible) if eligible else {}
    samples: list[dict[str, Any]] = []
    for row in eligible:
        key = group_key(row)
        split = assignments[key]
        samples.append(
            {
                "sample_id": row["sample_id"],
                "relative_path": row["relative_path"],
                "label": row["label"],
                "defect_type": row.get("defect_type", ""),
                "severity": row.get("severity", ""),
                "split": split,
                "group_key": key,
                "case_id": row.get("case_id", ""),
                "run_id": row.get("run_id", ""),
                "device_id": row.get("device_id", "unknown"),
                "build_id": row.get("build_id", "unknown"),
            }
        )

    counts = Counter((sample["split"], sample["label"]) for sample in samples)
    missing_metadata = {
        field: sum(1 for row in eligible if not row.get(field) or row.get(field) == "unknown")
        for field in ("device_id", "build_id")
    }
    return {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "ready": not errors and not incomplete and bool(samples),
        "source_labels": "labels.csv",
        "policy": {
            "grouping": "build_id + device_id + run_id",
            "normal_only_training": True,
            "ratios_for_normal_only_groups": {"train": 0.6, "validation": 0.2, "test": 0.2},
            "groups_containing_anomaly": "validation_or_test_only",
            "uncertain_and_invalid_capture_excluded": True,
        },
        "summary": {
            "row_count": len(rows),
            "eligible_count": len(samples),
            "incomplete_count": len(incomplete),
            "error_count": len(errors),
            "counts": {f"{split}/{label}": count for (split, label), count in sorted(counts.items())},
            "missing_metadata": missing_metadata,
        },
        "incomplete_sample_ids": incomplete,
        "errors": errors,
        "samples": samples,
    }


def materialize(dataset: Path, destination: Path, manifest: dict[str, Any]) -> None:
    if destination.exists():
        raise FileExistsError(f"materialize destination already exists: {destination}")
    for sample in manifest["samples"]:
        source = dataset / sample["relative_path"]
        target_dir = destination / sample["split"] / sample["label"]
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{sample['sample_id']}_{source.name}"
        shutil.copy2(source, target)
    (destination / "training_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main() -> int:
    args = parse_args()
    dataset = args.dataset.resolve()
    labels = (args.labels or dataset / "labels.csv").resolve()
    output = (args.output or dataset / "training_manifest.json").resolve()
    rows = read_rows(labels)
    manifest = prepare(dataset, rows)
    manifest["source_labels"] = str(labels)
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.materialize:
        if not manifest["ready"]:
            raise ValueError("labels are not ready; inspect training_manifest.json before materializing")
        materialize(dataset, args.materialize.resolve(), manifest)
    print(json.dumps(manifest["summary"], ensure_ascii=False))
    print(output)
    if args.require_complete and not manifest["ready"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
