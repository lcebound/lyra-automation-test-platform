from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from app.services.test_design.automation_router import AutomationRouter
from app.services.test_design.capability_catalog import CAPABILITIES, RUNNER_CAPABILITIES
from app.services.test_design.llm_gateway import TestDesignLlmGateway
from app.services.test_design.review_policy import blocks_implementation
from app.services.test_design.semantic_compiler import RequirementSemanticCompiler
from app.services.test_design.schemas import GameTestCase, LogicalUnit, RequirementBlock, TestKnowledgeContext, TestPrecondition
from app.services.test_design.validators import validate_cases
from app.services.test_design.testspec_adapter import TestSpecAdapter


class GenerationContractTests(unittest.TestCase):
    def test_comparison_subject_excludes_temporal_and_baseline_phrases(self):
        for text, subject, operator in (
            ("调用后计数器比调用前增加。", "计数器", "greater_than_baseline"),
            ("操作后资源数量相较于操作前有所减少。", "资源数量", "less_than_baseline"),
            ("响应时延相比基线降低。", "响应时延", "less_than_baseline"),
        ):
            with self.subTest(text=text):
                oracle = RequirementSemanticCompiler().compile(text).derived_oracles[0]
                self.assertEqual((oracle.subject, oracle.operator), (subject, operator))
        self.assertFalse(RequirementSemanticCompiler().compile("数量比另一对象减少。").derived_oracles)

    def setUp(self):
        self.block = RequirementBlock(block_id="B-001", document_version_id="v1", type="RULE",
            title="计数器", start_line=1, end_line=1, text="调用后计数器增加。", text_digest="digest")
        self.unit = LogicalUnit(unit_id="LU-001", title="计数器", summary="状态变化", primary_block_ids=["B-001"])
        self.case = GameTestCase.model_validate({
            "case_id": "case", "source_unit_id": "LU-001", "title": "计数器", "objective": "计数增加",
            "requirement_refs": [{"block_id": "B-001"}],
            "steps": [{"step_id": "S1", "action": "调用接口", "expected": ["计数增加"], "evidence_refs": ["B-001"]}],
            "oracles": [{"oracle_id": "O1", "subject": "计数", "operator": "greater_than_baseline",
                         "expected": "计数@before_action", "checkpoint_after": "S1", "evidence_refs": ["B-001"]}],
            "automation": {"eligibility": "eligible", "recommended_runner": "cqtest",
                           "required_capabilities": ["component_fixture", "state_oracle"]},
        })

    def test_unknown_capability_cannot_gain_support_by_matching_a_word(self):
        self.case.automation.required_capabilities = ["unsupported_health_override"]
        report = validate_cases([self.case], self.unit, [self.block])
        self.assertFalse(report.valid)
        decision = AutomationRouter().route(self.case)
        self.assertEqual(decision.decision, "blocked")
        self.assertEqual(decision.missing_capabilities, ["unsupported_health_override"])

    def test_declared_missing_capability_is_not_ignored_by_router(self):
        self.case.automation.missing_capabilities = ["external_event_sensor"]
        self.assertTrue(validate_cases([self.case], self.unit, [self.block]).valid)
        decision = AutomationRouter().route(self.case)
        self.assertEqual(decision.decision, "blocked")
        self.assertIn("external_event_sensor", decision.missing_capabilities)

    def test_empty_runner_registry_disables_automation(self):
        self.assertEqual(AutomationRouter({}).route(self.case).decision, "blocked")

    def test_fixed_value_cannot_masquerade_as_baseline_even_in_approved_design(self):
        self.case.oracles[0].operator = "equals_baseline"
        for value in (7, "7", None, True):
            with self.subTest(value=value):
                self.case.oracles[0].expected = value
                self.assertFalse(validate_cases([self.case], self.unit, [self.block]).valid)
                self.case.review_status = "human_approved"
                with self.assertRaisesRegex(ValueError, "观测契约无效"):
                    TestSpecAdapter().adapt(self.case, AutomationRouter().route(self.case))

    def test_execution_constraint_cannot_become_setup_or_state_oracle(self):
        constraint = "不得通过直接写入计数器替代接口调用"
        self.case.forbidden_behaviors = [constraint]
        self.case.preconditions = [TestPrecondition(
            id="P1", text=constraint, evidence_refs=["B-001"])]
        self.case.oracles[0].expected = constraint
        report = validate_cases([self.case], self.unit, [self.block])
        self.assertFalse(report.valid)
        self.assertTrue(any("前置状态" in error for error in report.errors))
        self.assertTrue(any("状态断言" in error for error in report.errors))

    def test_warning_that_breaks_execution_is_blocking_but_style_warning_is_not(self):
        for kind in ("weak_oracle", "unexecutable_step", "environment_gap", "automation_misclassification"):
            self.assertTrue(blocks_implementation({"issue_type": kind, "severity": "warning"}))
        self.assertFalse(blocks_implementation({"issue_type": "low_value", "severity": "warning"}))
        self.assertTrue(blocks_implementation({"issue_type": "low_value", "severity": "error"}))

    def test_writer_and_repair_receive_the_same_catalog_as_routing(self):
        gateway = TestDesignLlmGateway()
        with patch("app.services.test_design.llm_gateway.chat_json", return_value={}) as chat:
            gateway.generate_cases(unit=self.unit, blocks=[self.block], target_platforms=["windows"],
                strategy="single", specialist="functional", config={"provider": "fixture"})
            gateway.repair_case(case=self.case, issues=[], blocks=[self.block],
                test_knowledge=TestKnowledgeContext(query=""),
                config={"provider": "fixture"})
        for call in chat.call_args_list:
            payload = json.loads(call.kwargs["user_prompt"])["input"]
            self.assertEqual(payload["capability_catalog"]["runners"], {k:sorted(v) for k,v in RUNNER_CAPABILITIES.items()})
            ids = payload["schema"]["$defs"]["AutomationInfo"]["properties"]["required_capabilities"]["items"]["enum"]
            self.assertEqual(ids, sorted(CAPABILITIES))

    def test_explicit_oracle_coverage_shares_assertion_and_preserves_description_sources(self):
        step = self.case.steps[0]
        step.expected = ['计数增加', '操作保持可用']
        step.expected_oracle_refs = [['O1'], []]
        self.case.review_status = 'human_approved'
        result = TestSpecAdapter().adapt(self.case, AutomationRouter().route(self.case))
        self.assertEqual(len(result['assert']), 2)
        self.assertIn('操作保持可用', result['assert'])
        oracle = next(item for item in result['design_contracts'] if item['source_kind'] == 'oracle')
        self.assertEqual(oracle['covered_step_expectations'][0]['text'], '计数增加')
        self.assertEqual(oracle['covered_step_expectations'][0]['source_id'], 'S1')
        self.assertEqual(oracle['checkpoint_after'], 'ACT-1')

    def test_invalid_oracle_coverage_cannot_remove_an_expected_result(self):
        self.case.review_status = 'human_approved'
        for mapping in ([['unknown']], [['O1'], []]):
            self.case.steps[0].expected_oracle_refs = mapping
            with self.subTest(mapping=mapping), self.assertRaisesRegex(ValueError, '观测契约无效'):
                TestSpecAdapter().adapt(self.case, AutomationRouter().route(self.case))

    def test_legacy_descriptions_without_coverage_are_not_silently_dropped(self):
        self.case.review_status = 'human_approved'
        result = TestSpecAdapter().adapt(self.case, AutomationRouter().route(self.case))
        self.assertEqual(len(result['assert']), 2)
        self.assertTrue(any(item['source_kind'] == 'step_expected' for item in result['design_contracts']))


if __name__ == "__main__":
    unittest.main()
