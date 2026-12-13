from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.build_existing_tests_index import (
    build_cqtest_implementation_index,
    build_cqtest_method_index,
    build_execution_controller_index,
    ensure_cqtest_indexes_fresh,
)
from LyraTestAgent.tools.test_retriever import retrieve_similar_tests
from LyraTestAgent.tools.symbol_lookup import search_lyra_source


class HybridRetrievalTests(unittest.TestCase):
    def test_cqtest_indexes_refresh_when_test_source_is_newer(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Sample.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                'TEST_CLASS_WITH_FLAGS(FSample, "Project.CQTest.Sample", Flags) '
                "{ TEST_METHOD(Jump) { Jump(); ASSERT_THAT(IsTrue(IsFalling())); } };",
                encoding="utf-8",
            )
            implementations = root / "indexes" / "implementations.jsonl"
            methods = root / "indexes" / "methods.jsonl"
            first = ensure_cqtest_indexes_fresh(root, implementations, methods)
            second = ensure_cqtest_indexes_fresh(root, implementations, methods)
            source.write_text(
                source.read_text(encoding="utf-8").replace(
                    "};", " TEST_METHOD(MoveForward) { AddMovementInput(); } };"
                ),
                encoding="utf-8",
            )
            future = max(implementations.stat().st_mtime, methods.stat().st_mtime) + 5.0
            source.touch()
            import os

            os.utime(source, (future, future))
            third = ensure_cqtest_indexes_fresh(root, implementations, methods)
            methods_text = methods.read_text(encoding="utf-8")

        self.assertTrue(first["rebuilt"])
        self.assertFalse(second["rebuilt"])
        self.assertEqual(third["reason"], "cqtest_source_newer_than_index")
        self.assertIn("MoveForward", methods_text)

    def test_refined_running_jump_query_retrieves_movement_and_jump_references(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            self._write_jsonl(platform, [])
            self._write_jsonl(
                methods,
                [
                    self._method("MoveForward", ["move_forward"]),
                    self._method("JumpLeavesGround", ["jump", "airborne"]),
                ],
            )
            result = retrieve_similar_tests(
                "施加持续向前移动\n在奔跑过程中跳跃\n断言水平位移增加",
                platform,
                limit=5,
                method_index_path=methods,
                minimum_confidence=0.01,
            )
        covered = {semantic for entry in result for semantic in entry["retrieval"]["matched_semantics"]}
        self.assertIn("move_forward", covered)
        self.assertIn("jump", covered)

    def test_local_direct_assertion_ranks_ahead_of_unrequested_network_animation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            self._write_jsonl(platform, [])
            network = self._method("NetworkPlayers_JumpAnimation", ["jump"])
            network["summary"] = "network client server animation replication jump"
            network["quality"] = {"structurally_reusable": True, "direct_assertion": False, "cloneable": False}
            local = self._method("Player_JumpLeavesGround", ["jump", "airborne"])
            local["summary"] = "jump IsFalling state assertion"
            local["quality"] = {"structurally_reusable": True, "direct_assertion": True, "cloneable": True}
            self._write_jsonl(methods, [network, local])
            result = retrieve_similar_tests(
                "角色跳跃后 IsFalling 为真",
                platform,
                limit=2,
                method_index_path=methods,
                minimum_confidence=0.01,
            )
        self.assertEqual(result[0]["run_filter"], "Player_JumpLeavesGround")
        self.assertIn("direct_assertion", result[0]["retrieval"]["reference_fit_reasons"])

    def test_simple_automation_tests_are_method_indexed_without_becoming_controllers(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            test_dir = root / "Source" / "LyraGame" / "Tests"
            test_dir.mkdir(parents=True)
            test_file = test_dir / "LyraBasicStackTest.cpp"
            test_file.write_text(
                """
#include "Misc/AutomationTest.h"
IMPLEMENT_SIMPLE_AUTOMATION_TEST(FBasicStackTest, "Lyra.Basic.Unit.Stack", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
bool FBasicStackTest::RunTest(const FString& Parameters)
{
    TestEqual(TEXT("count"), 2, 2);
    return true;
}
""",
                encoding="utf-8",
            )

            implementations = build_cqtest_implementation_index(root)
            methods = build_cqtest_method_index(root)
            controllers = build_execution_controller_index(root)

        self.assertEqual(len(implementations), 1)
        self.assertEqual(implementations[0]["type"], "AutomationTestImplementation")
        self.assertEqual(len(methods), 1)
        self.assertEqual(methods[0]["run_filter"], "Lyra.Basic.Unit.Stack")
        self.assertEqual(methods[0]["type"], "AutomationTestMethod")
        self.assertIn("TestEqual", methods[0]["body"])
        self.assertEqual(controllers, [])

    def test_method_index_creates_one_entry_per_test_method(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Sample.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                '#include "CQTest.h"\nTEST_CLASS_WITH_FLAGS(FSample, "Project.CQTest.Sample", Flags)\n'
                "{ TEST_METHOD(JumpFive) { for (int I=0; I<5; ++I) { Jump(); ASSERT_THAT(IsTrue(IsFalling())); } }\n"
                "TEST_METHOD(FireAmmo) { FireWeapon(); ASSERT_THAT(IsTrue(CurrentAmmo < StartAmmo)); } };",
                encoding="utf-8",
            )
            methods = build_cqtest_method_index(root)
        self.assertEqual({entry["run_filter"] for entry in methods}, {"JumpFive", "FireAmmo"})
        self.assertIn("jump", next(entry for entry in methods if entry["run_filter"] == "JumpFive")["semantic_terms"])
        self.assertIn("ammo", next(entry for entry in methods if entry["run_filter"] == "FireAmmo")["semantic_terms"])

    def test_custom_actor_macro_and_setup_are_indexed_as_test_ir(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Actor.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                'ACTOR_ANIMATION_TEST(InputCrouchAnimationTest, "Project.CQTest.Actor")\n'
                '{ InputCrouchAnimationTest() : ShooterTestsActorAnimationTest(TEXT("L_Basic")) {} '
                "BEFORE_EACH() { PawnActions->ToggleCrouch(); } "
                "TEST_METHOD(Crouched) { IsPlayerAnimationPlaying(); } };",
                encoding="utf-8",
            )
            methods = build_cqtest_method_index(root)
        self.assertEqual(len(methods), 1)
        self.assertEqual(methods[0]["class_macro"], "ACTOR_ANIMATION_TEST")
        self.assertEqual(methods[0]["class_name"], "InputCrouchAnimationTest")
        self.assertEqual(methods[0]["base_fixture"], "ShooterTestsActorAnimationTest")
        self.assertIn("ToggleCrouch", methods[0]["test_ir"]["setup"]["calls"])
        self.assertFalse(methods[0]["quality"]["cloneable"])

    def test_placeholder_method_is_not_retrieved(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            self._write_jsonl(platform, [self._case("crouch", "蹲伏", "CrouchDraft", 100)])
            draft = self._method("CrouchDraft", ["crouch"])
            draft["quality"] = {"placeholder": True, "structurally_reusable": False}
            self._write_jsonl(methods, [draft])
            result = retrieve_similar_tests("角色蹲伏", platform, method_index_path=methods, minimum_confidence=0.01)
        self.assertEqual(result, [])

    def test_hybrid_retrieval_prefers_ammo_and_rejects_forbidden_damage(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            cases = [
                self._case("ammo", "开火后弹药减少", "FireAmmo", 50),
                self._case("damage", "开火造成伤害和生命值下降", "FireDamage", 99),
            ]
            method_entries = [
                self._method("FireAmmo", ["weapon_fire", "ammo"]),
                self._method("FireDamage", ["weapon_fire", "damage"]),
            ]
            self._write_jsonl(platform, cases)
            self._write_jsonl(methods, method_entries)
            result = retrieve_similar_tests(
                "开火但不验证伤害，只验证弹药减少",
                platform,
                method_index_path=methods,
                minimum_confidence=0.05,
            )
        self.assertTrue(result)
        self.assertEqual(result[0]["platform_case_id"], "ammo")
        self.assertFalse(result[0]["retrieval"]["forbidden_hits"])

    def test_low_confidence_query_does_not_fall_back_to_unrelated_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = Path(temp) / "platform.jsonl"
            self._write_jsonl(index, [self._case("damage", "武器伤害", "FireDamage", 99)])
            result = retrieve_similar_tests("验证天气系统中的昼夜月相", index, minimum_confidence=0.2)
        self.assertEqual(result, [])

    def test_composite_request_keeps_partial_pickup_evidence_and_drops_damage_noise(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            self._write_jsonl(
                platform,
                [
                    self._case("pickup", "拾取并装备步枪", "PickUpRifle", 50),
                    self._case("damage", "开火造成伤害", "FireDamage", 99),
                ],
            )
            self._write_jsonl(
                methods,
                [self._method("PickUpRifle", ["item_pickup", "inventory"]), self._method("FireDamage", ["damage"])],
            )
            result = retrieve_similar_tests(
                "丢弃枪械然后捡起",
                platform,
                method_index_path=methods,
                minimum_confidence=0.05,
            )
        self.assertEqual([entry["platform_case_id"] for entry in result], ["pickup"])
        self.assertEqual(result[0]["retrieval"]["matched_semantics"], ["item_pickup"])

    def test_composite_request_reserves_reference_slots_for_each_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            self._write_jsonl(
                platform,
                [
                    self._case("crouch-a", "角色蹲伏移动", "CrouchA", 99),
                    self._case("crouch-b", "角色蹲伏旋转", "CrouchB", 98),
                    self._case("jump", "角色跳跃", "Jump", 1),
                ],
            )
            self._write_jsonl(
                methods,
                [
                    self._method("CrouchA", ["crouch"]),
                    self._method("CrouchB", ["crouch"]),
                    self._method("Jump", ["jump"]),
                ],
            )
            result = retrieve_similar_tests(
                "角色先跳跃再蹲伏",
                platform,
                limit=2,
                method_index_path=methods,
                minimum_confidence=0.01,
            )
        covered = {semantic for entry in result for semantic in entry["retrieval"]["matched_semantics"]}
        self.assertEqual(covered, {"jump", "crouch"})

    def test_partial_reference_with_extra_actions_is_visible_but_requires_implementation_gate(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            self._write_jsonl(
                platform,
                [
                    self._case("pickup", "拾取步枪", "PickUpRifle", 50),
                    self._case("damage", "拾取步枪后开火造成伤害", "PickUpAndDamage", 99),
                ],
            )
            self._write_jsonl(
                methods,
                [
                    self._method("PickUpRifle", ["item_pickup", "ammo"]),
                    self._method("PickUpAndDamage", ["item_pickup", "weapon_fire", "damage"]),
                ],
            )
            result = retrieve_similar_tests(
                "丢弃枪械然后捡起",
                platform,
                method_index_path=methods,
                minimum_confidence=0.05,
            )
        self.assertEqual({entry["platform_case_id"] for entry in result}, {"pickup", "damage"})
        damage = next(entry for entry in result if entry["platform_case_id"] == "damage")
        self.assertIn("damage", damage["retrieval"]["unrequested_semantics"])
        self.assertEqual(damage["retrieval"]["reuse_policy"], "partial_reference_requires_implementation_spec")

    def test_gameplay_tag_infrastructure_does_not_hide_matching_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            self._write_jsonl(
                platform,
                [self._case("ammo", "开火并验证弹药减少", "FireConsumesAmmo", 80)],
            )
            self._write_jsonl(
                methods,
                [self._method("FireConsumesAmmo", ["weapon_fire", "ammo", "gameplay_tag"])],
            )
            result = retrieve_similar_tests(
                "开火但不验证伤害，只验证弹药减少",
                platform,
                method_index_path=methods,
                minimum_confidence=0.05,
            )
        self.assertEqual([entry["platform_case_id"] for entry in result], ["ammo"])
        self.assertEqual(result[0]["retrieval"]["unrequested_semantics"], ["gameplay_tag"])

    def test_source_search_prefers_runtime_capabilities_over_editor_keyword_noise(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = Path(temp) / "symbols.jsonl"
            self._write_jsonl(
                index,
                [
                    {
                        "symbol": "ULyraEditorWeaponValidator",
                        "type": "UCLASS",
                        "module": "LyraEditor",
                        "header": "Source/LyraEditor/WeaponValidator.h",
                        "functions": ["ValidateItem"],
                    },
                    {
                        "symbol": "ULyraEquipmentManagerComponent",
                        "type": "UCLASS",
                        "module": "LyraGame",
                        "header": "Source/LyraGame/Equipment/LyraEquipmentManagerComponent.h",
                        "functions": ["UnequipItem", "RemoveEntry"],
                    },
                    {
                        "symbol": "UPickupableStatics",
                        "type": "UCLASS",
                        "module": "LyraGame",
                        "header": "Source/LyraGame/Interaction/PickupableStatics.h",
                        "functions": ["AddPickupToInventory"],
                    },
                ],
            )
            result = search_lyra_source("丢弃武器后捡起", index)
        self.assertTrue(result)
        self.assertEqual(result[0]["module"], "LyraGame")
        self.assertNotEqual(result[0]["symbol"], "ULyraEditorWeaponValidator")

    @staticmethod
    def _case(case_id: str, summary: str, method: str, priority: int) -> dict[str, object]:
        return {
            "source": "platform_test_case",
            "platform_case_id": case_id,
            "name": summary,
            "summary": summary,
            "run_filter": method,
            "priority": priority,
            "implementation": {"file": "Plugins/Test.cpp", "run_filter": method},
        }

    @staticmethod
    def _method(method: str, semantics: list[str]) -> dict[str, object]:
        return {
            "id": "Plugins/Test.cpp::" + method,
            "source": "cqtest_method",
            "run_filter": method,
            "name": method,
            "summary": method,
            "semantic_terms": semantics,
        }

    @staticmethod
    def _write_jsonl(path: Path, values: list[dict[str, object]]) -> None:
        path.write_text("\n".join(json.dumps(value, ensure_ascii=False) for value in values), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
