from __future__ import annotations

import re

from app.services.test_design.schemas import AutomationDecision, GameTestCase


class TestSpecAdapter:
    def adapt(self, case: GameTestCase, decision: AutomationDecision) -> dict:
        if case.review_status != "human_approved":
            raise ValueError("只有人工批准的测试设计才能创建自动化任务。")
        if decision.decision != "cqtest":
            raise ValueError(f"当前自动化路由为 {decision.decision}，不能创建 CQTest 任务。")
        assert_lines = [expected for step in case.steps for expected in step.expected]
        assert_lines.extend(self._oracle_text(oracle.model_dump()) for oracle in case.oracles)
        if not assert_lines:
            raise ValueError("测试设计没有可转换的断言。")
        requirement_refs = [ref.model_dump() for ref in case.requirement_refs]
        notes = {
            "source_case_id": case.case_id,
            "requirement_refs": requirement_refs,
            "environment": case.environment.model_dump(),
            "oracle_contracts": [oracle.model_dump() for oracle in case.oracles],
            "requested_platforms": case.target_platforms,
            "recommended_runner": decision.decision,
            "design_version": case.version,
        }
        arrange = [item.text for item in case.preconditions]
        if not arrange:
            arrange = ["按测试设计中的 EnvironmentContract 初始化测试环境"]
        return {
            "test_name": self._test_name(case.title, case.case_id),
            "test_type": "CQTest",
            "target_module": "ShooterTestsRuntime",
            "target_behavior": case.objective,
            "arrange": arrange,
            "act": [item.action for item in case.steps],
            "assert": assert_lines,
            "source_dependencies": decision.required_capabilities,
            "execution_mode": "编辑器自动化",
            "risk": [case.priority, case.case_type, *case.automation.missing_capabilities],
            "forbidden_behaviors": [],
            "similar_tests": [],
            "related_source_files": [],
            "estimated_modified_files": [],
            "notes": "TEST_DESIGN_CONTEXT=" + __import__("json").dumps(notes, ensure_ascii=False, separators=(",", ":")),
            **notes,
        }

    @staticmethod
    def _oracle_text(oracle: dict) -> str:
        return (
            f"在 {oracle['checkpoint_after']} 后，{oracle['subject']} "
            f"{oracle['operator']} {oracle.get('expected')}"
        )

    @staticmethod
    def _test_name(title: str, case_id: str) -> str:
        words = re.findall(r"[A-Za-z0-9]+", title)
        suffix = "".join(word[:1].upper() + word[1:] for word in words[:6]) or case_id.replace("-", "")
        return f"Lyra.Generated.{suffix}"
