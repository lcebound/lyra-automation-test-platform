from __future__ import annotations

import unittest

from LyraTestAgent.tools.intent_analyzer import analyze_intent
from LyraTestAgent.tools.semantic_resolver import negative_semantics, semantic_keys
from LyraTestAgent.tools.semantic_resolver import forbidden_violations


class NegationScopeTests(unittest.TestCase):
    def test_chinese_bridge_verbs_remain_inside_negation_scope(self) -> None:
        for text in ("不造成伤害", "不验证伤害", "不要触发开火", "无需检查弹药"):
            with self.subTest(text=text):
                self.assertTrue(negative_semantics(text))
        intent = analyze_intent("开火但不造成伤害，只验证弹药减少")
        self.assertIn("weapon_fire", intent.keys)
        self.assertIn("ammo", intent.keys)
        self.assertNotIn("damage", intent.keys)
        self.assertIn("damage", intent.forbidden_keys)

    def test_english_bridge_verbs_remain_inside_negation_scope(self) -> None:
        self.assertIn("damage", negative_semantics("fire but do not cause damage"))
        self.assertNotIn("damage", semantic_keys("fire but does not cause damage"))

    def test_health_and_later_ammo_comparison_do_not_form_cross_line_damage(self) -> None:
        code = "HealthSet->GetHealth() > 0;\nGetMagazineAmmo() < StartingMagazineAmmo;\nHealthSet != nullptr;"
        self.assertEqual(forbidden_violations(["damage"], code), [])


if __name__ == "__main__":
    unittest.main()
