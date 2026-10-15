"""One quality gate for automatic repair, draft status and human approval."""
from __future__ import annotations

from app.services.test_design.schemas import ReviewIssue


BLOCKING_ISSUE_TYPES = frozenset({
    "fact_drift", "missing_coverage", "unexecutable_step", "weak_oracle",
    "environment_gap", "automation_misclassification",
})


def blocks_implementation(issue: ReviewIssue | dict) -> bool:
    value = issue.model_dump() if isinstance(issue, ReviewIssue) else issue
    return value.get("severity") == "error" or value.get("issue_type") in BLOCKING_ISSUE_TYPES
