from __future__ import annotations

import unittest

from LyraTestAgent.tools.plan_verifier import verify_execution_plan


class PlanVerifierTests(unittest.TestCase):
    def test_assertion_requires_observer_oracle_and_data_edge(self) -> None:
        result = verify_execution_plan(
            [{"requirement_id": "ASSERT-1", "phase": "assert"}],
            {
                "nodes": [{
                    "node_id": "ORACLE",
                    "requirement_id": "ASSERT-1",
                    "requirement_ids": ["ASSERT-1"],
                    "operator": "oracle",
                    "oracle": {"operator": "equals", "expected": True},
                    "status": "resolved",
                }],
                "edges": [],
            },
        )
        self.assertFalse(result.ready)
        self.assertEqual(
            {issue.code for issue in result.issues},
            {"observer_missing", "observer_oracle_disconnected"},
        )

    def test_composed_command_path_is_a_valid_operator_dag(self) -> None:
        result = verify_execution_plan(
            [{"requirement_id": "ACT-1", "phase": "act"}],
            {
                "nodes": [
                    {
                        "node_id": "RESOLVE",
                        "requirement_id": "ACT-1",
                        "operator": "command",
                        "symbol": "UFixture",
                        "function": "ResolvePawn",
                        "status": "resolved",
                    },
                    {
                        "node_id": "JUMP",
                        "requirement_id": "ACT-1",
                        "operator": "command",
                        "symbol": "ACharacter",
                        "function": "Jump",
                        "status": "resolved",
                    },
                ],
                "edges": [{"source": "RESOLVE", "target": "JUMP", "relation": "sequence"}],
            },
        )
        self.assertTrue(result.ready)
        self.assertEqual(result.coverage, 1.0)

    def test_cycle_is_rejected_even_when_each_operator_is_resolved(self) -> None:
        result = verify_execution_plan(
            [{"requirement_id": "ACT-1", "phase": "act"}],
            {
                "nodes": [
                    {"node_id": "A", "requirement_id": "ACT-1", "operator": "command", "symbol": "T", "function": "A", "status": "resolved"},
                    {"node_id": "B", "requirement_id": "ACT-1", "operator": "command", "symbol": "T", "function": "B", "status": "resolved"},
                ],
                "edges": [
                    {"source": "A", "target": "B", "relation": "sequence"},
                    {"source": "B", "target": "A", "relation": "sequence"},
                ],
            },
        )
        self.assertFalse(result.ready)
        self.assertIn("cycle", {issue.code for issue in result.issues})


if __name__ == "__main__":
    unittest.main()
