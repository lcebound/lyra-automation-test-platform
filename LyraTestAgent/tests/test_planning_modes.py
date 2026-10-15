from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from LyraTestAgent.tools.exploration import (
    activate_exploration_batch,
    begin_exploration,
    exploration_budget_exhausted,
    finish_exploration_batch,
    pending_exploration_batches,
    record_exploration_attempt,
)
from LyraTestAgent.tools.implementation_plan import (
    EXPLORATORY_MODE,
    GROUNDED_MODE,
    PLAN_EXPLORATION_REQUIRED,
    PLAN_READY,
    build_implementation_plan,
    promote_plan_with_bindings,
)
from LyraTestAgent.tools.implementation_spec import ApiBinding, ImplementationSpec, RequirementBinding
from LyraTestAgent.tools.testspec import TestSpec


class PlanningModesTests(unittest.TestCase):
    def test_reference_without_indexed_owner_does_not_claim_grounded_mode(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.Generated.Action",
            target_module="ShooterTestsRuntime",
            arrange=["准备对象"],
            act=["执行操作"],
            assert_=["结果成立"],
        )
        bindings = [
            _binding("ARRANGE-1", "arrange", "准备对象", [], []),
            _binding("ACT-1", "act", "执行操作", ["UTestComponent"], ["PerformAction"]),
            _binding("ASSERT-1", "assert", "结果成立", ["UTestComponent"], ["ReadResult"]),
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Tests/Sample.cpp"
            source.parent.mkdir(parents=True)
            source.write_text(
                'TEST_CLASS_WITH_FLAGS(FSample, "Project.CQTest.Sample", EAutomationTestFlags::EditorContext)\n'
                "{ TEST_METHOD(B_Test_Sample) {} };\n",
                encoding="utf-8",
            )
            reference = [{"implementation": {"file": "Tests/Sample.cpp", "run_filter": "B_Test_Sample"}}]
            direct_spec = ImplementationSpec(
                status="executable",
                strategy="verified_reference_clone",
                reference_file="Tests/Sample.cpp",
                reference_method="B_Test_Sample",
                bindings=bindings,
                coverage=1.0,
                references=[{"file": "Tests/Sample.cpp", "method": "B_Test_Sample"}],
            )
            composed_spec = ImplementationSpec(
                status="composable",
                strategy="composed_references",
                reference_file="Tests/Sample.cpp",
                reference_method="B_Test_Sample",
                bindings=bindings,
                coverage=1.0,
                references=[{"file": "Tests/Sample.cpp", "method": "B_Test_Sample"}],
            )
            with patch("LyraTestAgent.tools.implementation_plan.build_implementation_spec", return_value=direct_spec):
                direct = build_implementation_plan(testspec, root, reference, [])
            with patch("LyraTestAgent.tools.implementation_plan.build_implementation_spec", return_value=composed_spec):
                composed = build_implementation_plan(testspec, root, reference, [])

        self.assertEqual(direct.mode, EXPLORATORY_MODE)
        self.assertEqual(composed.mode, EXPLORATORY_MODE)
        self.assertEqual(direct.planning_status, PLAN_EXPLORATION_REQUIRED)
        self.assertEqual(composed.planning_status, PLAN_EXPLORATION_REQUIRED)

    def test_unseen_behavior_enters_exploration_with_source_hypotheses(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.Generated.PhaseGate",
            target_module="ShooterTestsRuntime",
            arrange=["准备相位门"],
            act=["激活相位门"],
            assert_=["能量读数大于 3"],
            source_dependencies=["UPhaseGateComponent"],
        )
        sources = [
            {
                "symbol": "UPhaseGateComponent",
                "header": "Source/Game/PhaseGateComponent.h",
                "functions": ["ActivatePhaseGate", "GetEnergyReading"],
                "retrieval": {"matched_requirements": ["ARRANGE-1", "ACT-1", "ASSERT-1"]},
            }
        ]
        with tempfile.TemporaryDirectory() as temp:
            plan = build_implementation_plan(testspec, Path(temp), [], sources)

        self.assertEqual(plan.mode, EXPLORATORY_MODE)
        self.assertEqual(plan.planning_status, PLAN_EXPLORATION_REQUIRED)
        self.assertTrue(plan.capability_candidates)
        session = begin_exploration(plan, session_id="phase-gate")
        self.assertEqual(session.exploration["status"], "active")
        self.assertTrue(session.exploration["hypotheses"])
        self.assertEqual(
            {item["requirement_id"] for item in session.exploration["hypotheses"]},
            {"ARRANGE-1", "ACT-1", "ASSERT-1"},
        )

    def test_validated_exploration_is_promoted_to_grounded_mode(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.Generated.PhaseGate",
            target_module="ShooterTestsRuntime",
            arrange=["准备相位门"],
            act=["激活相位门"],
            assert_=["能量读数大于 3"],
            source_dependencies=["UPhaseGateComponent"],
        )
        source = {
            "symbol": "UPhaseGateComponent",
            "header": "Source/Game/PhaseGateComponent.h",
            "functions": ["ActivatePhaseGate", "GetEnergyReading"],
            "retrieval": {"matched_requirements": ["ARRANGE-1", "ACT-1", "ASSERT-1"]},
        }
        with tempfile.TemporaryDirectory() as temp:
            plan = begin_exploration(
                build_implementation_plan(testspec, Path(temp), [], [source]),
                session_id="phase-gate",
            )
        spec = ImplementationSpec(
            status="executable",
            strategy="llm_new_implementation",
            reference_file="",
            reference_method="",
            coverage=1.0,
            bindings=[
                _binding("ARRANGE-1", "arrange", "准备相位门", [], []),
                _binding("ACT-1", "act", "激活相位门", ["UPhaseGateComponent"], ["ActivatePhaseGate"]),
                _binding("ASSERT-1", "assert", "能量读数大于 3", ["UPhaseGateComponent"], ["GetEnergyReading"]),
            ],
        )

        promoted = promote_plan_with_bindings(plan, spec)

        self.assertEqual(promoted.mode, GROUNDED_MODE)
        self.assertEqual(promoted.planning_status, PLAN_READY)
        self.assertEqual(promoted.confidence, 1.0)
        self.assertTrue(all(node["status"] == "resolved" for node in promoted.execution_graph["nodes"]))

    def test_runtime_verified_registry_can_close_plan_without_legacy_semantics(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.Generated.PhaseGateReuse",
            target_module="ShooterTestsRuntime",
            arrange=["准备相位门"],
            act=["激活相位门"],
            assert_=["能量读数大于 3"],
        )
        verified = {
            "ARRANGE-1": [_verified_entry("arrange", "准备相位门", "UPhaseGateFixture", "PrepareGate", "setup")],
            "ACT-1": [_verified_entry("act", "激活相位门", "UPhaseGateComponent", "ActivatePhaseGate", "command")],
            "ASSERT-1": [_verified_entry("assert", "能量读数大于 3", "UPhaseGateComponent", "GetEnergyReading", "observer")],
        }
        with tempfile.TemporaryDirectory() as temp:
            with patch("LyraTestAgent.tools.implementation_plan.load_matching_capabilities", return_value=verified):
                plan = build_implementation_plan(
                    testspec,
                    Path(temp),
                    [],
                    [{
                        "symbol": "UPhaseGateFixture",
                        "header": "Source/Game/PhaseGateFixture.h",
                        "functions": ["PrepareGate"],
                    }, {
                        "symbol": "UPhaseGateComponent",
                        "header": "Source/Game/PhaseGateComponent.h",
                        "functions": ["ActivatePhaseGate", "GetEnergyReading"],
                    }],
                )
        self.assertEqual(plan.mode, GROUNDED_MODE)
        self.assertEqual(plan.planning_status, PLAN_READY)
        self.assertEqual(plan.generation_strategy, "grounded_synthesis")

    def test_exploration_budget_is_explicit(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.Generated.Unknown",
            target_module="ShooterTestsRuntime",
            arrange=["准备对象"],
            act=["执行未知操作"],
            assert_=["结果有效"],
            source_dependencies=["UUnknownComponent"],
        )
        source = {
            "symbol": "UUnknownComponent",
            "header": "UnknownComponent.h",
            "functions": ["TryOperation", "ReadResult"],
            "retrieval": {"matched_requirements": ["ARRANGE-1", "ACT-1", "ASSERT-1"]},
        }
        with tempfile.TemporaryDirectory() as temp:
            plan = begin_exploration(build_implementation_plan(testspec, Path(temp), [], [source]), session_id="budget")
        for _ in range(3):
            plan = record_exploration_attempt(plan, stage="generation", status="rejected", summary="invalid")
        self.assertTrue(exploration_budget_exhausted(plan, "generation"))

    def test_exploration_advances_candidate_batches_and_records_hypothesis_outcome(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.Generated.Unknown",
            target_module="ShooterTestsRuntime",
            act=["执行未知操作"],
            assert_=["结果有效"],
        )
        sources = [{
            "symbol": "UUnknownComponent",
            "header": "UnknownComponent.h",
            "functions": ["TryOperation", "TryAlternative", "ReadResult"],
            "retrieval": {"matched_requirements": ["ACT-1", "ASSERT-1"]},
        }]
        with tempfile.TemporaryDirectory() as temp:
            plan = begin_exploration(build_implementation_plan(testspec, Path(temp), [], sources), session_id="batches")
        batches = pending_exploration_batches(plan)
        self.assertGreaterEqual(len(batches), 2)
        active = activate_exploration_batch(plan, batches[0]["batch_id"])
        self.assertTrue(active.exploration["active_candidate_ids"])
        rejected = finish_exploration_batch(active, batches[0]["batch_id"], status="rejected", error="compile")
        self.assertEqual(rejected.exploration["batches"][0]["status"], "rejected")
        self.assertTrue(any(item["status"] == "rejected" for item in rejected.exploration["hypotheses"]))


def _binding(
    requirement_id: str,
    phase: str,
    requirement: str,
    symbols: list[str],
    functions: list[str],
) -> RequirementBinding:
    return RequirementBinding(
        requirement_id=requirement_id,
        phase=phase,
        requirement=requirement,
        semantic_keys=[],
        symbols=symbols,
        headers=["Source/Game/PhaseGateComponent.h"] if symbols else [],
        functions=functions,
        reference_file="",
        reference_method="",
        evidence=["validated"],
        status="bound",
        binding_kind="no_op" if phase == "arrange" and not functions else "api",
        no_op_reason="fixture owns setup" if phase == "arrange" and not functions else "",
        api_bindings=[
            ApiBinding(owner=symbols[0], method=function, signature=function, header="Source/Game/PhaseGateComponent.h")
            for function in functions
        ],
    )


def _verified_entry(phase: str, goal: str, symbol: str, function: str, role: str) -> dict[str, object]:
    return {
        "phase": phase,
        "goal": goal,
        "symbol": symbol,
        "function": function,
        "role": role,
        "confidence": 1.0,
        "similarity": 1.0,
        "verification_level": "mutation_verified",
        "evidence_sources": ["runtime"],
    }


if __name__ == "__main__":
    unittest.main()
