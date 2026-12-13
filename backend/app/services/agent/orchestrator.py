from __future__ import annotations

import json
import hashlib
import re
import sys
import threading
import uuid
from dataclasses import dataclass, field as dc_field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from functools import wraps

from app.database import Database
from app.services.agent.schemas import AgentResponse, AgentTask, AgentTaskRequest, AgentToolSpec, TestCaseDraft
from app.services.agent.task_store import AgentTaskStore
from app.services.telemetry import runtime_metrics


PROJECT_CODE_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_CODE_ROOT))


STATE_CREATED = "CREATED"
STATE_TESTSPEC_GENERATING = "TESTSPEC_GENERATING"
STATE_TESTSPEC_REVIEW_REQUIRED = "TESTSPEC_REVIEW_REQUIRED"
STATE_TESTSPEC_APPROVED = "TESTSPEC_APPROVED"
STATE_EVIDENCE_PLANNING = "EVIDENCE_PLANNING"
STATE_EXPLORATION_REQUIRED = "EXPLORATION_REQUIRED"
STATE_EXPLORING = "EXPLORING"
STATE_PLAN_READY = "PLAN_READY"
STATE_CAPABILITY_GAP = "CAPABILITY_GAP"
STATE_CODE_GENERATING = "CODE_GENERATING"
STATE_IMPLEMENTATION_DRAFT = "IMPLEMENTATION_DRAFT"
STATE_IMPLEMENTATION_BLOCKED = "IMPLEMENTATION_BLOCKED"
STATE_PATCH_REVIEW_REQUIRED = "PATCH_REVIEW_REQUIRED"
STATE_PATCH_APPROVED = "PATCH_APPROVED"
STATE_BUILDING = "BUILDING"
STATE_RUNNING_TEST = "RUNNING_TEST"
STATE_COMPLETED_UNVERIFIED = "COMPLETED_UNVERIFIED"
STATE_COMPLETED = "COMPLETED"
STATE_FAILED = "FAILED"
STATE_CANCELLED = "CANCELLED"


@dataclass
class AgentTaskRecord:
    id: str
    message: str
    task_type: str
    target_platforms: list[str]
    context: dict[str, Any]
    status: str = STATE_CREATED
    created_at: str = dc_field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = dc_field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    summary: str = ""
    testspec: dict[str, Any] = dc_field(default_factory=dict)
    approved_testspec: dict[str, Any] = dc_field(default_factory=dict)
    grounding: dict[str, Any] = dc_field(default_factory=dict)
    patch: str = ""
    patch_guard: dict[str, Any] = dc_field(default_factory=dict)
    modified_files: list[str] = dc_field(default_factory=list)
    implementation_plan: dict[str, Any] = dc_field(default_factory=dict)
    execution: dict[str, Any] = dc_field(default_factory=dict)
    diagnosis: dict[str, Any] = dc_field(default_factory=dict)
    repair: dict[str, Any] = dc_field(default_factory=dict)
    quality: dict[str, Any] = dc_field(default_factory=dict)
    artifacts: dict[str, Any] = dc_field(default_factory=dict)
    workflow_trace: list[dict[str, Any]] = dc_field(default_factory=list)
    record_version: int = 0
    operation_id: str = ""
    operation_step: int = 0
    pending_operation: dict[str, Any] = dc_field(default_factory=dict)
    human_review: dict[str, Any] = dc_field(default_factory=lambda: {
        "testspec_reviewed": False,
        "testspec_edited": False,
        "patch_reviewed": False,
        "patch_approved": False,
        "review_comments": [],
    })


def _serialized_task_operation(function):
    @wraps(function)
    def wrapper(self, task_id: str, *args: Any, **kwargs: Any):
        with self._task_lock(task_id):
            return function(self, task_id, *args, **kwargs)
    return wrapper


class AgentOrchestrator:
    """Human-in-the-loop adapter for the rebuilt LyraTestAgent MVP."""

    def __init__(self, *args: Any, workspace_root: Path | None = None,
                 restore_records: bool = True, **kwargs: Any) -> None:
        self.workspace_root = workspace_root or Path(__file__).resolve().parents[4]
        self.new_agent_root = self.workspace_root / "LyraTestAgent"
        self.catalog_service = kwargs.get("catalog_service")
        self.mutation_injector = kwargs.get("mutation_injector")
        database = kwargs.get("database")
        if database is None:
            state_db_path = Path(
                kwargs.get("state_db_path")
                or self.new_agent_root / "generated" / "state" / "agent_tasks.sqlite3"
            )
            database = Database.for_sqlite(state_db_path)
        self._store = AgentTaskStore(database, migrate_legacy=restore_records)
        from app.services.agent.generation_jobs import AgentGenerationJobs

        self.generation_jobs = AgentGenerationJobs(self, kwargs.get("job_queue"))
        self._record_locks: dict[str, threading.RLock] = {}
        restored = [
            self._record_from_payload(value) if kwargs.get("job_queue") else self._recover_record(self._record_from_payload(self._latest_payload(value)))
            for value in (self._store.load_all() if restore_records else ())
        ]
        self._records: dict[str, AgentTaskRecord] = {record.id: record for record in restored}
        self._task_order: list[str] = [record.id for record in restored]
        self._drafts: list[TestCaseDraft] = []
        self._background_threads: dict[str, threading.Thread] = {}

    def run(self, request: AgentTaskRequest) -> AgentResponse:
        return self.generate_testspec(request)

    def generate_testspec(self, request: AgentTaskRequest) -> AgentResponse:
        self._prevalidate_requested_llm(request)
        record = self._create_testspec_record(request)
        return self._generate_testspec_for_record(record, "")

    def import_testspec(self, request: AgentTaskRequest, testspec: dict[str, Any]) -> AgentResponse:
        """Import a traced TestSpec from the test-design domain for human review.

        The adapter is deterministic, so this path deliberately skips natural-
        language TestSpec generation. Evidence retrieval still runs after human
        approval, before any implementation patch is produced.
        """
        record = self._create_testspec_record(request)
        from LyraTestAgent.tools.execution_environment import resolve_execution_environment

        testspec = resolve_execution_environment(testspec)
        normalized = self._normalize_testspec(testspec)
        self._validate_testspec(normalized)
        record.testspec = normalized
        record.status = STATE_TESTSPEC_REVIEW_REQUIRED
        record.summary = "测试设计已转换为 Lyra TestSpec，需要人工确认后才能生成代码。"
        record.updated_at = self._now()
        self._trace_step(record, "import_test_design", "completed", record.summary)
        return self._response(
            record,
            record.summary,
            self._tool_calls("completed", until="generate_testspec"),
        )

    def start_testspec_generation(self, request: AgentTaskRequest) -> AgentResponse:
        """Create a visible task immediately and generate its TestSpec in the background."""
        self._prevalidate_requested_llm(request)
        record = self._create_testspec_record(request)
        record.status = STATE_TESTSPEC_GENERATING
        record.summary = "已创建生成任务，正在准备检索参考材料。"
        record.updated_at = self._now()
        self._trace_step(record, "start", "active", "已接收用户需求，正在启动测试规格规划。")
        response = self._response(
            record,
            record.summary,
            self._tool_calls("pending", until="generate_testspec"),
        )

        worker = threading.Thread(
            target=self._run_testspec_generation_in_background,
            args=(record,),
            name=f"agent-testspec-{record.id[:8]}",
            daemon=True,
        )
        self._background_threads[record.id] = worker
        worker.start()
        return response

    @staticmethod
    def _prevalidate_requested_llm(request: AgentTaskRequest) -> None:
        from LyraTestAgent.tools.llm_client import has_llm_config, validate_llm_config

        config = request.context.get("llm") if isinstance(request.context.get("llm"), dict) else {}
        if has_llm_config(config) and not config.get("mock_response"):
            validate_llm_config(config)

    def _create_testspec_record(self, request: AgentTaskRequest) -> AgentTaskRecord:
        record = AgentTaskRecord(
            id=str(uuid.uuid4()),
            message=request.message,
            task_type=request.task_type or "test_case_generation",
            target_platforms=self._normalize_platforms(request.target_platforms),
            context=request.context,
            operation_id=str(uuid.uuid4()),
        )
        self._records[record.id] = record
        self._task_order.insert(0, record.id)
        return record

    def _run_testspec_generation_in_background(self, record: AgentTaskRecord) -> None:
        try:
            self._generate_testspec_for_record(record, "")
        finally:
            self._background_threads.pop(record.id, None)

    @_serialized_task_operation
    def regenerate_testspec(
        self,
        task_id: str,
        user_feedback: str = "",
        edited_testspec: dict[str, Any] | None = None,
        llm_config: dict[str, Any] | None = None,
    ) -> AgentResponse | None:
        record = self._records.get(task_id)
        if record is None:
            return None
        if record.testspec.get("source_case_id"):
            raise RuntimeError("此规格来自已评审的设计用例。请在测试用例生成中修改源用例并重新批准，再创建新版自动化任务。")
        self._start_operation(record)
        if record.status in {
            STATE_CANCELLED,
            STATE_PATCH_APPROVED,
            STATE_BUILDING,
            STATE_RUNNING_TEST,
            STATE_COMPLETED_UNVERIFIED,
            STATE_COMPLETED,
        }:
            raise RuntimeError(f"当前状态为 {record.status}，不能重新生成测试规格。")
        self._refresh_llm_context(record, llm_config)
        return self._generate_testspec_for_record(record, user_feedback, edited_testspec or {})

    @_serialized_task_operation
    def approve_testspec(self, task_id: str, edited_testspec: dict[str, Any], review_comments: list[str] | None = None) -> AgentResponse | None:
        record = self._records.get(task_id)
        if record is None:
            return None
        self._start_operation(record)
        if record.status != STATE_TESTSPEC_REVIEW_REQUIRED:
            raise RuntimeError(f"只有在 {STATE_TESTSPEC_REVIEW_REQUIRED} 状态下才能确认测试规格，当前状态为 {record.status}。")
        self._validate_testspec(edited_testspec)
        final_testspec = self._normalize_testspec(edited_testspec)
        self._validate_testspec(final_testspec)
        if record.testspec.get("source_case_id"):
            immutable_fields = (
                "target_behavior", "arrange", "act", "assert", "forbidden_behaviors",
                "source_case_id", "requirement_refs", "environment", "oracle_contracts",
                "design_contracts", "requested_platforms", "recommended_runner", "design_version",
            )
            if any(final_testspec.get(key) != record.testspec.get(key) for key in immutable_fields):
                raise RuntimeError("已批准用例的行为与断言不能在实现阶段改写，请修改源用例并重新评审。")
        record.approved_testspec = final_testspec
        record.status = STATE_TESTSPEC_APPROVED
        record.updated_at = self._now()
        record.human_review["testspec_reviewed"] = True
        record.human_review["testspec_edited"] = final_testspec != record.testspec
        record.human_review["review_comments"].extend(review_comments or [])
        return self._generate_patch_for_record(record, "")

    @_serialized_task_operation
    def regenerate_patch(
        self,
        task_id: str,
        user_feedback: str = "",
        llm_config: dict[str, Any] | None = None,
    ) -> AgentResponse | None:
        record = self._records.get(task_id)
        if record is None:
            return None
        self._start_operation(record)
        resumable_states = {
            STATE_PATCH_REVIEW_REQUIRED,
            STATE_TESTSPEC_APPROVED,
            STATE_EXPLORATION_REQUIRED,
            STATE_PLAN_READY,
            STATE_CAPABILITY_GAP,
            STATE_IMPLEMENTATION_DRAFT,
            STATE_IMPLEMENTATION_BLOCKED,
        }
        if record.status == STATE_FAILED and record.approved_testspec:
            resumable_states.add(STATE_FAILED)
        if record.status not in resumable_states:
            raise RuntimeError(
                f"只有已确认测试规格或待审补丁的任务才能重新生成代码，当前状态为 {record.status}。"
            )
        if not record.approved_testspec:
            raise RuntimeError("任务没有已审批的 TestSpec，无法继续生成代码。")
        self._refresh_llm_context(record, llm_config)
        return self._generate_patch_for_record(record, user_feedback)

    @staticmethod
    def _refresh_llm_context(record: AgentTaskRecord, llm_config: dict[str, Any] | None) -> None:
        if not isinstance(llm_config, dict) or not llm_config:
            return
        existing = record.context.get("llm") if isinstance(record.context.get("llm"), dict) else {}
        refreshed = dict(existing)
        for key in ("provider", "model", "base_url", "api_key", "max_generation_attempts", "max_exploration_batches", "enable_thinking", "timeout_seconds", "max_tokens", "stream"):
            value = llm_config.get(key)
            if value not in (None, ""):
                refreshed[key] = value
        record.context["llm"] = refreshed

    @_serialized_task_operation
    def approve_patch(
        self,
        task_id: str,
        execute_build: bool = False,
        execute_test: bool = False,
        review_comments: list[str] | None = None,
        llm_config: dict[str, Any] | None = None,
    ) -> AgentResponse | None:
        record = self._records.get(task_id)
        if record is None:
            return None
        self._refresh_llm_context(record, llm_config)
        self._start_operation(record)
        if record.status != STATE_PATCH_REVIEW_REQUIRED:
            raise RuntimeError(f"只有在 {STATE_PATCH_REVIEW_REQUIRED} 状态下才能确认代码补丁，当前状态为 {record.status}。")
        if record.patch_guard.get("status") != "pass":
            raise RuntimeError("PatchGuard 未通过，必须重新生成代码补丁后才能确认。")

        import hashlib

        if (record.execution.get("patch_sha256") == hashlib.sha256(record.patch.encode()).hexdigest()
                and self._verification(record)["runtime_verified"]):
            record.human_review["patch_approved"] = True
            record.human_review["review_comments"].extend(review_comments or [])
            record.status = STATE_COMPLETED
            record.summary = "修复补丁已批准，已保存的隔离编译和真实测试证据与该补丁一致。"
            self._finalize_quality(record)
            record.artifacts["report"] = self._write_report(record)
            return self._response(record, record.summary, [])

        from LyraTestAgent.tools.execution_workspace import mark_execution_workspace, prepare_execution_workspace

        workspace = prepare_execution_workspace(
            self.new_agent_root / "config" / "lyra_paths.json",
            record.patch,
            self.new_agent_root / "generated" / "execution_workspaces",
            run_id=f"{record.id}-{uuid.uuid4().hex[:8]}",
        )
        record.status = STATE_PATCH_APPROVED
        record.human_review["patch_reviewed"] = True
        record.human_review["patch_approved"] = True
        record.human_review["review_comments"].extend(review_comments or [])
        record.updated_at = self._now()
        record.artifacts["execution_workspace"] = workspace.to_dict()
        record.artifacts["applied_files"] = workspace.applied_files

        record.status = STATE_BUILDING
        record.updated_at = self._now()
        self._trace_step(record, "build", "running", "开始隔离编译。")
        should_build = execute_build or execute_test
        target_module = str(record.approved_testspec.get("target_module") or record.testspec.get("target_module") or "ShooterTestsRuntime")
        target_module_build = self._run_build(should_build, workspace.config_path, module=target_module, record=record)
        build = (
            self._run_build(True, workspace.config_path, record=record)
            if execute_test and target_module_build.get("passed") is True
            else target_module_build
        )
        from LyraTestAgent.tools.ue_build import assess_build_scope

        build_scope = assess_build_scope(
            target_module_build,
            build,
            str(record.artifacts.get("test_file") or ""),
            target_module,
        )

        record.status = STATE_RUNNING_TEST
        record.updated_at = self._now()
        self._trace_step(record, "automation_test", "running", "检查测试发现与执行结果。")
        if should_build and build.get("passed") is not True:
            discovery = {
                "executed": False,
                "status": "skipped",
                "found": None,
                "reason": "隔离工作树编译未通过，跳过发现和执行。",
            }
            test = {
                "executed": False,
                "status": "skipped",
                "passed": None,
                "reason": "隔离工作树编译未通过，跳过执行。",
            }
        else:
            discovery = self._run_discovery(record, execute_test, workspace.config_path)
            if execute_test and discovery.get("status") != "found":
                test = {
                    "executed": False,
                    "status": "skipped",
                    "passed": None,
                    "reason": "Automation List 没有发现测试入口，跳过执行。",
                }
            else:
                test = self._run_test(record, execute_test, workspace.config_path)
        record.execution = {
            "patch_sha256": hashlib.sha256(record.patch.encode()).hexdigest(),
            "target_module_build": target_module_build,
            "build": build,
            "build_scope": build_scope,
            "discovery": discovery,
            "test": test,
        }
        from LyraTestAgent.tools.testspec import TestSpec
        from LyraTestAgent.tools.verification import build_mutation_plan, execute_mutation_plan

        approved_testspec = TestSpec.from_dict(record.approved_testspec or record.testspec)
        mutation_plan = build_mutation_plan(approved_testspec)
        if (
            self.mutation_injector is not None
            and execute_test
            and test.get("passed") is True
            and test.get("status") == "passed"
        ):
            mutation_plan = execute_mutation_plan(
                mutation_plan,
                injector=self.mutation_injector,
                run_test=lambda: self._run_test(record, True, workspace.config_path),
                context={
                    "task_id": record.id,
                    "workspace": workspace.to_dict(),
                    "testspec": approved_testspec.to_dict(),
                },
            )
        record.execution["mutation"] = mutation_plan
        record.diagnosis = {}
        execution_failed = should_build and (
            build.get("passed") is not True
            or (execute_test and (discovery.get("status") != "found" or test.get("passed") is not True))
        )
        mark_execution_workspace(
            workspace,
            "failed" if execution_failed else "passed" if should_build else "blocked",
        )
        if execution_failed:
            repair = self._repair_failed_execution(record, execute_test=execute_test, max_rounds=3)
            record.repair = {key: value for key, value in repair.items() if key != "patch_text"}
            if isinstance(repair.get("final_execution"), dict) and repair["final_execution"]:
                record.execution = repair["final_execution"]
                record.execution["mutation"] = build_mutation_plan(approved_testspec)
            if repair.get("repair_count"):
                record.patch = str(repair.get("patch_text") or record.patch)
                record.patch_guard = self._patch_guard_review(
                    __import__("LyraTestAgent.tools.patch_guard", fromlist=["patch_guard"]).patch_guard(record.patch)
                )
                record.human_review["patch_approved"] = False
                record.artifacts["patch"] = str(repair.get("repaired_patch") or record.artifacts.get("patch") or "")
                repaired_execution = record.execution
                if (repaired_execution.get("build", {}).get("passed") is True
                        and (not execute_test or (repaired_execution.get("discovery", {}).get("status") == "found"
                                                  and repaired_execution.get("test", {}).get("passed") is True))):
                    record.status = STATE_PATCH_REVIEW_REQUIRED
                    record.summary = "严格修复循环生成的新补丁已通过请求的复测，需要再次审查。"
                    record.updated_at = self._now()
                    return self._response(record, record.summary, self._tool_calls("completed"))
        else:
            record.repair = {"attempted": False, "repair_count": 0, "reason": "执行未失败，无需修复。"}
        from LyraTestAgent.tools.failure_routing import classify_execution_failure
        from LyraTestAgent.tools.implementation_plan import ImplementationPlan, upgrade_plan_evidence
        from LyraTestAgent.tools.verified_capabilities import persist_runtime_verified_plan

        final_build = record.execution.get("build") if isinstance(record.execution.get("build"), dict) else {}
        final_discovery = record.execution.get("discovery") if isinstance(record.execution.get("discovery"), dict) else {}
        final_test = record.execution.get("test") if isinstance(record.execution.get("test"), dict) else {}
        final_execution_failed = should_build and (
            final_build.get("passed") is not True
            or (execute_test and (final_discovery.get("status") != "found" or final_test.get("passed") is not True))
        )
        exhausted_probe_stages = self._record_exploration_probe_results(record)
        verification = self._finalize_quality(record)
        self._record_execution_stage_metrics(record, final_build, final_discovery, final_test)
        if should_build and final_build.get("passed") is True and record.implementation_plan:
            upgraded_plan = upgrade_plan_evidence(
                ImplementationPlan.from_dict(record.implementation_plan),
                level="compile_verified",
                source=str((record.artifacts.get("execution_workspace") or {}).get("workspace_root") or ""),
            )
            runtime_ids = self._passed_requirement_ids(final_test)
            if execute_test and final_test.get("passed") is True and runtime_ids:
                upgraded_plan = upgrade_plan_evidence(
                    upgraded_plan,
                    level="runtime_verified",
                    source=str((record.artifacts.get("execution_workspace") or {}).get("workspace_root") or ""),
                    verified_requirement_ids=runtime_ids,
                )
            mutation = record.execution.get("mutation") if isinstance(record.execution.get("mutation"), dict) else {}
            mutation_ids = self._passed_requirement_ids(mutation)
            discriminating_ids = mutation_ids if verification["mutation_verified"] else (runtime_ids & mutation_ids)
            if verification["mutation_verified"] and discriminating_ids:
                upgraded_plan = upgrade_plan_evidence(
                    upgraded_plan,
                    level="mutation_verified",
                    source=str((record.artifacts.get("execution_workspace") or {}).get("workspace_root") or ""),
                    verified_requirement_ids=discriminating_ids,
                )
            record.implementation_plan = upgraded_plan.to_dict()
            if verification["mutation_verified"] and discriminating_ids:
                record.artifacts["verified_capabilities"] = persist_runtime_verified_plan(
                    record.implementation_plan,
                    task_id=record.id,
                    path=self.new_agent_root / "indexes" / "verified_capabilities.jsonl",
                )
        if final_execution_failed:
            failure_route = classify_execution_failure(record.execution)
            record.diagnosis = {**record.diagnosis, "failure_route": failure_route.to_dict()}
        if verification["runtime_verified"]:
            record.status = STATE_COMPLETED
            record.summary = "代码补丁已通过隔离编译、Automation 发现和目标测试执行。"
        elif final_execution_failed:
            route = str((record.diagnosis.get("failure_route") or {}).get("route") or "")
            if exhausted_probe_stages:
                record.status = STATE_IMPLEMENTATION_BLOCKED
                record.summary = "探索探针预算已耗尽；已保留全部失败证据，需要调整 TestSpec、夹具或能力候选。"
            elif route in {"exploration", "evidence_planning"}:
                record.status = STATE_EXPLORATION_REQUIRED
                record.summary = "代码已运行但实现计划或观测路径不成立，已回流到探索阶段。"
            else:
                record.status = STATE_FAILED
                record.summary = "代码补丁未通过请求的编译或测试验证，不能标记为完成。"
        else:
            record.status = STATE_COMPLETED_UNVERIFIED
            record.summary = "代码补丁已生成并应用到隔离工作树，但尚未完成真实 Automation Test 验证。"
        record.updated_at = self._now()
        record.artifacts["report"] = self._write_report(record)
        record.artifacts["case_draft_created"] = True
        config_path = self.new_agent_root / "config" / "lyra_paths.json"
        if config_path.is_file():
            from LyraTestAgent.tools.execution_workspace import cleanup_finished_workspaces

            cleanup_config = json.loads(config_path.read_text(encoding="utf-8"))
            cleanup_finished_workspaces(config_path, keep=max(1, int(cleanup_config.get("execution_keep_completed", 5))))
        return self._response(record, record.summary, self._tool_calls("completed"))

    def cancel_task(self, task_id: str) -> AgentResponse | None:
        record = self._refresh_record(task_id)
        if record is None:
            return None
        if record.pending_operation:
            return self.generation_jobs.cancel(record)
        self._start_operation(record)
        record.status = STATE_CANCELLED
        record.summary = "任务已由用户取消。"
        record.updated_at = self._now()
        return self._response(record, record.summary, [])

    def get_task_response(self, task_id: str) -> AgentResponse | None:
        record = self._refresh_record(task_id)
        if record is None:
            return None
        return self._response(record, record.summary or record.status, [], persist=False)

    def list_tasks(self, limit: int = 20) -> list[AgentTask]:
        for payload in self._store.load_all():
            self._refresh_record(str(payload["id"]))
        self._task_order = sorted(self._records, key=lambda task_id: self._records[task_id].updated_at, reverse=True)
        return [self._task(self._records[task_id]) for task_id in self._task_order[:limit] if task_id in self._records]

    def _refresh_record(self, task_id: str) -> AgentTaskRecord | None:
        cached = self._records.get(task_id)
        if task_id in self.generation_jobs.runtime or task_id in self._background_threads:
            return cached
        payload = self._store.load(task_id)
        if payload is None:
            return cached
        record = self._record_from_payload(payload)
        if cached and cached.record_version == record.record_version:
            record.context["llm"] = cached.context.get("llm", record.context.get("llm", {}))
        self._records[task_id] = record
        return record

    def list_tools(self) -> list[AgentToolSpec]:
        return [
            AgentToolSpec(name="generate_testspec", description="使用 LLM 或受限本地规划器生成可审查 TestSpec。"),
            AgentToolSpec(name="context_builder", description="整理相似测试、源码符号和生成约束，提供给 LLM。"),
            AgentToolSpec(name="implementation_plan", description="构建版本化需求契约、能力证据和统一执行图。"),
            AgentToolSpec(name="exploration", description="证据不完整时，在预算内探索并验证新的 API 组合路径。"),
            AgentToolSpec(name="cqtest_generator", description="基于已冻结的证据执行图生成 CQTest 代码补丁。", permission="write_patch"),
            AgentToolSpec(name="llm_cqtest_generator", description="在已验证 API/include 范围内组合或探索实现，不得重解释测试目标。", permission="write_patch"),
            AgentToolSpec(name="patch_guard", description="在用户确认代码补丁前拦截越权路径。", permission="read_write_guarded"),
        ]

    def list_case_drafts(self, limit: int = 20) -> list[dict[str, Any]]:
        self._refresh_case_drafts()
        return [self._dump_model(draft) for draft in self._drafts[:limit]]

    def get_case_draft(self, draft_id: str) -> TestCaseDraft | None:
        self._refresh_case_drafts()
        for draft in self._drafts:
            if draft.id == draft_id:
                return draft
        return None

    def _refresh_case_drafts(self) -> None:
        drafts: list[TestCaseDraft] = []
        for payload in self._store.load_all():
            record = self._record_from_payload(payload)
            if not record.artifacts.get("case_draft_created") and not (
                record.patch and record.execution and record.human_review.get("patch_reviewed")
            ):
                continue
            draft = self._draft_from_record(record)
            if record.artifacts.get("catalog_case_id"):
                draft.status = "promoted"
                draft.updated_at = record.artifacts.get("catalog_promoted_at", record.updated_at)
            drafts.append(draft)
        self._drafts = drafts

    def promote_case_draft(self, draft_id: str) -> dict[str, Any] | None:
        draft = self.get_case_draft(draft_id)
        if draft is None:
            return None
        if draft.status != "ready":
            return {
                "promoted": False,
                "reason": "只有通过静态检查、真实编译、测试发现和全部目标平台执行的草稿才能入库。",
                "draft": self._dump_model(draft),
            }
        with self._task_lock(draft.source_task_id):
            record = self._refresh_record(draft.source_task_id)
            if record is None:
                return None
            if record.pending_operation or not self._ready_for_catalog(record):
                return {"promoted": False, "reason": "任务正在更新或执行证据不足，请等待当前版本验证完成。"}
            try:
                self.generation_jobs._validate_source(record)
            except ValueError as exc:
                return {"promoted": False, "reason": str(exc)}
            catalog_case = self._promote_draft_to_catalog(draft)
            if catalog_case is None:
                return {"promoted": False, "reason": "用例库服务不可用，草稿已保留。"}
            draft.status = "promoted"
            draft.updated_at = self._now()
            record.artifacts["catalog_case_id"] = catalog_case.get("id", draft.id)
            record.artifacts["catalog_promoted_at"] = draft.updated_at
            record.updated_at = draft.updated_at
            self._response(record, record.summary, [])
            return {"promoted": True, "draft": self._dump_model(draft), "test_case": catalog_case}

    def _generate_testspec_for_record(
        self,
        record: AgentTaskRecord,
        user_feedback: str,
        edited_testspec: dict[str, Any] | None = None,
    ) -> AgentResponse:
        record.status = STATE_TESTSPEC_GENERATING
        record.updated_at = self._now()
        record.workflow_trace = []
        self._trace_step(record, "start", "completed", "接收用户需求，进入测试规格规划流程。")
        try:
            import sys

            if str(self.workspace_root) not in sys.path:
                sys.path.insert(0, str(self.workspace_root))
            from LyraTestAgent.run_mvp import MvpError, _read_json, _require_non_empty, _require_platform_cases
            from LyraTestAgent.tools.build_existing_tests_index import ensure_cqtest_indexes_fresh
            from LyraTestAgent.tools.build_lyra_symbols_index import ensure_symbol_indexes_fresh
            from LyraTestAgent.tools.context_builder import build_testspec_context
            from LyraTestAgent.tools.llm_client import has_llm_config
            from LyraTestAgent.tools.symbol_lookup import augment_sources_for_testspec, search_lyra_source
            from LyraTestAgent.tools.test_retriever import retrieve_similar_tests
            from LyraTestAgent.tools.testspec import TestSpec
            from LyraTestAgent.tools.testspec_generator import generate_testspec
            from LyraTestAgent.tools.testspec_generator import review_testspec_alignment

            root = self.new_agent_root
            config = _read_json(root / "config" / "lyra_paths.json")
            project_root = Path(config["project_root"])
            if not project_root.exists():
                raise MvpError(f"Lyra 项目根目录不存在：{project_root}")
            platform_index = root / "indexes" / "platform_test_cases.jsonl"
            cqtest_index = root / "indexes" / "cqtest_implementations.jsonl"
            symbols_index = root / "indexes" / "lyra_symbols.jsonl"
            dependencies_index = root / "indexes" / "module_dependencies.jsonl"
            methods_index = root / "indexes" / "cqtest_methods.jsonl"
            symbol_index_health = ensure_symbol_indexes_fresh(project_root, symbols_index, dependencies_index)
            cqtest_index_health = ensure_cqtest_indexes_fresh(project_root, cqtest_index, methods_index)
            index_health = {
                "status": "rebuilt" if symbol_index_health.get("rebuilt") or cqtest_index_health.get("rebuilt") else "fresh",
                "rebuilt": bool(symbol_index_health.get("rebuilt") or cqtest_index_health.get("rebuilt")),
                "symbols": symbol_index_health,
                "cqtests": cqtest_index_health,
            }
            _require_non_empty(platform_index, "platform test cases index")
            _require_non_empty(cqtest_index, "CQTest implementations index")
            _require_platform_cases(platform_index)
            _require_non_empty(symbols_index, "Lyra symbols index")
            _require_non_empty(dependencies_index, "module dependencies index")
            self._trace_step(
                record,
                "validate_indexes",
                "completed",
                "索引和 Lyra 项目配置可用；过期索引已自动刷新。" if index_health.get("rebuilt") else "索引和 Lyra 项目配置可用。",
                index_health,
            )

            reviewed_edits = self._reviewed_testspec_edits(record.testspec, edited_testspec or {})
            reviewed_constraints = self._reviewed_testspec_constraints(reviewed_edits)
            request_parts = [record.message]
            if record.target_platforms:
                request_parts.append("目标平台：" + "、".join(record.target_platforms))
            if reviewed_constraints:
                request_parts.append("用户已在审查页修改测试规格，以下内容必须作为重生成约束：")
                request_parts.extend(reviewed_constraints)
            if user_feedback:
                request_parts.append(f"用户审查反馈：{user_feedback}")
            request_text = "\n".join(request_parts)
            self._trace_step(record, "retrieve_similar_tests", "active", "正在检索相似平台用例和 CQTest 实现。")
            similar_tests = retrieve_similar_tests(
                request_text,
                platform_index,
                limit=5,
                method_index_path=methods_index if methods_index.exists() else None,
            )
            reference_count = sum(bool(test.get("implementation")) for test in similar_tests)
            evidence_mode = "reference_and_source" if reference_count else "source_only"
            self._trace_step(
                record,
                "retrieve_similar_tests",
                "completed",
                f"获得 {len(similar_tests)} 条候选参考，其中 {reference_count} 条有源码实现；证据模式：{evidence_mode}。",
                {"candidate_count": len(similar_tests), "implementation_count": reference_count, "evidence_mode": evidence_mode},
            )
            self._trace_step(record, "search_related_sources", "active", "正在检索 Lyra 源码符号和模块依赖。")
            related_sources = search_lyra_source(request_text, symbols_index, limit=8)
            if not related_sources:
                raise MvpError("没有找到相关 Lyra 源码符号，拒绝生成缺少依据的测试规格。")
            self._trace_step(record, "search_related_sources", "completed", f"获得 {len(related_sources)} 个源码符号参考。")

            llm_config = self.generation_jobs.llm_config(record)
            self._trace_step(record, "build_planner_context", "active", "正在整理精简的规划上下文。")
            planner_context = build_testspec_context(
                user_request=request_text,
                similar_tests=similar_tests,
                related_sources=related_sources,
            )
            self._trace_step(
                record,
                "build_planner_context",
                "completed",
                "已整理 LLM 规划上下文。",
                {
                    "intent_hints": planner_context.get("intent_hints", {}),
                    "similar_test_count": len(planner_context.get("similar_tests", [])),
                    "source_count": len(planner_context.get("related_sources", [])),
                },
            )
            self._trace_step(record, "plan_testspec", "active", "正在调用规划器生成结构化 TestSpec。")
            testspec_obj = generate_testspec(request_text, similar_tests, related_sources, llm_config=llm_config)
            if has_llm_config(llm_config) and "Capability Registry 本地规划回退" in testspec_obj.notes:
                generation_mode = "local_capability_fallback"
            else:
                generation_mode = "llm" if has_llm_config(llm_config) else "local_capability_planner"
            self._trace_step(record, "plan_testspec", "completed", f"使用 {generation_mode} 生成测试规格。")
            testspec = testspec_obj.to_dict()
            testspec = self._normalize_testspec(testspec)
            testspec = self._apply_reviewed_testspec_edits(testspec, reviewed_edits)
            self._validate_testspec(testspec)
            related_sources = augment_sources_for_testspec(
                TestSpec.from_dict(testspec),
                symbols_index,
                related_sources,
                limit=20,
            )
            refined_query = self._testspec_retrieval_query(testspec, record.target_platforms)
            self._trace_step(
                record,
                "refine_similar_tests",
                "active",
                "正在按已确定的动作和断言补充 CQTest 参考。",
            )
            refined_tests = retrieve_similar_tests(
                refined_query,
                platform_index,
                limit=8,
                method_index_path=methods_index,
            )
            similar_tests = self._merge_similar_tests(refined_tests, similar_tests, limit=8)
            self._trace_step(
                record,
                "refine_similar_tests",
                "completed",
                f"按 TestSpec 重新检索后保留 {len(similar_tests)} 条互补参考。",
                {
                    "refined_candidate_count": len(refined_tests),
                    "merged_candidate_count": len(similar_tests),
                    "matched_semantics": sorted(
                        {
                            str(value)
                            for test in similar_tests
                            for value in (test.get("retrieval") or {}).get("matched_semantics", [])
                        }
                    ),
                },
            )
            self._trace_step(
                record,
                "expand_requirement_sources",
                "completed",
                f"按 TestSpec 各项需求扩展到 {len(related_sources)} 个源码符号参考。",
                {
                    "source_count": len(related_sources),
                    "requirement_matches": {
                        str(source.get("symbol") or ""): (source.get("retrieval") or {}).get("matched_requirements", [])
                        for source in related_sources
                    },
                },
            )
            self._trace_step(record, "guardrail_review", "active", "正在检查需求覆盖率和禁止行为。")
            planning_review = review_testspec_alignment(request_text, TestSpec.from_dict(testspec))
            self._trace_step(
                record,
                "guardrail_review",
                planning_review.get("status", "completed"),
                "完成测试规格覆盖率和语义护栏检查。",
                planning_review,
            )
            testspec["estimated_modified_files"] = self._estimated_modified_files(testspec, project_root)
            if user_feedback:
                existing_notes = str(testspec.get("notes") or "").strip()
                testspec["notes"] = f"{existing_notes}\n已根据反馈重新生成：{user_feedback}".strip()
            if reviewed_constraints:
                record.human_review["review_comments"].append("已按审查页中的人工修改重新生成测试规格。")
            record.testspec = testspec
            record.grounding = {
                "similar_tests": similar_tests,
                "related_sources": related_sources,
                "generation_mode": generation_mode,
                "llm_provider": llm_config.get("provider") or "",
                "llm_model": llm_config.get("model") or "",
                "planner_context": {
                    "intent_hints": planner_context.get("intent_hints", {}),
                    "similar_test_count": len(planner_context.get("similar_tests", [])),
                    "source_count": len(planner_context.get("related_sources", [])),
                    "evidence_mode": planner_context.get("evidence_mode", evidence_mode),
                },
                "planning_review": planning_review,
            }
            record.status = STATE_TESTSPEC_REVIEW_REQUIRED
            record.summary = "测试规格已生成，需要人工审查后才能生成代码。"
            record.updated_at = self._now()
            self._trace_step(record, "human_testspec_review", "active", "等待人工审查测试规格。")
            return self._response(record, record.summary, self._tool_calls("completed", until="generate_testspec"))
        except Exception as exc:
            self._trace_step(record, "failed", "failed", str(exc))
            record.status = STATE_FAILED
            record.summary = str(exc)
            record.updated_at = self._now()
            return self._response(record, record.summary, self._tool_calls("failed", until="generate_testspec"))

    @staticmethod
    def _testspec_retrieval_query(testspec: dict[str, Any], target_platforms: list[str]) -> str:
        values = [
            str(testspec.get("target_behavior") or ""),
            *[str(value) for value in testspec.get("act", []) or []],
            *[str(value) for value in testspec.get("assert", []) or []],
        ]
        if target_platforms:
            values.append("目标平台：" + "、".join(target_platforms))
        return "\n".join(value for value in values if value.strip())

    @staticmethod
    def _merge_similar_tests(
        primary: list[dict[str, Any]],
        fallback: list[dict[str, Any]],
        *,
        limit: int,
    ) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for test in [*primary, *fallback]:
            implementation = test.get("implementation") if isinstance(test.get("implementation"), dict) else {}
            key = str(
                implementation.get("method_index_id")
                or test.get("id")
                or implementation.get("run_filter")
                or test.get("run_filter")
                or f"{test.get('file')}::{test.get('name')}"
            )
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(test)
            if len(merged) >= limit:
                break
        return merged

    def _generate_patch_for_record(self, record: AgentTaskRecord, user_feedback: str) -> AgentResponse:
        previous_patch = record.patch
        previous_failure = self._execution_failure_log(record.id, record.execution, 0) if record.execution else None
        self._invalidate_execution_evidence(record)
        record.status = STATE_EVIDENCE_PLANNING
        record.updated_at = self._now()
        try:
            import sys

            if str(self.workspace_root) not in sys.path:
                sys.path.insert(0, str(self.workspace_root))
            from LyraTestAgent.run_mvp import _quality_gate, _read_json
            from LyraTestAgent.tools.build_existing_tests_index import ensure_cqtest_indexes_fresh
            from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError, generate_cqtest_patch
            from LyraTestAgent.tools.exploration import (
                activate_exploration_batch,
                begin_exploration,
                exploration_budget_exhausted,
                finish_exploration_batch,
                pending_exploration_batches,
                persist_exploration,
                record_exploration_attempt,
            )
            from LyraTestAgent.tools.implementation_spec import ImplementationSpec
            from LyraTestAgent.tools.llm_client import has_llm_config
            from LyraTestAgent.tools.llm_cqtest_generator import generate_cqtest_with_llm
            from LyraTestAgent.tools.implementation_plan import (
                EXPLORATORY_MODE,
                PLAN_CAPABILITY_GAP,
                PLAN_READY,
                ImplementationPlan,
                build_implementation_plan,
                promote_plan_with_bindings,
            )
            from LyraTestAgent.tools.patch_guard import patch_guard
            from LyraTestAgent.tools.capability_assets import retrieve_capability_assets
            from LyraTestAgent.tools.symbol_lookup import augment_sources_for_testspec
            from LyraTestAgent.tools.test_retriever import retrieve_similar_tests
            from LyraTestAgent.tools.testspec import TestSpec

            config = _read_json(self.new_agent_root / "config" / "lyra_paths.json")
            project_root = Path(config["project_root"])
            testspec = TestSpec.from_dict(record.approved_testspec or record.testspec)
            cqtest_index = self.new_agent_root / "indexes" / "cqtest_implementations.jsonl"
            methods_index = self.new_agent_root / "indexes" / "cqtest_methods.jsonl"
            platform_index = self.new_agent_root / "indexes" / "platform_test_cases.jsonl"
            cqtest_index_health = ensure_cqtest_indexes_fresh(project_root, cqtest_index, methods_index)
            refined_tests = retrieve_similar_tests(
                self._testspec_retrieval_query(testspec.to_dict(), record.target_platforms),
                platform_index,
                limit=8,
                method_index_path=methods_index,
            )
            record.grounding["similar_tests"] = self._merge_similar_tests(
                refined_tests,
                record.grounding.get("similar_tests", []),
                limit=8,
            )
            capability_asset_search = retrieve_capability_assets(
                self._testspec_retrieval_query(testspec.to_dict(), record.target_platforms),
                project_root, methods_index,
                similar_tests=record.grounding["similar_tests"], include_fixtures=False,
            )
            record.grounding["capability_assets"] = capability_asset_search
            self._trace_step(
                record,
                "refresh_generation_grounding",
                "completed",
                f"代码生成前已按审批后的 TestSpec 刷新参考，共保留 {len(record.grounding['similar_tests'])} 条。",
                {
                    "index_rebuilt": bool(cqtest_index_health.get("rebuilt")),
                    "refined_candidate_count": len(refined_tests),
                    "matched_semantics": sorted(
                        {
                            str(value)
                            for test in record.grounding["similar_tests"]
                            for value in (test.get("retrieval") or {}).get("matched_semantics", [])
                        }
                    ),
                },
            )
            related_sources = augment_sources_for_testspec(
                testspec,
                self.new_agent_root / "indexes" / "lyra_symbols.jsonl",
                record.grounding.get("related_sources", []),
                limit=20,
            )
            record.grounding["related_sources"] = related_sources
            plan_object = build_implementation_plan(
                testspec,
                project_root,
                record.grounding.get("similar_tests", []),
                related_sources,
                capability_asset_search,
            )
            llm_config = self.generation_jobs.llm_config(record)
            if previous_failure is not None:
                from LyraTestAgent.tools.execution_repair import execution_feedback

                llm_config["execution_feedback"] = execution_feedback(previous_patch, previous_failure, testspec)
            exploration_dir = self.new_agent_root / "generated" / "exploration" / record.id
            if plan_object.mode == EXPLORATORY_MODE and plan_object.planning_status != PLAN_CAPABILITY_GAP:
                previous_exploration = (
                    record.implementation_plan.get("exploration", {})
                    if isinstance(record.implementation_plan, dict)
                    else {}
                )
                import hashlib

                contract_files = ["tools/llm_cqtest_generator.py", "tools/queued_cpp.py", "tools/api_capabilities.py",
                                  "tools/api_receiver_guard.py",
                                  "tools/api_linkage.py", "tools/repair_diagnosis.py",
                                  "tools/cqtest_generator.py", "tools/gameplay_tag_registry.py",
                                  "config/test_api_catalog.json", "config/fixtures.json"]
                contract_revision = hashlib.sha256(b"".join(
                    (self.new_agent_root / path).read_bytes() for path in contract_files
                    if (self.new_agent_root / path).is_file())).hexdigest()
                if previous_exploration and previous_exploration.get("contract_revision") != contract_revision:
                    archive = exploration_dir / f"previous-contract-{uuid.uuid4().hex[:8]}.json"
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    archive.write_text(json.dumps(previous_exploration, ensure_ascii=False, indent=2), encoding="utf8")
                    previous_exploration = {}
                plan_object = begin_exploration(
                    plan_object,
                    session_id=record.id,
                    previous=previous_exploration if isinstance(previous_exploration, dict) else {},
                )
                plan_object.exploration["contract_revision"] = contract_revision
                record.artifacts["exploration"] = persist_exploration(plan_object, exploration_dir)
            implementation_plan = plan_object.to_dict()
            record.implementation_plan = implementation_plan
            record.grounding["fixture_selection"] = plan_object.fixture_selection
            self._trace_step(
                record,
                "implementation_plan",
                "completed" if plan_object.planning_status == PLAN_READY else "active",
                str(implementation_plan.get("summary") or "完成 CQTest 实现计划。"),
                implementation_plan,
            )
            generated = None
            needs_synthesis = plan_object.requires_synthesis
            if plan_object.planning_status == PLAN_CAPABILITY_GAP:
                record.status = STATE_CAPABILITY_GAP
                record.summary = plan_object.summary
                record.updated_at = self._now()
                return self._response(record, record.summary, self._tool_calls("failed", until="cqtest_generator"))
            if needs_synthesis and not has_llm_config(llm_config):
                record.status = STATE_PLAN_READY if plan_object.planning_status == PLAN_READY else STATE_EXPLORATION_REQUIRED
                record.summary = (
                    "证据执行图已完成，需要配置 LLM 生成组合实现。"
                    if plan_object.planning_status == PLAN_READY
                    else "已进入探索模式，需要配置 LLM 验证和组合候选实现路径。"
                )
                record.updated_at = self._now()
                return self._response(record, record.summary, self._tool_calls("pending", until="cqtest_generator"))
            if needs_synthesis and has_llm_config(llm_config):
                record.status = STATE_EXPLORING if plan_object.mode == EXPLORATORY_MODE else STATE_CODE_GENERATING
                candidate_dir = self.new_agent_root / "generated" / "candidates" / record.id / uuid.uuid4().hex
                record.artifacts["llm_candidates"] = str(candidate_dir)
                batches = pending_exploration_batches(plan_object) if plan_object.mode == EXPLORATORY_MODE else []
                if plan_object.mode == EXPLORATORY_MODE and not batches:
                    raise CqTestGenerationError("探索批次已耗尽；不能退回无范围约束的生成。",
                                               code="exploration_exhausted")
                attempts = batches or [{"batch_id": ""}]
                batch_limit = max(1, min(3, int(llm_config.get("max_exploration_batches") or 2)))
                attempts = attempts[:batch_limit]
                generated = None
                llm_spec = None
                last_generation_error: CqTestGenerationError | None = None
                for batch in attempts:
                    batch_id = str(batch.get("batch_id") or "")
                    if batch_id:
                        plan_object = activate_exploration_batch(plan_object, batch_id)
                        implementation_plan = plan_object.to_dict()
                        record.implementation_plan = implementation_plan
                        record.artifacts["exploration"] = persist_exploration(plan_object, exploration_dir)
                    attempt_config = dict(llm_config)
                    try:
                        generated, llm_spec = generate_cqtest_with_llm(
                            testspec=testspec,
                            project_root=project_root,
                            related_sources=related_sources,
                            similar_tests=record.grounding.get("similar_tests", []),
                            llm_config=attempt_config,
                            attempt_artifact_dir=candidate_dir / batch_id if batch_id else candidate_dir,
                            implementation_plan=implementation_plan,
                        )
                    except CqTestGenerationError as exc:
                        last_generation_error = exc
                        if exc.code == "llm_transport_exhausted":
                            raise
                        if not batch_id:
                            raise
                        plan_object = finish_exploration_batch(
                            plan_object,
                            batch_id,
                            status="rejected",
                            error=str(exc),
                        )
                        plan_object = record_exploration_attempt(
                            plan_object,
                            stage="generation",
                            status="rejected",
                            summary=f"{batch_id} 未通过生成与静态验证：{exc}",
                            diagnostics=exc.diagnostics,
                        )
                        record.implementation_plan = plan_object.to_dict()
                        record.artifacts["exploration"] = persist_exploration(plan_object, exploration_dir)
                        continue
                    if batch_id:
                        plan_object = finish_exploration_batch(plan_object, batch_id, status="validated")
                    break
                if generated is None or llm_spec is None:
                    if last_generation_error is not None:
                        raise last_generation_error
                    raise CqTestGenerationError("探索批次没有生成任何候选实现。")
                plan_object = promote_plan_with_bindings(plan_object, llm_spec)
                if plan_object.exploration:
                    plan_object = record_exploration_attempt(
                        plan_object,
                        stage="generation",
                        status="validated",
                        summary="候选实现通过 API、Trace、断言数据流与静态结构校验。",
                        artifacts=[str(candidate_dir)],
                    )
                    record.artifacts["exploration"] = persist_exploration(plan_object, exploration_dir)
                implementation_plan = {
                    **plan_object.to_dict(),
                    "generation_attempts": llm_spec.generation_attempts,
                    "validation_feedback": llm_spec.validation_feedback,
                }
                record.implementation_plan = implementation_plan
                self._trace_step(
                    record,
                    "llm_new_implementation",
                    "completed",
                    "实现模型已在证据计划约束内生成候选；探索计划已提升为证据约束实现。",
                    {
                        "coverage": llm_spec.coverage,
                        "binding_count": len(llm_spec.bindings),
                        "strategy": llm_spec.strategy,
                        "generation_attempts": llm_spec.generation_attempts,
                        "validation_feedback": llm_spec.validation_feedback,
                    },
                )
            if plan_object.planning_status != PLAN_READY:
                record.status = (
                    STATE_CAPABILITY_GAP
                    if plan_object.planning_status == PLAN_CAPABILITY_GAP
                    else STATE_EXPLORATION_REQUIRED
                )
                record.summary = str(implementation_plan.get("summary") or "当前需求无法生成可执行 CQTest。")
                record.updated_at = self._now()
                return self._response(record, record.summary, self._tool_calls("failed", until="cqtest_generator"))
            if generated is None:
                record.status = STATE_CODE_GENERATING
                generated = generate_cqtest_patch(
                    testspec,
                    project_root,
                    related_sources,
                    record.grounding.get("similar_tests", []),
                    ImplementationSpec.from_dict(implementation_plan.get("implementation_spec", {})),
                )
            self._trace_step(
                record,
                "generate_cqtest",
                "completed",
                "已根据 ImplementationSpec 生成 CQTest 候选补丁。",
                {"test_file": generated.test_file},
            )
            patch_path = self._save_patch_artifact(record, testspec.test_name, generated.patch)
            guard = patch_guard(generated.patch, dependency_fix=False)
            record.patch = generated.patch
            record.patch_guard = self._patch_guard_review(guard)
            for platform in self._normalize_platforms(record.target_platforms):
                runtime_metrics.increment(
                    "lyra_case_pipeline_stage_total", stage="generated", platform=platform,
                    outcome="passed" if bool(generated.patch) else "failed",
                )
                runtime_metrics.increment(
                    "lyra_case_pipeline_stage_total", stage="static", platform=platform,
                    outcome="passed" if record.patch_guard.get("status") == "pass" else "failed",
                )
            record.modified_files = list(guard.get("modified_files") or [])
            record.quality = _quality_gate(testspec, generated.patch, implementation_plan.get("implementation_spec"))
            record.artifacts.update({"patch": str(patch_path), "test_file": generated.test_file})
            record.quality["trace_review"] = generated.trace_review
            record.quality["semantic_trace_coverage"] = generated.trace_review.get("semantic_trace_coverage", 0.0)
            record.quality["oracle_coverage"] = generated.trace_review.get("oracle_coverage", 0.0)
            record.quality["requirement_coverage"] = min(
                float(record.quality.get("requirement_coverage") or 0.0),
                float(generated.trace_review.get("semantic_trace_coverage") or 0.0),
                float(generated.trace_review.get("oracle_coverage") or 0.0),
            )
            self._trace_step(
                record,
                "patch_guard",
                "failed" if guard.get("placeholder_assertions") else "completed",
                "PatchGuard 已检查修改范围、占位断言和补丁结构。",
                record.patch_guard,
            )
            if guard.get("placeholder_assertions"):
                record.status = STATE_IMPLEMENTATION_DRAFT
                record.summary = "生成的 CQTest 含占位或必失败断言，已阻止进入代码审查。"
                record.updated_at = self._now()
                return self._response(record, record.summary, self._tool_calls("failed", until="patch_guard"))
            if user_feedback:
                record.human_review["review_comments"].append(f"已根据反馈重新生成代码补丁：{user_feedback}")
            record.status = STATE_PATCH_REVIEW_REQUIRED
            record.summary = "CQTest 代码补丁已生成，写入文件前需要审查 PatchGuard 结果。"
            record.updated_at = self._now()
            return self._response(record, record.summary, self._tool_calls("completed"))
        except Exception as exc:
            diagnostic_factory = getattr(exc, "to_dict", None)
            generation_failure = diagnostic_factory() if callable(diagnostic_factory) else {}
            if generation_failure:
                record.implementation_plan = {
                    **record.implementation_plan,
                    "last_generation_status": "failed",
                    "summary": str(exc),
                    "generation_failure": generation_failure,
                }
            self._trace_step(record, "failed", "failed", str(exc), generation_failure)
            plan_mode = str(record.implementation_plan.get("mode") or "")
            if generation_failure.get("code") == "llm_transport_exhausted" and (
                generation_failure.get("diagnostics") or {}
            ).get("retryable"):
                record.status = STATE_EXPLORATION_REQUIRED if plan_mode == "exploratory_implementation" else STATE_PLAN_READY
                record.summary = "模型连接失败；已保存尝试记录，可从当前计划重试代码生成。"
                record.updated_at = self._now()
                return self._response(record, record.summary, self._tool_calls("pending", until="cqtest_generator"))
            if generation_failure.get("code") == "llm_transport_exhausted":
                record.status = STATE_FAILED
                record.summary = "模型请求未被服务端接受；已保存错误记录，请修正配置后重新生成。"
                record.updated_at = self._now()
                return self._response(record, record.summary, self._tool_calls("failed", until="cqtest_generator"))
            if plan_mode == "exploratory_implementation":
                from LyraTestAgent.tools.exploration import (
                    exploration_budget_exhausted,
                    persist_exploration,
                    record_exploration_attempt,
                )
                from LyraTestAgent.tools.implementation_plan import ImplementationPlan

                failed_plan = record_exploration_attempt(
                    ImplementationPlan.from_dict(record.implementation_plan),
                    stage="generation",
                    status="rejected",
                    summary=str(exc),
                    diagnostics=generation_failure,
                    artifacts=list((generation_failure.get("diagnostics") or {}).get("attempt_artifacts", []) or []),
                )
                exhausted = exploration_budget_exhausted(failed_plan, "generation")
                if exhausted:
                    failed_plan = record_exploration_attempt(
                        failed_plan,
                        stage="generation",
                        status="exhausted",
                        summary="探索生成预算已耗尽，需要调整 TestSpec、补充测试入口或人工确认能力。",
                    )
                record.implementation_plan = failed_plan.to_dict()
                exploration_dir = self.new_agent_root / "generated" / "exploration" / record.id
                record.artifacts["exploration"] = persist_exploration(failed_plan, exploration_dir)
                record.status = STATE_IMPLEMENTATION_BLOCKED if exhausted else STATE_EXPLORATION_REQUIRED
            else:
                record.status = STATE_FAILED
            record.summary = str(exc)
            record.updated_at = self._now()
            return self._response(record, record.summary, self._tool_calls("failed"))

    def _save_patch_artifact(self, record: AgentTaskRecord, test_name: str, patch: str) -> Path:
        self.generation_jobs.check(record)
        directory = self.new_agent_root / "generated" / "patches" / record.id / record.operation_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self._safe_name(test_name)}.patch"
        path.write_text(patch, encoding="utf-8")
        return path

    @staticmethod
    def _invalidate_execution_evidence(record: AgentTaskRecord) -> None:
        if record.execution:
            record.artifacts.setdefault("execution_history", []).append({
                "patch": record.artifacts.get("patch"), "execution": record.execution,
                "execution_workspace": record.artifacts.get("execution_workspace"),
            })
        record.execution = {}
        record.patch_guard = {}
        record.quality.pop("verification", None)
        record.artifacts.pop("case_draft_created", None)
        record.human_review["patch_reviewed"] = False
        record.human_review["patch_approved"] = False

    def _normalize_testspec(self, value: dict[str, Any]) -> dict[str, Any]:
        result = {
            "test_name": str(value.get("test_name") or "Lyra.Generated.Test"),
            "test_type": str(value.get("test_type") or "CQTest"),
            "target_module": str(value.get("target_module") or "ShooterTestsRuntime"),
            "target_behavior": str(value.get("target_behavior") or ""),
            "arrange": self._string_list(value.get("arrange")),
            "act": self._string_list(value.get("act")),
            "assert": self._string_list(value.get("assert") or value.get("assert_")),
            "source_dependencies": self._string_list(value.get("source_dependencies")),
            "similar_tests": self._string_list(value.get("similar_tests")),
            "related_source_files": self._string_list(value.get("related_source_files") or value.get("related_sources")),
            "execution_mode": str(value.get("execution_mode") or "编辑器自动化"),
            "risk": self._string_list(value.get("risk")),
            "estimated_modified_files": self._string_list(value.get("estimated_modified_files")),
            "notes": str(value.get("notes") or ""),
            "forbidden_behaviors": self._string_list(value.get("forbidden_behaviors")),
            "source_case_id": str(value.get("source_case_id") or ""),
            "requirement_refs": [
                dict(item) for item in value.get("requirement_refs", []) if isinstance(item, dict)
            ] if isinstance(value.get("requirement_refs"), list) else [],
            "environment": dict(value.get("environment") or {}) if isinstance(value.get("environment"), dict) else {},
            "oracle_contracts": [
                dict(item) for item in value.get("oracle_contracts", []) if isinstance(item, dict)
            ] if isinstance(value.get("oracle_contracts"), list) else [],
            "design_contracts": [
                dict(item) for item in value.get("design_contracts", []) if isinstance(item, dict)
            ] if isinstance(value.get("design_contracts"), list) else [],
            "requested_platforms": self._string_list(value.get("requested_platforms")),
            "recommended_runner": str(value.get("recommended_runner") or ""),
            "design_version": int(value.get("design_version") or 0),
        }
        return result

    def _reviewed_testspec_constraints(self, value: dict[str, Any]) -> list[str]:
        if not value:
            return []
        constraints: list[str] = []
        labels = {
            "test_name": "测试名称",
            "target_behavior": "测试目标",
            "arrange": "准备步骤",
            "act": "执行动作",
            "assert": "断言检查",
            "source_dependencies": "相关 Lyra 类 / 组件",
            "risk": "风险点",
            "notes": "备注",
        }
        for field, label in labels.items():
            raw_value = value.get(field)
            if field == "assert":
                raw_value = raw_value or value.get("assert_")
            if field in {"arrange", "act", "assert", "source_dependencies", "risk"}:
                items = self._string_list(raw_value)
                if items:
                    constraints.append(f"{label}：{'；'.join(items)}")
            else:
                text = str(raw_value or "").strip()
                if text:
                    constraints.append(f"{label}：{text}")
        return constraints

    def _reviewed_testspec_edits(self, current: dict[str, Any], edited: dict[str, Any]) -> dict[str, Any]:
        if not edited:
            return {}
        result: dict[str, Any] = {}
        string_fields = ["test_name", "target_behavior", "notes", "execution_mode"]
        list_fields = ["arrange", "act", "assert", "source_dependencies", "risk"]
        for field in string_fields:
            new_value = str(edited.get(field) or "").strip()
            old_value = str(current.get(field) or "").strip()
            if new_value and new_value != old_value:
                result[field] = new_value
        for field in list_fields:
            edited_raw = edited.get(field)
            current_raw = current.get(field)
            if field == "assert":
                edited_raw = edited_raw or edited.get("assert_")
                current_raw = current_raw or current.get("assert_")
            new_items = self._string_list(edited_raw)
            old_items = self._string_list(current_raw)
            if new_items and new_items != old_items:
                result[field] = new_items
        return result

    def _apply_reviewed_testspec_edits(self, generated: dict[str, Any], edited: dict[str, Any]) -> dict[str, Any]:
        if not edited:
            return generated
        result = dict(generated)
        string_fields = ["test_name", "target_behavior", "notes", "execution_mode"]
        list_fields = ["arrange", "act", "assert", "source_dependencies", "risk"]
        for field in string_fields:
            text = str(edited.get(field) or "").strip()
            if text:
                result[field] = text
        for field in list_fields:
            raw_value = edited.get(field)
            if field == "assert":
                raw_value = raw_value or edited.get("assert_")
            items = self._string_list(raw_value)
            if items:
                result[field] = items
        return result

    def _validate_testspec(self, value: dict[str, Any]) -> None:
        errors: list[str] = []
        if not str(value.get("test_name") or "").strip():
            errors.append("测试名称不能为空。")
        if not str(value.get("target_behavior") or "").strip():
            errors.append("测试目标不能为空。")

        imported_design = bool(str(value.get("source_case_id") or "").strip())
        required_lists = [
            ("arrange", "准备步骤"),
            ("act", "执行动作"),
            ("assert", "断言检查"),
        ]
        if not imported_design:
            required_lists.append(("source_dependencies", "相关 Lyra 类 / 组件"))
        for field, label in required_lists:
            field_value = value.get(field)
            if field == "assert":
                field_value = field_value or value.get("assert_")
            if not self._string_list(field_value):
                errors.append(f"{label}至少需要 1 条。")

        if not imported_design and not self._string_list(value.get("related_source_files") or value.get("related_sources")):
            errors.append("至少需要 1 个相关源码文件。")
        if value.get("design_contracts"):
            from LyraTestAgent.tools.implementation_spec import design_contracts_for_testspec
            from LyraTestAgent.tools.testspec import TestSpec

            try:
                design_contracts_for_testspec(TestSpec.from_dict(value))
            except ValueError as exc:
                errors.append(str(exc))

        if errors:
            raise RuntimeError("测试规格未通过校验：" + " ".join(errors))

    def _estimated_modified_files(self, testspec: dict[str, Any], project_root: Path) -> list[str]:
        module = str(testspec.get("target_module") or "ShooterTestsRuntime")
        leaf = self._safe_name(str(testspec.get("test_name") or "Lyra.Generated.Test")).replace(".", "_")
        matches = list(project_root.glob(f"Plugins/**/Source/{module}"))
        if matches:
            return [(matches[0] / "Private" / "Generated" / f"{leaf}.cpp").relative_to(project_root).as_posix()]
        return [f"Source/{module}/Private/Generated/{leaf}.cpp"]

    def _patch_guard_review(self, guard: dict[str, Any]) -> dict[str, Any]:
        warnings: list[str] = []
        if guard.get("business_source_modified"):
                warnings.append("代码补丁修改了 Lyra 业务源码。")
        if guard.get("unauthorized_edit"):
                warnings.append("代码补丁触及了允许策略之外的路径。")
        if guard.get("deleted_files"):
                warnings.append("代码补丁包含删除文件操作。")
        if guard.get("build_cs_edits"):
                warnings.append("代码补丁修改了 Build.cs。")
        if guard.get("placeholder_assertions"):
                warnings.append("代码补丁包含占位或必失败断言。")
        return {**guard, "warnings": warnings}

    def _run_build(
        self,
        execute: bool,
        config_path: Path | None = None,
        module: str | None = None,
        record: AgentTaskRecord | None = None,
    ) -> dict[str, Any]:
        import sys

        if str(self.workspace_root) not in sys.path:
            sys.path.insert(0, str(self.workspace_root))
        from LyraTestAgent.tools.ue_build import run_unreal_build

        timeout = self.generation_jobs.remaining_timeout(record, 3600) if record else 3600
        result = dict(
            run_unreal_build(
                config_path or self.new_agent_root / "config" / "lyra_paths.json",
                execute=execute,
                module=module,
                timeout_seconds=timeout,
            )
        )
        if record:
            self.generation_jobs.check(record)
        return result

    def _run_test(self, record: AgentTaskRecord, execute: bool, config_path: Path | None = None) -> dict[str, Any]:
        import sys

        if str(self.workspace_root) not in sys.path:
            sys.path.insert(0, str(self.workspace_root))
        from LyraTestAgent.tools.ue_test_runner import run_automation_test

        timeout = self.generation_jobs.remaining_timeout(record, 1800)
        result = dict(
            run_automation_test(
                config_path or self.new_agent_root / "config" / "lyra_paths.json",
                str(record.approved_testspec.get("test_name") or record.testspec.get("test_name")),
                execute=execute,
                patch_text=record.patch,
                similar_tests=record.grounding.get("similar_tests", []),
                execute_required_runner=True,
                timeout_seconds=timeout,
            )
        )
        self.generation_jobs.check(record)
        return result

    def _run_discovery(self, record: AgentTaskRecord, execute: bool, config_path: Path | None = None) -> dict[str, Any]:
        import sys

        if str(self.workspace_root) not in sys.path:
            sys.path.insert(0, str(self.workspace_root))
        from LyraTestAgent.tools.ue_test_runner import run_automation_discovery

        timeout = self.generation_jobs.remaining_timeout(record, 600)
        result = dict(
            run_automation_discovery(
                config_path or self.new_agent_root / "config" / "lyra_paths.json",
                str(record.approved_testspec.get("test_name") or record.testspec.get("test_name")),
                execute=execute,
                patch_text=record.patch,
                timeout_seconds=timeout,
            )
        )
        self.generation_jobs.check(record)
        return result

    def _repair_failed_execution(
        self,
        record: AgentTaskRecord,
        *,
        execute_test: bool,
        max_rounds: int,
    ) -> dict[str, Any]:
        import sys

        if str(self.workspace_root) not in sys.path:
            sys.path.insert(0, str(self.workspace_root))
        from LyraTestAgent.tools.execution_workspace import mark_execution_workspace, prepare_execution_workspace
        from LyraTestAgent.tools.patch_guard import patch_guard
        from LyraTestAgent.tools.repair_from_log import repair_patch_from_log

        symbols = self.new_agent_root / "indexes" / "lyra_symbols.jsonl"
        cqtests = self.new_agent_root / "indexes" / "cqtest_implementations.jsonl"
        current_patch = record.patch
        current_execution = record.execution
        rounds: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []
        repaired_path = ""
        for round_number in range(1, max(1, min(max_rounds, 3)) + 1):
            log_path = self._execution_failure_log(record.id, current_execution, round_number)
            if log_path is None:
                break
            from LyraTestAgent.tools.ue_log_parser import parse_unreal_log
            from LyraTestAgent.tools.execution_plan import cqtest_automation_name

            parsed_failure = parse_unreal_log(log_path, cqtest_automation_name(
                str((record.approved_testspec or record.testspec).get("test_name") or ""), current_patch))
            if any(item.get("error_type") == "EnvironmentPortConflict" for item in parsed_failure["errors"]):
                rounds.append({"round": round_number, "log": str(log_path), "passed": False,
                               "route": "execution_environment", "error": "Listener port conflict requires environment repair; test code unchanged."})
                break
            try:
                repair = repair_patch_from_log(current_patch, log_path, symbols, cqtests)
            except Exception as exc:
                try:
                    repair = self._repair_execution_with_model(record, current_patch, log_path, round_number)
                except Exception as model_exc:
                    rounds.append({"round": round_number, "log": str(log_path), "error": str(exc),
                                   "model_error": str(model_exc), "passed": False})
                    break
            if not repair.repaired:
                try:
                    repair = self._repair_execution_with_model(record, current_patch, log_path, round_number)
                except Exception as exc:
                    rounds.append({"round": round_number, "log": str(log_path), "model_error": str(exc), "passed": False})
                    break
            current_patch = repair.patch
            guard = patch_guard(current_patch)
            if guard.get("status") != "pass":
                rounds.append({"round": round_number, "log": str(log_path), "guard": guard, "passed": False})
                break
            patch_path = self._save_patch_artifact(record, f"repair{round_number}", current_patch)
            repaired_path = str(patch_path)
            workspace = prepare_execution_workspace(
                self.new_agent_root / "config" / "lyra_paths.json",
                current_patch,
                self.new_agent_root / "generated" / "execution_workspaces",
                run_id=f"{record.id}-repair{round_number}-{uuid.uuid4().hex[:8]}",
            )
            record.patch = current_patch
            record.artifacts["execution_workspace"] = workspace.to_dict()
            record.artifacts["applied_files"] = workspace.applied_files
            target_module = str(record.approved_testspec.get("target_module") or record.testspec.get("target_module") or "ShooterTestsRuntime")
            target_build = self._run_build(True, workspace.config_path, module=target_module, record=record)
            build = self._run_build(True, workspace.config_path, record=record) if execute_test and target_build.get("passed") is True else target_build
            from LyraTestAgent.tools.ue_build import assess_build_scope

            build_scope = assess_build_scope(
                target_build,
                build,
                str(record.artifacts.get("test_file") or ""),
                target_module,
            )
            if build.get("passed") is True:
                discovery = self._run_discovery(record, execute_test, workspace.config_path)
                test = (
                    self._run_test(record, True, workspace.config_path)
                    if execute_test and discovery.get("status") == "found"
                    else {"executed": False, "status": "skipped", "passed": None}
                )
            else:
                discovery = {"executed": False, "status": "skipped", "found": None}
                test = {"executed": False, "status": "skipped", "passed": None}
            current_execution = {
                "patch_sha256": __import__("hashlib").sha256(current_patch.encode()).hexdigest(),
                "target_module_build": target_build,
                "build": build,
                "build_scope": build_scope,
                "discovery": discovery,
                "test": test,
            }
            passed = build.get("passed") is True and (
                not execute_test or (discovery.get("status") == "found" and test.get("passed") is True)
            )
            mark_execution_workspace(workspace, "passed" if passed else "failed")
            round_actions = [{"round": round_number, **action} for action in repair.actions]
            actions.extend(round_actions)
            rounds.append(
                {
                    "round": round_number,
                    "log": str(log_path),
                    "actions": round_actions,
                    "workspace": workspace.to_dict(),
                    "execution": current_execution,
                    "passed": passed,
                }
            )
            if passed:
                break
        return {
            "attempted": True,
            "repair_count": len([item for item in rounds if item.get("actions")]),
            "actions": actions,
            "rounds": rounds,
            "repaired_patch": repaired_path,
            "patch_text": current_patch,
            "final_execution": current_execution,
        }

    def _repair_execution_with_model(self, record: AgentTaskRecord, patch: str, log: Path, round_number: int):
        """Regenerate through all implementation gates; never text-edit a test to pass."""
        from LyraTestAgent.tools.implementation_plan import PLAN_READY, ImplementationPlan, promote_plan_with_bindings
        from LyraTestAgent.tools.llm_client import has_llm_config
        from LyraTestAgent.tools.llm_cqtest_generator import generate_cqtest_with_llm
        from LyraTestAgent.tools.repair_from_log import RepairResult
        from LyraTestAgent.tools.testspec import TestSpec

        config = dict(self.generation_jobs.llm_config(record))
        if not has_llm_config(config):
            raise RuntimeError("No model is configured for evidence-constrained execution repair.")
        from LyraTestAgent.tools.execution_repair import execution_feedback

        approved = TestSpec.from_dict(record.approved_testspec or record.testspec)
        config["execution_feedback"] = {"round": round_number, **execution_feedback(patch, log, approved)}
        project_config = json.loads((self.new_agent_root / "config/lyra_paths.json").read_text(encoding="utf8"))
        directory = self.new_agent_root / "generated/candidates" / record.id / f"execution-repair-{round_number}"
        generated, bindings = generate_cqtest_with_llm(
            testspec=approved,
            project_root=Path(project_config["project_root"]),
            related_sources=record.grounding.get("related_sources", []),
            similar_tests=record.grounding.get("similar_tests", []),
            llm_config=config, attempt_artifact_dir=directory, implementation_plan=record.implementation_plan,
        )
        if generated.patch == patch:
            raise RuntimeError("Execution repair returned an unchanged candidate.")
        plan = promote_plan_with_bindings(ImplementationPlan.from_dict(record.implementation_plan), bindings)
        if plan.planning_status != PLAN_READY:
            raise RuntimeError("Execution repair did not resolve the implementation evidence plan.")
        from LyraTestAgent.tools.patch_guard import patch_guard

        if patch_guard(generated.patch).get("status") != "pass":
            raise RuntimeError("Execution repair failed PatchGuard.")
        record.implementation_plan = plan.to_dict()
        return RepairResult(True, generated.patch,
                            [{"type": "model_implementation_repair", "source": str(log), "artifacts": str(directory)}], {})

    def _execution_failure_log(
        self,
        task_id: str,
        execution: dict[str, Any],
        round_number: int,
    ) -> Path | None:
        build = execution.get("build", {})
        if build.get("executed") and build.get("passed") is False:
            log_dir = self.new_agent_root / "generated" / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            path = log_dir / f"{self._safe_name(task_id)}.repair{round_number}.build.log"
            path.write_text(str(build.get("stdout") or "") + "\n" + str(build.get("stderr") or ""), encoding="utf-8")
            return path
        test = execution.get("test", {})
        candidate = Path(str(test.get("log_path") or ""))
        if test.get("executed") and test.get("passed") is False and candidate.exists():
            return candidate
        runner = test.get("required_runner") if isinstance(test.get("required_runner"), dict) else {}
        candidate = Path(str(runner.get("log_path") or ""))
        return candidate if runner.get("executed") and runner.get("status") == "failed" and candidate.exists() else None

    def _write_report(self, record: AgentTaskRecord) -> str:
        import sys

        if str(self.workspace_root) not in sys.path:
            sys.path.insert(0, str(self.workspace_root))
        from LyraTestAgent.tools.report_generator import generate_report

        payload = {
            "status": record.status,
            "task": record.message,
            "testspec": record.approved_testspec or record.testspec,
            "grounding": record.grounding,
            "implementation_plan": record.implementation_plan,
            "execution": record.execution,
            "diagnosis": record.diagnosis,
            "repair": record.repair,
            "safety": record.patch_guard,
            "quality": record.quality,
            "human_review": record.human_review,
            "artifacts": record.artifacts,
        }
        report_path = generate_report(payload, self.new_agent_root / "generated" / "reports")
        payload_path = report_path.with_suffix(".json")
        payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        record.artifacts["payload_json"] = str(payload_path)
        return str(report_path)

    def _draft_from_record(self, record: AgentTaskRecord) -> TestCaseDraft:
        import sys

        if str(self.workspace_root) not in sys.path:
            sys.path.insert(0, str(self.workspace_root))
        from LyraTestAgent.tools.execution_plan import cqtest_automation_name

        testspec = record.approved_testspec or record.testspec
        name = str(testspec.get("test_name") or "Lyra.Generated.CQTest")
        automation_path = str(record.execution.get("test", {}).get("automation_name") or "")
        if not automation_path:
            automation_path = cqtest_automation_name(name, record.patch)
        run_filter = automation_path.split(".")[-1] if automation_path else self._method_name(name)
        verification = self._verification(record)
        requested_platforms = verification["requested_platforms"]
        unverified_platforms = verification["unverified_platforms"]
        tags = ["agent-generated", "cqtest", "generated"]
        tags.extend(f"{platform}-unverified" for platform in unverified_platforms)
        return TestCaseDraft(
            id=self._case_id_from_name(name) + "." + record.id[:8],
            name=name,
            framework="cqtest",
            suite=self._suite_from_automation_path(automation_path),
            description=str(testspec.get("target_behavior") or record.message),
            target_platforms=requested_platforms,
            automation_path=automation_path,
            run_filter=run_filter,
            map_name=self._map_name_from_record(record),
            tags=tags,
            status=self._draft_status(record),
            risks=list(testspec.get("risk") or []),
            validation={
                "passed": verification["catalog_ready"],
                "static_passed": record.patch_guard.get("status") == "pass",
                "errors": record.patch_guard.get("errors", []),
                "verification": verification,
                "quality": record.quality,
                "execution": record.execution,
                "implementation_plan": record.implementation_plan,
                "human_review": record.human_review,
                "unreal_implementation": {
                    "artifact_dir": str(Path(str(record.artifacts.get("patch", ""))).parent),
                    "patch": record.artifacts.get("patch"),
                    "test_file": record.artifacts.get("test_file"),
                    "report": record.artifacts.get("report"),
                },
            },
            source_task_id=record.id,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    def _draft_status(self, record: AgentTaskRecord) -> str:
        return "ready" if record.human_review.get("patch_approved") and self._ready_for_catalog(record) else "implementation_required"

    def _ready_for_catalog(self, record: AgentTaskRecord) -> bool:
        build = record.execution.get("build", {})
        discovery = record.execution.get("discovery", {})
        test = record.execution.get("test", {})
        runtime_ready = (
            record.patch_guard.get("status") == "pass"
            and not record.patch_guard.get("placeholder_assertions")
            and build.get("executed") is True
            and build.get("passed") is True
            and discovery.get("executed") is True
            and discovery.get("status") == "found"
            and test.get("executed") is True
            and test.get("passed") is True
            and test.get("status") == "passed"
        )
        return runtime_ready and self._verification(record)["catalog_ready"]

    def _verification(self, record: AgentTaskRecord) -> dict[str, Any]:
        from LyraTestAgent.tools.verification import assess_execution_verification

        return assess_execution_verification(record.execution, record.target_platforms or ["windows"])

    def refresh_execution_verification(self, task_id: str) -> AgentResponse | None:
        """Reassess saved real execution evidence after verification rule updates."""
        with self._task_lock(task_id):
            record = self._refresh_record(task_id)
            if record is None:
                return None
            if record.pending_operation or record.status in {STATE_BUILDING, STATE_RUNNING_TEST}:
                raise RuntimeError("运行中的任务不能重算执行验证。")
            previous = record.status
            test = record.execution.get("test") or {}
            if test.get("executed") is True and type(test.get("returncode")) is int and test.get("log_path"):
                from LyraTestAgent.tools.execution_plan import cqtest_automation_name
                from LyraTestAgent.tools.ue_test_runner import evaluate_automation_result

                expected = cqtest_automation_name(str((record.approved_testspec or record.testspec).get("test_name") or ""), record.patch)
                verdict = evaluate_automation_result(log_path=Path(test["log_path"]), automation_name=expected,
                                                    returncode=test["returncode"])
                record.execution["test"] = {**test, "log_verdict": verdict,
                                            "passed": verdict["passed"], "status": verdict["status"]}
            verification = self._finalize_quality(record)
            if (verification["runtime_verified"] and record.patch_guard.get("status") == "pass"
                    and record.human_review.get("patch_approved") is True
                    and previous in {STATE_COMPLETED_UNVERIFIED, STATE_FAILED, STATE_IMPLEMENTATION_BLOCKED, STATE_EXPLORATION_REQUIRED}):
                record.status = STATE_COMPLETED
                record.summary = "生成测试模块已在隔离工作树编译，Automation 发现和目标测试执行通过。"
            self._trace_step(record, "execution_verification_reassessed", "completed",
                "按实际编译范围重新核对已保存执行证据。", {"previous_status": previous, "verification": verification})
            record.artifacts["report"] = self._write_report(record)
            return self._response(record, record.summary, [])

    def _finalize_quality(self, record: AgentTaskRecord) -> dict[str, Any]:
        verification = self._verification(record)
        record.execution["verification"] = verification
        record.quality["verification"] = verification
        issues = [str(item) for item in record.quality.get("issues", []) or []]
        issues = [item for item in issues if not item.startswith("执行验证：")]
        if not verification["runtime_verified"]:
            issues.append("执行验证：尚未通过真实 Automation Test，当前产物只能视为未验证草稿。")
        if verification["unverified_platforms"]:
            issues.append("执行验证：以下目标平台尚未验证：" + "、".join(verification["unverified_platforms"]))
        if not verification["mutation_verified"]:
            issues.append("执行验证：尚未通过 mutation 验证，不能证明测试能捕获目标回归。")
        record.quality["issues"] = list(dict.fromkeys(issues))
        return verification

    @staticmethod
    def _record_execution_stage_metrics(
        record: AgentTaskRecord,
        build: dict[str, Any],
        discovery: dict[str, Any],
        test: dict[str, Any],
    ) -> None:
        command = build.get("command") or []
        raw_platform = str(command[2]).lower() if isinstance(command, list) and len(command) > 2 else ""
        platform = "windows" if "win" in raw_platform else "android" if "android" in raw_platform else "unknown"
        outcomes = {
            "build": "skipped" if build.get("executed") is not True else "passed" if build.get("passed") is True else "failed",
            "discovery": "skipped" if discovery.get("executed") is not True else "passed" if discovery.get("status") == "found" else "failed",
            "runtime": "skipped" if test.get("executed") is not True else "passed" if test.get("passed") is True else "failed",
        }
        record.quality["pipeline_stage_outcomes"] = {"platform": platform, **outcomes}
        for stage, outcome in outcomes.items():
            runtime_metrics.increment(
                "lyra_case_pipeline_stage_total", stage=stage, platform=platform, outcome=outcome,
            )

    def _record_exploration_probe_results(self, record: AgentTaskRecord) -> set[str]:
        if not record.implementation_plan or not isinstance(record.implementation_plan.get("exploration"), dict):
            return set()
        exploration = record.implementation_plan.get("exploration") or {}
        if not exploration:
            return set()
        from LyraTestAgent.tools.exploration import (
            exploration_budget_exhausted,
            persist_exploration,
            record_exploration_attempt,
        )
        from LyraTestAgent.tools.implementation_plan import ImplementationPlan

        plan = ImplementationPlan.from_dict(record.implementation_plan)
        exhausted: set[str] = set()
        probes = (
            ("compile_probe", record.execution.get("build")),
            ("runtime_probe", record.execution.get("test")),
        )
        for stage, raw in probes:
            if not isinstance(raw, dict) or raw.get("executed") is not True:
                continue
            passed = raw.get("passed") is True and (stage != "runtime_probe" or raw.get("status") == "passed")
            plan = record_exploration_attempt(
                plan,
                stage=stage,
                status="validated" if passed else "rejected",
                summary=(
                    f"{stage} 通过。"
                    if passed
                    else f"{stage} 失败：" + "; ".join(str(item) for item in raw.get("errors", []) or [])
                ),
                diagnostics=raw,
            )
            if not passed and exploration_budget_exhausted(plan, stage):
                exhausted.add(stage)
                plan = record_exploration_attempt(
                    plan,
                    stage=stage,
                    status="exhausted",
                    summary=f"{stage} 预算已耗尽。",
                )
        record.implementation_plan = plan.to_dict()
        exploration_dir = self.new_agent_root / "generated" / "exploration" / record.id
        record.artifacts["exploration"] = persist_exploration(plan, exploration_dir)
        return exhausted

    @staticmethod
    def _passed_requirement_ids(result: dict[str, Any]) -> set[str]:
        raw = result.get("requirement_results") if isinstance(result, dict) else None
        if isinstance(raw, dict):
            return {
                str(requirement_id)
                for requirement_id, value in raw.items()
                if (value.get("passed") is True if isinstance(value, dict) else value is True)
            }
        if not isinstance(raw, list):
            return set()
        return {
            str(item.get("requirement_id") or "")
            for item in raw
            if isinstance(item, dict) and item.get("passed") is True and item.get("requirement_id")
        }

    def _map_name_from_record(self, record: AgentTaskRecord) -> str:
        level_names = list(dict.fromkeys(re.findall(r"\bL_[A-Za-z0-9_]+\b", record.patch)))
        similar_tests = record.grounding.get("similar_tests", [])
        reference_maps = [
            str(item.get("map_name") or "")
            for item in similar_tests
            if isinstance(item, dict) and item.get("map_name")
        ]
        for level_name in level_names:
            matched = next((map_name for map_name in reference_maps if level_name in map_name), "")
            if matched:
                return matched
        if level_names:
            return level_names[0]
        return reference_maps[0] if reference_maps else ""

    def _promote_draft_to_catalog(self, draft: TestCaseDraft) -> dict[str, Any] | None:
        if self.catalog_service is None:
            return None
        from app.services.catalog import TestCaseCreate

        payload = TestCaseCreate(
            id=draft.id,
            name=draft.name,
            framework=draft.framework,
            suite=draft.suite,
            description=draft.description,
            target_platforms=draft.target_platforms,
            automation_path=draft.automation_path,
            run_filter=draft.run_filter,
            map_name=draft.map_name,
            tags=draft.tags,
            status="ready",
            priority=draft.priority,
            skip_reason="",
            assumptions=draft.risks,
            category_id=self._category_from_draft(draft),
        )
        return self.catalog_service.create_case(payload, replace=True)

    def _case_id_from_name(self, name: str) -> str:
        leaf = self._safe_name(name).replace(".", "_").lower()
        return "lyra.cqtest.generated." + (leaf or uuid.uuid4().hex[:8])

    def _method_name(self, name: str) -> str:
        from LyraTestAgent.tools.cqtest_generator import _method_name

        return _method_name(name)

    def _suite_from_automation_path(self, automation_path: str) -> str:
        prefix = "Project.CQTest."
        if not automation_path.startswith(prefix):
            return "ShooterTests.Generated"
        parts = automation_path[len(prefix) :].split(".")
        if len(parts) <= 2:
            return "ShooterTests.Generated"
        return ".".join(parts[:-2])

    def _category_from_draft(self, draft: TestCaseDraft) -> str:
        text = " ".join([draft.name, draft.description, draft.automation_path, " ".join(draft.tags)]).lower()
        if any(term in text for term in ["network", "server", "client", "联机"]):
            return "network"
        return "functional"

    def _response(
        self,
        record: AgentTaskRecord,
        message: str,
        tool_calls: list[dict[str, Any]],
        *,
        persist: bool = True,
    ) -> AgentResponse:
        if persist:
            self.generation_jobs.check(record)
            record.record_version = self._store.save(
                record.id,
                record.updated_at,
                self._persistable_record(record),
                expected_version=record.record_version,
                queue_lease=self.generation_jobs.lease(record),
            )
        truthful_calls = self._truthful_tool_calls(record, tool_calls)
        return AgentResponse(task=self._task(record), message=message, plan=self._plan(record), tool_calls=truthful_calls)

    def _truthful_tool_calls(
        self,
        record: AgentTaskRecord,
        requested_calls: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Derive UI tool states from durable workflow evidence, not the final task state."""
        if not record.workflow_trace:
            return requested_calls
        trace_by_name = {
            str(step.get("name") or ""): str(step.get("status") or "")
            for step in record.workflow_trace
        }
        trace_names = {
            "test_retriever": ("retrieve_similar_tests",),
            "symbol_lookup": ("search_related_sources",),
            "context_builder": ("build_planner_context",),
            "generate_testspec": ("plan_testspec", "guardrail_review"),
            "implementation_plan": ("implementation_plan",),
            "exploration": ("llm_new_implementation",),
            "cqtest_generator": ("generate_cqtest", "llm_new_implementation"),
            "patch_guard": ("patch_guard",),
        }

        def normalized_status(status: str) -> str:
            value = status.lower()
            if value in {"completed", "complete", "pass", "passed", "executable", "success", "succeeded"}:
                return "completed"
            if value in {"failed", "fail", "blocked", "rejected", "draft", "error"}:
                return "failed"
            return "pending"

        calls: list[dict[str, Any]] = []
        for call in requested_calls:
            item = dict(call)
            statuses = [
                normalized_status(trace_by_name[name])
                for name in trace_names.get(str(call.get("tool_name") or ""), ())
                if name in trace_by_name
            ]
            if "failed" in statuses:
                item["status"] = "failed"
            elif "completed" in statuses:
                item["status"] = "completed"
            else:
                item["status"] = "pending"
            calls.append(item)

        failure_states = {
            STATE_FAILED,
            STATE_IMPLEMENTATION_BLOCKED,
            STATE_IMPLEMENTATION_DRAFT,
            STATE_CAPABILITY_GAP,
        }
        if record.status in failure_states and not any(call["status"] == "failed" for call in calls):
            pending_index = next(
                (index for index, call in enumerate(calls) if call["status"] == "pending"),
                len(calls) - 1,
            )
            if pending_index >= 0:
                calls[pending_index]["status"] = "failed"
        return calls

    def _record_from_payload(self, value: dict[str, Any]) -> AgentTaskRecord:
        fields = AgentTaskRecord.__dataclass_fields__
        filtered = {key: item for key, item in value.items() if key in fields}
        return AgentTaskRecord(**filtered)

    def _latest_payload(self, value: dict[str, Any]) -> dict[str, Any]:
        task_id = str(value.get("id") or "")
        if not task_id:
            return value
        checkpoint = self._store.load_latest_checkpoint(task_id)
        if not checkpoint or not isinstance(checkpoint.get("payload"), dict):
            return value
        checkpoint_payload = dict(checkpoint["payload"])
        stored_trace = value.get("workflow_trace") if isinstance(value.get("workflow_trace"), list) else []
        checkpoint_trace = checkpoint_payload.get("workflow_trace") if isinstance(checkpoint_payload.get("workflow_trace"), list) else []
        if len(checkpoint_trace) <= len(stored_trace):
            return value
        checkpoint_payload["record_version"] = int(value.get("record_version") or 0)
        return checkpoint_payload

    def _recover_record(self, record: AgentTaskRecord) -> AgentTaskRecord:
        recovery_states = {
            STATE_TESTSPEC_GENERATING: STATE_CREATED,
            STATE_EVIDENCE_PLANNING: STATE_TESTSPEC_APPROVED,
            STATE_EXPLORING: STATE_EXPLORATION_REQUIRED,
            STATE_CODE_GENERATING: STATE_TESTSPEC_APPROVED,
            STATE_BUILDING: STATE_PATCH_REVIEW_REQUIRED,
            STATE_RUNNING_TEST: STATE_PATCH_REVIEW_REQUIRED,
        }
        recovered = recovery_states.get(record.status)
        if recovered:
            previous = record.status
            record.status = recovered
            record.summary = f"服务重启时任务停留在 {previous}，已恢复到安全检查点 {recovered}。"
            record.updated_at = self._now()
            record.workflow_trace.append(
                {
                    "name": "recover_after_restart",
                    "status": "completed",
                    "summary": record.summary,
                    "timestamp": record.updated_at,
                    "data": {"previous_status": previous, "recovered_status": recovered},
                }
            )
            record.record_version = self._store.save(
                record.id,
                record.updated_at,
                self._persistable_record(record),
                expected_version=record.record_version,
            )
        return record

    def _persistable_record(self, record: AgentTaskRecord) -> dict[str, Any]:
        return self._redact_secrets(dict(record.__dict__))

    def _redact_secrets(self, value: Any) -> Any:
        if isinstance(value, dict):
            result: dict[str, Any] = {}
            for key, item in value.items():
                normalized = str(key).lower().replace("-", "_")
                if normalized in {"api_key", "apikey", "password", "access_token", "refresh_token", "secret"}:
                    result[key] = ""
                else:
                    result[key] = self._redact_secrets(item)
            return result
        if isinstance(value, list):
            return [self._redact_secrets(item) for item in value]
        return value

    def _task(self, record: AgentTaskRecord) -> AgentTask:
        return AgentTask(
            id=record.id,
            task_type=record.task_type,
            message=record.message,
            status=record.status,
            created_at=record.created_at,
            updated_at=record.updated_at,
            summary=record.summary,
            result={
                "generation_policy": dict(record.context.get("generation_policy") or {}),
                "implementation_profile": dict((record.context.get("test_design") or {}).get("implementation_profile") or {}),
                "source_design": dict(record.context.get("test_design") or {}),
                "pending_operation": {key: value for key, value in record.pending_operation.items() if key != "arguments"},
                "testspec": record.testspec,
                "approved_testspec": record.approved_testspec,
                "grounding": record.grounding,
                "implementation_plan": record.implementation_plan,
                "patch": record.patch,
                "patch_guard": record.patch_guard,
                "modified_files": record.modified_files,
                "execution": record.execution,
                "diagnosis": record.diagnosis,
                "repair": record.repair,
                "quality": record.quality,
                "artifacts": record.artifacts,
                "workflow_trace": record.workflow_trace,
                "human_review": record.human_review,
            },
        )

    def _plan(self, record: AgentTaskRecord) -> list[dict[str, Any]]:
        order = [
            STATE_CREATED,
            STATE_TESTSPEC_GENERATING,
            STATE_TESTSPEC_REVIEW_REQUIRED,
            STATE_TESTSPEC_APPROVED,
            STATE_EVIDENCE_PLANNING,
            STATE_EXPLORATION_REQUIRED,
            STATE_EXPLORING,
            STATE_PLAN_READY,
            STATE_CAPABILITY_GAP,
            STATE_CODE_GENERATING,
            STATE_IMPLEMENTATION_DRAFT,
            STATE_IMPLEMENTATION_BLOCKED,
            STATE_PATCH_REVIEW_REQUIRED,
            STATE_PATCH_APPROVED,
            STATE_BUILDING,
            STATE_RUNNING_TEST,
            STATE_COMPLETED_UNVERIFIED,
            STATE_COMPLETED,
        ]
        current_index = order.index(record.status) if record.status in order else -1
        return [
            {
                "name": state,
                "status": "completed" if index < current_index else "active" if index == current_index else "pending",
            }
            for index, state in enumerate(order)
        ]

    def _tool_calls(self, status: str, until: str = "patch_guard") -> list[dict[str, Any]]:
        calls = [
            {"tool_name": "test_retriever", "status": status, "permission": "read_only"},
            {"tool_name": "symbol_lookup", "status": status, "permission": "read_only"},
            {"tool_name": "context_builder", "status": status, "permission": "read_only"},
            {"tool_name": "generate_testspec", "status": status, "permission": "read_only"},
        ]
        if until != "generate_testspec":
            calls.append({"tool_name": "implementation_plan", "status": status, "permission": "read_only"})
            calls.append({"tool_name": "exploration", "status": status, "permission": "read_only"})
            calls.extend(
                [
                    {"tool_name": "cqtest_generator", "status": status, "permission": "write_patch"},
                    {"tool_name": "patch_guard", "status": status, "permission": "read_write_guarded"},
                ]
            )
        return calls

    def _string_list(self, value: Any) -> list[str]:
        if isinstance(value, str):
            return [line.strip() for line in value.splitlines() if line.strip()]
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    def _normalize_platforms(self, values: list[str]) -> list[str]:
        aliases = {"win64": "windows", "windows_server": "windows", "android_device": "android"}
        normalized: list[str] = []
        for value in values or ["windows"]:
            platform = aliases.get(str(value).strip().lower(), str(value).strip().lower())
            if platform and platform not in normalized:
                normalized.append(platform)
        return normalized or ["windows"]

    def _safe_name(self, value: str) -> str:
        return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value).strip("_") or "GeneratedCQTest"

    def _trace_step(
        self,
        record: AgentTaskRecord,
        name: str,
        status: str,
        summary: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.generation_jobs.check(record)
        record.operation_step += 1
        trace = {
            "name": name,
            "status": status,
            "summary": summary,
            "timestamp": self._now(),
            "data": data or {},
            "operation_id": record.operation_id,
            "operation_step": record.operation_step,
        }
        record.workflow_trace.append(trace)
        record.updated_at = str(trace["timestamp"])
        digest = hashlib.sha256(
            json.dumps(data or {}, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16]
        idempotency_key = f"{record.operation_id or record.id}:{record.operation_step}:{name}:{status}:{digest}"
        self._store.append_checkpoint(
            record.id,
            step_name=name,
            status=status,
            idempotency_key=idempotency_key,
            payload=self._persistable_record(record),
            queue_lease=self.generation_jobs.lease(record),
        )
        record.record_version = self._store.save(
            record.id,
            record.updated_at,
            self._persistable_record(record),
            expected_version=record.record_version,
            queue_lease=self.generation_jobs.lease(record),
        )

    def _task_lock(self, task_id: str) -> threading.RLock:
        return self._record_locks.setdefault(task_id, threading.RLock())

    @staticmethod
    def _start_operation(record: AgentTaskRecord) -> None:
        if record.pending_operation:
            record.operation_id = str(record.pending_operation["operation_id"])
            return
        record.operation_id = str(uuid.uuid4())
        record.operation_step = 0

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _dump_model(self, value: Any) -> dict[str, Any]:
        if hasattr(value, "model_dump"):
            return value.model_dump()
        if hasattr(value, "dict"):
            return value.dict()
        return dict(value)
