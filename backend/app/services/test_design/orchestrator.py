from __future__ import annotations

import threading
import os
import time
import uuid
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, TypeVar

from pydantic import ValidationError
from LyraTestAgent.tools.llm_client import LlmClientError, LlmConfigurationError, LlmHttpError, validate_llm_config

from app.database import Database
from app.services.execution_queue import ExecutionCancelled
from app.services.llm_credentials import LlmCredentialStore
from app.services.agent.schemas import AgentTaskRequest
from app.services.test_design.automation_router import AutomationRouter
from app.services.test_design.review_policy import blocks_implementation
from app.services.test_design.observation_contracts import observation_errors
from app.services.test_design.block_service import content_digest, materialize_blocks, normalize_requirement
from app.services.test_design.llm_gateway import TestDesignLlmGateway
from app.services.test_design.llm_budget import TokenBudget
from app.services.test_design.question_policy import RequirementQuestionPolicy
from app.services.test_design.game_domain_service import GameDomainService, add_conflict_questions, bind_domain_evidence
from app.services.test_design.schemas import (
    AutomationTaskCreate,
    BlockPlan,
    CaseBatch,
    ConfirmationAnswer,
    ConfirmationSubmit,
    GameTestCase,
    GameScope,
    GameRuleDocument,
    IntegrationLogicalUnit,
    LogicalUnit,
    RequirementFact,
    RequirementReview,
    ReviewResult,
    SemanticRequirement,
    TestDesignCaseUpdate,
    TestDesignJob,
    TestDesignJobCreate,
    UnitPlan,
    TestKnowledgeContext,
    ValidationReport,
)
from app.services.test_design.semantic_compiler import RequirementSemanticCompiler
from app.services.test_design.store import TestDesignStore
from app.services.test_design.test_knowledge_service import TestKnowledgeService
from app.services.test_design.testspec_adapter import TestSpecAdapter
from app.services.test_design.validators import (
    validate_requirement_sources,
    build_coverage,
    validate_block_ranges,
    validate_blocks_against_content,
    validate_cases,
    validate_unit_plan,
)


T = TypeVar("T")
MODEL_FIRST_MODE = "model_first_domain_v2"

ACTIVE_STATES = {
    "NORMALIZING_REQUIREMENT",
    "REQUIREMENT_REVIEWING",
    "FINALIZING_REQUIREMENT",
    "BUILDING_BLOCKS",
    "VALIDATING_BLOCKS",
    "BUILDING_UNITS",
    "VALIDATING_UNITS",
    "GENERATING_CASES",
    "VALIDATING_CASES",
    "REVIEWING_CASES",
    "ROUTING_AUTOMATION",
}


class TestDesignOrchestrator:
    def __init__(
        self,
        *,
        database: Database,
        agent_orchestrator: Any | None = None,
        llm_gateway: TestDesignLlmGateway | None = None,
        automation_router: AutomationRouter | None = None,
        semantic_compiler: RequirementSemanticCompiler | None = None,
        knowledge_service: TestKnowledgeService | None = None,
        game_domain_service: GameDomainService | None = None,
        question_policy: RequirementQuestionPolicy | None = None,
        job_queue: Any | None = None,
    ) -> None:
        self.store = TestDesignStore(database)
        self.credential_store = LlmCredentialStore(database)
        self.agent_orchestrator = agent_orchestrator
        self.llm = llm_gateway or TestDesignLlmGateway()
        self.router = automation_router or AutomationRouter()
        # Constructor compatibility only. Interpretation belongs to the model;
        # legacy parser results must never constrain generation/editing/repair.
        self.semantic_compiler = semantic_compiler or RequirementSemanticCompiler()
        self.knowledge_service = knowledge_service or TestKnowledgeService()
        self.game_domain_service = game_domain_service or GameDomainService()
        self.question_policy = question_policy or RequirementQuestionPolicy()
        self.testspec_adapter = TestSpecAdapter()
        self.job_queue = job_queue
        self._llm_configs: dict[str, dict[str, Any]] = {}
        self._token_budgets: dict[str, TokenBudget] = {}
        self._deadlines: dict[str, float] = {}
        self._queue_contexts: dict[str, Any] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._threads_guard = threading.RLock()
        self._locks: dict[str, threading.RLock] = {}
        if self.job_queue is None:
            self._recover_interrupted_jobs()

    def create_job(self, request: TestDesignJobCreate) -> TestDesignJob:
        if request.generation_policy.enable_second_candidate:
            raise ValueError("enable_second_candidate 尚未实现，不能启用。")
        if type(self.llm) is TestDesignLlmGateway and not request.llm.get("mock_response"):
            validate_llm_config(request.llm)
        normalized = normalize_requirement(request.content)
        job_id = str(uuid.uuid4())
        document_id = f"REQ-{uuid.uuid4()}"
        self._remember_llm_config(job_id, request.llm)
        self.store.create_job(
            job_id=job_id,
            document_id=document_id,
            title=request.title,
            source_type=request.source_type,
            original_content=request.content,
            normalized_content=normalized,
            target_platforms=self._normalize_platforms(request.target_platforms),
            policy=request.generation_policy,
        )
        self._token_budgets[job_id] = TokenBudget(request.generation_policy.token_budget)
        self._update_job(job_id, result={
            "llm_profile": self._safe_llm_profile(request.llm),
            "game_scope": request.game_scope.model_dump(),
            "game_rule_documents": [item.model_dump() for item in request.game_rule_documents],
        })
        self._dispatch(job_id, "initial")
        return self._required_job(job_id)

    def submit_confirmations(self, job_id: str, request: ConfirmationSubmit) -> TestDesignJob:
        job = self._required_job(job_id)
        if job.status != "WAITING_REQUIREMENT_CONFIRMATION":
            raise ValueError(f"当前状态为 {job.status}，不能提交需求确认。")
        questions = {
            item["question_id"]: item
            for item in job.result.get("requirement_review", {}).get("questions", [])
            if isinstance(item, dict) and item.get("question_id")
        }
        supplied = {answer.question_id: answer for answer in request.answers}
        missing = [key for key, value in questions.items() if value.get("blocking", True) and key not in supplied]
        if missing:
            raise ValueError("以下阻塞问题尚未回答：" + "、".join(missing))
        if request.llm:
            if type(self.llm) is TestDesignLlmGateway and not request.llm.get("mock_response"):
                validate_llm_config(request.llm)
            self._remember_llm_config(job_id, request.llm)
        answers = [answer.model_dump() for answer in request.answers]
        result = dict(job.result)
        result["confirmation_answers"] = answers
        if request.llm:
            result["llm_profile"] = self._safe_llm_profile(request.llm)
        self._update_job(
            job_id,
            status="FINALIZING_REQUIREMENT",
            summary="需求确认已提交，正在构建最终需求版本。",
            result=result,
        )
        self._dispatch(job_id, "after_confirmation", answers=answers)
        return self._required_job(job_id)

    def retry_partial(self, job_id: str, llm: dict[str, Any]) -> TestDesignJob:
        job = self._required_job(job_id)
        if job.status != "PARTIAL_SUCCESS":
            raise ValueError(f"当前状态为 {job.status}，没有可重试的部分结果。")
        if type(self.llm) is TestDesignLlmGateway and not llm.get("mock_response"):
            validate_llm_config(llm)
        with self._threads_guard:
            active = self._threads.get(job_id)
            if active and active.is_alive():
                raise ValueError("该任务仍有生成线程运行，请稍后重试。")
            self._remember_llm_config(job_id, llm)
            result = dict(job.result)
            result["llm_profile"] = self._safe_llm_profile(llm)
            self._update_job(job_id, status="GENERATING_CASES", summary="正在重试失败 Unit 或独立审查。", result=result)
            self._dispatch(job_id, "retry_partial")
        return self._required_job(job_id)

    def _run_retry_partial(self, job_id: str) -> None:
        with self._job_lock(job_id):
            try:
                job = self._required_job(job_id)
                checkpoints = self.store.checkpoints(job_id)
                unit_checkpoint = next((item for item in reversed(checkpoints) if item["step_name"] == "units"), None)
                if unit_checkpoint is None:
                    raise ValueError("缺少持久化 Unit 计划，无法局部重试。")
                unit_plan = UnitPlan.model_validate(unit_checkpoint["payload"]["plan"])
                version = self.store.latest_requirement_version(job_id)
                if version is None:
                    raise ValueError("需求版本不存在，无法局部重试。")
                blocks = self.store.blocks(job_id)
                units = self.store.units(job_id)
                failures = dict(job.result.get("unit_failures") or {})
                retry_units = [unit for unit in units if unit.unit_id in failures]
                semantic = SemanticRequirement()
                knowledge = self._knowledge_for_job(job_id)
                generated_new = False
                if retry_units:
                    generated, _, retried_failures = self._generate_all_cases(
                        job_id, retry_units, blocks, job, self._llm_config(job_id), semantic, knowledge,
                        allow_empty=True,
                    )
                    generated_new = bool(generated)
                    failures = {**{key: value for key, value in failures.items() if key not in {unit.unit_id for unit in retry_units}}, **retried_failures}
                cases = [GameTestCase.model_validate(item["case"]) for item in self.store.cases(job_id)]
                coverage = build_coverage(cases, blocks, unit_plan)
                review = ReviewResult()
                review_error = ""
                repair_log: list[dict[str, Any]] = list(job.result.get("review_repairs") or [])
                if not generated_new and job.result.get("review") and not job.result.get("review_error"):
                    review = ReviewResult.model_validate(job.result["review"])
                elif job.generation_policy.enable_independent_review:
                    self._transition(job_id, "REVIEWING_CASES", "正在重新审查现存草稿。", 6)
                    try:
                        review, cases, repair_log = self._review_and_repair(
                            job_id, cases, blocks, coverage, knowledge, self._llm_config(job_id),
                        )
                    except Exception as exc:
                        review_error = str(exc)
                error_ids = {item.case_id for item in review.issues if blocks_implementation(item)}
                self._check_cancel(job_id)
                for case in cases:
                    status = "needs_revision" if "" in error_ids or case.case_id in error_ids else "ai_reviewed" if not review_error and job.generation_policy.enable_independent_review else "draft"
                    if case.review_status != "human_approved" or status == "needs_revision":
                        self.store.set_generated_review_status(case.case_id, status, queue_lease=self._queue_lease(job_id))
                decisions = {case.case_id: self.router.route(case, knowledge).model_dump() for case in cases}
                for case_id, decision in decisions.items():
                    self.store.set_automation_decision(case_id, decision, queue_lease=self._queue_lease(job_id))
                result = dict(job.result)
                result.pop("pipeline_error", None)
                result.update({
                    "coverage": coverage, "review": review.model_dump(), "review_error": review_error,
                    "review_repairs": repair_log,
                    "review_case_versions": {case.case_id: case.version for case in cases},
                    "unit_failures": failures,
                    "llm_usage": self._usage_summary(job_id),
                    "counts": {
                        "blocks": len(blocks), "lus": len(unit_plan.lus), "ilus": len(unit_plan.ilus),
                        "cases": len(cases),
                        "automation_candidates": sum(item["decision"] not in {"manual", "blocked"} for item in decisions.values()),
                    },
                })
                partial = bool(failures or review_error or not coverage["valid"])
                self._update_job(
                    job_id, status="PARTIAL_SUCCESS" if partial else "WAITING_CASE_REVIEW",
                    summary=f"局部重试完成，保留 {len(cases)} 条草稿；剩余失败 Unit {len(failures)} 个。",
                    error="", progress={"step": "case_review", "completed": 8, "total": 9}, result=result,
                )
            except ExecutionCancelled:
                return
            except Exception as exc:
                self._fail(job_id, exc)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.store.get_job(job_id)
        if job is None:
            return None
        return {**job.model_dump(), "checkpoints": self.store.checkpoints(job_id)}

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        return [job.model_dump() for job in self.store.list_jobs(limit)]

    def cancel(self, job_id: str) -> TestDesignJob | None:
        current = self.store.request_cancel(job_id)
        queue_key = str((current.result if current else {}).get("queue_job_key") or "")
        if self.job_queue is not None and queue_key:
            queued = self.job_queue.get_by_key(queue_key)
            if queued is not None:
                self.job_queue.request_cancel(queued["id"])
        return current

    def wait_for_idle(self, job_id: str, timeout_seconds: float = 5.0) -> bool:
        """Wait until the job's local worker has finished its final cleanup."""
        with self._threads_guard:
            thread = self._threads.get(job_id)
        if thread is None:
            return True
        thread.join(max(0.0, timeout_seconds))
        return not thread.is_alive()

    def close(self, timeout_seconds: float = 5.0) -> None:
        """Wait for all local design workers before releasing their database."""
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while True:
            with self._threads_guard:
                threads = list(self._threads.values())
            if not threads:
                return
            for thread in threads:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                thread.join(remaining)

    def blocks(self, job_id: str) -> list[dict[str, Any]]:
        self._required_job(job_id)
        return [value.model_dump() for value in self.store.blocks(job_id)]

    def units(self, job_id: str) -> list[dict[str, Any]]:
        self._required_job(job_id)
        return [value.model_dump() for value in self.store.units(job_id)]

    def cases(self, job_id: str) -> list[dict[str, Any]]:
        job = self._required_job(job_id)
        knowledge = self._knowledge_for_job(job_id)
        values = self.store.cases(job_id)
        for value in values:
            case = GameTestCase.model_validate(value["case"])
            decision = self.router.route(case, knowledge).model_dump()
            if decision != value.get("automation_decision"):
                self.store.set_automation_decision(case.case_id, decision)
                value["automation_decision"] = decision
        candidate_count = sum(
            value.get("automation_decision", {}).get("decision") not in {"manual", "blocked", None}
            for value in values
        )
        result = dict(job.result)
        counts = dict(result.get("counts") or {})
        if counts.get("automation_candidates") != candidate_count:
            counts["automation_candidates"] = candidate_count
            result["counts"] = counts
            self._update_job(job_id, result=result)
        return values

    def coverage(self, job_id: str) -> dict[str, Any]:
        return dict(self._required_job(job_id).result.get("coverage") or {})

    def update_case(self, case_id: str, request: TestDesignCaseUpdate) -> dict[str, Any]:
        current = self.store.case(case_id)
        if current is None:
            raise KeyError(case_id)
        if request.case.case_id != case_id:
            raise ValueError("Path case_id 与 payload.case.case_id 必须一致。")
        if request.case.version != int(current["case"].get("version") or 1):
            raise ValueError("用例版本已变化，请重新读取后再修改。")
        unit = self._unit_for_case(current)
        blocks = self.store.blocks(self._job_id_for_case(case_id))
        knowledge = self._knowledge_for_job(self._job_id_for_case(case_id))
        report = validate_cases(
            [request.case], unit, blocks, {item.evidence_id for item in knowledge.evidence},
            game_domain=knowledge.game_domain,
        )
        if not report.valid:
            raise ValueError("用例校验失败：" + "；".join(report.errors))
        revised = request.case.model_copy(update={"review_status": "draft"})
        updated = self.store.update_case(case_id, revised, actor=request.actor, reason=request.reason,
            validation=report.model_dump(), automation_decision=self.router.route(revised, knowledge).model_dump())
        self._update_job(self._job_id_for_case(case_id), status="WAITING_CASE_REVIEW", summary="用例已修改，请重新评审当前版本后再生成自动化实现。")
        return updated

    def batch_review(self, case_ids: list[str], decision: str, comment: str = "") -> list[dict[str, Any]]:
        if decision == "approve":
            for case_id in case_ids:
                current = self.store.case(case_id)
                if current is None:
                    raise KeyError(case_id)
                if errors := observation_errors(GameTestCase.model_validate(current["case"])):
                    raise ValueError("观测契约无效，请先修复后再批准：" + "；".join(errors))
                job = self._required_job(self._job_id_for_case(case_id))
                issues = job.result.get("review", {}).get("issues", [])
                reviewed_version = (job.result.get("review_case_versions") or {}).get(case_id)
                current_version = int(current["case"].get("version") or 1)
                unresolved = [
                    item for item in issues
                    if blocks_implementation(item)
                    and item.get("case_id") in {"", case_id}
                    and (reviewed_version is None or reviewed_version == current_version)
                ]
                if unresolved and not comment.strip():
                    raise ValueError(f"{case_id} 有未解决的独立审查错误；请先修复或填写人工覆盖理由。")
        status = "human_approved" if decision == "approve" else "rejected"
        values = self.store.set_case_review_status(case_ids, status, comment=comment)
        touched_jobs = {self._job_id_for_case(case_id) for case_id in case_ids}
        for job_id in touched_jobs:
            all_cases = self.store.cases(job_id)
            if all(item["case"].get("review_status") in {"human_approved", "rejected"} for item in all_cases):
                approved = sum(item["case"].get("review_status") == "human_approved" for item in all_cases)
                job = self._required_job(job_id)
                result = dict(job.result)
                result["human_review"] = {"approved": approved, "total": len(all_cases), "comment": comment}
                self._update_job(
                    job_id,
                    status="PARTIAL_SUCCESS" if result.get("unit_failures") or result.get("review_error") else "CASE_DESIGN_COMPLETED",
                    summary=f"人工评审完成：批准 {approved}/{len(all_cases)} 条测试设计。",
                    result=result,
                )
        return values

    def route_case(self, case_id: str) -> dict[str, Any]:
        current = self.store.case(case_id)
        if current is None:
            raise KeyError(case_id)
        job_id = self._job_id_for_case(case_id)
        decision = self.router.route(
            GameTestCase.model_validate(current["case"]), self._knowledge_for_job(job_id)
        ).model_dump()
        self.store.set_automation_decision(case_id, decision)
        return decision

    def create_automation_task(self, case_id: str, request: AutomationTaskCreate) -> dict[str, Any]:
        with self._job_lock(self._job_id_for_case(case_id)):
            return self._create_automation_task_locked(case_id, request)

    def _create_automation_task_locked(self, case_id: str, request: AutomationTaskCreate) -> dict[str, Any]:
        if self.agent_orchestrator is None:
            raise RuntimeError("LyraTestAgent orchestrator 未配置。")
        current = self.store.case(case_id)
        if current is None:
            raise KeyError(case_id)
        case = GameTestCase.model_validate(current["case"])
        if case.review_status != "human_approved":
            raise ValueError("只有人工批准的当前版本用例才能创建或继续自动化任务。")
        profile = self._safe_llm_profile(request.llm)
        if current.get("automation_task_id"):
            existing = self.agent_orchestrator.get_task_response(current["automation_task_id"])
            if existing is not None:
                payload = self._dump(existing)
                spec = payload.get("task", {}).get("result", {}).get("testspec", {})
                existing_profile = payload.get("task", {}).get("result", {}).get("implementation_profile", {})
                if (
                    spec.get("source_case_id") == case_id
                    and spec.get("design_version") == case.version
                    and existing_profile == profile
                    and payload.get("task", {}).get("status") != "CANCELLED"
                ):
                    return payload
        decision = self.router.route(case, self._knowledge_for_job(self._job_id_for_case(case_id)))
        self.store.set_automation_decision(case_id, decision.model_dump())
        testspec = self.testspec_adapter.adapt(case, decision)
        agent_request = AgentTaskRequest(
            message=f"来自测试设计 {case.case_id}：{case.objective}",
            task_type="test_case_generation",
            target_platforms=case.target_platforms,
            context={
                "llm": request.llm,
                "test_design": {
                    "source_job_id": self._job_id_for_case(case_id),
                    "source_case_id": case.case_id,
                    "design_version": case.version,
                    "requirement_refs": [ref.model_dump() for ref in case.requirement_refs],
                    "implementation_profile": profile,
                },
                "generation_policy": self._required_job(self._job_id_for_case(case_id)).generation_policy.model_dump(),
            },
        )
        response = self.agent_orchestrator.import_testspec(agent_request, testspec)
        self.store.set_automation_task(case_id, response.task.id)
        return self._dump(response)

    def _run_initial(self, job_id: str) -> None:
        with self._job_lock(job_id):
            try:
                self._check_cancel(job_id)
                job = self._required_job(job_id)
                document = self.store.document(job_id)
                if document is None:
                    raise RuntimeError("需求文档不存在。")
                cached = job.result
                if cached.get("interpretation_mode") == MODEL_FIRST_MODE and all(cached.get(key) for key in ("requirement_review", "semantic_requirement", "test_knowledge")):
                    review = RequirementReview.model_validate(cached["requirement_review"])
                    semantic = SemanticRequirement()
                    knowledge = TestKnowledgeContext.model_validate(cached["test_knowledge"])
                    if not any(question.blocking for question in review.questions):
                        version = self.store.latest_requirement_version(job_id)
                        if version is None:
                            version = self.store.create_requirement_version(
                                version_id=f"REQ-V-{uuid.uuid4()}", document_id=str(document["id"]),
                                content=str(document["normalized_content"]), answers=[],
                            )
                            self.store.save_facts(str(document["id"]), str(version["id"]), review.facts)
                            self._checkpoint(job_id, "final_requirement", {
                                "version_id": version["id"], "digest": version["content_digest"],
                            })
                        if not version.get("confirmation_answers"):
                            self._run_design_pipeline(job_id, version, review, semantic, knowledge)
                            return
                self._transition(job_id, "REQUIREMENT_REVIEWING", "正在提取需求事实并识别阻塞歧义。", 1)
                content = str(document["normalized_content"])
                semantic = SemanticRequirement()
                knowledge = self.knowledge_service.retrieve(content)
                knowledge.game_domain = self.game_domain_service.retrieve(
                    content, GameScope.model_validate(job.result.get("game_scope") or {}),
                    [GameRuleDocument.model_validate(item) for item in job.result.get("game_rule_documents", [])],
                )
                review = self._retry_stage(
                    job_id, "requirement_reviewer", job.generation_policy.max_attempts_per_stage,
                    lambda errors: self.llm.review_requirement(
                        content=content,
                        document_id=str(document["id"]),
                        test_knowledge=knowledge,
                        config=self._llm_config(job_id),
                        validation_errors=errors,
                    ),
                    lambda raw: self._normalize_review(raw, str(document["id"]), content),
                    lambda value: validate_requirement_sources(value, content, knowledge.game_domain),
                )
                review = add_conflict_questions(review, knowledge.game_domain)
                review = self.question_policy.resolve(review, semantic, knowledge)
                result = dict(job.result)
                result["requirement_review"] = review.model_dump()
                result["semantic_requirement"] = semantic.model_dump()
                result["interpretation_mode"] = MODEL_FIRST_MODE
                result["test_knowledge"] = knowledge.model_dump()
                result["llm_usage"] = self._usage_summary(job_id)
                self.store.save_facts(str(document["id"]), "", review.facts)
                self._checkpoint(
                    job_id,
                    "test_knowledge",
                    {
                        "semantic_requirement": semantic.model_dump(),
                        "evidence": [item.model_dump() for item in knowledge.evidence],
                        "warnings": knowledge.warnings,
                        "game_domain": knowledge.game_domain.model_dump(),
                    },
                )
                self._checkpoint(job_id, "requirement_review", review.model_dump())
                blocking = [question for question in review.questions if question.blocking]
                if blocking:
                    self._update_job(
                        job_id,
                        status="WAITING_REQUIREMENT_CONFIRMATION",
                        summary=f"发现 {len(blocking)} 个影响测试预期的歧义，需要人工确认。",
                        progress={"step": "requirement_confirmation", "completed": 2, "total": 9},
                        result=result,
                    )
                    return
                self._update_job(job_id, result=result)
                version = self.store.create_requirement_version(
                    version_id=f"REQ-V-{uuid.uuid4()}",
                    document_id=str(document["id"]),
                    content=str(document["normalized_content"]),
                    answers=[],
                )
                self.store.save_facts(str(document["id"]), str(version["id"]), review.facts)
                self._checkpoint(job_id, "final_requirement", {"version_id": version["id"], "digest": version["content_digest"]})
                self._run_design_pipeline(job_id, version, review, semantic, knowledge)
            except ExecutionCancelled:
                return
            except Exception as exc:
                self._fail(job_id, exc)

    def _run_after_confirmation(self, job_id: str, answers: list[ConfirmationAnswer]) -> None:
        with self._job_lock(job_id):
            try:
                self._check_cancel(job_id)
                job = self._required_job(job_id)
                document = self.store.document(job_id)
                if document is None:
                    raise RuntimeError("需求文档不存在。")
                base = str(document["normalized_content"])
                appendix = ["", "## 人工确认"]
                for answer in answers:
                    appendix.append(f"- {answer.question_id}: {answer.answer}")
                final_content = normalize_requirement(base + "\n" + "\n".join(appendix))
                version = self.store.create_requirement_version(
                    version_id=f"REQ-V-{uuid.uuid4()}",
                    document_id=str(document["id"]),
                    content=final_content,
                    answers=[answer.model_dump() for answer in answers],
                )
                review = RequirementReview.model_validate(job.result.get("requirement_review") or {})
                confirmed_facts = list(review.facts)
                for index, answer in enumerate(answers, start=1):
                    confirmed_facts.append(
                        RequirementFact(
                            fact_id=f"HCF-{index:03d}",
                            text=answer.answer,
                            source_document_id=str(document["id"]),
                            source_type="human_confirmation",
                            status="confirmed",
                            tags=[answer.question_id],
                        )
                    )
                review = review.model_copy(update={"facts": confirmed_facts, "questions": []})
                self.store.save_facts(str(document["id"]), str(version["id"]), confirmed_facts)
                self._checkpoint(job_id, "final_requirement", {"version_id": version["id"], "digest": version["content_digest"]})
                semantic = SemanticRequirement()
                # Keep the exact approved rule snapshot reviewed before confirmation.
                knowledge = self._knowledge_for_job(job_id)
                result = dict(self._required_job(job_id).result)
                result["semantic_requirement"] = semantic.model_dump()
                result["interpretation_mode"] = MODEL_FIRST_MODE
                result["test_knowledge"] = knowledge.model_dump()
                result["llm_usage"] = self._usage_summary(job_id)
                self._update_job(job_id, result=result)
                self._run_design_pipeline(job_id, version, review, semantic, knowledge)
            except ExecutionCancelled:
                return
            except Exception as exc:
                self._fail(job_id, exc)

    def _run_design_pipeline(
        self,
        job_id: str,
        version: dict[str, Any],
        review: RequirementReview,
        semantic: SemanticRequirement,
        knowledge: TestKnowledgeContext,
    ) -> None:
        job = self._required_job(job_id)
        config = self._llm_config(job_id)
        content = str(version["content"])
        policy = job.generation_policy
        self._check_cancel(job_id)

        self._transition(job_id, "BUILDING_BLOCKS", "正在规划连续 BLOCK。", 3)
        stored_blocks = self.store.blocks(job_id)
        current_block_plan = any(
            item["step_name"] == "blocks" and item.get("payload", {}).get("interpretation_mode") == MODEL_FIRST_MODE
            for item in self.store.checkpoints(job_id)
        )
        can_reuse_blocks = current_block_plan and bool(stored_blocks) and all(
            block.document_version_id == str(version["id"]) for block in stored_blocks
        ) and validate_blocks_against_content(stored_blocks, content).valid
        if can_reuse_blocks:
            blocks = stored_blocks
        else:
            block_plan = self._retry_stage(
                job_id,
                "block_builder",
                policy.max_attempts_per_stage,
                lambda errors: self.llm.build_blocks(
                    content=content,
                    facts=[fact.model_dump() for fact in review.facts],
                    config=config,
                    validation_errors=errors,
                ),
                BlockPlan.model_validate,
                lambda plan: validate_block_ranges(plan.blocks, len(content.splitlines())),
            )
            blocks = materialize_blocks(
                document_version_id=str(version["id"]), content=content, ranges=block_plan.blocks
            )
        block_report = validate_blocks_against_content(blocks, content)
        if not block_report.valid:
            raise ValueError("BLOCK 实体校验失败：" + "；".join(block_report.errors))
        if not can_reuse_blocks:
            self.store.replace_blocks(job_id, blocks)
        self._checkpoint(job_id, "blocks", {
            "blocks": [value.model_dump() for value in blocks], "validation": block_report.model_dump(),
            "planning_mode": "reused" if can_reuse_blocks else "model",
            "interpretation_mode": MODEL_FIRST_MODE,
        })

        self._transition(job_id, "BUILDING_UNITS", "正在构建 LU 和 ILU。", 4)
        unit_plan = self._retry_stage(
            job_id,
            "unit_architect",
            policy.max_attempts_per_stage,
            lambda errors: self.llm.build_units(
                blocks=blocks, config=config, validation_errors=errors, test_knowledge=knowledge,
            ),
            UnitPlan.model_validate,
            lambda plan: validate_unit_plan(plan, blocks),
        )
        unit_plan = self._normalize_unit_plan(unit_plan)
        unit_report = validate_unit_plan(unit_plan, blocks)
        if not unit_report.valid:
            raise ValueError("LU/ILU 归一化校验失败：" + "；".join(unit_report.errors))
        units: list[LogicalUnit | IntegrationLogicalUnit] = [*unit_plan.lus, *unit_plan.ilus]
        self.store.replace_units(job_id, units, unit_report.model_dump())
        self._checkpoint(job_id, "units", {
            "plan": unit_plan.model_dump(), "validation": unit_report.model_dump(),
            "planning_mode": "model", "interpretation_mode": MODEL_FIRST_MODE,
        })

        self._transition(
            job_id,
            "GENERATING_CASES",
            f"正在以 {policy.strategy} 策略按 {len(units)} 个 Unit 生成用例。",
            5,
        )
        generated, _, failures = self._generate_all_cases(
            job_id, units, blocks, job, config, semantic, knowledge
        )
        cases = generated
        coverage = build_coverage(cases, blocks, unit_plan)
        self._checkpoint(job_id, "cases", {"case_count": len(cases), "coverage": coverage})

        review_result = ReviewResult()
        review_error = ""
        repair_log: list[dict[str, Any]] = []
        if policy.enable_independent_review and cases:
            self._transition(job_id, "REVIEWING_CASES", "正在执行独立用例审查。", 6)
            try:
                review_result, cases, repair_log = self._review_and_repair(
                    job_id, cases, blocks, coverage, knowledge, config,
                )
                self._checkpoint(job_id, "case_review", review_result.model_dump())
            except Exception as exc:
                review_error = str(exc)
                self._checkpoint(job_id, "case_review_failed", {"error": review_error})

        self._check_cancel(job_id)
        issue_ids = {issue.case_id for issue in review_result.issues if blocks_implementation(issue)}
        global_issue = "" in issue_ids
        for index, case in enumerate(cases):
            status = "needs_revision" if global_issue or case.case_id in issue_ids else "ai_reviewed" if policy.enable_independent_review and not review_error else "draft"
            if case.review_status != status:
                updated = case.model_copy(update={"review_status": status})
                self.store.set_generated_review_status(case.case_id, status, queue_lease=self._queue_lease(job_id))
                cases[index] = updated

        self._transition(job_id, "ROUTING_AUTOMATION", "正在根据能力证据选择 Runner。", 7)
        decisions = {case.case_id: self.router.route(case, knowledge).model_dump() for case in cases}
        for case_id, decision in decisions.items():
            self.store.set_automation_decision(case_id, decision, queue_lease=self._queue_lease(job_id))
        result = dict(self._required_job(job_id).result)
        result.update(
            {
                "requirement_version_id": version["id"],
                "requirement_digest": content_digest(content),
                "block_validation": block_report.model_dump(),
                "unit_validation": unit_report.model_dump(),
                "coverage": coverage,
                "review": review_result.model_dump(),
                "review_error": review_error,
                "review_repairs": repair_log,
                "review_case_versions": {case.case_id: case.version for case in cases},
                "unit_failures": failures,
                "llm_usage": self._usage_summary(job_id),
                "counts": {
                    "blocks": len(blocks),
                    "lus": len(unit_plan.lus),
                    "ilus": len(unit_plan.ilus),
                    "cases": len(cases),
                    "automation_candidates": sum(value["decision"] not in {"manual", "blocked"} for value in decisions.values()),
                },
            }
        )
        self._update_job(
            job_id,
            status="PARTIAL_SUCCESS" if failures or review_error or not coverage["valid"] else "WAITING_CASE_REVIEW",
            summary=f"已保存 {len(cases)} 条测试设计；失败 Unit {len(failures)} 个。" if failures else f"已生成 {len(cases)} 条可追溯测试设计，等待人工评审。",
            progress={"step": "case_review", "completed": 8, "total": 9},
            result=result,
        )
        self._checkpoint(job_id, "routing", {"decisions": decisions})

    def _generate_all_cases(
        self,
        job_id: str,
        units: list[LogicalUnit | IntegrationLogicalUnit],
        blocks: list[Any],
        job: TestDesignJob,
        config: dict[str, Any],
        semantic: SemanticRequirement,
        knowledge: TestKnowledgeContext,
        allow_empty: bool = False,
    ) -> tuple[list[GameTestCase], dict[str, dict[str, Any]], dict[str, str]]:
        outputs: dict[str, list[GameTestCase]] = {}
        reports: dict[str, dict[str, Any]] = {}
        failures: dict[str, str] = {}
        implementation_ids = {item.evidence_id for item in knowledge.evidence}

        def generate(unit: LogicalUnit | IntegrationLogicalUnit) -> tuple[str, list[GameTestCase], dict[str, Any]]:
            self._check_cancel(job_id)
            unit_blocks = self._blocks_for_unit(unit, blocks)
            merged: list[GameTestCase] = []
            specialists = self._specialists(unit, unit_blocks, job.generation_policy)
            for specialist in specialists:
                batch = self._retry_stage(
                    job_id,
                    f"case_writer:{unit.unit_id}:{specialist}",
                    job.generation_policy.max_attempts_per_stage,
                    lambda errors, specialist=specialist: self.llm.generate_cases(
                        unit=unit,
                        blocks=unit_blocks,
                        target_platforms=job.target_platforms,
                        strategy=job.generation_policy.strategy,
                        specialist=specialist,
                        config=config,
                        test_knowledge=knowledge,
                        validation_errors=errors,
                    ),
                    lambda raw: CaseBatch(cases=[
                        bind_domain_evidence(case, knowledge.game_domain)
                        for case in CaseBatch.model_validate(raw).cases
                    ]),
                    lambda value: validate_cases(
                        value.cases, unit, unit_blocks, implementation_ids,
                        game_domain=knowledge.game_domain,
                    ),
                )
                merged.extend(batch.cases)
            merged = self._deduplicate_cases(merged)
            merged = [
                case.model_copy(update={"case_id": f"{unit.unit_id}-CASE-{index:03d}"})
                for index, case in enumerate(merged, start=1)
            ]
            report = validate_cases(
                merged, unit, unit_blocks, implementation_ids,
                game_domain=knowledge.game_domain,
            )
            if not report.valid:
                raise ValueError(f"{unit.unit_id} 合并后校验失败：" + "；".join(report.errors))
            prefix = job_id.replace("-", "")[:8]
            merged = [
                case.model_copy(update={
                    "case_id": f"GTC-{prefix}-{unit.unit_id}-{index:03d}",
                    "review_status": "draft", "version": 1,
                    "target_platforms": job.target_platforms,
                })
                for index, case in enumerate(merged, start=1)
            ]
            decisions = {case.case_id: self.router.route(case, knowledge).model_dump() for case in merged}
            self._check_cancel(job_id)
            context = self._queue_contexts.get(job_id)
            lease = (context.job_id, context.worker_id, context.fencing_token) if context is not None else None
            if not self.store.replace_unit_cases(
                job_id, unit.unit_id, merged, report.model_dump(), decisions, queue_lease=lease,
            ):
                raise CancelledError(job_id)
            self._checkpoint(job_id, f"unit_cases:{unit.unit_id}", {"cases": [case.model_dump() for case in merged], "validation": report.model_dump()})
            return unit.unit_id, merged, report.model_dump()

        if job.generation_policy.strategy == "multi_agent":
            with ThreadPoolExecutor(max_workers=min(job.generation_policy.max_concurrency, len(units))) as executor:
                futures = {executor.submit(generate, unit): unit.unit_id for unit in units}
                for future in as_completed(futures):
                    try:
                        unit_id, cases, report = future.result()
                        outputs[unit_id] = cases
                        reports[unit_id] = report
                    except ExecutionCancelled:
                        raise
                    except Exception as exc:
                        failures[futures[future]] = str(exc)
                        if job.generation_policy.fail_fast:
                            raise
        else:
            for unit in units:
                try:
                    unit_id, cases, report = generate(unit)
                    outputs[unit_id] = cases
                    reports[unit_id] = report
                except ExecutionCancelled:
                    raise
                except Exception as exc:
                    failures[unit.unit_id] = str(exc)
                    if job.generation_policy.fail_fast:
                        raise
        ordered = [case for unit in units for case in outputs.get(unit.unit_id, [])]
        if not ordered and not allow_empty:
            raise ValueError("所有 Unit 生成失败：" + "；".join(f"{key}: {value}" for key, value in failures.items()))
        return ordered, reports, failures

    def _retry_stage(
        self,
        job_id: str,
        name: str,
        max_attempts: int,
        invoke: Callable[[list[str]], dict[str, Any]],
        parse: Callable[[dict[str, Any]], T],
        validate: Callable[[T], Any],
    ) -> T:
        errors: list[str] = []
        rejected_candidate: dict[str, Any] | None = None
        job = self._required_job(job_id)
        current_version = self.store.latest_requirement_version(job_id) or {}
        version_id = str(job.result.get("requirement_version_id") or current_version.get("id") or "pending")
        policy_digest = content_digest(job.generation_policy.model_dump_json())
        previous_attempts = sum(item["step_name"] == name for item in self.store.checkpoints(job_id))
        for attempt in range(1, max_attempts + 1):
            self._check_cancel(job_id)
            attempt_number = previous_attempts + attempt
            key = f"{name}:{version_id}:{policy_digest}:schema2:{attempt_number}"
            try:
                feedback = list(errors)
                if rejected_candidate is not None:
                    feedback.append("上一版被拒绝的 JSON（请逐项修复错误，保留有效设计和事实，不要重新发明）："
                                    + json.dumps(rejected_candidate, ensure_ascii=False))
                raw = invoke(feedback)
                rejected_candidate = raw
                self._check_cancel(job_id)
                value = parse(raw)
                report = validate(value)
                self._checkpoint(
                    job_id,
                    name,
                    {"attempt": attempt_number, "validation": report.model_dump()},
                    idempotency_key=key,
                    status="validated" if report.valid else "rejected",
                )
                if report.valid:
                    return value
                errors = report.errors
            except (ValidationError, ValueError) as exc:
                errors = [str(exc)]
                self._checkpoint(
                    job_id,
                    name,
                    {"attempt": attempt_number, "validation": {"valid": False, "errors": errors}},
                    idempotency_key=key,
                    status="rejected",
                )
            except LlmConfigurationError:
                raise
            except LlmHttpError as exc:
                if not exc.retryable or attempt == max_attempts:
                    raise
                errors = [f"HTTP {exc.status} 暂时失败"]
                self._checkpoint(
                    job_id, name,
                    {"attempt": attempt_number, "http_status": exc.status, "retry_after": exc.retry_after},
                    idempotency_key=key, status="failed_retryable",
                )
                self._sleep_retry(job_id, exc.retry_after if exc.retry_after is not None else min(2 ** (attempt - 1), 4))
            except LlmClientError as exc:
                if attempt == max_attempts or not isinstance(exc.__cause__, OSError):
                    raise
                errors = [str(exc)]
                self._checkpoint(job_id, name, {"attempt": attempt_number, "transient_error": str(exc)}, idempotency_key=key, status="failed_retryable")
                self._sleep_retry(job_id, min(2 ** (attempt - 1), 4))
        raise ValueError(f"{name} 在 {max_attempts} 次尝试后仍未通过：" + "；".join(errors))

    def _transition(self, job_id: str, status: str, summary: str, completed: int) -> None:
        self._check_cancel(job_id)
        self._update_job(
            job_id,
            status=status,
            summary=summary,
            error="",
            progress={"step": status.lower(), "completed": completed, "total": 9},
        )

    def _checkpoint(
        self,
        job_id: str,
        step_name: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        status: str = "completed",
    ) -> None:
        self.store.append_checkpoint(
            job_id,
            step_name=step_name,
            status=status,
            idempotency_key=idempotency_key or f"{step_name}:{content_digest(str(payload))}",
            payload=payload,
            queue_lease=self._queue_lease(job_id),
        )

    def _fail(self, job_id: str, exc: Exception) -> None:
        saved_cases = self.store.cases(job_id)
        partial = bool(saved_cases)
        job = self._required_job(job_id)
        result = dict(job.result)
        if partial:
            result["pipeline_error"] = str(exc)
        result["llm_usage"] = self._usage_summary(job_id)
        self._update_job(
            job_id,
            status="PARTIAL_SUCCESS" if partial else "FAILED",
            summary=f"流水线中断，已保留 {len(saved_cases)} 条草稿。" if partial else "测试设计流水线失败，未绕过质量门禁。",
            error=str(exc),
            result=result,
        )
        try:
            self._checkpoint(job_id, "failed", {"error": str(exc)})
        except Exception:
            pass

    def _check_cancel(self, job_id: str) -> None:
        context = self._queue_contexts.get(job_id)
        if context is not None:
            try:
                context.raise_if_cancelled()
            except Exception as exc:
                raise CancelledError(job_id) from exc
        if self.store.cancel_requested(job_id):
            raise CancelledError(job_id)
        if time.monotonic() >= self._deadlines.get(job_id, float("inf")):
            raise DeadlineExceededError("测试设计任务已达到最大运行时长。")

    def _sleep_retry(self, job_id: str, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            self._check_cancel(job_id)
            time.sleep(max(0.0, min(0.25, end - time.monotonic())))
        self._check_cancel(job_id)

    def _dispatch(self, job_id: str, action: str, *, answers: list[dict[str, Any]] | None = None) -> None:
        if self.job_queue is None:
            if action == "initial":
                self._start_thread(job_id, self._run_initial)
            elif action == "after_confirmation":
                self._start_thread(
                    job_id, self._run_after_confirmation,
                    [ConfirmationAnswer.model_validate(item) for item in answers or []],
                )
            else:
                self._start_thread(job_id, self._run_retry_partial)
            return
        job_key = f"test-design:{job_id}:{action}:{uuid.uuid4().hex}"
        result = dict(self._required_job(job_id).result)
        result["queue_job_key"] = job_key
        self._update_job(job_id, result=result)
        try:
            self.job_queue.enqueue(
                "test_design_generation",
                {"design_job_id": job_id, "action": action, "answers": answers or []},
                job_key=job_key,
                target_platform="logical", target_id=job_id,
                max_attempts=3,
            )
        except Exception as exc:
            self._fail(job_id, exc)
            raise

    def execute_queue_job(self, payload: dict[str, Any], context: Any) -> dict[str, Any]:
        job_id = str(payload.get("design_job_id") or "")
        action = str(payload.get("action") or "")
        if not job_id or action not in {"initial", "after_confirmation", "retry_partial"}:
            raise ValueError("无效的测试设计队列任务。")
        with self._job_lock(job_id):
            return self._execute_queue_job_locked(job_id, action, payload, context)

    def _execute_queue_job_locked(
        self, job_id: str, action: str, payload: dict[str, Any], context: Any,
    ) -> dict[str, Any]:
        self._queue_contexts[job_id] = context
        self._deadlines[job_id] = time.monotonic() + self._required_job(job_id).generation_policy.max_duration_seconds
        try:
            job = self._required_job(job_id)
            if job.status in {"CANCELLED", "WAITING_REQUIREMENT_CONFIRMATION", "WAITING_CASE_REVIEW", "CASE_DESIGN_COMPLETED"}:
                return {"design_status": job.status, "reused": True}
            units = self.store.units(job_id)
            if units and job.status in ACTIVE_STATES | {"PARTIAL_SUCCESS"}:
                saved = self.store.cases(job_id)
                completed = {item["case"].get("source_unit_id") for item in saved}
                result = dict(job.result)
                result["unit_failures"] = {
                    unit.unit_id: "Worker 中断此 Unit；正在从已保存的 Unit 继续。"
                    for unit in units if unit.unit_id not in completed
                }
                result["review_error"] = "Worker 中断后需要重新审查已保存草稿。"
                self._update_job(job_id, status="PARTIAL_SUCCESS", result=result)
                self._run_retry_partial(job_id)
            elif action == "initial":
                self._run_initial(job_id)
            elif action == "after_confirmation":
                answers = [ConfirmationAnswer.model_validate(item) for item in payload.get("answers") or []]
                self._run_after_confirmation(job_id, answers)
            else:
                raise ValueError("缺少持久化 Unit 计划，无法局部重试。")
            final = self._required_job(job_id)
            if final.status == "FAILED":
                raise RuntimeError(final.error or "测试设计任务失败。")
            self._check_cancel(job_id)
            return {"design_status": final.status}
        finally:
            self._queue_contexts.pop(job_id, None)
            self._deadlines.pop(job_id, None)
            self._llm_configs.pop(job_id, None)
            self._token_budgets.pop(job_id, None)

    @staticmethod
    def _safe_llm_profile(config: dict[str, Any]) -> dict[str, Any]:
        allowed = {"provider", "base_url", "model", "enable_thinking", "max_tokens", "timeout_seconds"}
        profile = {key: value for key, value in config.items() if key in allowed}
        stages = config.get("stages")
        if isinstance(stages, dict):
            profile["stages"] = {
                str(role): {key: value for key, value in stage.items() if key in allowed}
                for role, stage in stages.items() if isinstance(stage, dict)
            }
        return profile

    def _start_thread(self, job_id: str, target: Callable[..., None], *args: Any) -> None:
        with self._threads_guard:
            active = self._threads.get(job_id)
            if active and active.is_alive():
                raise RuntimeError("该任务已有生成线程在运行。")
            thread = threading.Thread(
                target=self._thread_target,
                args=(job_id, target, args),
                name=f"test-design-{job_id[:8]}",
                daemon=True,
            )
            self._threads[job_id] = thread
        thread.start()

    def _thread_target(self, job_id: str, target: Callable[..., None], args: tuple[Any, ...]) -> None:
        try:
            self._deadlines[job_id] = time.monotonic() + self._required_job(job_id).generation_policy.max_duration_seconds
            target(job_id, *args)
        finally:
            with self._threads_guard:
                self._threads.pop(job_id, None)
            # The worker has exited, so its in-memory secret is no longer usable.
            # Avoid a final database read after publishing a terminal status: on
            # Windows + SQLite WAL that read can keep the database file open after
            # callers have already observed completion and begun teardown.
            self._llm_configs.pop(job_id, None)
            self._token_budgets.pop(job_id, None)
            self._deadlines.pop(job_id, None)

    def _recover_interrupted_jobs(self) -> None:
        for job in self.store.jobs_in_states(ACTIVE_STATES):
            if job.status in ACTIVE_STATES:
                cases = self.store.cases(job.id)
                units = self.store.units(job.id)
                if units:
                    completed = {item["case"].get("source_unit_id") for item in cases}
                    failures = {
                        unit.unit_id: "后端重启中断此 Unit；请提交 LLM 配置重试。"
                        for unit in units if unit.unit_id not in completed
                    }
                    result = dict(job.result)
                    result["unit_failures"] = failures
                    result["review_error"] = "后端重启后需要重新审查已保存草稿。"
                    for item in cases:
                        if item["case"].get("review_status") != "human_approved":
                            self.store.set_generated_review_status(item["case"]["case_id"], "draft")
                    self._update_job(
                        job.id, status="PARTIAL_SUCCESS",
                        summary=f"后端重启后恢复 {len(cases)} 条已保存草稿和 {len(units)} 个 Unit，可局部重试。",
                        result=result,
                    )
                    continue
                self._update_job(
                    job.id,
                    status="FAILED",
                    summary="后端重启中断了模型调用；已保留完成的 checkpoint。",
                    error="runtime LLM secret is intentionally not persisted",
                )

    def _required_job(self, job_id: str) -> TestDesignJob:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _llm_config(self, job_id: str) -> dict[str, Any]:
        job = self._required_job(job_id)
        config = self._llm_configs.get(job_id)
        if config is None:
            config = self.credential_store.restore(f"test-design:{job_id}", job.result.get("llm_profile") or {})
        if not config:
            raise ValueError("没有可用的 LLM 配置；请在重试时提供配置或设置 Worker 环境变量。")
        result = dict(config)
        if job_id not in self._llm_configs and type(self.llm) is TestDesignLlmGateway:
            validate_llm_config(result)
        if job_id not in self._token_budgets:
            charged = sum(
                max(0, int(item["payload"].get("charged_tokens") or 0))
                for item in self.store.checkpoints(job_id)
                if item["step_name"].startswith("llm_call:")
            )
            self._token_budgets[job_id] = TokenBudget(job.generation_policy.token_budget, charged)
        result["_token_budget"] = self._token_budgets[job_id]
        if job_id in self._deadlines:
            result["_deadline_monotonic"] = self._deadlines[job_id]
        result["_record_llm_call"] = lambda event: self.store.append_checkpoint(
            job_id, step_name=f"llm_call:{event['role']}", status=event["status"],
            idempotency_key=f"llm_call:{uuid.uuid4()}", payload=event,
            queue_lease=self._queue_lease(job_id),
        )
        stage_models = job.generation_policy.stage_models
        if stage_models:
            stages = {key: dict(value) for key, value in (result.get("stages") or {}).items() if isinstance(value, dict)}
            for role, model in stage_models.items():
                if model.strip():
                    stages.setdefault(role, {})["model"] = model.strip()
            result["stages"] = stages
        return result

    def _remember_llm_config(self, job_id: str, config: dict[str, Any]) -> None:
        external = os.getenv("LYRA_WORKER_MODE", "").strip().lower() == "external"
        persisted = False
        if self.job_queue is not None:
            persisted = self.credential_store.save(f"test-design:{job_id}", config, required=external)
        if persisted and external:
            self._llm_configs.pop(job_id, None)
        else:
            self._llm_configs[job_id] = dict(config)

    def _update_job(self, job_id: str, **values: Any) -> TestDesignJob | None:
        return self.store.update_job(job_id, queue_lease=self._queue_lease(job_id), **values)

    def _queue_lease(self, job_id: str) -> tuple[str, str, int] | None:
        context = self._queue_contexts.get(job_id)
        return (context.job_id, context.worker_id, context.fencing_token) if context is not None else None

    def _usage_summary(self, job_id: str) -> dict[str, int]:
        budget = self._token_budgets.get(job_id)
        if budget is not None:
            return budget.snapshot()
        job = self.store.get_job(job_id)
        return dict(job.result.get("llm_usage") or {}) if job else {}

    def _knowledge_for_job(self, job_id: str) -> TestKnowledgeContext:
        payload = self._required_job(job_id).result.get("test_knowledge") or {}
        if not isinstance(payload, dict) or not payload.get("query"):
            return TestKnowledgeContext(query="")
        return TestKnowledgeContext.model_validate(payload)

    def _job_lock(self, job_id: str) -> threading.RLock:
        return self._locks.setdefault(job_id, threading.RLock())

    def _job_id_for_case(self, case_id: str) -> str:
        current = self.store.case(case_id)
        if current is None:
            raise KeyError(case_id)
        with self.store.database.connect() as connection:
            row = connection.execute("SELECT job_id FROM test_design_cases WHERE id = ?", (case_id,)).fetchone()
        if row is None:
            raise KeyError(case_id)
        return str(row[0])

    def _unit_for_case(self, current: dict[str, Any]) -> LogicalUnit | IntegrationLogicalUnit:
        case = GameTestCase.model_validate(current["case"])
        job_id = self._job_id_for_case(case.case_id)
        unit = next((value for value in self.store.units(job_id) if value.unit_id == case.source_unit_id), None)
        if unit is None:
            raise ValueError(f"找不到来源 Unit {case.source_unit_id}。")
        return unit

    def _review_and_repair(
        self,
        job_id: str,
        cases: list[GameTestCase],
        blocks: list[Any],
        coverage: dict[str, Any],
        knowledge: TestKnowledgeContext,
        config: dict[str, Any],
        _repair_round: int = 1,
        _previous_review: ReviewResult | None = None,
    ) -> tuple[ReviewResult, list[GameTestCase], list[dict[str, Any]]]:
        review = _previous_review or ReviewResult.model_validate(self.llm.review_cases(
            blocks=blocks, cases=cases, coverage=coverage, config=config, test_knowledge=knowledge,
        ))
        self._validate_review(review, cases, blocks, knowledge)
        repair = getattr(self.llm, "repair_case", None)
        if not callable(repair):
            return review, cases, []
        issue_groups: dict[str, list[Any]] = {}
        for issue in review.issues:
            if blocks_implementation(issue) and issue.case_id and issue.issue_type != "duplicate":
                issue_groups.setdefault(issue.case_id, []).append(issue)
        repair_log: list[dict[str, Any]] = []
        revised = list(cases)
        for index, case in enumerate(cases):
            issues = issue_groups.get(case.case_id)
            if not issues or case.review_status == "human_approved":
                continue
            unit = next((value for value in self.store.units(job_id) if value.unit_id == case.source_unit_id), None)
            if unit is None:
                continue
            unit_blocks = self._blocks_for_unit(unit, blocks)
            record: dict[str, Any] = {
                "case_id": case.case_id, "issue_ids": [item.issue_id for item in issues],
            }
            try:
                def parse_repair(raw: dict[str, Any]) -> GameTestCase:
                    candidate = bind_domain_evidence(GameTestCase.model_validate(raw["case"]), knowledge.game_domain)
                    return candidate.model_copy(update={
                        "case_id": case.case_id, "source_unit_id": case.source_unit_id,
                        "target_platforms": case.target_platforms, "version": case.version,
                        "review_status": "draft",
                    })

                candidate = self._retry_stage(
                    job_id, f"case_contract_repair:{case.case_id}:{_repair_round}",
                    self._required_job(job_id).generation_policy.max_attempts_per_stage,
                    lambda errors: repair(case=case, issues=issues, blocks=unit_blocks,
                                          test_knowledge=knowledge, config=config, validation_errors=errors),
                    parse_repair,
                    lambda value: validate_cases([value], unit, unit_blocks,
                        {item.evidence_id for item in knowledge.evidence}, game_domain=knowledge.game_domain),
                )
                report = validate_cases(
                    [candidate], unit, unit_blocks,
                    {item.evidence_id for item in knowledge.evidence},
                    game_domain=knowledge.game_domain,
                )
                if not report.valid:
                    raise ValueError("局部修复未通过校验：" + "；".join(report.errors))
                saved = self.store.update_case(
                    case.case_id, candidate, actor="ai_case_repair",
                    reason="Reviewer issues: " + ", ".join(record["issue_ids"]),
                    require_active_job=True,
                    queue_lease=(
                        self._queue_contexts[job_id].job_id,
                        self._queue_contexts[job_id].worker_id,
                        self._queue_contexts[job_id].fencing_token,
                    ) if job_id in self._queue_contexts else None,
                    validation=report.model_dump(),
                    automation_decision=self.router.route(candidate, knowledge).model_dump(),
                )
                revised[index] = GameTestCase.model_validate(saved["case"])
                record["status"] = "saved"
                record["version"] = revised[index].version
            except ExecutionCancelled:
                raise
            except Exception as exc:
                record["status"] = "rejected"
                record["error"] = str(exc)
            repair_log.append(record)
            self._checkpoint(job_id, f"case_repair:{case.case_id}", record)
        if any(item["status"] == "saved" for item in repair_log):
            self._check_cancel(job_id)
            try:
                rerun = ReviewResult.model_validate(self.llm.review_cases(
                    blocks=blocks, cases=revised, coverage=coverage, config=config, test_knowledge=knowledge,
                ))
                self._validate_review(rerun, revised, blocks, knowledge)
                review = rerun
            except Exception as exc:
                self._check_cancel(job_id)
                repair_log.append({"status": "rereview_failed", "error": str(exc)})
                self._checkpoint(job_id, "case_rereview_failed", {"error": str(exc)})
        max_rounds = min(3, self._required_job(job_id).generation_policy.max_attempts_per_stage)
        if (_repair_round < max_rounds and any(item.get("status") == "saved" for item in repair_log)
                and any(blocks_implementation(issue) and issue.case_id for issue in review.issues)):
            review, revised, following = self._review_and_repair(
                job_id, revised, blocks, coverage, knowledge, config,
                _repair_round=_repair_round + 1, _previous_review=review,
            )
            repair_log.extend(following)
        return review, revised, repair_log

    @staticmethod
    def _validate_review(
        review: ReviewResult, cases: list[GameTestCase], blocks: list[Any],
        knowledge: TestKnowledgeContext | None = None,
    ) -> None:
        case_ids = {case.case_id for case in cases}
        block_ids = {block.block_id for block in blocks}
        for issue in review.issues:
            if issue.case_id and issue.case_id not in case_ids:
                raise ValueError(f"Reviewer 问题引用了不存在的用例：{issue.case_id}")
            unknown = set(issue.evidence_refs) - block_ids
            if unknown:
                raise ValueError("Reviewer 问题引用了不存在的 BLOCK：" + "、".join(sorted(unknown)))
            allowed_rules = {item.evidence_id for item in knowledge.game_domain.rules} if knowledge else set()
            if set(issue.domain_rule_refs) - allowed_rules:
                raise ValueError("Reviewer 问题引用了不存在的领域规则。")

    @staticmethod
    def _normalize_review(raw: dict[str, Any], document_id: str, content: str) -> RequirementReview:
        value = dict(raw)
        facts = []
        line_count = len(content.splitlines())
        for index, item in enumerate(value.get("facts") or [], start=1):
            if not isinstance(item, dict):
                continue
            fact = dict(item)
            fact["fact_id"] = f"RF-{index:03d}"
            fact["source_document_id"] = document_id
            fact["source_type"] = "original"
            span = fact.get("source_span")
            if isinstance(span, dict) and (
                int(span.get("start_line") or 0) < 1 or int(span.get("end_line") or 0) > line_count
            ):
                fact["source_span"] = None
            facts.append(fact)
        questions = []
        for index, item in enumerate(value.get("questions") or [], start=1):
            if isinstance(item, dict):
                question = dict(item)
                question["question_id"] = f"Q-{index:03d}"
                question["related_lines"] = [
                    int(line) for line in question.get("related_lines") or [] if str(line).isdigit() and 1 <= int(line) <= line_count
                ]
                questions.append(question)
        return RequirementReview.model_validate(
            {"facts": facts, "questions": questions, "warnings": value.get("warnings") or []}
        )

    @staticmethod
    def _normalize_unit_plan(plan: UnitPlan) -> UnitPlan:
        lu_mapping = {unit.unit_id: f"LU-{index:03d}" for index, unit in enumerate(plan.lus, start=1)}
        lus = [unit.model_copy(update={"unit_id": lu_mapping[unit.unit_id]}) for unit in plan.lus]
        ilus = []
        for index, unit in enumerate(plan.ilus, start=1):
            handoffs = [
                handoff.model_copy(
                    update={
                        "from_lu_id": lu_mapping.get(handoff.from_lu_id, handoff.from_lu_id),
                        "to_lu_id": lu_mapping.get(handoff.to_lu_id, handoff.to_lu_id),
                    }
                )
                for handoff in unit.handoffs
            ]
            ilus.append(
                unit.model_copy(
                    update={
                        "unit_id": f"ILU-{index:03d}",
                        "covered_lu_ids": [lu_mapping.get(value, value) for value in unit.covered_lu_ids],
                        "handoffs": handoffs,
                    }
                )
            )
        return UnitPlan(block_roles=plan.block_roles, lus=lus, ilus=ilus, warnings=plan.warnings)

    @staticmethod
    def _blocks_for_unit(
        unit: LogicalUnit | IntegrationLogicalUnit, blocks: list[Any]
    ) -> list[Any]:
        ids = (
            set(unit.primary_block_ids) | set(unit.support_block_ids)
            if isinstance(unit, LogicalUnit)
            else set(unit.evidence_block_ids) | set(unit.support_block_ids)
        )
        return [block for block in blocks if block.block_id in ids]

    @staticmethod
    def _specialists(
        unit: LogicalUnit | IntegrationLogicalUnit,
        blocks: list[Any],
        policy: Any,
    ) -> list[str]:
        base = "integration" if isinstance(unit, IntegrationLogicalUnit) else "functional"
        if policy.strategy != "multi_agent" or not policy.enable_specialist_generators:
            return [base]
        text = " ".join([unit.title, *(block.text for block in blocks)]).lower()
        values = [base]
        if any(token in text for token in ("replication", "authority", "client", "server", "多人", "客户端", "服务端", "同步")):
            values.append("network")
        if any(token in text for token in ("fps", "frame", "latency", "memory", "性能", "帧率", "时延", "内存", "长稳")):
            values.append("performance")
        return list(dict.fromkeys(values))

    @staticmethod
    def _deduplicate_cases(cases: list[GameTestCase]) -> list[GameTestCase]:
        seen: set[tuple[Any, ...]] = set()
        values: list[GameTestCase] = []
        for case in cases:
            fingerprint = (
                case.source_unit_id,
                case.case_type,
                tuple(sorted(case.domain_rule_refs)),
                tuple(item.text.strip().lower() for item in case.preconditions),
                json.dumps(case.environment.model_dump(), sort_keys=True, ensure_ascii=False),
                tuple((step.action.strip().lower(), step.repeat, tuple(step.expected)) for step in case.steps),
                tuple((oracle.subject, oracle.operator, json.dumps(oracle.expected, sort_keys=True, ensure_ascii=False),
                       oracle.checkpoint_after) for oracle in case.oracles),
                tuple(sorted(case.forbidden_behaviors)),
                tuple(sorted(ref.block_id for ref in case.requirement_refs)),
            )
            if fingerprint not in seen:
                seen.add(fingerprint)
                values.append(case)
        return values

    @staticmethod
    def _normalize_platforms(values: list[str]) -> list[str]:
        aliases = {"windows_client": "windows", "win": "windows", "android_client": "android"}
        normalized = [aliases.get(str(value).strip().lower(), str(value).strip().lower()) for value in values]
        return list(dict.fromkeys(value for value in normalized if value)) or ["windows"]

    @staticmethod
    def _dump(value: Any) -> dict[str, Any]:
        if hasattr(value, "model_dump"):
            return value.model_dump()
        if hasattr(value, "dict"):
            return value.dict()
        return dict(value)


class CancelledError(ExecutionCancelled):
    pass


class DeadlineExceededError(RuntimeError):
    pass
