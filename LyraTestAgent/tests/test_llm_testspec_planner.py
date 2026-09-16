from __future__ import annotations

import unittest
from unittest.mock import patch

from LyraTestAgent.tools.testspec_generator import generate_testspec


SIMILAR_TESTS = [
    {
        "name": "Lyra CQTest - 蹲伏前移动画",
        "summary": "验证玩家蹲伏后向前移动时的动画状态。",
        "source": "platform_test_case",
        "platform_case_id": "lyra.cqtest.animation.crouch_forward",
        "suite": "ShooterTests.Actor.Animation",
        "implementation": {
            "file": "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/ShooterTestsActorAnimationTests.cpp",
            "run_filter": "PlayerCrouched_ForwardMovement",
            "line": 60,
        },
    }
]

RELATED_SOURCES = [
    {
        "symbol": "ULyraHeroComponent",
        "type": "UCLASS",
        "header": "Source/LyraGame/Character/LyraHeroComponent.h",
        "source": "Source/LyraGame/Character/LyraHeroComponent.cpp",
        "module": "LyraGame",
        "functions": ["Input_Crouch", "Input_Move", "Input_AbilityInputTagPressed"],
        "keywords": ["component"],
    },
    {
        "symbol": "ULyraCharacterMovementComponent",
        "type": "UCLASS",
        "header": "Source/LyraGame/Character/LyraCharacterMovementComponent.h",
        "source": "Source/LyraGame/Character/LyraCharacterMovementComponent.cpp",
        "module": "LyraGame",
        "functions": ["GetMaxSpeed", "SimulateMovement"],
        "keywords": ["component"],
    },
]


class LlmTestSpecPlannerTests(unittest.TestCase):
    def test_llm_testspec_allows_source_only_evidence(self) -> None:
        spec = generate_testspec(
            "生成一个 Lyra 蹲伏的 CQTest",
            [],
            RELATED_SOURCES,
            llm_config={
                "api_key": "test",
                "model": "mock",
                "base_url": "http://mock",
                "mock_response": {
                    "test_name": "Lyra.Crouch.SourceOnly",
                    "target_behavior": "验证角色蹲伏。",
                    "arrange": ["创建玩家。"],
                    "act": ["触发蹲伏。"],
                    "assert": ["角色处于蹲伏状态。"],
                    "source_dependencies": ["ULyraHeroComponent"],
                    "risk": ["需要推进帧。"],
                },
            },
        )
        self.assertEqual(spec.test_name, "Lyra.Crouch.SourceOnly")
        self.assertEqual(spec.similar_tests, [])

    def test_llm_testspec_preserves_jump_count(self) -> None:
        spec = generate_testspec(
            "生成一个 Lyra 跳五下的 CQTest",
            SIMILAR_TESTS,
            RELATED_SOURCES,
            llm_config={
                "api_key": "test",
                "model": "mock",
                "base_url": "http://mock",
                "mock_response": {
                    "test_name": "Lyra.Jump.FiveTimes",
                    "test_type": "CQTest",
                    "target_module": "ShooterTestsRuntime",
                    "target_behavior": "验证 Lyra 角色能够连续跳五下。",
                    "arrange": ["创建玩家 Pawn。"],
                    "act": ["连续触发 5 次跳跃输入。"],
                    "assert": ["角色跳跃流程执行 5 次且没有错误日志。"],
                    "source_dependencies": ["ULyraHeroComponent"],
                    "execution_mode": "编辑器自动化",
                    "risk": ["跳跃状态可能需要推进多帧观察。"],
                    "similar_tests": ["Lyra CQTest - 蹲伏前移动画：验证输入驱动动画状态。"],
                    "related_source_files": ["Source/LyraGame/Character/LyraHeroComponent.h"],
                },
            },
        )

        self.assertEqual(spec.test_name, "Lyra.Jump.FiveTimes")
        self.assertIn("五", spec.target_behavior)
        self.assertTrue(any("5" in step or "五" in step for step in spec.act))

    def test_llm_testspec_discards_implicit_fire_damage_and_falls_back(self) -> None:
        spec = generate_testspec(
                "生成一个 Lyra 武器开火的 CQTest",
                SIMILAR_TESTS,
                RELATED_SOURCES,
                llm_config={
                    "api_key": "test",
                    "model": "mock",
                    "base_url": "http://mock",
                    "mock_response": {
                        "test_name": "Lyra.Weapon.FireDamage",
                        "test_type": "CQTest",
                        "target_module": "ShooterTestsRuntime",
                        "target_behavior": "验证角色使用武器开火后目标生命值下降。",
                        "arrange": ["创建玩家和目标。"],
                        "act": ["触发武器开火。"],
                        "assert": ["目标生命值下降。"],
                        "source_dependencies": ["ULyraHeroComponent"],
                        "execution_mode": "编辑器自动化",
                        "risk": ["需要目标对象。"],
                        "similar_tests": ["Lyra CQTest - 武器开火冒烟：验证基础开火流程。"],
                        "related_source_files": ["Source/LyraGame/Character/LyraHeroComponent.h"],
                    },
                },
            )
        generated = " ".join([spec.target_behavior, *spec.act, *spec.assert_])
        self.assertIn("开火", generated)
        self.assertNotIn("生命值下降", generated)
        self.assertIn("Capability Registry", spec.notes)

    def test_llm_testspec_derives_missing_source_dependencies(self) -> None:
        spec = generate_testspec(
            "生成一个 Lyra 蹲伏的 CQTest",
            SIMILAR_TESTS,
            RELATED_SOURCES,
            llm_config={
                "api_key": "test",
                "model": "mock",
                "base_url": "http://mock",
                "mock_response": {
                    "test_name": "Lyra.Crouch",
                    "target_behavior": "验证角色蹲伏。",
                    "arrange": ["创建玩家。"],
                    "act": ["触发蹲伏。"],
                    "assert": ["角色处于蹲伏状态。"],
                },
            },
        )
        self.assertTrue(spec.source_dependencies)
        self.assertTrue(set(spec.source_dependencies) <= {source["symbol"] for source in RELATED_SOURCES})

    def test_llm_testspec_repairs_only_missing_core_fields(self) -> None:
        first_response = {
            "test_name": "Lyra.Crouch.Repaired",
            "target_behavior": "验证角色蹲伏。",
            "arrange": ["创建玩家。"],
            "assert": ["角色处于蹲伏状态。"],
            "source_dependencies": ["ULyraHeroComponent"],
        }
        with patch(
            "LyraTestAgent.tools.intent_planner.chat_json",
            side_effect=[first_response, {"act": ["触发蹲伏输入。"]}],
        ) as mocked_chat:
            spec = generate_testspec(
                "生成一个 Lyra 蹲伏的 CQTest",
                SIMILAR_TESTS,
                RELATED_SOURCES,
                llm_config={"api_key": "test", "model": "mock", "base_url": "http://mock"},
            )
        self.assertEqual(spec.test_name, "Lyra.Crouch.Repaired")
        self.assertEqual(spec.act, ["触发蹲伏输入。"])
        self.assertEqual(mocked_chat.call_count, 2)

    def test_llm_testspec_inherits_explicit_negative_constraint(self) -> None:
        spec = generate_testspec(
            "开火但不验证伤害，只验证弹药减少",
            SIMILAR_TESTS,
            RELATED_SOURCES,
            llm_config={
                "api_key": "test",
                "model": "mock",
                "base_url": "http://mock",
                "mock_response": {
                    "test_name": "Lyra.Fire.Ammo",
                    "test_type": "CQTest",
                    "target_module": "ShooterTestsRuntime",
                    "target_behavior": "验证开火后弹药减少。",
                    "arrange": ["准备武器和弹药。"],
                    "act": ["触发武器开火。"],
                    "assert": ["弹药数量减少。"],
                    "source_dependencies": ["ULyraHeroComponent"],
                    "execution_mode": "编辑器自动化",
                    "risk": ["需要推进帧。"],
                    "similar_tests": ["开火消耗弹药。"],
                    "related_source_files": ["Source/LyraGame/Character/LyraHeroComponent.h"],
                },
            },
        )
        self.assertEqual(spec.forbidden_behaviors, ["damage"])


if __name__ == "__main__":
    unittest.main()
