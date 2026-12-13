from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GenerationPolicy(StrictModel):
    input_mode: Literal["auto", "quick", "full"] = "auto"
    strategy: Literal["single", "multi_agent"] = "single"
    max_concurrency: int = Field(default=3, ge=1, le=8)
    max_attempts_per_stage: int = Field(default=2, ge=1, le=4)
    enable_independent_review: bool = True
    enable_specialist_generators: bool = True
    enable_second_candidate: bool = False
    token_budget: int = Field(default=200_000, ge=1_000, le=2_000_000)
    max_duration_seconds: int = Field(default=3600, ge=30, le=86400)
    fail_fast: bool = False
    stage_models: dict[str, str] = Field(default_factory=dict)

class GameScope(StrictModel):
    game_id: str = ""
    version: str = ""
    mode: str = ""


class GameRuleDocument(StrictModel):
    rule_id: str = Field(min_length=1)
    rule_key: str = Field(min_length=1, description="Stable identity of the product rule across revisions")
    title: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=4000)
    source: str = Field(min_length=1, description="Document path/URL and section; never fetched automatically")
    revision: str = Field(min_length=1)
    game_id: str = Field(min_length=1)
    versions: list[str] = Field(min_length=1)
    modes: list[str] = Field(default_factory=lambda: ["*"])
    status: Literal["approved", "draft", "deprecated"] = "draft"
    source_kind: Literal["product_rule", "design_document", "config_contract"] = "product_rule"

    @model_validator(mode="after")
    def information_only(self) -> "GameRuleDocument":
        if not all(value.strip() for value in (self.rule_id, self.rule_key, self.title, self.text,
                                                self.source, self.revision, self.game_id)):
            raise ValueError("规则内容、标识和来源不能为空白。")
        if "```" in self.text or re.search(
            r"(?m)^\s*(?:#include\b|UCLASS\s*\(|TEST_METHOD\s*\(|ASSERT_\w+\s*\(|def \w+\s*\()", self.text,
        ):
            raise ValueError("游戏规则只接收自然语言信息，请移除代码片段。")
        return self


class GameRuleEvidence(GameRuleDocument):
    evidence_id: str
    content_digest: str


class GameDomainContext(StrictModel):
    scope: GameScope = Field(default_factory=GameScope)
    rules: list[GameRuleEvidence] = Field(default_factory=list)
    conflicts: list[list[GameRuleEvidence]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    retrieval: dict[str, Any] = Field(default_factory=dict)


class TestDesignJobCreate(StrictModel):
    title: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1)
    source_type: Literal["text", "markdown"] = "text"
    target_platforms: list[str] = Field(default_factory=lambda: ["windows"])
    generation_policy: GenerationPolicy = Field(default_factory=GenerationPolicy)
    llm: dict[str, Any] = Field(default_factory=dict)
    game_scope: GameScope = Field(default_factory=GameScope)
    game_rule_documents: list[GameRuleDocument] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def require_rule_scope(self) -> "TestDesignJobCreate":
        if self.game_rule_documents and (not self.game_scope.game_id.strip() or not self.game_scope.version.strip()):
            raise ValueError("补充游戏规则时必须指定游戏及版本。")
        return self


class SourceSpan(StrictModel):
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_order(self) -> "SourceSpan":
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self


class RequirementFact(StrictModel):
    fact_id: str
    text: str = Field(min_length=1)
    source_document_id: str = ""
    source_span: SourceSpan | None = None
    source_type: Literal["original", "human_confirmation"] = "original"
    status: Literal["confirmed", "unconfirmed", "rejected"] = "confirmed"
    tags: list[str] = Field(default_factory=list)


class ConfirmationQuestion(StrictModel):
    question_id: str
    question: str = Field(min_length=1)
    reason: str = ""
    related_lines: list[int] = Field(default_factory=list)
    blocking: bool = True
    domain_rule_refs: list[str] = Field(default_factory=list)
    gap_type: Literal[
        "product_decision",
        "test_setup",
        "action_execution",
        "oracle_precision",
        "implementation_detail",
        "unknown",
    ] = "unknown"


class DerivedOracle(StrictModel):
    oracle_id: str
    source_text: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    operator: Literal[
        "less_than_baseline",
        "greater_than_baseline",
        "equals_baseline",
        "less_than_or_equal",
        "greater_than_or_equal",
        "equals",
        "contains",
        "not_contains",
    ]
    expected: Any = None
    baseline: str = ""
    condition: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_lines: list[int] = Field(default_factory=list)


class OrderedAction(StrictModel):
    text: str = Field(min_length=1)
    repeat: int = Field(default=1, ge=1)
    source_line: int = Field(ge=1)
    order: int = Field(ge=1)


class SemanticRequirement(StrictModel):
    preconditions: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    guard_phrases: list[str] = Field(default_factory=list)
    derived_oracles: list[DerivedOracle] = Field(default_factory=list)
    ordered_actions: list[OrderedAction] = Field(default_factory=list)
    forbidden_behaviors: list[str] = Field(default_factory=list)
    unsupported_clauses: list[str] = Field(default_factory=list)


class TestKnowledgeEvidence(StrictModel):
    evidence_id: str
    source_case_id: str = ""
    source_name: str = ""
    source_file: str = ""
    run_filter: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    semantic_terms: list[str] = Field(default_factory=list)
    setup_patterns: list[str] = Field(default_factory=list)
    action_patterns: list[str] = Field(default_factory=list)
    oracle_patterns: list[str] = Field(default_factory=list)
    map_name: str = ""
    target_platforms: list[str] = Field(default_factory=list)
    authority: Literal["test_ir", "approved_test", "legacy_test"] = "test_ir"


class TestKnowledgeContext(StrictModel):
    query: str
    evidence: list[TestKnowledgeEvidence] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    game_domain: GameDomainContext = Field(default_factory=GameDomainContext)


class QuestionResolution(StrictModel):
    question_id: str
    disposition: Literal[
        "AUTO_RESOLVED_DERIVED",
        "AUTO_RESOLVED_REFERENCE",
        "NON_BLOCKING_ASSUMPTION",
        "BLOCKING_PRODUCT_DECISION",
        "DISMISSED_LOW_VALUE",
    ]
    reason: str = Field(min_length=1)
    evidence_refs: list[str] = Field(default_factory=list)
    derived_contract: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class RequirementReview(StrictModel):
    facts: list[RequirementFact] = Field(default_factory=list)
    questions: list[ConfirmationQuestion] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    resolutions: list[QuestionResolution] = Field(default_factory=list)


class ConfirmationAnswer(StrictModel):
    question_id: str
    answer: str = Field(min_length=1)


class ConfirmationSubmit(StrictModel):
    answers: list[ConfirmationAnswer] = Field(min_length=1)
    llm: dict[str, Any] = Field(default_factory=dict)


BlockType = Literal["SECTION", "TABLE", "FLOW", "RULE", "APPENDIX"]


class BlockRange(StrictModel):
    type: BlockType = "RULE"
    title: str = Field(min_length=1, max_length=512)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    fact_ids: list[str] = Field(default_factory=list)


class BlockPlan(StrictModel):
    blocks: list[BlockRange] = Field(min_length=1)


class RequirementBlock(StrictModel):
    block_id: str
    document_version_id: str
    type: BlockType
    title: str
    start_line: int
    end_line: int
    text: str
    text_digest: str
    fact_ids: list[str] = Field(default_factory=list)


class Handoff(StrictModel):
    from_lu_id: str
    to_lu_id: str
    artifact: str = Field(min_length=1)
    expected_invariant: str = Field(min_length=1)


class LogicalUnit(StrictModel):
    unit_id: str
    unit_type: Literal["LU"] = "LU"
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    primary_block_ids: list[str] = Field(min_length=1)
    support_block_ids: list[str] = Field(default_factory=list)
    risk_tags: list[str] = Field(default_factory=list)
    test_focus: list[str] = Field(default_factory=list)
    excluded_focus: list[str] = Field(default_factory=list)


class IntegrationLogicalUnit(StrictModel):
    unit_id: str
    unit_type: Literal["ILU"] = "ILU"
    title: str = Field(min_length=1)
    covered_lu_ids: list[str] = Field(min_length=2)
    evidence_block_ids: list[str] = Field(min_length=1)
    support_block_ids: list[str] = Field(default_factory=list)
    flow_goal: str = Field(min_length=1)
    flow_outline: list[str] = Field(min_length=2)
    handoffs: list[Handoff] = Field(min_length=1)
    excluded_atomic_focus: list[str] = Field(default_factory=list)


class UnitPlan(StrictModel):
    block_roles: dict[str, Literal["primary", "support", "support_only"]]
    lus: list[LogicalUnit] = Field(min_length=1)
    ilus: list[IntegrationLogicalUnit] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RequirementRef(StrictModel):
    block_id: str
    fact_ids: list[str] = Field(default_factory=list)


class TestPrecondition(StrictModel):
    id: str
    text: str = Field(min_length=1)
    evidence_refs: list[str] = Field(default_factory=list)
    implementation_refs: list[str] = Field(default_factory=list)


class StepTermination(StrictModel):
    subject: str = Field(min_length=1)
    operator: str = Field(min_length=1)
    expected: Any
    evidence_refs: list[str] = Field(min_length=1)


class TestStep(StrictModel):
    step_id: str
    action: str = Field(min_length=1)
    repeat: int = Field(default=1, ge=1)
    repeat_evidence: str = ""
    until: StepTermination | None = Field(default=None,
        description="Observable termination condition for one complete bounded operation, distinct from a fixed repeat count")
    source_action_order: int | None = Field(default=None, ge=1)
    expected: list[str] = Field(default_factory=list)
    expected_oracle_refs: list[list[str]] = Field(default_factory=list,
        description="Optional positional coverage: each expected description maps to oracle IDs at this step; empty entry remains a separate assertion")
    evidence_refs: list[str] = Field(default_factory=list)
    implementation_refs: list[str] = Field(default_factory=list)


class TestOracle(StrictModel):
    oracle_id: str
    subject: str = Field(min_length=1)
    operator: str = Field(min_length=1)
    expected: Any
    literal_evidence: str = ""
    checkpoint_after: str
    evidence_refs: list[str] = Field(default_factory=list)
    implementation_refs: list[str] = Field(default_factory=list)


class TestEnvironment(StrictModel):
    map_name: str = ""
    map_directory: str = ""
    fixture_id: str = ""
    fixture_requirements: dict[str, list[str]] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=30, ge=1, le=300)
    experience: str = ""
    game_feature_plugins: list[str] = Field(default_factory=list)
    net_mode: Literal["standalone", "client_server", "dedicated_server"] = "standalone"
    client_count: int = Field(default=1, ge=1, le=64)
    authority_expectation: Literal["client", "server", "both"] = "client"


class AutomationInfo(StrictModel):
    eligibility: Literal["eligible", "partial", "manual", "blocked"] = "manual"
    recommended_runner: Literal["cqtest", "replay_bridge", "gauntlet", "performance", "manual"] = "manual"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    required_capabilities: list[str] = Field(default_factory=list)
    missing_capabilities: list[str] = Field(default_factory=list)
    reason: str = ""


class GameTestCase(StrictModel):
    schema_version: Literal[1] = 1
    case_id: str
    source_unit_id: str
    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    requirement_refs: list[RequirementRef] = Field(min_length=1)
    preconditions: list[TestPrecondition] = Field(default_factory=list)
    steps: list[TestStep] = Field(min_length=1)
    oracles: list[TestOracle] = Field(default_factory=list)
    priority: Literal["P0", "P1", "P2", "P3"] = "P1"
    case_type: Literal[
        "functional", "boundary", "negative", "integration", "network", "performance", "stability"
    ] = "functional"
    target_platforms: list[str] = Field(default_factory=list)
    environment: TestEnvironment = Field(default_factory=TestEnvironment)
    test_data: list[dict[str, Any]] = Field(default_factory=list)
    cleanup: list[str] = Field(default_factory=list)
    forbidden_behaviors: list[str] = Field(default_factory=list)
    automation: AutomationInfo = Field(default_factory=AutomationInfo)
    review_status: Literal["draft", "ai_reviewed", "needs_revision", "human_approved", "rejected"] = "draft"
    version: int = Field(default=1, ge=1)
    domain_rule_refs: list[str] = Field(default_factory=list)
    domain_rule_evidence: list[GameRuleEvidence] = Field(default_factory=list)


class CaseBatch(StrictModel):
    cases: list[GameTestCase] = Field(min_length=1)


class ReviewIssue(StrictModel):
    issue_id: str
    case_id: str = ""
    issue_type: Literal[
        "fact_drift",
        "missing_coverage",
        "duplicate",
        "low_value",
        "unexecutable_step",
        "weak_oracle",
        "environment_gap",
        "automation_misclassification",
    ]
    severity: Literal["error", "warning"] = "warning"
    message: str
    evidence_refs: list[str] = Field(default_factory=list)
    domain_rule_refs: list[str] = Field(default_factory=list)


class ReviewFindingAudit(StrictModel):
    issue: ReviewIssue
    disposition: Literal["supported", "unsupported"]
    reason: str = Field(min_length=1)
    requirement_quote: str = ""


class ReviewResult(StrictModel):
    issues: list[ReviewIssue] = Field(default_factory=list)
    summary: str = ""
    finding_audits: list[ReviewFindingAudit] = Field(default_factory=list)
    reviewer_summary: str = ""


class ValidationReport(StrictModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)


class AutomationDecision(StrictModel):
    case_id: str
    decision: Literal["cqtest", "replay_bridge", "gauntlet", "performance", "manual", "blocked"]
    confidence: float = Field(ge=0.0, le=1.0)
    required_capabilities: list[str] = Field(default_factory=list)
    matched_evidence: list[str] = Field(default_factory=list)
    missing_capabilities: list[str] = Field(default_factory=list)
    required_environment: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    human_confirmation_required: bool = False
    readiness: Literal["unassessed", "candidate", "blocked"] = "unassessed"


class TestDesignCaseUpdate(StrictModel):
    case: GameTestCase
    reason: str = Field(min_length=1)
    actor: str = "human"


class CaseBatchReview(StrictModel):
    case_ids: list[str] = Field(min_length=1)
    decision: Literal["approve", "reject"]
    comment: str = ""


class AutomationTaskCreate(StrictModel):
    llm: dict[str, Any] = Field(default_factory=dict)


class TestDesignJob(StrictModel):
    id: str
    title: str
    status: str
    source_type: str
    target_platforms: list[str]
    generation_policy: GenerationPolicy
    summary: str = ""
    error: str = ""
    progress: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
