from __future__ import annotations

import re

from app.services.test_design.schemas import AutomationDecision, GameTestCase
from app.services.test_design.observation_contracts import observation_errors


class TestSpecAdapter:
    def adapt(self, case: GameTestCase, decision: AutomationDecision) -> dict:
        if case.review_status != "human_approved":
            raise ValueError("只有人工批准的测试设计才能创建自动化任务。")
        if errors := observation_errors(case):
            raise ValueError("观测契约无效，请先修复源用例并重新评审：" + "；".join(errors))
        if decision.decision != "cqtest":
            raise ValueError(f"当前自动化路由为 {decision.decision}，不能创建 CQTest 任务。")
        assert_lines = [expected for step in case.steps for index, expected in enumerate(step.expected)
                        if not step.expected_oracle_refs or not step.expected_oracle_refs[index]]
        assert_lines.extend(self._oracle_text(oracle.model_dump()) for oracle in case.oracles)
        if not assert_lines:
            raise ValueError("测试设计没有可转换的断言。")
        requirement_refs = [ref.model_dump() for ref in case.requirement_refs]
        arrange = [item.text for item in case.preconditions]
        if not arrange:
            arrange = ["按测试设计中的 EnvironmentContract 初始化测试环境"]
        step_ids = {step.step_id: f"ACT-{index}" for index, step in enumerate(case.steps, start=1)}
        design_contracts = [
            {
                "requirement_id": f"ARRANGE-{index}", "phase": "arrange", "goal": text,
                "source_id": case.preconditions[index - 1].id if case.preconditions else "environment",
                "source_kind": "precondition" if case.preconditions else "environment",
                "evidence_refs": case.preconditions[index - 1].evidence_refs if case.preconditions else [],
                "implementation_refs": case.preconditions[index - 1].implementation_refs if case.preconditions else [],
            }
            for index, text in enumerate(arrange, start=1)
        ]
        design_contracts.extend({
            "requirement_id": step_ids[step.step_id], "phase": "act", "goal": self._step_action(step),
            "source_id": step.step_id, "source_kind": "step",
            "repeat": step.repeat,
            "repeat_evidence": step.repeat_evidence,
            "until": step.until.model_dump() if step.until else None,
            "source_action_order": step.source_action_order,
            "evidence_refs": step.evidence_refs, "implementation_refs": step.implementation_refs,
        } for step in case.steps)
        assertion_index = 0
        for step in case.steps:
            for index, expected in enumerate(step.expected):
                if step.expected_oracle_refs and step.expected_oracle_refs[index]:
                    continue
                assertion_index += 1
                design_contracts.append({
                    "requirement_id": f"ASSERT-{assertion_index}", "phase": "assert", "goal": expected,
                    "source_id": step.step_id, "source_kind": "step_expected",
                    "checkpoint_after": step_ids[step.step_id], "operator": "satisfies",
                    "expected": expected, "evidence_refs": step.evidence_refs,
                    "implementation_refs": step.implementation_refs,
                })
        for oracle in case.oracles:
            assertion_index += 1
            design_contracts.append({
                "requirement_id": f"ASSERT-{assertion_index}", "phase": "assert",
                "goal": self._oracle_text(oracle.model_dump()),
                "source_id": oracle.oracle_id, "source_kind": "oracle",
                "checkpoint_after": step_ids[oracle.checkpoint_after],
                "subject": oracle.subject, "operator": oracle.operator, "expected": oracle.expected,
                "literal_evidence": oracle.literal_evidence,
                "evidence_refs": oracle.evidence_refs, "implementation_refs": oracle.implementation_refs,
                "covered_step_expectations": [
                    {"source_id": step.step_id, "expected_index": index, "text": expected,
                     "evidence_refs": step.evidence_refs, "implementation_refs": step.implementation_refs}
                    for step in case.steps for index, expected in enumerate(step.expected)
                    if step.expected_oracle_refs and oracle.oracle_id in step.expected_oracle_refs[index]
                ],
            })
        notes = {
            "source_case_id": case.case_id,
            "requirement_refs": requirement_refs,
            "environment": case.environment.model_dump(),
            "oracle_contracts": [oracle.model_dump() for oracle in case.oracles],
            "requested_platforms": case.target_platforms,
            "recommended_runner": decision.decision,
            "design_version": case.version,
            "domain_rule_refs": case.domain_rule_refs,
            "domain_rule_evidence": [item.model_dump() for item in case.domain_rule_evidence],
        }
        for contract in design_contracts:
            contract["domain_rule_refs"] = case.domain_rule_refs
        return {
            "test_name": f"{self._test_name(case.title, case.case_id)}.V{case.version}",
            "test_type": "CQTest",
            "target_module": "ShooterTestsRuntime",
            "target_behavior": case.objective,
            "arrange": arrange,
            "act": [self._step_action(item) for item in case.steps],
            "assert": assert_lines,
            "source_dependencies": decision.required_capabilities,
            "execution_mode": "编辑器自动化",
            "risk": [case.priority, case.case_type, *case.automation.missing_capabilities],
            "forbidden_behaviors": case.forbidden_behaviors,
            "similar_tests": [],
            "related_source_files": [],
            "estimated_modified_files": [],
            "notes": "TEST_DESIGN_CONTEXT=" + __import__("json").dumps(notes, ensure_ascii=False, separators=(",", ":")),
            **notes,
            "design_contracts": design_contracts,
        }

    @staticmethod
    def _step_action(step) -> str:
        if step.until is None:
            return step.action
        condition = step.until
        return f"{step.action}（直到 {condition.subject} {condition.operator} {condition.expected}）"

    @staticmethod
    def _oracle_text(oracle: dict) -> str:
        return (
            f"在 {oracle['checkpoint_after']} 后，{oracle['subject']} "
            f"{oracle['operator']} {oracle.get('expected')}"
        )

    @staticmethod
    def _test_name(title: str, case_id: str) -> str:
        words = re.findall(r"[A-Za-z0-9]+", title)
        suffix = "".join(word[:1].upper() + word[1:] for word in words[:6]) or "Case"
        return f"Lyra.Generated.{suffix}.{case_id.replace('-', '')}"
