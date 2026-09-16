from __future__ import annotations

import unittest

from LyraTestAgent.tools.implementation_spec import execution_sequence_for_requirements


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


if __name__ == "__main__":
    unittest.main()
