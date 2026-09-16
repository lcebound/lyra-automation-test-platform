from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.symbol_lookup import augment_sources_for_testspec
from LyraTestAgent.tools.testspec import TestSpec


class RequirementSourceRetrievalTests(unittest.TestCase):
    def test_assertion_requirements_expand_sources_after_testspec_planning(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = Path(temp) / "symbols.jsonl"
            values = [
                {
                    "symbol": "ALyraCharacter",
                    "type": "UCLASS",
                    "module": "LyraGame",
                    "header": "Source/LyraGame/Character/LyraCharacter.h",
                    "functions": ["Crouch", "IsCrouched"],
                    "keywords": ["crouch", "character"],
                },
                {
                    "symbol": "ULyraCharacterMovementComponent",
                    "type": "UCLASS",
                    "module": "LyraGame",
                    "header": "Source/LyraGame/Character/LyraCharacterMovementComponent.h",
                    "functions": ["IsFalling", "CanAttemptJump"],
                    "keywords": ["jump", "movement"],
                },
            ]
            index.write_text("\n".join(json.dumps(value) for value in values), encoding="utf-8")
            testspec = TestSpec(
                test_name="Composite",
                act=["触发角色蹲伏"],
                assert_=["跳跃后 IsFalling 返回 true"],
            )
            result = augment_sources_for_testspec(testspec, index, [], limit=10)

        by_symbol = {str(item["symbol"]): item for item in result}
        self.assertEqual(set(by_symbol), {"ALyraCharacter", "ULyraCharacterMovementComponent"})
        self.assertIn("ACT-1", by_symbol["ALyraCharacter"]["retrieval"]["matched_requirements"])
        self.assertIn(
            "ASSERT-1",
            by_symbol["ULyraCharacterMovementComponent"]["retrieval"]["matched_requirements"],
        )

    def test_existing_source_is_deduplicated_and_kept(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = Path(temp) / "symbols.jsonl"
            source = {
                "symbol": "ALyraCharacter",
                "type": "UCLASS",
                "module": "LyraGame",
                "header": "Source/LyraGame/Character/LyraCharacter.h",
                "functions": ["Crouch"],
                "keywords": ["crouch"],
            }
            index.write_text(json.dumps(source), encoding="utf-8")
            result = augment_sources_for_testspec(
                TestSpec(test_name="Crouch", act=["角色 crouch"]),
                index,
                [source],
            )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["symbol"], "ALyraCharacter")

    def test_stale_source_payload_is_refreshed_from_current_index(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            index = Path(temp) / "symbols.jsonl"
            current = {
                "symbol": "ALyraCharacter",
                "type": "UCLASS",
                "module": "LyraGame",
                "header": "Source/LyraGame/Character/LyraCharacter.h",
                "functions": ["ToggleCrouch"],
                "keywords": ["crouch"],
            }
            index.write_text(json.dumps(current), encoding="utf-8")
            stale = {**current, "functions": ["ALyraCharacter", "UnrelatedFunction"]}
            result = augment_sources_for_testspec(
                TestSpec(test_name="Crouch", act=["角色 crouch"]),
                index,
                [stale, {"symbol": "used", "header": current["header"], "functions": ["ALyraCharacter"]}],
            )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["functions"], ["ToggleCrouch"])


if __name__ == "__main__":
    unittest.main()
