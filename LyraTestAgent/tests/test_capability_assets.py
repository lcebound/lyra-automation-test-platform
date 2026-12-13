from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.build_existing_tests_index import build_cqtest_method_index
from LyraTestAgent.tools.capability_assets import compose_capability_assets, retrieve_capability_assets, verify_asset_source
from LyraTestAgent.tools.test_retriever import retrieve_similar_tests


class CapabilityAssetTests(unittest.TestCase):
    def test_mixed_test_yields_safe_fixture_command_and_observer_assets(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Mixed.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                '#include "CQTest.h"\n'
                'TEST_CLASS_WITH_FLAGS(FMixed, "Project.CQTest.Mixed", EAutomationTestFlags::EditorContext)\n'
                '{ BEFORE_EACH() { EquipWeapon(); }\n'
                'TEST_METHOD(FireAndDamage) {\n'
                'FireWeapon();\nApplyDamage();\n'
                'ASSERT_THAT(IsTrue(CurrentAmmo < StartingAmmo));\n'
                'ASSERT_THAT(IsTrue(CurrentHealth < StartingHealth));\n'
                '} };', encoding="utf-8",
            )
            method_index = root / "methods.jsonl"
            method_index.write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in build_cqtest_method_index(root)),
                encoding="utf-8",
            )
            platform_index = root / "platform.jsonl"
            platform_index.write_text("", encoding="utf-8")
            query = "开火只验证弹药减少，不验证伤害"
            whole_tests = retrieve_similar_tests(query, platform_index, method_index_path=method_index, minimum_confidence=0.01)
            result = retrieve_capability_assets(query, root, method_index, include_fixtures=True)
            self.assertEqual(whole_tests, [])
            snippets = {item["snippet"] for item in result["candidates"]}
            self.assertIn("FireWeapon();", snippets)
            self.assertIn("ASSERT_THAT(IsTrue(CurrentAmmo < StartingAmmo));", snippets)
            self.assertTrue(any(item["role"] == "fixture" for item in result["candidates"]))
            standard = retrieve_capability_assets(query, root, method_index)
            self.assertTrue(standard["candidates"])
            self.assertNotIn("fixture", {item["role"] for item in standard["candidates"]})
            self.assertIn("FireWeapon();", {item["snippet"] for item in standard["candidates"]})
            self.assertNotIn("ApplyDamage();", snippets)
            self.assertTrue(all(item["verification_level"] == "source_indexed" for item in result["candidates"]))
            self.assertTrue(all(not item["composition_ready"] for item in result["candidates"]))
            composition = compose_capability_assets([
                {"requirement_id": "ARRANGE-1", "phase": "arrange", "goal": "装备武器"},
                {"requirement_id": "ACT-1", "phase": "act", "goal": "开火"},
                {"requirement_id": "ASSERT-1", "phase": "assert", "goal": "弹药减少"},
            ], result["candidates"])
            self.assertEqual(composition["missing_requirements"], [])
            self.assertEqual(composition["matched_requirements"], ["ACT-1", "ARRANGE-1", "ASSERT-1"])
            source.write_text(source.read_text(encoding="utf-8") + "\n// changed", encoding="utf-8")
            self.assertFalse(verify_asset_source(root, result["candidates"][0]))


if __name__ == "__main__":
    unittest.main()
