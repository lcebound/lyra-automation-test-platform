from __future__ import annotations

from typing import Any


class ReportValidationError(ValueError):
    pass


def validate_report(report: dict[str, Any]) -> None:
    evidence_ids = {
        str(item["artifact_id"])
        for item in report.get("evidence", [])
        if isinstance(item, dict) and item.get("artifact_id")
    }
    for claim in report.get("claims", []):
        missing = set(claim.get("evidence_ids") or []) - evidence_ids
        if missing:
            raise ReportValidationError(f"claim references missing evidence: {sorted(missing)}")
    verification = report.get("verification") or {}
    for name in ("reproduced", "fix_applied", "fix_verified"):
        if verification.get(name) is True and not report.get(f"{name}_evidence_ids"):
            raise ReportValidationError(f"{name} requires explicit evidence references")
    if report.get("resolution") == "diagnosed" and not report.get("claims"):
        raise ReportValidationError("diagnosed reports require evidence-linked claims")
