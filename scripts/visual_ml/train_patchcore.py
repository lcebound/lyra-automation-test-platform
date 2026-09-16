from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import torch
from anomalib.data import Folder
from anomalib.engine import Engine
from anomalib.models import Patchcore


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Train and evaluate a PatchCore sidecar experiment.")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backbone", default="resnet18")
    parser.add_argument("--coreset-ratio", type=float, default=0.1)
    return parser.parse_args()


def scalar(value: Any) -> float:
    if isinstance(value, torch.Tensor):
        return float(value.detach().cpu().reshape(-1)[0])
    if isinstance(value, np.ndarray):
        return float(value.reshape(-1)[0])
    return float(value)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prediction_rows(predictions: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for batch in predictions:
        paths = getattr(batch, "image_path", None) or batch.get("image_path")
        scores = getattr(batch, "pred_score", None)
        if scores is None and isinstance(batch, dict):
            scores = batch.get("pred_score")
        if isinstance(paths, (str, Path)):
            paths = [paths]
        if isinstance(scores, torch.Tensor):
            scores = scores.detach().cpu().reshape(-1).tolist()
        elif not isinstance(scores, (list, tuple)):
            scores = [scores]
        for path, score in zip(paths, scores, strict=True):
            path = Path(path)
            parts = [part.lower() for part in path.parts]
            split = "validation" if "validation" in parts else "test" if "test" in parts else "unknown"
            label = "anomaly" if "anomaly" in parts else "normal"
            rows.append({"path": str(path), "split": split, "label": label, "score": scalar(score)})
    return rows


def best_f1_threshold(rows: list[dict[str, Any]]) -> float:
    candidates = sorted({row["score"] for row in rows})
    if not candidates:
        raise ValueError("validation set is empty")
    best = (-1.0, candidates[0])
    for threshold in candidates:
        tp = sum(row["label"] == "anomaly" and row["score"] >= threshold for row in rows)
        fp = sum(row["label"] == "normal" and row["score"] >= threshold for row in rows)
        fn = sum(row["label"] == "anomaly" and row["score"] < threshold for row in rows)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        if (f1, threshold) > best:
            best = (f1, threshold)
    return best[1]


def metrics(rows: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    tp = sum(row["label"] == "anomaly" and row["score"] >= threshold for row in rows)
    fp = sum(row["label"] == "normal" and row["score"] >= threshold for row in rows)
    tn = sum(row["label"] == "normal" and row["score"] < threshold for row in rows)
    fn = sum(row["label"] == "anomaly" and row["score"] < threshold for row in rows)
    return {
        "samples": len(rows),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "recall": tp / (tp + fn) if tp + fn else 0.0,
        "false_positive_rate": fp / (fp + tn) if fp + tn else 0.0,
        "accuracy": (tp + tn) / len(rows) if rows else 0.0,
    }


def main() -> int:
    args = parse_args()
    # Keep the substituted ASCII drive path. Path.resolve() expands it back to
    # the physical Chinese project path, which Anomalib 2.6 rejects.
    dataset = args.dataset.absolute()
    output = args.output.absolute()
    output.mkdir(parents=True, exist_ok=True)
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable; the project-local CUDA PyTorch build is required")
    torch.manual_seed(20260907)
    torch.cuda.manual_seed_all(20260907)
    np.random.seed(20260907)

    datamodule = Folder(
        name="lyra_visual_v1",
        normal_dir=dataset / "train/normal",
        abnormal_dir=[dataset / "validation/anomaly", dataset / "test/anomaly"],
        normal_test_dir=[dataset / "validation/normal", dataset / "test/normal"],
        train_batch_size=1,
        eval_batch_size=1,
        num_workers=0,
        test_split_mode="from_dir",
        val_split_mode="none",
        seed=20260907,
    )
    model = Patchcore(
        backbone=args.backbone,
        layers=("layer2", "layer3"),
        pre_trained=True,
        coreset_sampling_ratio=args.coreset_ratio,
        num_neighbors=3,
        precision="float32",
        visualizer=False,
        evaluator=False,
    )
    engine = Engine(
        default_root_dir=output,
        accelerator="gpu",
        devices=1,
        max_epochs=1,
        logger=False,
        enable_progress_bar=False,
        deterministic=True,
        limit_val_batches=0,
    )
    started = time.perf_counter()
    engine.fit(model=model, datamodule=datamodule)
    fit_seconds = time.perf_counter() - started
    predict_started = time.perf_counter()
    predictions = engine.predict(model=model, datamodule=datamodule)
    predict_seconds = time.perf_counter() - predict_started
    rows = prediction_rows(predictions)
    validation = [row for row in rows if row["split"] == "validation"]
    test = [row for row in rows if row["split"] == "test"]
    threshold = best_f1_threshold(validation)
    normal_scores = [row["score"] for row in validation if row["label"] == "normal"]
    review_threshold = float(np.quantile(normal_scores, 0.95)) if normal_scores else threshold
    review_threshold = min(review_threshold, threshold)
    state_path = output / "patchcore_state.pt"
    torch.save(model.state_dict(), state_path)
    state_sha256 = sha256(state_path)
    report = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "sidecar_experiment_only",
        "model": {
            "algorithm": "PatchCore",
            "anomalib_version": __import__("anomalib").__version__,
            "torch_version": torch.__version__,
            "backbone": args.backbone,
            "layers": ["layer2", "layer3"],
            "coreset_ratio": args.coreset_ratio,
            "state_path": state_path.name,
            "state_sha256": state_sha256,
            "version": f"patchcore-resnet18-v1-{state_sha256[:12]}",
        },
        "hardware": {
            "device": torch.cuda.get_device_name(0),
            "cuda": torch.version.cuda,
            "peak_gpu_memory_mb": round(torch.cuda.max_memory_allocated() / 1024 / 1024, 2),
        },
        "timing": {
            "fit_seconds": fit_seconds,
            "predict_seconds": predict_seconds,
            "mean_predict_ms": predict_seconds * 1000 / len(rows) if rows else math.nan,
        },
        "thresholds": {
            "review": review_threshold,
            "block": threshold,
            "method": "validation normal p95 for review; validation best F1 for block",
        },
        "validation": metrics(validation, threshold),
        "test": metrics(test, threshold),
        "limitations": [
            "Only 15 normal training screenshots and 5 labeled anomalies are available.",
            "Historical records do not contain build_id, so cross-build validation is unavailable.",
            "Viewpoint replay deviations dominate the anomaly examples and are not a complete defect taxonomy.",
            "Model output must remain non-blocking until real-device and real-defect acceptance criteria are met.",
        ],
        "predictions": rows,
    }
    (output / "experiment_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"validation": report["validation"], "test": report["test"], "thresholds": report["thresholds"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
