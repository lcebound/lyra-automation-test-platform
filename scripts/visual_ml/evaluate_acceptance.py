from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def check(name: str, actual: Any, operator: str, required: Any) -> dict[str, Any]:
    passed = actual >= required if operator == ">=" else actual <= required
    return {"name": name, "actual": actual, "operator": operator, "required": required, "passed": passed}


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate whether visual ML is safe to enable as a CI blocker.")
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--training-manifest", type=Path, required=True)
    parser.add_argument("--patchcore-report", type=Path, required=True)
    parser.add_argument("--ocr-report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    policy = json.loads(args.policy.read_text(encoding="utf-8"))
    training = json.loads(args.training_manifest.read_text(encoding="utf-8"))
    patchcore = json.loads(args.patchcore_report.read_text(encoding="utf-8"))
    ocr = json.loads(args.ocr_report.read_text(encoding="utf-8"))
    samples = training["samples"]
    train_normal = sum(item["split"] == "train" and item["label"] == "normal" for item in samples)
    test_anomaly = sum(item["split"] == "test" and item["label"] == "anomaly" for item in samples)
    devices = {item["device_id"] for item in samples if item.get("device_id") not in {"", "unknown"}}
    builds = {item["build_id"] for item in samples if item.get("build_id") not in {"", "unknown"}}
    p = policy["patchcore"]
    patch_checks = [
        check("train_normal", train_normal, ">=", p["minimum_train_normal"]),
        check("test_anomaly", test_anomaly, ">=", p["minimum_test_anomaly"]),
        check("devices", len(devices), ">=", p["minimum_devices"]),
        check("builds", len(builds), ">=", p["minimum_builds"]),
        check("test_precision", patchcore["test"]["precision"], ">=", p["minimum_test_precision"]),
        check("test_recall", patchcore["test"]["recall"], ">=", p["minimum_test_recall"]),
        check("test_false_positive_rate", patchcore["test"]["false_positive_rate"], "<=", p["maximum_test_false_positive_rate"]),
        check("mean_inference_ms", patchcore["timing"]["mean_predict_ms"], "<=", p["maximum_mean_inference_ms"]),
    ]
    o = policy["ocr"]
    # OCR inventory has no expected-text ground truth yet. Keep explicit zeros
    # instead of treating successful text extraction as accuracy evidence.
    ocr_checks = [
        check("ground_truth_samples", 0, ">=", o["minimum_ground_truth_samples"]),
        check("text_accuracy", 0.0, ">=", o["minimum_text_accuracy"]),
        check("p95_inference_ms", ocr["p95_ms"], "<=", o["maximum_p95_inference_ms"]),
    ]
    patch_approved = all(item["passed"] for item in patch_checks)
    ocr_approved = all(item["passed"] for item in ocr_checks)
    report = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "policy_version": policy["version"],
        "formal_gate_approved": patch_approved and ocr_approved,
        "components": {
            "rules_and_approved_baseline": {"blocking_allowed": True},
            "patchcore": {"blocking_allowed": patch_approved, "checks": patch_checks},
            "ocr": {"blocking_allowed": ocr_approved, "checks": ocr_checks},
        },
        "recommended_ci_mode": {
            "require_visual_analysis": True,
            "rules_and_approved_baseline_blocking": True,
            "patchcore_mode": "blocking" if patch_approved else "sidecar_review",
            "ocr_mode": "blocking" if ocr_approved else "evidence_only",
        },
        "reason": policy["gate_rule"],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"formal_gate_approved": report["formal_gate_approved"], "patchcore": patch_approved, "ocr": ocr_approved}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
