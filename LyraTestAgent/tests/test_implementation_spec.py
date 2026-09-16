from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.implementation_spec import (
    build_implementation_spec,
    review_generated_trace,
    semantic_keys_for_text,
    trace_markers,
)
from LyraTestAgent.tools.cqtest_generator import _inject_trace_markers
from LyraTestAgent.tools.testspec import TestSpec


class ImplementationSpecTests(unittest.TestCase):
    def test_negative_state_assertion_is_not_a_global_forbidden_behavior(self) -> None:
        testspec = TestSpec(
            test_name="InventoryState",
            target_behavior="丢弃并重新拾取物品",
            act=["丢弃物品", "拾取物品"],
            assert_=["丢弃后物品不在装备栏", "拾取后物品重新进入装备栏"],
        )
        from LyraTestAgent.tools.implementation_spec import _forbidden_semantics

        self.assertNotIn("inventory", _forbidden_semantics(testspec))

    def test_shooter_fixture_name_is_not_weapon_fire_semantic(self) -> None:
        keys = semantic_keys_for_text("加载 L_ShooterTest_Basic 并创建 FShooterTestsActorInputTestHelper")
        self.assertNotIn("weapon_fire", keys)

    def test_drop_and_pickup_are_distinct_implementation_semantics(self) -> None:
        keys = semantic_keys_for_text("通过 Lyra 装备流程丢弃当前枪械，再拾取对应 Pickup。")
        self.assertIn("weapon_drop", keys)
        self.assertIn("item_pickup", keys)

    def test_reference_must_cover_action_count_and_assertion(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            relative = "Plugins/Test/Source/ShooterTestsRuntime/Private/Jump.cpp"
            path = root / relative
            path.parent.mkdir(parents=True)
            path.write_text(
                'TEST_CLASS_WITH_FLAGS(FJump, "Project.CQTest", EAutomationTestFlags::EditorContext)\n'
                '{ BEFORE_EACH() { LoadMap(); } TEST_METHOD(JumpFive) '
                '{ for (int32 I=0; I<5; ++I) { Character->Jump(); ASSERT_THAT(IsTrue(Movement->IsFalling())); } } };',
                encoding="utf-8",
            )
            spec = build_implementation_spec(
                self._jump_spec(),
                root,
                [{"implementation": {"file": relative, "run_filter": "JumpFive"}}],
                [{"symbol": "ACharacter", "header": "GameFramework/Character.h", "functions": ["Jump"]}],
            )
        self.assertEqual(spec.status, "executable")
        self.assertEqual(spec.coverage, 1.0)
        markers = {binding.phase: marker for binding, marker in zip(spec.bindings, trace_markers(spec), strict=True)}
        patch = "\n".join(
            [
                "+TEST_METHOD(B_Test_JumpFive)",
                "+{",
                f"+// {markers['arrange']}",
                f"+// {markers['act']}",
                "+for (int32 I=0; I<5; ++I) { Character->Jump(); }",
                f"+// {markers['assert']}",
                "+ASSERT_THAT(IsTrue(Movement->IsFalling()));",
                "+}",
            ]
        )
        self.assertEqual(review_generated_trace(patch, spec)["status"], "pass")

        detached_patch = (
            "\n".join(f"+// {marker}" for marker in trace_markers(spec))
            + "\n+TEST_METHOD(B_Test_JumpFive)\n+{\n+Character->Jump();\n"
            "+ASSERT_THAT(IsTrue(Movement->IsFalling()));\n+}"
        )
        detached_review = review_generated_trace(detached_patch, spec)
        self.assertEqual(detached_review["status"], "fail")
        self.assertTrue(detached_review["invalid_marker_location_ids"])

        method = "TEST_METHOD(JumpFive)\n{\nCharacter->Jump();\nASSERT_THAT(IsTrue(Movement->IsFalling()));\n}"
        traced_method = _inject_trace_markers(method, "JumpFive", spec)
        self.assertNotIn("TEST_METHOD(JumpFive)\n// LYRA_TRACE", traced_method)
        self.assertIn("TEST_METHOD(JumpFive)\n{\n// LYRA_TRACE", traced_method)
        traced_patch = "\n".join("+" + line for line in traced_method.splitlines())
        self.assertEqual(review_generated_trace(traced_patch, spec)["status"], "pass")

    def test_reference_with_damage_is_rejected_when_damage_is_forbidden(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            relative = "Plugins/Test/Source/ShooterTestsRuntime/Private/Fire.cpp"
            path = root / relative
            path.parent.mkdir(parents=True)
            path.write_text(
                'TEST_CLASS_WITH_FLAGS(FFire, "Project.CQTest", EAutomationTestFlags::EditorContext)\n'
                '{ BEFORE_EACH() { LoadMap(); } TEST_METHOD(Fire) '
                '{ FireWeapon(); ASSERT_THAT(IsTrue(CurrentAmmo < StartingAmmo)); ASSERT_THAT(IsTrue(Health < StartHealth)); } };',
                encoding="utf-8",
            )
            testspec = TestSpec(
                test_name="Lyra.Fire.AmmoOnly",
                target_behavior="开火但不验证伤害，只验证弹药减少",
                arrange=["加载地图"],
                act=["触发武器开火"],
                assert_=["弹药减少", "不验证生命值下降"],
                source_dependencies=["ULyraRangedWeaponInstance"],
            )
            spec = build_implementation_spec(
                testspec,
                root,
                [{"implementation": {"file": relative, "run_filter": "Fire"}}],
                [{"symbol": "ULyraRangedWeaponInstance", "header": "Weapons/LyraRangedWeaponInstance.h", "functions": ["Fire"]}],
            )
        self.assertEqual(spec.status, "draft")
        self.assertIn("damage", spec.forbidden_semantics)
        self.assertTrue(any("禁止" in blocker for blocker in spec.blockers))

    def test_minimal_reference_is_selected_over_one_with_extra_action(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            relative = "Plugins/Test/Source/ShooterTestsRuntime/Private/Fire.cpp"
            path = root / relative
            path.parent.mkdir(parents=True)
            path.write_text(
                'TEST_CLASS_WITH_FLAGS(FFire, "Project.CQTest", EAutomationTestFlags::EditorContext)\n'
                '{ BEFORE_EACH() { LoadMap(); } '
                'TEST_METHOD(SwitchThenFire) { SwitchEquipment(); FireWeapon(); ASSERT_THAT(IsTrue(CurrentAmmo < StartAmmo)); } '
                'TEST_METHOD(FireOnly) { FireWeapon(); ASSERT_THAT(IsTrue(CurrentAmmo < StartAmmo)); } };',
                encoding="utf-8",
            )
            testspec = TestSpec(
                test_name="Lyra.Fire.Ammo",
                arrange=["加载地图"],
                act=["武器开火"],
                assert_=["弹药减少"],
                source_dependencies=["ULyraRangedWeaponInstance"],
                forbidden_behaviors=["damage"],
            )
            spec = build_implementation_spec(
                testspec,
                root,
                [
                    {"implementation": {"file": relative, "run_filter": "SwitchThenFire"}},
                    {"implementation": {"file": relative, "run_filter": "FireOnly"}},
                ],
                [{"symbol": "ULyraRangedWeaponInstance", "header": "Weapons/LyraRangedWeaponInstance.h", "functions": ["Fire"]}],
            )
        self.assertEqual(spec.status, "executable")
        self.assertEqual(spec.reference_method, "FireOnly")
        self.assertEqual(spec.unrequested_semantics, [])

    def test_multiple_reference_methods_can_cover_one_composite_spec(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            relative = "Plugins/Test/Source/ShooterTestsRuntime/Private/Movement.cpp"
            path = root / relative
            path.parent.mkdir(parents=True)
            path.write_text(
                'TEST_CLASS_WITH_FLAGS(FMovement, "Project.CQTest", EAutomationTestFlags::EditorContext)\n'
                '{ BEFORE_EACH() { LoadMap(); } '
                'TEST_METHOD(Jump) { Character->Jump(); ASSERT_THAT(IsTrue(Movement->IsFalling())); } '
                'TEST_METHOD(Crouch) { Character->Crouch(); ASSERT_THAT(IsTrue(Movement->IsCrouching())); } };',
                encoding="utf-8",
            )
            testspec = TestSpec(
                test_name="Lyra.JumpThenCrouch",
                arrange=["加载地图"],
                act=["触发跳跃", "触发蹲伏"],
                assert_=["跳跃后 IsFalling 为真", "蹲伏后 IsCrouching 为真"],
                source_dependencies=["ACharacter", "UCharacterMovementComponent"],
            )
            spec = build_implementation_spec(
                testspec,
                root,
                [
                    {"implementation": {"file": relative, "run_filter": "Jump"}},
                    {"implementation": {"file": relative, "run_filter": "Crouch"}},
                ],
                [
                    {"symbol": "ACharacter", "header": "GameFramework/Character.h", "functions": ["Jump", "Crouch"]},
                    {
                        "symbol": "UCharacterMovementComponent",
                        "header": "GameFramework/CharacterMovementComponent.h",
                        "functions": ["IsFalling", "IsCrouching"],
                    },
                ],
            )
        self.assertEqual(spec.status, "composable")
        self.assertEqual(spec.strategy, "composed_references")
        self.assertEqual(spec.coverage, 1.0)
        self.assertEqual({item["method"] for item in spec.references}, {"Jump", "Crouch"})

    @staticmethod
    def _jump_spec() -> TestSpec:
        return TestSpec(
            test_name="Lyra.JumpFive",
            target_behavior="连续跳五下",
            arrange=["加载地图"],
            act=["连续跳五下"],
            assert_=["每次跳跃后 IsFalling 为真"],
            source_dependencies=["ACharacter"],
        )


if __name__ == "__main__":
    unittest.main()
