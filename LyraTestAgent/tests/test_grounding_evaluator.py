from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.grounding_evaluator import evaluate_grounding_cases


class GroundingEvaluatorTests(unittest.TestCase):
    def test_fixture_case_reports_complete_grounding(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins" / "Test.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                'TEST_CLASS_WITH_FLAGS(FJump, "Project.CQTest.Jump", Flags) {'
                ' BEFORE_EACH() { LoadMap(); }'
                ' TEST_METHOD(Jump) { Character->Jump(); ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling())); }'
                '};',
                encoding="utf-8",
            )
            platform = root / "platform.jsonl"
            methods = root / "methods.jsonl"
            symbols = root / "symbols.jsonl"
            platform.write_text(
                json.dumps(
                    {
                        "source": "platform_test_case",
                        "platform_case_id": "jump",
                        "name": "角色跳跃",
                        "summary": "角色跳跃",
                        "implementation": {"file": "Plugins/Test.cpp", "run_filter": "Jump"},
                    }
                ),
                encoding="utf-8",
            )
            methods.write_text(
                json.dumps(
                    {
                        "run_filter": "Jump",
                        "semantic_terms": ["jump"],
                        "quality": {"placeholder": False, "structurally_reusable": True},
                    }
                ),
                encoding="utf-8",
            )
            symbols.write_text(
                json.dumps(
                    {
                        "symbol": "ALyraCharacter",
                        "type": "UCLASS",
                        "module": "LyraGame",
                        "header": "Source/LyraGame/Character/LyraCharacter.h",
                        "functions": ["Jump", "IsFalling"],
                        "keywords": ["jump", "character"],
                    }
                ),
                encoding="utf-8",
            )
            report = evaluate_grounding_cases(
                cases=[
                    {
                        "id": "jump",
                        "request": "角色跳跃",
                        "testspec": {
                            "test_name": "Eval.Jump",
                            "target_behavior": "角色跳跃",
                            "arrange": ["加载地图准备角色"],
                            "act": ["触发角色跳跃"],
                            "assert": ["跳跃后 IsFalling 返回 true"],
                            "environment": {"map_directory": "/Game/Tests", "map_name": "TestMap"},
                        },
                        "expected_retrieval_semantics": ["jump"],
                    }
                ],
                project_root=root,
                platform_index=platform,
                method_index=methods,
                symbol_index=symbols,
            )

        self.assertEqual(report["summary"]["pass_rate"], 1.0)
        self.assertTrue(report["cases"][0]["passed"])


if __name__ == "__main__":
    unittest.main()
