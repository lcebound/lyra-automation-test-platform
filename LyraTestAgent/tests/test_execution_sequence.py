from __future__ import annotations

import unittest

from LyraTestAgent.tools.implementation_spec import execution_sequence_for_requirements, execution_sequence_for_testspec
from LyraTestAgent.tools.requirement_contract import compile_requirement_contracts
from LyraTestAgent.tools.testspec import TestSpec as Spec


class ExecutionSequenceTests(unittest.TestCase):
    def test_state_assertions_are_interleaved_after_matching_actions(self) -> None:
        requirements = [
            ("ARRANGE-1", "arrange", "准备角色"),
            ("ACT-1", "act", "触发角色跳跃"),
            ("ACT-2", "act", "等待角色落地"),
            ("ACT-3", "act", "触发角色蹲伏"),
            ("ASSERT-1", "assert", "IsFalling 返回 true"),
            ("ASSERT-2", "assert", "IsMovingOnGround 返回 true"),
            ("ASSERT-3", "assert", "IsCrouching 返回 true且胶囊体高度缩小"),
        ]
        sequence = execution_sequence_for_requirements(requirements)

        self.assertEqual(
            [item["requirement_id"] for item in sequence],
            ["ARRANGE-1", "ACT-1", "ASSERT-1", "ACT-2", "ASSERT-2", "ACT-3", "ASSERT-3"],
        )
        self.assertEqual(sequence[2]["checkpoint_after"], "ACT-1")
        self.assertEqual(sequence[6]["checkpoint_after"], "ACT-3")

    def test_tied_semantics_attach_assertion_to_latest_matching_action(self) -> None:
        requirements = [
            ("ARRANGE-1", "arrange", "准备角色"),
            ("ACT-1", "act", "触发角色跳跃"),
            ("ACT-2", "act", "等待角色进入 Falling 移动状态"),
            ("ACT-3", "act", "等待角色落地恢复站立"),
            ("ACT-4", "act", "触发角色蹲伏"),
            ("ASSERT-1", "assert", "跳跃后 IsFalling 移动状态为 true"),
            ("ASSERT-2", "assert", "落地后 IsFalling 为 false"),
            ("ASSERT-3", "assert", "蹲伏后 IsCrouching 移动状态为 true"),
        ]

        sequence = execution_sequence_for_requirements(requirements)

        self.assertEqual(
            [item["requirement_id"] for item in sequence],
            [
                "ARRANGE-1",
                "ACT-1",
                "ACT-2",
                "ASSERT-1",
                "ACT-3",
                "ASSERT-2",
                "ACT-4",
                "ASSERT-3",
            ],
        )

    def test_imported_contract_uses_explicit_checkpoint_and_typed_oracle(self) -> None:
        spec = Spec(
            test_name="Imported", arrange=["准备"], act=["开火", "等待"],
            assert_=["弹药减少"],
            design_contracts=[
                {"requirement_id": "ARRANGE-1", "phase": "arrange", "goal": "准备", "source_id": "P1"},
                {"requirement_id": "ACT-1", "phase": "act", "goal": "开火", "source_id": "S1"},
                {"requirement_id": "ACT-2", "phase": "act", "goal": "等待", "source_id": "S2"},
                {"requirement_id": "ASSERT-1", "phase": "assert", "goal": "弹药减少",
                 "source_id": "O1", "source_kind": "oracle", "checkpoint_after": "ACT-1",
                 "subject": "弹药", "operator": "less_than_baseline", "expected": "开火前弹药",
                 "evidence_refs": ["B-001"]},
            ],
        )
        sequence = execution_sequence_for_testspec(spec)
        self.assertEqual([item["requirement_id"] for item in sequence],
                         ["ARRANGE-1", "ACT-1", "ASSERT-1", "ACT-2"])
        contract = compile_requirement_contracts(spec)[-1]
        self.assertEqual(contract.operator, "less_than_baseline")
        self.assertEqual(contract.expected, "开火前弹药")
        self.assertEqual(contract.checkpoint_after, "ACT-1")
        self.assertEqual(contract.source_id, "O1")
        self.assertEqual(contract.requirement_refs, ["B-001"])

    def test_imported_contract_rejects_stale_test_spec(self) -> None:
        spec = Spec(test_name="Imported", act=["新动作"], design_contracts=[
            {"requirement_id": "ACT-1", "phase": "act", "goal": "旧动作", "source_id": "S1"},
        ])
        with self.assertRaisesRegex(ValueError, "不一致"):
            execution_sequence_for_testspec(spec)


if __name__ == "__main__":
    unittest.main()
