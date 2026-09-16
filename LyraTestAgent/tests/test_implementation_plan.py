from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.implementation_plan import build_implementation_plan
from LyraTestAgent.tools.testspec import TestSpec


class ImplementationPlanTests(unittest.TestCase):
    def test_standard_cqtest_reference_is_executable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                'TEST_CLASS_WITH_FLAGS(FSample, "Project.CQTest.ShooterTests.Generated", EAutomationTestFlags::EditorContext)\n'
                "{\nBEFORE_EACH() { LoadMap(); }\n"
                "TEST_METHOD(B_Test_Sample) { for (int32 Index = 0; Index < 5; ++Index) { InputCrouch(); ASSERT_THAT(IsTrue(IsCrouched())); } }\n};\n",
                encoding="utf-8",
            )
            plan = build_implementation_plan(
                _testspec(),
                root,
                [{"implementation": {"file": source.relative_to(root).as_posix(), "run_filter": "B_Test_Sample"}}],
                [{"symbol": "ULyraCharacterMovementComponent", "header": "Source/LyraGame/Character/LyraCharacterMovementComponent.h", "functions": ["IsCrouching"]}],
            )

        self.assertEqual(plan.status, "executable")
        self.assertEqual(plan.implementation_spec["coverage"], 1.0)

    def test_custom_macro_reference_stays_draft(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/ShooterTestsActorAnimationTests.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                'ACTOR_ANIMATION_TEST(InputCrouchAnimationTest, "Project.CQTest.ShooterTests.Actor.Animation")\n'
                "{\nTEST_METHOD(PlayerCrouched_ForwardMovement) {}\n};\n",
                encoding="utf-8",
            )
            plan = build_implementation_plan(
                _testspec(),
                root,
                [{"implementation": {"file": source.relative_to(root).as_posix(), "run_filter": "PlayerCrouched_ForwardMovement"}}],
                [{"symbol": "ULyraCharacterMovementComponent", "header": "Source/LyraGame/Character/LyraCharacterMovementComponent.h"}],
            )

        self.assertEqual(plan.status, "draft")
        self.assertTrue(plan.blockers)


def _testspec() -> TestSpec:
    return TestSpec(
        test_name="Lyra.Generated.RepeatedCrouchFiveTimes",
        test_type="CQTest",
        target_module="ShooterTestsRuntime",
        target_behavior="验证连续蹲起五次。",
        arrange=["加载地图"],
        act=["连续蹲起五次"],
        assert_=["每次蹲起状态正确"],
        source_dependencies=["ULyraCharacterMovementComponent"],
        execution_mode="编辑器自动化",
        risk=[],
        similar_tests=["ref"],
        related_sources=["Source/LyraGame/Character/LyraCharacterMovementComponent.h"],
    )


if __name__ == "__main__":
    unittest.main()
