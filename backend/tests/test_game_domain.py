"""Controlled evidence and pipeline checks; not a benchmark of model understanding."""
import json
import time
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.database import Database
from app.services.test_design.game_domain_service import (
    GameDomainService, add_conflict_questions, bind_domain_evidence,
)
from app.services.test_design.llm_gateway import TestDesignLlmGateway as Gateway, design_knowledge
from app.services.test_design.orchestrator import TestDesignOrchestrator as Orchestrator
from app.services.test_design.question_policy import RequirementQuestionPolicy
from app.services.test_design.schemas import (
    AutomationDecision, ConfirmationSubmit, GameDomainContext, GameRuleDocument, GameScope,
    GameTestCase, LogicalUnit, RequirementBlock, RequirementReview, SemanticRequirement,
    TestDesignJobCreate as JobCreate, TestKnowledgeContext as Knowledge,
    TestKnowledgeEvidence as KnowledgeEvidence,
)
from app.services.test_design.testspec_adapter import TestSpecAdapter as SpecAdapter
from app.services.test_design.validators import validate_cases, validate_requirement_sources


SCOPE = GameScope(game_id="demo", version="v1", mode="team")


def document(**changes):
    return GameRuleDocument.model_validate({
        "rule_id": "respawn-1", "rule_key": "respawn.health", "title": "复活后的生命值",
        "text": "团队竞技中，角色复活后生命值恢复到100。", "source": "示例策划文档 §3",
        "revision": "1", "game_id": "demo", "versions": ["v1"], "modes": ["team"],
        "status": "approved", **changes,
    })


def rank_all(query, texts, *, kind):
    assert kind == "game_rules"
    return [(i, {"mode": "controlled"}) for i in range(len(texts))]


def retrieve(tmp_path, docs, *, scope=SCOPE, ranker=rank_all):
    return GameDomainService(tmp_path / "missing.jsonl", ranker=ranker).retrieve("验证复活", scope, docs)


@pytest.mark.parametrize("changes", [
    {"game_id": "other"}, {"versions": ["v2"]}, {"modes": ["solo"]},
    {"status": "draft"}, {"status": "deprecated"},
])
def test_scope_and_approval_filter_before_ranking(tmp_path, changes):
    seen = []
    def rank(query, texts, **kwargs):
        seen.extend(texts)
        return rank_all(query, texts, **kwargs)
    domain = retrieve(tmp_path, [document(), document(rule_id="wrong", text="不应入检索。", **changes)], ranker=rank)
    assert len(domain.rules) == 1
    assert len(seen) == 1 and "不应入检索" not in seen[0]


def test_missing_mode_excludes_mode_specific_rules(tmp_path):
    domain = retrieve(tmp_path, [document()], scope=GameScope(game_id="demo", version="v1"))
    assert not domain.rules and domain.warnings
    assert retrieve(tmp_path, [document(modes=["*"])], scope=GameScope(game_id="demo", version="v1")).rules


def test_missing_scope_or_no_hit_does_not_invent_evidence(tmp_path):
    assert not retrieve(tmp_path, [document()], scope=GameScope()).rules
    assert not retrieve(tmp_path, [document()], ranker=lambda *a, **k: []).rules
    def broken(*args, **kwargs):
        raise RuntimeError("offline")
    assert not retrieve(tmp_path, [document()], ranker=broken).rules


def test_same_rule_conflicts_include_unranked_revision_and_block(tmp_path):
    domain = retrieve(tmp_path, [document(), document(revision="2", text="复活后生命值恢复到50。")],
                      ranker=lambda *a, **k: [(0, {"mode": "controlled"})])
    assert not domain.rules and len(domain.conflicts[0]) == 2
    review = add_conflict_questions(RequirementReview(), domain)
    resolved = RequirementQuestionPolicy().resolve(review, SemanticRequirement(), Knowledge(query="", game_domain=domain))
    assert resolved.questions[0].blocking
    assert len(resolved.resolutions[0].evidence_refs) == 2


def test_product_gaps_are_not_dismissed_as_setup_or_api_details():
    review = RequirementReview.model_validate({"questions": [{
        "question_id": "Q", "question": "初始角色通过 API 复活后生命值应该是多少？",
        "related_lines": [1], "gap_type": "product_decision",
    }]})
    resolved = RequirementQuestionPolicy().resolve(review, SemanticRequirement(), Knowledge(query=""))
    assert resolved.questions[0].blocking


def test_registry_quarantines_invalid_code_and_preserves_source_digest(tmp_path):
    path = tmp_path / "rules.jsonl"
    path.write_text("invalid\n" + json.dumps(document().model_dump(), ensure_ascii=False), encoding="utf-8")
    domain = GameDomainService(path, ranker=rank_all).retrieve("复活", SCOPE, [])
    assert len(domain.rules) == 1 and domain.warnings
    changed = retrieve(tmp_path, [document(text="复活后生命值恢复到50。")])
    assert changed.rules[0].evidence_id != domain.rules[0].evidence_id
    with pytest.raises(ValidationError):
        document(text="```cpp\nASSERT_THAT(health == 100);\n```")
    with pytest.raises(ValidationError):
        document(source_kind="implementation")


def case(domain):
    return bind_domain_evidence(GameTestCase.model_validate({
        "case_id": "C", "source_unit_id": "LU", "title": "复活", "objective": "验证复活后生命值",
        "requirement_refs": [{"block_id": "B"}], "domain_rule_refs": [domain.rules[0].evidence_id],
        "steps": [{"step_id": "S", "action": "触发角色复活", "expected": ["角色恢复生命值"], "evidence_refs": ["B"]}],
        "oracles": [{"oracle_id": "O", "subject": "角色生命值", "operator": "equals", "expected": 100,
                     "literal_evidence": "100", "checkpoint_after": "S", "evidence_refs": ["B"]}],
    }), domain)


def validate(value, domain):
    return validate_cases([value], LogicalUnit(unit_id="LU", title="复活", summary="复活", primary_block_ids=["B"]),
                          [RequirementBlock(block_id="B", document_version_id="V", type="RULE", title="复活",
                                            start_line=1, end_line=1, text="验证角色死亡后复活", text_digest="d")],
                          game_domain=domain)


def test_domain_literal_and_snapshot_validation(tmp_path):
    domain = retrieve(tmp_path, [document()])
    value = case(domain)
    assert validate(value, domain).valid
    assert not validate(value.model_copy(update={"domain_rule_refs": ["invented"]}), domain).valid
    assert not validate(value.model_copy(update={"domain_rule_evidence": []}), domain).valid
    invalid = value.model_copy(deep=True)
    invalid.oracles[0].expected = 99
    assert not validate(invalid, domain).valid
    assert not validate(value, GameDomainContext()).valid
    value.review_status = "human_approved"
    spec = SpecAdapter().adapt(value, AutomationDecision(case_id="C", decision="cqtest", confidence=1, reason="controlled"))
    assert spec["domain_rule_evidence"][0]["content_digest"] == domain.rules[0].content_digest
    assert all(item["domain_rule_refs"] == value.domain_rule_refs for item in spec["design_contracts"])


def test_unknown_rule_in_requirement_review_rejected():
    review = RequirementReview.model_validate({"questions": [{
        "question_id": "Q", "question": "规则冲突？", "related_lines": [1], "domain_rule_refs": ["invented"],
    }]})
    assert not validate_requirement_sources(review, "需求").valid


def test_design_roles_never_receive_testir_code(tmp_path):
    domain = retrieve(tmp_path, [document()])
    knowledge = Knowledge(query="复活", game_domain=domain, evidence=[KnowledgeEvidence(
        evidence_id="TK-1", source_name="SecretCppMethod", source_file="secret.cpp", semantic_terms=["health"],
        setup_patterns=["SpawnActor<Secret>()"], action_patterns=["SecretApi()"],
        oracle_patterns=["ASSERT_THAT(SecretValue == 123)"],
    )])
    captured = []
    gateway = Gateway()
    unit = LogicalUnit(unit_id="LU", title="复活", summary="复活", primary_block_ids=["B"])
    with patch.object(gateway, "_call", side_effect=lambda **kw: captured.append(kw) or {"cases": [], "case": {}}):
        gateway.review_requirement(content="验证复活", document_id="D", test_knowledge=knowledge, config={})
        gateway.build_units(blocks=[], test_knowledge=knowledge, config={})
        gateway.generate_cases(unit=unit, blocks=[], target_platforms=[], strategy="single", specialist="functional",
                               test_knowledge=knowledge, config={})
        gateway.review_cases(blocks=[], cases=[], coverage={}, test_knowledge=knowledge, config={})
        # Test repair receives rules and the abstract case, too.
        gateway.repair_case(case=case(domain), issues=[], blocks=[], test_knowledge=knowledge, config={})
    for call in captured:
        payload = json.dumps(call["payload"], ensure_ascii=False)
        assert "100" in payload and "示例策划文档" in payload
        assert not any(text in payload for text in ["Secret", "ASSERT_THAT", "secret.cpp", "setup_patterns"])
    role_schema = captured[1]["payload"]["response_schema"]["properties"]["block_roles"]["additionalProperties"]
    assert role_schema["type"] == "string"
    assert set(role_schema["enum"]) == {"primary", "support", "support_only"}
    assert "domain_rule_evidence" not in gateway._writer_case_schema()["properties"]
    assert "source_name" not in json.dumps(design_knowledge(knowledge))


def test_review_audit_keeps_real_defects_and_records_unrequested_expectations():
    block = RequirementBlock(block_id="B", document_version_id="V", type="RULE", title="移动",
                             start_line=1, end_line=1, text="角色移动后位置改变", text_digest="d")
    issues = [
        {"issue_id": "I1", "issue_type": "weak_oracle", "severity": "error", "message": "没有观察位置",
         "evidence_refs": ["B"]},
        {"issue_id": "I2", "issue_type": "weak_oracle", "severity": "error", "message": "必须移动十米",
         "evidence_refs": ["B"]},
    ]
    auditor = {"decisions": [
        {"issue_id": "I1", "disposition": "supported", "reason": "确实要求位置变化", "requirement_quote": "位置改变"},
        {"issue_id": "I2", "disposition": "unsupported", "reason": "原文未规定距离", "requirement_quote": ""},
    ]}
    gateway = Gateway()
    with patch.object(gateway, "_call", side_effect=[{"issues": issues}, auditor]):
        result = gateway.review_cases(blocks=[block], cases=[], coverage={}, config={})
    assert result["issues"] == [issues[0]]
    assert result["finding_audits"][1]["issue"] == issues[1]
    assert result["finding_audits"][1]["disposition"] == "unsupported"


@pytest.mark.parametrize("decisions", [[], [
    {"issue_id": "I1", "disposition": "supported", "reason": "虚假引用", "requirement_quote": "不在原文"},
]])
def test_review_audit_cannot_pass_with_missing_verdict_or_false_citation(decisions):
    gateway = Gateway()
    with patch.object(gateway, "_call", side_effect=[
        {"issues": [{"issue_id": "I1", "issue_type": "weak_oracle", "message": "需要审查"}]},
        {"decisions": decisions},
    ]), pytest.raises(ValueError):
        gateway.review_cases(blocks=[], cases=[], coverage={}, config={})


def test_until_survives_design_adapter_without_becoming_a_repeat_count():
    value = GameTestCase.model_validate({
        "case_id": "C", "source_unit_id": "LU", "title": "移动", "objective": "到达目标",
        "review_status": "human_approved", "requirement_refs": [{"block_id": "B"}],
        "steps": [{"step_id": "S", "action": "持续移动", "evidence_refs": ["B"],
                   "until": {"subject": "是否到达目标", "operator": "equals", "expected": True, "evidence_refs": ["B"]}}],
        "oracles": [{"oracle_id": "O", "subject": "是否到达目标", "operator": "equals", "expected": True,
                     "checkpoint_after": "S", "evidence_refs": ["B"]}],
    })
    spec = SpecAdapter().adapt(value, AutomationDecision(case_id="C", decision="cqtest", confidence=1, reason="controlled"))
    contract = next(item for item in spec["design_contracts"] if item["requirement_id"] == "ACT-1")
    assert contract["repeat"] == 1
    assert contract["until"]["expected"] is True
    assert "直到" in spec["act"][0]


def test_expectation_mapping_is_structural_and_rejects_conflicting_arrays():
    value = {"steps": [{"expectations": [{"text": "状态改变", "oracle_refs": ["O1"]},
                                           {"text": "独立检查", "oracle_refs": []}]}]}
    step = Gateway._normalize_expectations(value)["steps"][0]
    assert step["expected"] == ["状态改变", "独立检查"]
    assert step["expected_oracle_refs"] == [["O1"], []]
    with pytest.raises(ValueError):
        Gateway._normalize_expectations({"steps": [{"expectations": [], "expected": ["冲突"]}]})


def test_real_bm25_rule_retrieval_refuses_unrelated_query(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRA_RAG_MODE", "bm25")
    service = GameDomainService(tmp_path / "none.jsonl")
    assert service.retrieve("角色复活后的生命值", SCOPE, [document()]).rules
    assert not service.retrieve("天气预报与股票交易", SCOPE, [document()]).rules


class ControlledGateway:
    def __init__(self, *, ask=False):
        self.ask = ask
        self.seen = []

    def review_requirement(self, **kwargs):
        self.seen.append(kwargs["test_knowledge"].game_domain.model_dump())
        return {"facts": [{"fact_id": "F", "text": kwargs["content"], "source_span": {"start_line": 1, "end_line": 1}}],
                "questions": ([{"question_id": "Q", "question": "复活方式是否需要确认？", "related_lines": [1],
                                "gap_type": "product_decision"}] if self.ask else [])}

    def build_blocks(self, **kwargs):
        return {"blocks": [{"title": "复活", "start_line": 1, "end_line": len(kwargs["content"].splitlines())}]}

    def build_units(self, **kwargs):
        block = kwargs["blocks"][0].block_id
        return {"block_roles": {block: "primary"}, "lus": [{
            "unit_id": "LU", "title": "复活", "summary": "复活", "primary_block_ids": [block],
        }]}

    def generate_cases(self, **kwargs):
        self.seen.append(kwargs["test_knowledge"].game_domain.model_dump())
        value = case(kwargs["test_knowledge"].game_domain).model_dump()
        block = kwargs["blocks"][0].block_id
        value["source_unit_id"] = kwargs["unit"].unit_id
        value["requirement_refs"] = [{"block_id": block}]
        value["steps"][0]["evidence_refs"] = [block]
        value["oracles"][0]["evidence_refs"] = [block]
        value["domain_rule_evidence"] = []  # Only the server can fill this.
        return {"cases": [value]}

    def review_cases(self, **kwargs):
        self.seen.append(kwargs["test_knowledge"].game_domain.model_dump())
        return {"issues": [], "summary": "controlled"}


class EmptyHistory:
    def retrieve(self, text):
        return Knowledge(query=text)


def wait_job(service, job_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = service.get_job(job_id)
        if job["status"] in {"WAITING_CASE_REVIEW", "WAITING_REQUIREMENT_CONFIRMATION", "FAILED"}:
            return job
        time.sleep(0.01)
    raise AssertionError(service.get_job(job_id))


@pytest.mark.parametrize("confirm", [False, True])
def test_pipeline_uses_rule_snapshot_and_confirmation_does_not_refresh_it(tmp_path, confirm):
    database = Database.for_sqlite(tmp_path / "design.sqlite")
    gateway = ControlledGateway(ask=confirm)
    domain_service = GameDomainService(tmp_path / "rules.jsonl", ranker=rank_all)
    service = Orchestrator(database=database, llm_gateway=gateway, knowledge_service=EmptyHistory(),
                           game_domain_service=domain_service)
    try:
        job = service.create_job(JobCreate(title="复活", content="验证角色死亡后复活", game_scope=SCOPE,
                                          game_rule_documents=[document()], llm={"provider": "controlled"}))
        result = wait_job(service, job.id)
        if confirm:
            assert result["status"] == "WAITING_REQUIREMENT_CONFIRMATION", result
            # A changed registry must not silently change a human-reviewed job.
            domain_service.rule_path.write_text(json.dumps(document(revision="2", text="复活后生命值恢复到50。").model_dump()), encoding="utf-8")
            service.submit_confirmations(job.id, ConfirmationSubmit(answers=[{"question_id": "Q-001", "answer": "使用原文规定的复活方式。"}]))
            result = wait_job(service, job.id)
        assert result["status"] == "WAITING_CASE_REVIEW", result
        saved = service.cases(job.id)[0]["case"]
        assert saved["domain_rule_evidence"][0]["revision"] == "1"
        assert saved["domain_rule_evidence"][0]["text"].endswith("100。")
        assert len(gateway.seen) == 3
        assert all(item["rules"][0]["revision"] == "1" for item in gateway.seen)
    finally:
        service.close()
        database.engine.dispose()
