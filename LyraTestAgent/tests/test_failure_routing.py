from __future__ import annotations

import unittest
import tempfile
from pathlib import Path

from LyraTestAgent.tools.failure_routing import classify_execution_failure
from LyraTestAgent.tools.implementation_plan import ImplementationPlan, upgrade_plan_evidence
from LyraTestAgent.tools.requirement_contract import RequirementContract
from LyraTestAgent.tools.verified_capabilities import load_matching_capabilities, persist_runtime_verified_plan


class FailureRoutingTests(unittest.TestCase):
    def test_runtime_assertion_routes_back_to_exploration(self) -> None:
        route = classify_execution_failure(
            {
                "build": {"passed": True},
                "discovery": {"status": "found"},
                "test": {"passed": False, "errors": ["Assertion failed: Expected true, Actual false"]},
            }
        )
        self.assertEqual(route.category, "oracle_or_behavior_error")
        self.assertEqual(route.route, "exploration")

    def test_compile_api_error_routes_to_code_generation(self) -> None:
        route = classify_execution_failure(
            {"build": {"passed": False, "errors": ["no member named Activate"]}}
        )
        self.assertEqual(route.category, "api_or_compile_error")
        self.assertEqual(route.route, "code_generation")

    def test_runtime_gate_upgrades_only_validated_evidence(self) -> None:
        plan = ImplementationPlan(
            status="executable",
            summary="ready",
            mode="grounded_implementation",
            planning_status="ready",
            confidence=0.85,
            evidence=[
                {
                    "evidence_id": "E1",
                    "requirement_id": "ACT-1",
                    "kind": "validated_generated_binding",
                    "level": "source_verified",
                    "confidence": 0.85,
                },
                {
                    "evidence_id": "E2",
                    "requirement_id": "ACT-1",
                    "kind": "source_declaration",
                    "level": "source_verified",
                    "confidence": 0.65,
                },
            ],
        )
        upgraded = upgrade_plan_evidence(
            plan,
            level="runtime_verified",
            source="workspace",
            verified_requirement_ids={"ACT-1"},
        )
        self.assertEqual(upgraded.confidence, 0.85)
        self.assertEqual(upgraded.evidence[0]["level"], "runtime_verified")
        self.assertEqual(upgraded.evidence[1]["level"], "source_verified")

    def test_runtime_pass_without_requirement_results_does_not_upgrade_every_binding(self) -> None:
        plan = ImplementationPlan(
            status="executable",
            summary="ready",
            mode="grounded_implementation",
            planning_status="ready",
            confidence=0.5,
            evidence=[
                {
                    "evidence_id": "E1",
                    "requirement_id": "ACT-1",
                    "kind": "validated_generated_binding",
                    "level": "compile_verified",
                }
            ],
        )
        upgraded = upgrade_plan_evidence(plan, level="runtime_verified", source="workspace")
        self.assertEqual(upgraded.evidence[0]["level"], "compile_verified")

    def test_only_runtime_verified_binding_is_persisted_and_retrievable(self) -> None:
        plan = {
            "requirements": [
                {"requirement_id": "ACT-1", "phase": "act", "intent": "invoke", "goal": "激活相位门"},
            ],
            "execution_graph": {
                "nodes": [
                    {
                        "requirement_id": "ACT-1",
                        "status": "resolved",
                        "symbol": "UPhaseGateComponent",
                        "function": "ActivatePhaseGate",
                        "role": "command",
                        "evidence_ids": ["E1", "E2"],
                    }
                ]
            },
            "evidence": [
                {"evidence_id": "E1", "level": "mutation_verified", "source": "mutation"},
                {"evidence_id": "E2", "level": "source_verified", "source": "header"},
            ],
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "verified.jsonl"
            result = persist_runtime_verified_plan(plan, task_id="task", path=path)
            matches = load_matching_capabilities(
                [RequirementContract("ACT-9", "act", "invoke", "subject", "再次激活相位门")],
                path,
            )
        self.assertEqual(result["added_or_updated"], 1)
        self.assertEqual(matches["ACT-9"][0]["function"], "ActivatePhaseGate")

    def test_runtime_only_evidence_is_not_persisted_to_capability_registry(self) -> None:
        plan = {
            "requirements": [{"requirement_id": "ACT-1", "phase": "act", "goal": "激活"}],
            "execution_graph": {
                "nodes": [{
                    "requirement_id": "ACT-1",
                    "status": "resolved",
                    "symbol": "UComponent",
                    "function": "Activate",
                    "role": "command",
                    "evidence_ids": ["E1"],
                }]
            },
            "evidence": [{"evidence_id": "E1", "level": "runtime_verified"}],
        }
        with tempfile.TemporaryDirectory() as temp:
            result = persist_runtime_verified_plan(plan, task_id="task", path=Path(temp) / "verified.jsonl")
        self.assertEqual(result["added_or_updated"], 0)


if __name__ == "__main__":
    unittest.main()
