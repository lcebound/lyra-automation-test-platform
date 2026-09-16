from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, TypeVar

from pydantic import ValidationError

from app.database import Database
from app.services.agent.schemas import AgentTaskRequest
from app.services.test_design.automation_router import AutomationRouter
from app.services.test_design.block_service import content_digest, materialize_blocks, normalize_requirement
from app.services.test_design.llm_gateway import TestDesignLlmGateway
from app.services.test_design.question_policy import RequirementQuestionPolicy
from app.services.test_design.schemas import (
    AutomationTaskCreate,
    BlockPlan,
    CaseBatch,
    ConfirmationAnswer,
    ConfirmationSubmit,
    GameTestCase,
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
)
from app.services.test_design.semantic_compiler import RequirementSemanticCompiler
from app.services.test_design.store import TestDesignStore
from app.services.test_design.test_knowledge_service import TestKnowledgeService
from app.services.test_design.testspec_adapter import TestSpecAdapter
from app.services.test_design.validators import (
    build_coverage,
    validate_block_ranges,
    validate_blocks_against_content,
    validate_cases,
    validate_unit_plan,
)


T = TypeVar("T")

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
        question_policy: RequirementQuestionPolicy | None = None,
    ) -> None:
        self.store = TestDesignStore(database)
        self.agent_orchestrator = agent_orchestrator
        self.llm = llm_gateway or TestDesignLlmGateway()
        self.router = automation_router or AutomationRouter()
        self.semantic_compiler = semantic_compiler or RequirementSemanticCompiler()
        self.knowledge_service = knowledge_service or TestKnowledgeService()
        self.question_policy = question_policy or RequirementQuestionPolicy()
        self.testspec_adapter = TestSpecAdapter()
        self._llm_configs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._threads_guard = threading.RLock()
        self._locks: dict[str, threading.RLock] = {}
        self._recover_interrupted_jobs()

    def create_job(self, request: TestDesignJobCreate) -> TestDesignJob:
        normalized = normalize_requirement(request.content)
        job_id = str(uuid.uuid4())
        document_id = f"REQ-{uuid.uuid4()}"
        self._llm_configs[job_id] = dict(request.llm)
        job = self.store.create_job(
            job_id=job_id,
            document_id=document_id,
            title=request.title,
            source_type=request.source_type,
            original_content=request.content,
            normalized_content=normalized,
            target_platforms=self._normalize_platforms(request.target_platforms),
            policy=request.generation_policy,
        )
        self._start_thread(job_id, self._run_initial)
        return job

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
            self._llm_configs[job_id] = dict(request.llm)
        answers = [answer.model_dump() for answer in request.answers]
        result = dict(job.result)
        result["confirmation_answers"] = answers
        self.store.update_job(
            job_id,
            status="FINALIZING_REQUIREMENT",
            summary="需求确认已提交，正在构建最终需求版本。",
            result=result,
        )
        self._start_thread(job_id, self._run_after_confirmation, request.answers)
        return self._required_job(job_id)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.store.get_job(job_id)
        if job is None:
            return None
        return {**job.model_dump(), "checkpoints": self.store.checkpoints(job_id)}

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        return [job.model_dump() for job in self.store.list_jobs(limit)]

    def cancel(self, job_id: str) -> TestDesignJob | None:
        return self.store.request_cancel(job_id)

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
            self.store.update_job(job_id, result=result)
        return values

    def coverage(self, job_id: str) -> dict[str, Any]:
        return dict(self._required_job(job_id).result.get("coverage") or {})

    def update_case(self, case_id: str, request: TestDesignCaseUpdate) -> dict[str, Any]:
        current = self.store.case(case_id)
        if current is None:
            raise KeyError(case_id)
        if request.case.case_id != case_id:
            raise ValueError("Path case_id 与 payload.case.case_id 必须一致。")
        unit = self._unit_for_case(current)
        blocks = self.store.blocks(self._job_id_for_case(case_id))
        report = validate_cases([request.case], unit, blocks)
        if not report.valid:
            raise ValueError("用例校验失败：" + "；".join(report.errors))
        return self.store.update_case(case_id, request.case, actor=request.actor, reason=request.reason)

    def batch_review(self, case_ids: list[str], decision: str, comment: str = "") -> list[dict[str, Any]]:
        status = "human_approved" if decision == "approve" else "rejected"
        values = self.store.set_case_review_status(case_ids, status)
        touched_jobs = {self._job_id_for_case(case_id) for case_id in case_ids}
        for job_id in touched_jobs:
            all_cases = self.store.cases(job_id)
            if all(item["case"].get("review_status") in {"human_approved", "rejected"} for item in all_cases):
                approved = sum(item["case"].get("review_status") == "human_approved" for item in all_cases)
                job = self._required_job(job_id)
                result = dict(job.result)
                result["human_review"] = {"approved": approved, "total": len(all_cases), "comment": comment}
                self.store.update_job(
                    job_id,
                    status="CASE_DESIGN_COMPLETED",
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
        if self.agent_orchestrator is None:
            raise RuntimeError("LyraTestAgent orchestrator 未配置。")
        current = self.store.case(case_id)
        if current is None:
            raise KeyError(case_id)
        if current.get("automation_task_id"):
            existing = self.agent_orchestrator.get_task_response(current["automation_task_id"])
            if existing is not None:
                return self._dump(existing)
        case = GameTestCase.model_validate(current["case"])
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
                    "source_case_id": case.case_id,
                    "design_version": case.version,
                    "requirement_refs": [ref.model_dump() for ref in case.requirement_refs],
                },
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
                self._transition(job_id, "REQUIREMENT_REVIEWING", "正在提取需求事实并识别阻塞歧义。", 1)
                content = str(document["normalized_content"])
                semantic = self.semantic_compiler.compile(content)
                knowledge = self.knowledge_service.retrieve(content)
                raw = self.llm.review_requirement(
                    content=content,
                    document_id=str(document["id"]),
                    semantic_requirement=semantic,
                    test_knowledge=knowledge,
                    config=self._llm_config(job_id),
                )
                review = self._normalize_review(raw, str(document["id"]), content)
                review = self.question_policy.resolve(review, semantic, knowledge)
                result = dict(job.result)
                result["requirement_review"] = review.model_dump()
                result["semantic_requirement"] = semantic.model_dump()
                result["test_knowledge"] = knowledge.model_dump()
                self.store.save_facts(str(document["id"]), "", review.facts)
                self._checkpoint(
                    job_id,
                    "test_knowledge",
                    {
                        "semantic_requirement": semantic.model_dump(),
                        "evidence": [item.model_dump() for item in knowledge.evidence],
                        "warnings": knowledge.warnings,
                    },
                )
                self._checkpoint(job_id, "requirement_review", review.model_dump())
                blocking = [question for question in review.questions if question.blocking]
                if blocking:
                    self.store.update_job(
                        job_id,
                        status="WAITING_REQUIREMENT_CONFIRMATION",
                        summary=f"发现 {len(blocking)} 个影响测试预期的歧义，需要人工确认。",
                        progress={"step": "requirement_confirmation", "completed": 2, "total": 9},
                        result=result,
                    )
                    return
                self.store.update_job(job_id, result=result)
                version = self.store.create_requirement_version(
                    version_id=f"REQ-V-{uuid.uuid4()}",
                    document_id=str(document["id"]),
                    content=str(document["normalized_content"]),
                    answers=[],
                )
                self.store.save_facts(str(document["id"]), str(version["id"]), review.facts)
                self._checkpoint(job_id, "final_requirement", {"version_id": version["id"], "digest": version["content_digest"]})
                self._run_design_pipeline(job_id, version, review, semantic, knowledge)
            except CancelledError:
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
                semantic = self.semantic_compiler.compile(final_content)
                knowledge = self.knowledge_service.retrieve(base)
                result = dict(self._required_job(job_id).result)
                result["semantic_requirement"] = semantic.model_dump()
                result["test_knowledge"] = knowledge.model_dump()
                self.store.update_job(job_id, result=result)
                self._run_design_pipeline(job_id, version, review, semantic, knowledge)
            except CancelledError:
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
        self.store.replace_blocks(job_id, blocks)
        self._checkpoint(job_id, "blocks", {"blocks": [value.model_dump() for value in blocks], "validation": block_report.model_dump()})

        self._transition(job_id, "BUILDING_UNITS", "正在构建 LU 和 ILU。", 4)
        unit_plan = self._retry_stage(
            job_id,
            "unit_architect",
            policy.max_attempts_per_stage,
            lambda errors: self.llm.build_units(blocks=blocks, config=config, validation_errors=errors),
            UnitPlan.model_validate,
            lambda plan: validate_unit_plan(plan, blocks),
        )
        unit_plan = self._normalize_unit_plan(unit_plan)
        unit_report = validate_unit_plan(unit_plan, blocks)
        if not unit_report.valid:
            raise ValueError("LU/ILU 归一化校验失败：" + "；".join(unit_report.errors))
        units: list[LogicalUnit | IntegrationLogicalUnit] = [*unit_plan.lus, *unit_plan.ilus]
        self.store.replace_units(job_id, units, unit_report.model_dump())
        self._checkpoint(job_id, "units", {"plan": unit_plan.model_dump(), "validation": unit_report.model_dump()})

        self._transition(
            job_id,
            "GENERATING_CASES",
            f"正在以 {policy.strategy} 策略按 {len(units)} 个 Unit 生成用例。",
            5,
        )
        generated, validations = self._generate_all_cases(
            job_id, units, blocks, job, config, semantic, knowledge
        )
        cases = self._normalize_case_ids(job_id, generated)
        coverage = build_coverage(cases, blocks, unit_plan)
        if not coverage["valid"]:
            raise ValueError("以下 primary BLOCK 没有生成用例：" + "、".join(coverage["uncovered_primary_block_ids"]))
        self._checkpoint(job_id, "cases", {"case_count": len(cases), "coverage": coverage})

        review_result = ReviewResult()
        if policy.enable_independent_review:
            self._transition(job_id, "REVIEWING_CASES", "正在执行独立用例审查。", 6)
            review_result = ReviewResult.model_validate(
                self.llm.review_cases(blocks=blocks, cases=cases, coverage=coverage, config=config)
            )
            self._checkpoint(job_id, "case_review", review_result.model_dump())

        self._transition(job_id, "ROUTING_AUTOMATION", "正在根据能力证据选择 Runner。", 7)
        decisions = {case.case_id: self.router.route(case, knowledge).model_dump() for case in cases}
        self.store.replace_cases(job_id, cases, validations, decisions)
        result = dict(self._required_job(job_id).result)
        result.update(
            {
                "requirement_version_id": version["id"],
                "requirement_digest": content_digest(content),
                "block_validation": block_report.model_dump(),
                "unit_validation": unit_report.model_dump(),
                "coverage": coverage,
                "review": review_result.model_dump(),
                "counts": {
                    "blocks": len(blocks),
                    "lus": len(unit_plan.lus),
                    "ilus": len(unit_plan.ilus),
                    "cases": len(cases),
                    "automation_candidates": sum(value["decision"] not in {"manual", "blocked"} for value in decisions.values()),
                },
            }
        )
        self.store.update_job(
            job_id,
            status="WAITING_CASE_REVIEW",
            summary=f"已生成 {len(cases)} 条可追溯测试设计，等待人工批量评审。",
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
    ) -> tuple[list[GameTestCase], dict[str, dict[str, Any]]]:
        outputs: dict[str, list[GameTestCase]] = {}
        reports: dict[str, dict[str, Any]] = {}

        def generate(unit: LogicalUnit | IntegrationLogicalUnit) -> tuple[str, list[GameTestCase], dict[str, Any]]:
            self._check_cancel(job_id)
            unit_blocks = self._blocks_for_unit(unit, blocks)
            merged: list[GameTestCase] = []
            for specialist in self._specialists(unit, unit_blocks, job.generation_policy):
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
                        semantic_requirement=semantic,
                        test_knowledge=knowledge,
                        validation_errors=errors,
                    ),
                    CaseBatch.model_validate,
                    lambda value: validate_cases(value.cases, unit, unit_blocks),
                )
                merged.extend(batch.cases)
            merged = self._deduplicate_cases(merged)
            merged = [
                case.model_copy(update={"case_id": f"{unit.unit_id}-CASE-{index:03d}"})
                for index, case in enumerate(merged, start=1)
            ]
            report = validate_cases(merged, unit, unit_blocks)
            if not report.valid:
                raise ValueError(f"{unit.unit_id} 合并后校验失败：" + "；".join(report.errors))
            return unit.unit_id, merged, report.model_dump()

        if job.generation_policy.strategy == "multi_agent":
            with ThreadPoolExecutor(max_workers=min(job.generation_policy.max_concurrency, len(units))) as executor:
                futures = {executor.submit(generate, unit): unit.unit_id for unit in units}
                for future in as_completed(futures):
                    unit_id, cases, report = future.result()
                    outputs[unit_id] = cases
                    reports[unit_id] = report
        else:
            for unit in units:
                unit_id, cases, report = generate(unit)
                outputs[unit_id] = cases
                reports[unit_id] = report
        ordered = [case for unit in units for case in outputs[unit.unit_id]]
        return ordered, reports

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
        for attempt in range(1, max_attempts + 1):
            self._check_cancel(job_id)
            try:
                value = parse(invoke(errors))
                report = validate(value)
                self._checkpoint(
                    job_id,
                    name,
                    {"attempt": attempt, "validation": report.model_dump()},
                    idempotency_key=f"{name}:{attempt}",
                )
                if report.valid:
                    return value
                errors = report.errors
            except (ValidationError, ValueError) as exc:
                errors = [str(exc)]
                self._checkpoint(
                    job_id,
                    name,
                    {"attempt": attempt, "validation": {"valid": False, "errors": errors}},
                    idempotency_key=f"{name}:{attempt}",
                )
        raise ValueError(f"{name} 在 {max_attempts} 次尝试后仍未通过：" + "；".join(errors))

    def _transition(self, job_id: str, status: str, summary: str, completed: int) -> None:
        self._check_cancel(job_id)
        self.store.update_job(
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
    ) -> None:
        self.store.append_checkpoint(
            job_id,
            step_name=step_name,
            status="completed",
            idempotency_key=idempotency_key or f"{step_name}:{content_digest(str(payload))}",
            payload=payload,
        )

    def _fail(self, job_id: str, exc: Exception) -> None:
        self.store.update_job(
            job_id,
            status="FAILED",
            summary="测试设计流水线失败，未绕过质量门禁。",
            error=str(exc),
        )
        try:
            self._checkpoint(job_id, "failed", {"error": str(exc)})
        except Exception:
            pass

    def _check_cancel(self, job_id: str) -> None:
        if self.store.cancel_requested(job_id):
            raise CancelledError(job_id)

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
            target(job_id, *args)
        finally:
            with self._threads_guard:
                self._threads.pop(job_id, None)
            # The worker has exited, so its in-memory secret is no longer usable.
            # Avoid a final database read after publishing a terminal status: on
            # Windows + SQLite WAL that read can keep the database file open after
            # callers have already observed completion and begun teardown.
            self._llm_configs.pop(job_id, None)

    def _recover_interrupted_jobs(self) -> None:
        for job in self.store.list_jobs(100):
            if job.status in ACTIVE_STATES:
                self.store.update_job(
                    job.id,
                    status="FAILED",
                    summary="后端重启中断了模型调用；已保留完成的 checkpoint，可重新创建任务。",
                    error="runtime LLM secret is intentionally not persisted",
                )

    def _required_job(self, job_id: str) -> TestDesignJob:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _llm_config(self, job_id: str) -> dict[str, Any]:
        config = self._llm_configs.get(job_id) or {}
        if not config:
            raise ValueError("没有可用的 LLM 配置；API Key 只保存在当前进程内存中。")
        return config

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
                tuple(step.action.strip().lower() for step in case.steps),
                tuple((oracle.subject, oracle.operator, str(oracle.expected)) for oracle in case.oracles),
                tuple(sorted(ref.block_id for ref in case.requirement_refs)),
            )
            if fingerprint not in seen:
                seen.add(fingerprint)
                values.append(case)
        return values

    @staticmethod
    def _normalize_case_ids(job_id: str, cases: list[GameTestCase]) -> list[GameTestCase]:
        prefix = job_id.replace("-", "")[:8]
        return [
            case.model_copy(update={"case_id": f"GTC-{prefix}-{index:03d}", "review_status": "ai_reviewed"})
            for index, case in enumerate(cases, start=1)
        ]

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


class CancelledError(RuntimeError):
    pass
