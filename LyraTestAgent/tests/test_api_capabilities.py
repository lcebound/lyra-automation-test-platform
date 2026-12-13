from __future__ import annotations

import unittest
from unittest.mock import patch

from LyraTestAgent.tools.api_capabilities import load_api_catalog, requirement_api_hints, select_allowed_api_sources


class ApiCapabilityTests(unittest.TestCase):
    def test_selected_symbol_keeps_contracts_and_cross_owner_access_dependencies(self):
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration

        catalog = [
            {"symbol": "USensor", "header": "Sensor.h", "functions": ["Read"],
             "usage_notes": ["Lookup this component on its documented owner."],
             "capabilities": {"inventory": {"assert": ["Read"]}},
             "access_dependencies": [{"owner": "UHost", "methods": ["GetSensor"]}]},
            {"symbol": "UHost", "header": "Host.h", "functions": ["GetSensor", "Reset"],
             "capabilities": {"inventory": {"act": ["Reset"]}}},
            {"symbol": "UUnused", "header": "Unused.h", "functions": ["Other"],
             "capabilities": {"inventory": {"act": ["Other"]}}},
        ]
        with patch('LyraTestAgent.tools.api_capabilities.load_api_catalog', return_value=catalog):
            selected, _ = select_allowed_api_sources(
                [{"symbol": "USensor", "header": "Sensor.h", "functions": ["Read"]}], [("ACT-1", "act", "开火")])
        by_owner = {item['symbol']: item for item in selected}
        self.assertEqual(by_owner['USensor']['usage_notes'], catalog[0]['usage_notes'])
        self.assertEqual(by_owner['UHost']['functions'], ['GetSensor'])
        self.assertNotIn('UUnused', by_owner)
        scoped = _scope_sources_to_active_exploration(selected, {
            'exploration': {'active_candidate_ids': ['H']},
            'capability_candidates': [{'candidate_id': 'H', 'symbol': 'USensor', 'function': 'Read'}]}, [])
        self.assertEqual(next(item for item in scoped if item['symbol'] == 'UHost')['functions'], ['GetSensor'])

    def test_action_hints_distinguish_commands_from_receiver_access(self) -> None:
        hints = requirement_api_hints([("ACT-1", "act", "开火")], [{
            "symbol": "UWeapon", "header": "Weapon.h",
            "capabilities": {"weapon_fire": {"act": ["Fire"], "access": ["GetInput"]}},
        }])
        candidate = hints[0]["candidates"][0]
        self.assertEqual(candidate["functions"], ["Fire", "GetInput"])
        self.assertEqual(candidate["primary_functions"], ["Fire"])

    def test_generator_excludes_non_public_indexed_functions(self) -> None:
        sources, _ = select_allowed_api_sources(
            [
                {
                    "symbol": "ULyraHeroComponent",
                    "header": "Source/LyraGame/Character/LyraHeroComponent.h",
                    "functions": ["FindHeroComponent", "Input_Crouch"],
                    "callable_functions": ["FindHeroComponent"],
                    "retrieval": {"matched_requirements": ["ACT-1"]},
                }
            ],
            [("ACT-1", "act", "触发角色蹲伏")],
        )
        hero = next(item for item in sources if item["symbol"] == "ULyraHeroComponent")
        self.assertIn("FindHeroComponent", hero["functions"])
        self.assertNotIn("Input_Crouch", hero["functions"])

    def test_indexed_functions_are_ranked_by_current_requirements_before_truncation(self) -> None:
        noisy = [f"Function{index:02d}" for index in range(60)]
        sources, _ = select_allowed_api_sources(
            [
                {
                    "symbol": "ALyraCharacter",
                    "header": "Source/LyraGame/Character/LyraCharacter.h",
                    "functions": [*noisy, "ToggleCrouch"],
                    "retrieval": {"matched_requirements": ["ACT-1"]},
                }
            ],
            [("ACT-1", "act", "触发角色蹲伏")],
        )
        lyra_character = next(item for item in sources if item["symbol"] == "ALyraCharacter")
        self.assertIn("ToggleCrouch", lyra_character["functions"])

    def test_core_type_with_more_requirement_matches_survives_context_budget(self) -> None:
        noisy = [
            {
                "symbol": f"UNoise{index}",
                "header": f"Source/Noise{index}.h",
                "functions": ["Unrelated"],
                "retrieval": {"matched_requirements": ["ACT-1"]},
            }
            for index in range(15)
        ]
        core = {
            "symbol": "ALyraCharacter",
            "type": "UCLASS",
            "header": "Source/LyraGame/Character/LyraCharacter.h",
            "functions": ["CanJumpInternal_Implementation", "ToggleCrouch"],
            "retrieval": {"matched_requirements": ["ACT-1", "ACT-2", "ASSERT-1", "ASSERT-2"]},
        }
        sources, _ = select_allowed_api_sources(
            [*noisy, core],
            [("ACT-1", "act", "角色跳跃"), ("ACT-2", "act", "角色蹲伏")],
            indexed_limit=12,
        )
        self.assertIn("ALyraCharacter", {item["symbol"] for item in sources})

    def test_requirement_hints_distinguish_actions_and_state_oracles(self) -> None:
        requirements = [
            ("ACT-1", "act", "触发角色跳跃"),
            ("ASSERT-1", "assert", "角色 IsFalling 返回 true"),
            ("ASSERT-2", "assert", "落地后恢复站立"),
            ("ASSERT-3", "assert", "胶囊体高度缩小"),
        ]
        hints = {item["requirement_id"]: item for item in requirement_api_hints(requirements, load_api_catalog())}

        self.assertIn("Jump", self._functions(hints["ACT-1"]))
        self.assertIn("IsFalling", self._functions(hints["ASSERT-1"]))
        self.assertIn("IsMovingOnGround", self._functions(hints["ASSERT-2"]))
        self.assertIn("GetUnscaledCapsuleHalfHeight", self._functions(hints["ASSERT-3"]))
        self.assertNotIn("Crouch", self._functions(hints["ASSERT-1"]))

    @staticmethod
    def _functions(hint: dict[str, object]) -> set[str]:
        return {
            str(function)
            for candidate in hint["candidates"]
            for function in candidate["functions"]
        }


if __name__ == "__main__":
    unittest.main()
