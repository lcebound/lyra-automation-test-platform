from __future__ import annotations

import unittest

from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.verification import assess_execution_verification, build_mutation_plan, execute_mutation_plan


class VerificationTests(unittest.TestCase):
    def test_dry_run_is_static_validated_not_completed(self) -> None:
        result = assess_execution_verification(
            {
                "build": {"executed": False},
                "discovery": {"executed": False, "status": "not_run"},
                "test": {"executed": False},
            },
            ["windows", "android"],
        )

        self.assertEqual(result["level"], "static_validated")
        self.assertFalse(result["runtime_verified"])
        self.assertEqual(result["unverified_platforms"], ["windows", "android"])

    def test_windows_runtime_does_not_claim_android_verification(self) -> None:
        result = assess_execution_verification(
            {
                "build": {"executed": True, "passed": True},
                "discovery": {"executed": True, "status": "found"},
                "test": {"executed": True, "passed": True, "status": "passed"},
                "mutation": {"executed": False, "status": "planned"},
            },
            ["windows", "android"],
        )

        self.assertEqual(result["level"], "runtime_verified")
        self.assertEqual(result["verified_platforms"], ["windows"])
        self.assertEqual(result["unverified_platforms"], ["android"])
        self.assertFalse(result["catalog_ready"])

    def test_mutation_plan_targets_requested_behavior_only(self) -> None:
        plan = build_mutation_plan(
            TestSpec(
                test_name="Lyra.Fire.AmmoOnly",
                target_behavior="开火并验证弹药减少，但不验证伤害",
                act=["触发武器开火"],
                assert_=["弹药减少"],
                forbidden_behaviors=["damage"],
            )
        )

        keys = {profile["semantic_key"] for profile in plan["profiles"]}
        self.assertEqual(keys, {"weapon_fire", "ammo"})
        self.assertNotIn("damage", keys)

    def test_mutation_executor_requires_mutant_failure_and_restored_pass(self) -> None:
        class Injector:
            def __init__(self) -> None:
                self.active = False

            def apply(self, profile, context):
                self.active = True
                return profile["id"]

            def restore(self, token, context):
                self.active = False

        injector = Injector()

        def run_test():
            return {
                "executed": True,
                "passed": not injector.active,
                "status": "failed" if injector.active else "passed",
            }

        result = execute_mutation_plan(
            {
                "status": "planned",
                "profiles": [{
                    "id": "jump_input_ignored",
                    "semantic_key": "jump",
                    "requirement_ids": ["ACT-1", "ASSERT-1"],
                }],
            },
            injector=injector,
            run_test=run_test,
        )
        self.assertTrue(result["passed"])
        self.assertTrue(result["results"][0]["mutant_killed"])
        self.assertTrue(result["results"][0]["restored_passed"])
        self.assertEqual(
            {item["requirement_id"] for item in result["requirement_results"]},
            {"ACT-1", "ASSERT-1"},
        )

    def test_mutation_executor_rejects_vacuous_test_that_still_passes(self) -> None:
        class Injector:
            def apply(self, profile, context):
                return "token"

            def restore(self, token, context):
                return None

        result = execute_mutation_plan(
            {"profiles": [{"id": "fault", "requirement_ids": ["ASSERT-1"]}]},
            injector=Injector(),
            run_test=lambda: {"executed": True, "passed": True, "status": "passed"},
        )
        self.assertFalse(result["passed"])
        self.assertFalse(result["results"][0]["mutant_killed"])


if __name__ == "__main__":
    unittest.main()
