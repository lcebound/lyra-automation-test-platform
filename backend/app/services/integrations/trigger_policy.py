from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TriggerDecision:
    findings: tuple[dict[str, Any], ...]
    suppressed_reason: str | None = None


DEFAULT_RULES: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "test-verdict-failed",
        "version": "1",
        "kind": "test_failure",
        "severity": "high",
        "policy": {"test_verdict": "failed"},
    },
    {
        "rule_id": "explicit-crash-signal",
        "version": "1",
        "kind": "crash",
        "severity": "critical",
        "policy": {"signals": ["crash", "fatal error", "unhandled exception"]},
    },
    {
        "rule_id": "comparable-performance-regression",
        "version": "1",
        "kind": "performance_regression",
        "severity": "high",
        "policy": {"comparison_status": "comparable", "regression": True},
    },
    {
        "rule_id": "execution-infrastructure-failure",
        "version": "1",
        "kind": "infrastructure_failure",
        "severity": "high",
        "policy": {"native_kind": "execution_job", "execution_status": "failed"},
    },
)


class TriggerPolicy:
    def evaluate(
        self,
        result: dict[str, Any],
        run: dict[str, Any],
        rules: list[dict[str, Any]],
    ) -> TriggerDecision:
        if result.get("execution_source") != "real":
            return TriggerDecision((), "simulated_execution")
        if result.get("execution_status") == "canceled":
            return TriggerDecision((), "canceled")
        if run.get("origin") == "agent" or run.get("investigation_id"):
            return TriggerDecision((), "agent_child_run")

        findings: list[dict[str, Any]] = []
        raw_text = " ".join(
            str(value or "")
            for value in (result.get("raw_status"), result.get("summary"), result.get("log_excerpt"))
        ).lower()
        metrics = result.get("metrics") or {}
        comparison = metrics.get("baseline_comparison") or {}
        for rule in rules:
            kind = rule["kind"]
            policy = rule.get("policy") or {}
            facts: dict[str, Any] | None = None
            if kind == "test_failure" and result.get("test_verdict") == policy.get("test_verdict"):
                facts = {
                    "execution_status": result.get("execution_status"),
                    "test_verdict": result.get("test_verdict"),
                    "raw_status": result.get("raw_status"),
                }
            elif kind == "crash" and any(signal in raw_text for signal in policy.get("signals", [])):
                facts = {"matched_signal": next(s for s in policy["signals"] if s in raw_text)}
            elif (
                kind == "performance_regression"
                and comparison.get("comparison_status") == policy.get("comparison_status")
                and bool(comparison.get("regression")) is bool(policy.get("regression"))
            ):
                facts = comparison
            elif (
                kind == "infrastructure_failure"
                and run.get("native_kind") == policy.get("native_kind")
                and result.get("execution_status") == policy.get("execution_status")
            ):
                facts = {
                    "failure_class": result.get("failure_class"),
                    "summary": result.get("summary"),
                    "attempt": result.get("attempt"),
                }
            if facts is not None:
                if result.get("native_reference"):
                    facts = {**facts, "native_reference": result["native_reference"]}
                findings.append(self._finding(result, run, rule, facts))
        return TriggerDecision(tuple(findings))

    @staticmethod
    def _finding(
        result: dict[str, Any], run: dict[str, Any], rule: dict[str, Any], facts: dict[str, Any]
    ) -> dict[str, Any]:
        environment = result.get("environment") or {}
        build = result.get("build") or {}
        incident_parts = [
            run["provider_id"],
            run["project_id"],
            str(build.get("id") or "unknown-build"),
            str((result.get("test_ref") or {}).get("test_id") or run["native_id"]),
            str(environment.get("environment_fingerprint") or environment.get("target_kind") or "unknown-env"),
            rule["kind"],
        ]
        readable = "/".join(part.replace("/", "_") for part in incident_parts)
        incident_key = readable[:430] + "/" + hashlib.sha256(readable.encode()).hexdigest()[:24]
        stable = json.dumps(
            [run["external_run_id"], result["revision"], rule["rule_id"], rule["version"]],
            separators=(",", ":"),
        )
        return {
            "finding_id": "finding-" + hashlib.sha256(stable.encode()).hexdigest()[:32],
            "incident_key": incident_key,
            "kind": rule["kind"],
            "severity": rule["severity"],
            "rule_id": rule["rule_id"],
            "rule_version": rule["version"],
            "facts": facts,
            "evidence_refs": [],
            "evidence_pending": True,
        }
