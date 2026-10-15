from __future__ import annotations

import unittest

from LyraTestAgent.tools.intent_analyzer import analyze_intent
from LyraTestAgent.tools.testspec_generator import generate_testspec


class IntentAnalyzerTests(unittest.TestCase):
    def test_cannot_fire_when_prompt_is_conditional_not_forbidden(self) -> None:
        for content in ("不能开火时显示提示", "不允许开火时弹出提示", "无法开火的时候弹药不变"):
            with self.subTest(content=content):
                intent = analyze_intent(content)
                self.assertIn("weapon_fire", intent.condition_keys)
                self.assertNotIn("weapon_fire", intent.forbidden_keys)
                self.assertNotIn("weapon_fire", intent.keys)

    def test_negated_damage_is_forbidden_not_requested(self) -> None:
        intent = analyze_intent("开火但不验证伤害，只验证弹药减少")
        self.assertIn("weapon_fire", intent.keys)
        self.assertIn("ammo", intent.keys)
        self.assertNotIn("damage", intent.keys)
        self.assertIn("damage", intent.forbidden_keys)
        self.assertFalse(intent.explicit_damage)

    def test_count_order_and_concurrency_are_preserved(self) -> None:
        sequential = analyze_intent("先蹲下，再向前走，然后开火")
        self.assertEqual(sequential.ordered_keys, ("crouch", "move_forward", "weapon_fire"))
        concurrent = analyze_intent("一边蹲着向前走，一边开火")
        self.assertEqual(concurrent.concurrent_groups, (("crouch", "move_forward", "weapon_fire"),))
        repeated = analyze_intent("连续跳五下")
        self.assertEqual(repeated.count_for("jump"), 5)

    def test_local_planner_generates_jump_count_without_llm(self) -> None:
        similar = [
            {
                "source": "platform_test_case",
                "name": "跳跃",
                "implementation": {
                    "file": "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Jump.cpp"
                },
            }
        ]
        sources = [
            {
                "symbol": "ALyraCharacter",
                "header": "Source/LyraGame/Character/LyraCharacter.h",
                "source": "Source/LyraGame/Character/LyraCharacter.cpp",
                "functions": ["Jump"],
                "keywords": ["jump", "character"],
            }
        ]
        spec = generate_testspec("连续跳五下", similar, sources)
        self.assertIn("5", " ".join([spec.target_behavior, *spec.act, *spec.assert_]))
        self.assertIn("Jump", spec.test_name)

    def test_source_grounded_planner_does_not_require_a_similar_test(self) -> None:
        sources = [
            {
                "symbol": "ALyraCharacter",
                "header": "Source/LyraGame/Character/LyraCharacter.h",
                "source": "Source/LyraGame/Character/LyraCharacter.cpp",
                "functions": ["ToggleCrouch"],
                "keywords": ["character"],
            }
        ]

        spec = generate_testspec("生成角色蹲伏 CQTest", [], sources)

        self.assertEqual(spec.target_module, "ShooterTestsRuntime")
        self.assertEqual(spec.similar_tests, [])
        self.assertIn("源码符号与能力目录", spec.notes)
        self.assertFalse(any("参考 CQTest" in step for step in spec.arrange))

    def test_action_graph_links_producer_to_consumer(self) -> None:
        graph = analyze_intent("丢弃枪械然后捡起").action_graph()
        capability_by_node = {node["id"]: node["capability"] for node in graph["nodes"]}
        causal_edges = [edge for edge in graph["edges"] if edge["type"] == "enables"]
        self.assertTrue(
            any(
                capability_by_node[edge["from"]] == "weapon_drop"
                and capability_by_node[edge["to"]] == "item_pickup"
                and "world_pickup_available" in edge["conditions"]
                for edge in causal_edges
            )
        )


if __name__ == "__main__":
    unittest.main()
