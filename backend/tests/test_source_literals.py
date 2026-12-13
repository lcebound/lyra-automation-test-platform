from decimal import Decimal
from unittest.mock import patch

import pytest

from app.services.test_design.llm_gateway import TestDesignLlmGateway as Gateway
from app.services.test_design.orchestrator import TestDesignOrchestrator as Orchestrator
from app.services.test_design.schemas import (
    AutomationDecision, GameTestCase, LogicalUnit, RequirementBlock, RequirementReview, SemanticRequirement,
    TestKnowledgeContext as Knowledge,
)
from app.services.test_design.source_literals import audit_literal, literal_numbers
from app.services.test_design.validators import validate_cases, validate_requirement_sources
from app.services.test_design.testspec_adapter import TestSpecAdapter


def case_value() -> dict:
    return {
        "case_id": "C1", "source_unit_id": "LU-001", "title": "重复动作", "objective": "验证真实完成",
        "requirement_refs": [{"block_id": "B-001", "fact_ids": []}],
        "steps": [{"step_id": "S1", "action": "跳跃", "repeat": 5, "repeat_evidence": "五回",
                   "expected": ["角色每次完成落地"], "evidence_refs": ["B-001"]}],
        "oracles": [{"oracle_id": "O1", "subject": "剩余弹药", "operator": "equals", "expected": 29,
                     "literal_evidence": "29", "checkpoint_after": "S1", "evidence_refs": ["B-001"]}],
    }


def validate(value: dict):
    unit = LogicalUnit(unit_id="LU-001", title="规则", summary="规则", primary_block_ids=["B-001"])
    block = RequirementBlock(block_id="B-001", document_version_id="v1", type="RULE", title="规则",
                             start_line=1, end_line=1, text="人物腾空五回，剩余弹药29发。", text_digest="digest")
    return validate_cases([GameTestCase.model_validate(value)], unit, [block])


@pytest.mark.parametrize("value,quote", [(5, "五回"), (5, "five times"), (29, "29"), (0.5, "0.5"), (101, "一百零一")])
def test_explicit_values_can_be_checked_without_action_keywords(value, quote):
    assert audit_literal(value, quote, ["原文：" + quote], "field")[0] == []


def test_numbers_inside_ordinary_chinese_words_are_not_counts():
    assert literal_numbers("一致，一旦") == set()
    assert literal_numbers("五次") == {Decimal(5)}
    assert literal_numbers("两三回，一百二") == set()


@pytest.mark.parametrize("value,quote,source", [(2, "五回", "五回"), (28, "29", "剩余29发"),
                                               (29, "29", "另一个 BLOCK 有29，本块无数值".split("，")[1]),
                                               (29, "30或29", "30或29"), ("Inactive", "Ready", "Ready")])
def test_literal_mismatch_or_wrong_source_is_rejected(value, quote, source):
    assert audit_literal(value, quote, [source], "field")[0]


def test_inferred_value_is_left_for_semantic_review_instead_of_guessing_a_rule():
    errors, warnings = audit_literal(0, "", ["空弹时不能开火"], "shots")
    assert not errors and warnings


def test_case_validation_checks_cited_count_and_value():
    value = case_value()
    assert validate(value).valid
    value["steps"][0]["repeat"] = 2
    assert not validate(value).valid
    value = case_value()
    value["oracles"][0]["expected"] = 28
    assert not validate(value).valid


def test_missing_repeat_quote_is_a_review_warning_not_a_regex_interpretation():
    value = case_value()
    value["steps"][0]["repeat_evidence"] = ""
    report = validate(value)
    assert report.valid and report.warnings


def test_model_source_step_numbers_do_not_require_a_preparsed_action_list():
    value = case_value()
    value["steps"][0]["source_action_order"] = 1
    assert validate(value).valid


def test_dedup_keeps_distinct_preconditions_counts_and_checkpoints():
    original = case_value()
    values = [original]
    for update in (
        {"preconditions": [{"id": "P1", "text": "空弹", "evidence_refs": ["B-001"]}]},
        {"steps": [{**original["steps"][0], "repeat": 2}]},
        {"oracles": [{**original["oracles"][0], "checkpoint_after": "S2"}]},
    ):
        values.append({**original, **update})
    cases = [GameTestCase.model_validate(value) for value in [*values, original]]
    assert len(Orchestrator._deduplicate_cases(cases)) == 4


def test_review_requires_real_line_citations():
    review = RequirementReview.model_validate({"facts": [{"fact_id": "F1", "text": "规则", "source_span": {"start_line": 1, "end_line": 9}}]})
    assert not validate_requirement_sources(review, "只有一行").valid


def test_literal_evidence_survives_conversion_to_testspec():
    value = GameTestCase.model_validate({**case_value(), "review_status": "human_approved"})
    decision = AutomationDecision(case_id=value.case_id, decision="cqtest", confidence=1, reason="controlled fixture")
    spec = TestSpecAdapter().adapt(value, decision)
    action = next(item for item in spec["design_contracts"] if item["phase"] == "act")
    oracle = next(item for item in spec["design_contracts"] if item["source_kind"] == "oracle")
    assert action["repeat_evidence"] == "五回"
    assert oracle["literal_evidence"] == "29"
    assert spec["oracle_contracts"][0]["literal_evidence"] == "29"


def test_legacy_semantic_argument_is_never_sent_to_model():
    captured = []
    gateway = Gateway()
    poison = SemanticRequirement(forbidden_behaviors=["不能开火"])
    with patch.object(gateway, "_call", side_effect=lambda **kwargs: captured.append(kwargs) or {"cases": []}):
        gateway.review_requirement(content="空弹时不能开火", document_id="D", semantic_requirement=poison,
                                   test_knowledge=Knowledge(query=""), config={})
        gateway.generate_cases(unit=LogicalUnit(unit_id="LU", title="t", summary="s", primary_block_ids=["B"]),
                               blocks=[], target_platforms=["windows"], strategy="single", specialist="functional",
                               semantic_requirement=poison, config={})
    assert all("semantic_requirement" not in request["payload"] for request in captured)
    assert captured[0]["payload"]["numbered_requirement"] == "0001: 空弹时不能开火"
