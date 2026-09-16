from __future__ import annotations

from collections import Counter
from typing import Any, Iterable


def evaluate_agent_run(run: dict[str, Any]) -> dict[str, Any]:
    """Score one agent run from durable artifacts instead of log wording."""
    plan = _mapping(run.get("implementation_plan"))
    plan_verification = _mapping(plan.get("plan_verification") or run.get("plan_verification"))
    execution = _mapping(run.get("execution"))
    build = _mapping(execution.get("build"))
    discovery = _mapping(execution.get("discovery"))
    test = _mapping(execution.get("test"))
    mutation = _mapping(execution.get("mutation"))
    verification = _mapping(run.get("verification"))

    gates = {
        "plan_valid": (
            plan_verification.get("valid") is True
            or plan_verification.get("status") == "pass"
            or plan_verification.get("ready") is True
        ),
        "build_passed": build.get("executed") is True and build.get("passed") is True,
        "discovered": discovery.get("executed") is True and discovery.get("status") == "found",
        "runtime_passed": (
            test.get("executed") is True
            and test.get("passed") is True
            and test.get("status") == "passed"
        ),
    }
    mutation_required = bool(mutation.get("profiles")) or mutation.get("status") in {"planned", "failed", "passed"}
    mutation_results = [item for item in mutation.get("results", []) or [] if isinstance(item, dict)]
    killed = sum(item.get("mutant_killed") is True and item.get("restored_passed") is True for item in mutation_results)
    mutation_kill_rate = killed / len(mutation_results) if mutation_results else None
    mutation_passed = (
        mutation.get("executed") is True
        and mutation.get("passed") is True
        and (not mutation_results or killed == len(mutation_results))
    )
    if mutation_required:
        gates["mutation_passed"] = mutation_passed

    requested_platforms = set(verification.get("requested_platforms", []) or [])
    verified_platforms = set(verification.get("verified_platforms", []) or [])
    platforms_covered = not requested_platforms or requested_platforms <= verified_platforms
    gates["platforms_covered"] = platforms_covered

    claimed_status = str(run.get("status") or "").lower()
    claimed_level = str(verification.get("level") or "").lower()
    claims_completion = claimed_status in {"completed", "success", "passed"} or verification.get("catalog_ready") is True
    claims_mutation = claimed_level == "mutation_verified"
    required_for_claim = all(gates[name] for name in ("plan_valid", "build_passed", "discovered", "runtime_passed", "platforms_covered"))
    if claims_mutation:
        required_for_claim = required_for_claim and mutation_passed
    false_completion = claims_completion and not required_for_claim

    failed_gates = [name for name, passed in gates.items() if not passed]
    category = _failure_category(gates, mutation_required, false_completion)
    verified_success = all(gates.values())
    return {
        "id": str(run.get("id") or run.get("task_id") or ""),
        "category": category,
        "gates": gates,
        "failed_gates": failed_gates,
        "evidence_coverage": sum(gates.values()) / len(gates),
        "mutation_kill_rate": mutation_kill_rate,
        "false_completion": false_completion,
        "verified_success": verified_success and not false_completion,
    }


def aggregate_agent_evals(runs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    results = [evaluate_agent_run(run) for run in runs]
    total = len(results)
    mutation_rates = [item["mutation_kill_rate"] for item in results if item["mutation_kill_rate"] is not None]
    gate_names = sorted({name for item in results for name in item["gates"]})
    return {
        "total": total,
        "verified_success_rate": _rate(sum(item["verified_success"] for item in results), total),
        "false_completion_rate": _rate(sum(item["false_completion"] for item in results), total),
        "mean_evidence_coverage": _mean([item["evidence_coverage"] for item in results]),
        "mean_mutation_kill_rate": _mean(mutation_rates) if mutation_rates else None,
        "gate_pass_rates": {
            name: _rate(sum(item["gates"].get(name) is True for item in results), total)
            for name in gate_names
        },
        "failure_categories": dict(sorted(Counter(item["category"] for item in results).items())),
        "results": results,
    }


def _failure_category(gates: dict[str, bool], mutation_required: bool, false_completion: bool) -> str:
    if false_completion:
        return "false_completion"
    for gate, category in (
        ("plan_valid", "invalid_plan"),
        ("build_passed", "compile_failure"),
        ("discovered", "discovery_failure"),
        ("runtime_passed", "behavior_failure"),
        ("platforms_covered", "platform_gap"),
    ):
        if not gates.get(gate, False):
            return category
    if mutation_required and not gates.get("mutation_passed", False):
        return "non_discriminating_test"
    return "verified"


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0
