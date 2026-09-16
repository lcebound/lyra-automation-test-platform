from __future__ import annotations

import json
import unittest
from pathlib import Path

from LyraTestAgent.tools.agent_eval import aggregate_agent_evals, evaluate_agent_run


def _successful_run() -> dict:
    return {
        "id": "success",
        "status": "completed",
        "implementation_plan": {"plan_verification": {"valid": True}},
        "execution": {
            "build": {"executed": True, "passed": True},
            "discovery": {"executed": True, "status": "found"},
            "test": {"executed": True, "passed": True, "status": "passed"},
            "mutation": {
                "status": "passed",
                "executed": True,
                "passed": True,
                "profiles": [{"id": "fault"}],
                "results": [{"mutant_killed": True, "restored_passed": True}],
            },
        },
        "verification": {
            "level": "mutation_verified",
            "catalog_ready": True,
            "requested_platforms": ["windows"],
            "verified_platforms": ["windows"],
        },
    }


class AgentEvalTests(unittest.TestCase):
    def test_detects_false_completion_without_runtime_evidence(self) -> None:
        run = _successful_run()
        run["execution"]["test"] = {"executed": False, "passed": None, "status": "not_run"}

        result = evaluate_agent_run(run)

        self.assertTrue(result["false_completion"])
        self.assertEqual(result["category"], "false_completion")
        self.assertFalse(result["verified_success"])

    def test_mutant_survival_marks_test_non_discriminating(self) -> None:
        run = _successful_run()
        run["status"] = "verification_failed"
        run["verification"]["catalog_ready"] = False
        run["verification"]["level"] = "runtime_verified"
        run["execution"]["mutation"]["passed"] = False
        run["execution"]["mutation"]["status"] = "failed"
        run["execution"]["mutation"]["results"][0]["mutant_killed"] = False

        result = evaluate_agent_run(run)

        self.assertEqual(result["category"], "non_discriminating_test")
        self.assertEqual(result["mutation_kill_rate"], 0.0)

    def test_aggregate_reports_gate_and_false_completion_rates(self) -> None:
        failed = _successful_run()
        failed["id"] = "bad"
        failed["execution"]["build"] = {"executed": True, "passed": False}
        aggregate = aggregate_agent_evals([_successful_run(), failed])

        self.assertEqual(aggregate["total"], 2)
        self.assertEqual(aggregate["verified_success_rate"], 0.5)
        self.assertEqual(aggregate["false_completion_rate"], 0.5)
        self.assertEqual(aggregate["gate_pass_rates"]["build_passed"], 0.5)

    def test_architecture_dataset_covers_required_failure_classes(self) -> None:
        path = Path(__file__).parents[1] / "evals" / "architecture_cases.json"
        cases = json.loads(path.read_text(encoding="utf-8"))
        categories = {case["expected_category"] for case in cases}

        self.assertTrue({
            "verified", "invalid_plan", "compile_failure", "behavior_failure",
            "non_discriminating_test", "platform_gap", "false_completion",
        } <= categories)
        for case in cases:
            self.assertEqual(
                evaluate_agent_run(case["run"])["category"],
                case["expected_category"],
                case["id"],
            )


if __name__ == "__main__":
    unittest.main()
