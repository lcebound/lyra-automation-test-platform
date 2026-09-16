from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError
from LyraTestAgent.tools.llm_cqtest_generator import generate_cqtest_with_llm
from LyraTestAgent.tools.testspec import TestSpec


CPP = r'''#include "CQTest.h"
#include "GameFramework/Character.h"
#include "GameFramework/CharacterMovementComponent.h"

#if WITH_AUTOMATION_TESTS
TEST_CLASS_WITH_FLAGS(FGeneratedJump, "Project.CQTest.Generated", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
{
    ACharacter* Character = nullptr;
    // LYRA_TRACE ARRANGE-1 phase=arrange semantics=harness
    BEFORE_EACH() { Character = NewObject<ACharacter>(); }

    TEST_METHOD(B_Test_JumpFive)
    {
        // LYRA_TRACE ACT-1 phase=act semantics=jump
        for (int32 Index = 0; Index < 5; ++Index) { Character->Jump(); }
        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));
    }
};
#endif
'''

COMPOSITE_CPP = r'''#include "CQTest.h"
#include "GameFramework/Character.h"
#include "GameFramework/CharacterMovementComponent.h"
#include "Components/CapsuleComponent.h"

#if WITH_AUTOMATION_TESTS
TEST_CLASS_WITH_FLAGS(FGeneratedComposite, "Project.CQTest.Generated", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
{
    ACharacter* Character = nullptr;
    // LYRA_TRACE ARRANGE-1 phase=arrange semantics=harness
    BEFORE_EACH() { Character = NewObject<ACharacter>(); }

    TEST_METHOD(B_Test_JumpLandCrouch)
    {
        // LYRA_TRACE ACT-1 phase=act semantics=jump
        Character->Jump();
        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));
        // LYRA_TRACE ACT-2 phase=act semantics=grounded
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsMovingOnGround()));
        // LYRA_TRACE ASSERT-2 phase=assert semantics=grounded
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsMovingOnGround()));
        // LYRA_TRACE ACT-3 phase=act semantics=crouch
        Character->Crouch();
        // LYRA_TRACE ASSERT-3 phase=assert semantics=crouch,capsule
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsCrouching()));
        ASSERT_THAT(IsTrue(Character->GetCapsuleComponent()->GetUnscaledCapsuleHalfHeight() > 0.0f));
    }
};
#endif
'''

RUNNING_JUMP_CPP = r'''#include "CQTest.h"
#include "GameFramework/Actor.h"
#include "GameFramework/Character.h"
#include "GameFramework/Pawn.h"

#if WITH_AUTOMATION_TESTS
TEST_CLASS_WITH_FLAGS(FGeneratedRunningJump, "Project.CQTest.Generated", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
{
    ACharacter* Character = nullptr;
    APawn* Pawn = nullptr;
    FVector StartLocation = FVector::ZeroVector;
    // LYRA_TRACE ARRANGE-1 phase=arrange semantics=harness
    BEFORE_EACH() { Character = NewObject<ACharacter>(); Pawn = Character; }

    TEST_METHOD(B_Test_RunningJump)
    {
        // LYRA_TRACE ACT-1 phase=act semantics=move_forward
        StartLocation = Character->GetActorLocation();
        Pawn->AddMovementInput(FVector::ForwardVector, 1.0f);
        // LYRA_TRACE ACT-2 phase=act semantics=jump
        Character->Jump();
        // LYRA_TRACE ASSERT-1 phase=assert semantics=horizontal_displacement
        AActor* Actor = Character;
        ASSERT_THAT(IsTrue(FVector::DistSquared2D(StartLocation, Actor->GetActorLocation()) > 0.0f));
    }
};
#endif
'''


class LlmCqTestGeneratorTests(unittest.TestCase):
    def test_active_exploration_batch_limits_exposed_functions(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration

        sources = [{"symbol": "UComponent", "functions": ["Primary", "Alternative"]}]
        plan = {
            "exploration": {"active_candidate_ids": ["C2"]},
            "capability_candidates": [
                {"candidate_id": "C1", "symbol": "UComponent", "function": "Primary"},
                {"candidate_id": "C2", "symbol": "UComponent", "function": "Alternative"},
            ],
            "execution_graph": {"nodes": []},
        }
        scoped = _scope_sources_to_active_exploration(sources, plan)
        self.assertEqual(scoped[0]["functions"], ["Alternative"])

    def test_running_jump_accepts_add_movement_input_and_displacement_oracle(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.RunningJump",
            target_module="ShooterTestsRuntime",
            arrange=["准备角色"],
            act=["向前移动使角色达到奔跑速度", "在奔跑过程中触发跳跃"],
            assert_=["断言角色在跳跃期间水平位移增加"],
        )
        bindings = [
            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
            {"requirement_id": "ACT-1", "symbols": ["APawn"], "functions": ["AddMovementInput"]},
            {"requirement_id": "ACT-2", "symbols": ["ACharacter"], "functions": ["Jump"]},
            {"requirement_id": "ASSERT-1", "symbols": ["AActor"], "functions": ["GetActorLocation"]},
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=testspec,
                project_root=root,
                related_sources=[],
                similar_tests=[],
                llm_config={"mock_response": {"cpp": RUNNING_JUMP_CPP, "bindings": bindings}},
            )
        self.assertEqual(spec.status, "executable")
        self.assertIn("AddMovementInput", generated.patch)
        assertion = next(binding for binding in spec.bindings if binding.requirement_id == "ASSERT-1")
        self.assertEqual(assertion.semantic_keys, ["horizontal_displacement"])

    def test_unbound_member_call_is_rejected_even_when_omitted_from_bindings(self) -> None:
        invented = CPP.replace("Character->Jump()", "Character->InventedJump()")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "InventedJump"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": invented,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": [], "functions": []},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_single_retry_feedback_aggregates_independent_cpp_errors(self) -> None:
        invalid = CPP.replace(
            "// LYRA_TRACE ACT-1 phase=act semantics=jump",
            "// LYRA_TRACE TEMP phase=act semantics=jump",
        ).replace(
            "// LYRA_TRACE ASSERT-1 phase=assert semantics=jump",
            "// LYRA_TRACE ACT-1 phase=act semantics=jump",
        ).replace(
            "// LYRA_TRACE TEMP phase=act semantics=jump",
            "// LYRA_TRACE ASSERT-1 phase=assert semantics=jump",
        ).replace(
            "ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));",
            "const bool bFalling = Character->GetCharacterMovement()->IsFalling();",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaises(CqTestGenerationError) as raised:
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "max_generation_attempts": 1,
                        "mock_response": {
                            "cpp": invalid,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        },
                    },
                )
        diagnostics = raised.exception.diagnostics
        messages = "\n".join(
            issue["message"]
            for issue in diagnostics["last_error"]["issues"]
        )
        self.assertIn("trace order", messages)
        self.assertIn("no meaningful assertion", messages)
        self.assertEqual(len(diagnostics["attempt_diagnostics"]), 1)

    def test_assertion_macro_allows_whitespace_before_parenthesis(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _contains_assertion

        self.assertTrue(_contains_assertion("ASSERT_THAT (IsTrue(Value));"))
        self.assertTrue(_contains_assertion("TestTrue (TEXT(\"value\"), Value);"))

    def test_each_assert_trace_requires_its_own_assertion(self) -> None:
        missing_assert = CPP.replace(
            "ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));",
            "const bool bFalling = Character->GetCharacterMovement()->IsFalling();",
        ).replace(
            "BEFORE_EACH() { Character = NewObject<ACharacter>(); }",
            "BEFORE_EACH() { Character = NewObject<ACharacter>(); ASSERT_THAT(IsNotNull(Character)); }",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "ASSERT-1"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": missing_assert,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_observer_call_must_feed_the_assertion(self) -> None:
        disconnected = CPP.replace(
            "ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));",
            "const bool bFalling = Character->GetCharacterMovement()->IsFalling();\n"
            "        ASSERT_THAT(IsTrue(true));",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "does not use a value"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": disconnected,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_allowed_type_name_is_not_treated_as_a_function_binding(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _validate_bindings

        with self.assertRaises(CqTestGenerationError):
            _validate_bindings(
                [("ARRANGE-1", "arrange", "创建 Lyra 角色")],
                [
                    {
                        "requirement_id": "ARRANGE-1",
                        "symbols": ["ALyraCharacter"],
                        "functions": ["ALyraCharacter"],
                    }
                ],
                [
                    {
                        "symbol": "ALyraCharacter",
                        "header": "Source/LyraGame/Character/LyraCharacter.h",
                        "include": "Character/LyraCharacter.h",
                        "functions": ["ToggleCrouch"],
                    }
                ],
            )

    def test_composite_state_checkpoints_follow_action_sequence(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.JumpLandCrouch",
            target_module="ShooterTestsRuntime",
            arrange=["准备角色"],
            act=["触发角色跳跃", "等待角色落地恢复站立", "触发角色蹲伏"],
            assert_=[
                "跳跃后 IsFalling 返回 true",
                "落地后 IsMovingOnGround 返回 true",
                "蹲伏后 IsCrouching 返回 true且胶囊体高度缩小",
            ],
        )
        bindings = [
            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
            {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
            {
                "requirement_id": "ACT-2",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsMovingOnGround"],
            },
            {"requirement_id": "ACT-3", "symbols": ["ACharacter"], "functions": ["Crouch"]},
            {
                "requirement_id": "ASSERT-1",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsFalling"],
            },
            {
                "requirement_id": "ASSERT-2",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsMovingOnGround"],
            },
            {
                "requirement_id": "ASSERT-3",
                "symbols": ["UCharacterMovementComponent", "ACharacter", "UCapsuleComponent"],
                "functions": ["IsCrouching", "GetCapsuleComponent", "GetUnscaledCapsuleHalfHeight"],
            },
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=testspec,
                project_root=root,
                related_sources=[],
                similar_tests=[],
                llm_config={"mock_response": {"cpp": COMPOSITE_CPP, "bindings": bindings}},
            )
        self.assertEqual(spec.status, "executable")
        self.assertIn("LYRA_TRACE ASSERT-1", generated.patch)

    def test_unique_function_owner_is_inferred_for_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            _, spec = generate_cqtest_with_llm(
                testspec=self._testspec(),
                project_root=root,
                related_sources=self._sources(),
                similar_tests=[],
                llm_config={
                    "mock_response": {
                        "cpp": CPP,
                        "bindings": [
                            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                            {"requirement_id": "ACT-1", "symbols": [], "functions": ["Jump"]},
                            {
                                "requirement_id": "ASSERT-1",
                                "symbols": ["UCharacterMovementComponent"],
                                "functions": ["IsFalling"],
                            },
                        ],
                    }
                },
            )
        act_binding = next(binding for binding in spec.bindings if binding.requirement_id == "ACT-1")
        self.assertEqual(act_binding.symbols, ["ACharacter"])

    def test_grounded_llm_cpp_produces_traced_patch(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module = root / "Plugins/Test/Source/ShooterTestsRuntime"
            module.mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=self._testspec(),
                project_root=root,
                related_sources=self._sources(),
                similar_tests=[],
                llm_config={
                    "mock_response": {
                        "cpp": CPP,
                        "bindings": [
                            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                            {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                            {
                                "requirement_id": "ASSERT-1",
                                "symbols": ["UCharacterMovementComponent"],
                                "functions": ["IsFalling"],
                            },
                        ],
                    }
                },
            )
        self.assertEqual(spec.status, "executable")
        self.assertEqual(spec.strategy, "llm_new_implementation")
        self.assertEqual(generated.trace_review["status"], "pass")
        self.assertIn("Character->Jump()", generated.patch)

    def test_non_indexed_include_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "non-indexed includes"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": CPP.replace('#include "CQTest.h"', '#include "CQTest.h"\n#include "Invented/Unsafe.h"'),
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_validation_feedback_retries_with_a_corrected_candidate(self) -> None:
        invalid = CPP.replace('#include "CQTest.h"', '#include "CQTest.h"\n#include "Invented/Unsafe.h"')
        bindings = [
            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
            {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
            {
                "requirement_id": "ASSERT-1",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsFalling"],
            },
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=self._testspec(),
                project_root=root,
                related_sources=self._sources(),
                similar_tests=[],
                llm_config={
                    "max_generation_attempts": 2,
                    "mock_responses": [
                        {"cpp": invalid, "bindings": bindings},
                        {"cpp": CPP, "bindings": bindings},
                    ],
                },
            )
        self.assertEqual(spec.status, "executable")
        self.assertEqual(spec.generation_attempts, 2)
        self.assertTrue(any("non-indexed includes" in item for item in spec.validation_feedback))
        self.assertNotIn("Invented/Unsafe.h", generated.patch)

    def test_validation_feedback_stops_after_bounded_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            artifacts = root / "attempts"
            with self.assertRaisesRegex(CqTestGenerationError, "after 2 attempts") as raised:
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    attempt_artifact_dir=artifacts,
                    llm_config={
                        "max_generation_attempts": 2,
                        "mock_responses": [{"cpp": "", "bindings": []}],
                    },
                )
            first_artifact_exists = (artifacts / "attempt-01.json").exists()
            second_artifact_text = (artifacts / "attempt-02.json").read_text(encoding="utf-8")
        self.assertEqual(raised.exception.code, "llm_validation_exhausted")
        self.assertEqual(raised.exception.diagnostics["attempts"], 2)
        self.assertEqual(len(raised.exception.diagnostics["validation_feedback"]), 2)
        self.assertEqual(len(raised.exception.diagnostics["attempt_artifacts"]), 2)
        self.assertTrue(first_artifact_exists)
        self.assertIn('"status": "rejected"', second_artifact_text)

    def test_requirement_cannot_use_code_from_another_trace_segment(self) -> None:
        misplaced = CPP.replace(
            "for (int32 Index = 0; Index < 5; ++Index) { Character->Jump(); }\n"
            "        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump",
            "// action intentionally missing from ACT-1\n"
            "        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump\n"
            "        for (int32 Index = 0; Index < 5; ++Index) { Character->Jump(); }",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "ACT-1"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": misplaced,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    @staticmethod
    def _testspec() -> TestSpec:
        return TestSpec(
            test_name="Lyra.JumpFive",
            target_module="ShooterTestsRuntime",
            arrange=["准备角色"],
            act=["连续跳 5 下"],
            assert_=["角色跳跃后 IsFalling 为真"],
            source_dependencies=["ACharacter", "UCharacterMovementComponent"],
        )

    @staticmethod
    def _sources() -> list[dict[str, object]]:
        return [
            {
                "symbol": "ACharacter",
                "header": "Source/Engine/GameFramework/Character.h",
                "functions": ["Jump"],
            },
            {
                "symbol": "UCharacterMovementComponent",
                "header": "Source/Engine/GameFramework/CharacterMovementComponent.h",
                "functions": ["IsFalling"],
            },
        ]


if __name__ == "__main__":
    unittest.main()
