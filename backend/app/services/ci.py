from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape

from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from app.config import get_unreal_project_config
from app.database import Database, DatabaseConnection, DatabaseRow
from app.services.automation import PerformanceTool
from app.services.catalog import TestCatalogService, TestCaseRunCreate
from app.services.execution_queue import (
    ExecutionCancelled,
    ExecutionContext,
    PersistentExecutionQueue,
)
from app.services.run_manifest import RunArtifactStore


CiPipelineStatus = Literal["dry_run", "queued", "running", "passed", "failed", "canceled"]


class CiPipelineCancelled(Exception):
    pass


class CiQualityGate(BaseModel):
    max_failed_cases: int = Field(default=0, ge=0)
    max_skipped_cases: int | None = Field(default=None, ge=0)
    minimum_pass_rate: float = Field(default=100.0, ge=0, le=100)
    require_tests: bool = False
    minimum_average_fps: float | None = Field(default=None, ge=0)
    maximum_p95_frame_time_ms: float | None = Field(default=None, ge=0)
    maximum_memory_mb: float | None = Field(default=None, ge=0)
    require_performance_samples: bool = False
    require_visual_analysis: bool = False
    max_visual_failures: int = Field(default=0, ge=0)
    block_on_visual_review: bool = False
    visual_timeout_seconds: int = Field(default=120, ge=1, le=3600)


class CiTestPlanUpsert(BaseModel):
    id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    case_ids: list[str] = Field(default_factory=list)
    quality_gate: CiQualityGate = Field(default_factory=CiQualityGate)


class CiArtifact(BaseModel):
    path: str = ""
    version: str = ""
    build_number: str = ""
    sha256: str = ""


class CiPipelineCreate(BaseModel):
    provider: str = Field(default="generic", min_length=1, max_length=50)
    external_id: str = Field(min_length=1, max_length=200)
    repository: str = Field(default="", max_length=500)
    branch: str = Field(default="", max_length=200)
    commit_sha: str = Field(default="", max_length=100)
    commit_message: str = Field(default="", max_length=1000)
    author: str = Field(default="", max_length=200)
    artifact: CiArtifact | None = None
    test_plan: str = Field(default="manual-selection", max_length=100)
    case_ids: list[str] = Field(default_factory=list)
    device_id: str = "demo-device-001"
    device_selector: dict[str, Any] | None = None
    target_platform: Literal["android", "windows", "windows_client", "windows_server"] = "android"
    package_name: str = Field(
        default_factory=lambda: get_unreal_project_config().package_name
    )
    performance_tool: PerformanceTool = "csv_profiler"
    install_policy: Literal["never", "if_missing", "replace"] = "never"
    deploy_artifact: bool = False
    execute: bool = False
    fail_on_skipped: bool = False
    quality_gate: CiQualityGate | None = None
    timeout_seconds: int = Field(default=1800, ge=10, le=21600)


class CiPipelineService:
    """Small CI adapter around the existing test catalog.

    CI records live in their own tables and do not change the behavior or schema of
    existing test-case APIs. Real execution is opt-in through ``execute=true``.
    """

    TERMINAL_RUN_STATUSES = {"passed", "failed", "skipped", "canceled"}

    def __init__(
        self,
        catalog_service: TestCatalogService,
        db_path: Path | None = None,
        poll_interval_seconds: float = 0.5,
        job_queue: PersistentExecutionQueue | None = None,
        artifact_root: Path | None = None,
        visual_inspection_service: Any | None = None,
        terminal_result_sink: Any | None = None,
        initialize_plans: bool = True,
    ) -> None:
        self.catalog_service = catalog_service
        self.db_path = db_path or catalog_service.db_path
        catalog_database = getattr(catalog_service, "database", None)
        self.database = Database.for_sqlite(self.db_path) if db_path is not None else catalog_database
        if self.database is None:
            self.database = Database.for_sqlite(self.db_path)
        self.poll_interval_seconds = poll_interval_seconds
        self.job_queue = job_queue
        self.visual_inspection_service = visual_inspection_service
        self.terminal_result_sink = terminal_result_sink
        self.artifacts = RunArtifactStore(artifact_root or self.db_path.parent / "runs")
        # Pipelines targeting the same device are serialized; different devices
        # can run concurrently. The database lease also protects multi-process use.
        self._execution_locks: dict[str, threading.Lock] = {}
        self._execution_locks_guard = threading.Lock()
        self._background_threads: set[threading.Thread] = set()
        self._background_threads_guard = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        if initialize_plans:
            self._seed_default_test_plans()

    def create_pipeline(self, payload: CiPipelineCreate, background: bool = True) -> dict:
        existing = self._get_by_external_id(payload.provider, payload.external_id)
        if existing is not None:
            return {**existing, "idempotent_replay": True}

        payload = self._resolve_test_plan(payload)
        if (
            payload.target_platform == "android"
            and getattr(self.catalog_service, "node_registry", None) is not None
            and (payload.device_id == "auto" or payload.device_selector)
        ):
            selected = self.catalog_service.node_registry.select_device(payload.device_selector)
            payload = payload.model_copy(update={"device_id": selected["id"]})
        self._validate_payload(payload)
        pipeline_id = str(uuid.uuid4())
        now = self._now()
        status: CiPipelineStatus = "queued" if payload.execute else "dry_run"
        summary = (
            "Pipeline queued for test execution."
            if payload.execute
            else "CI request validated. Set execute=true to run selected test cases."
        )
        artifact = payload.artifact or CiArtifact()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ci_pipelines (
                  id, provider, external_id, repository, branch, commit_sha,
                  commit_message, author, artifact_path, artifact_version,
                  artifact_build_number, artifact_sha256, test_plan, case_ids,
                  run_ids, device_id, target_platform, package_name,
                  performance_tool, install_policy, execute_requested,
                  fail_on_skipped, timeout_seconds, status, summary,
                  created_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    pipeline_id,
                    payload.provider,
                    payload.external_id,
                    payload.repository,
                    payload.branch,
                    payload.commit_sha,
                    payload.commit_message,
                    payload.author,
                    artifact.path,
                    artifact.version,
                    artifact.build_number,
                    artifact.sha256.lower(),
                    payload.test_plan,
                    json.dumps(payload.case_ids, ensure_ascii=False),
                    "[]",
                    payload.device_id,
                    payload.target_platform,
                    payload.package_name,
                    payload.performance_tool,
                    payload.install_policy,
                    int(payload.execute),
                    int(payload.fail_on_skipped),
                    payload.timeout_seconds,
                    status,
                    summary,
                    now,
                    now if not payload.execute else None,
                ),
            )
            conn.execute(
                """
                UPDATE ci_pipelines
                SET deploy_requested = ?, deployment_status = ?
                WHERE id = ?
                """,
                (
                    int(payload.deploy_artifact),
                    "pending" if payload.deploy_artifact and payload.execute else (
                        "planned" if payload.deploy_artifact else "not_requested"
                    ),
                    pipeline_id,
                ),
            )
            quality_gate = payload.quality_gate or CiQualityGate(
                max_skipped_cases=0 if payload.fail_on_skipped else None
            )
            conn.execute(
                """
                UPDATE ci_pipelines
                SET quality_gate = ?, gate_result = '{}', cancel_requested = 0
                WHERE id = ?
                """,
                (quality_gate.model_dump_json(), pipeline_id),
            )
        self._create_stages(
            pipeline_id,
            deploy_requested=payload.deploy_artifact,
            execute_requested=payload.execute,
        )
        manifest_path = self._write_manifest(pipeline_id, payload)
        self._update_pipeline(pipeline_id, manifest_path=str(manifest_path))

        if payload.execute:
            if background and self.job_queue is not None:
                try:
                    self.job_queue.enqueue(
                        "ci_pipeline",
                        {
                            "pipeline_id": pipeline_id,
                            "request": payload.model_dump(mode="json"),
                        },
                        job_key=self._execution_job_key(pipeline_id),
                        # Coordinators have a dedicated worker pool. Scope their
                        # lease by device so independent devices can progress in
                        # parallel without allowing two pipelines on one device.
                        target_platform="coordinator",
                        target_id=f"ci:{payload.device_id}",
                        priority=60,
                        max_attempts=1,
                    )
                except Exception as exc:
                    self._update_pipeline(
                        pipeline_id,
                        status="failed",
                        summary=f"Failed to enqueue CI pipeline: {exc}",
                        finished_at=self._now(),
                    )
                    self._fail_active_stage(pipeline_id, str(exc))
                    self._skip_pending_stages(pipeline_id, "CI queue submission failed.")
                    raise
            elif background:
                self._start_background_pipeline(pipeline_id, payload)
            else:
                self._execute_pipeline(pipeline_id, payload)
        pipeline = self.get_pipeline(pipeline_id)
        assert pipeline is not None
        return pipeline

    def close(self, timeout_seconds: float = 5.0) -> None:
        """Wait for local background pipelines and release database resources."""
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while True:
            with self._background_threads_guard:
                threads = list(self._background_threads)
            if not threads:
                break
            for thread in threads:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                thread.join(remaining)
            if time.monotonic() >= deadline:
                break
        self.database.engine.dispose()

    def _start_background_pipeline(
        self, pipeline_id: str, payload: CiPipelineCreate
    ) -> None:
        def run() -> None:
            try:
                self._execute_pipeline(pipeline_id, payload)
            finally:
                with self._background_threads_guard:
                    self._background_threads.discard(thread)

        thread = threading.Thread(
            target=run,
            name=f"ci-pipeline-{pipeline_id}",
            daemon=True,
        )
        with self._background_threads_guard:
            self._background_threads.add(thread)
        thread.start()

    def list_pipelines(self, page: int = 1, page_size: int = 20) -> dict:
        page = max(1, page)
        page_size = max(1, min(page_size, 100))
        offset = (page - 1) * page_size
        with self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM ci_pipelines").fetchone()[0])
            rows = conn.execute(
                """
                SELECT * FROM ci_pipelines
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (page_size, offset),
            ).fetchall()
        return {
            "items": [self._enrich_pipeline(self._pipeline_from_row(row)) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        }

    def summary(self) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN status = 'passed' THEN 1 ELSE 0 END) AS passed,
                       SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                       SUM(CASE WHEN status = 'canceled' THEN 1 ELSE 0 END) AS canceled,
                       SUM(CASE WHEN status IN ('queued', 'running') THEN 1 ELSE 0 END) AS active
                FROM ci_pipelines
                """
            ).fetchone()
            leases = int(conn.execute("SELECT COUNT(*) FROM ci_device_leases").fetchone()[0])
        total = int(row["total"] or 0)
        passed = int(row["passed"] or 0)
        failed = int(row["failed"] or 0)
        return {
            "total": total,
            "passed": passed,
            "failed": failed,
            "canceled": int(row["canceled"] or 0),
            "active": int(row["active"] or 0),
            "device_leases": leases,
            "pass_rate": round((passed / (passed + failed)) * 100, 2)
            if passed + failed
            else 0,
        }

    def get_pipeline(self, pipeline_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ci_pipelines WHERE id = ?", (pipeline_id,)
            ).fetchone()
        return self._enrich_pipeline(self._pipeline_from_row(row)) if row else None

    def list_test_plans(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ci_test_plans ORDER BY name ASC"
            ).fetchall()
        return [self._test_plan_from_row(row) for row in rows]

    def get_test_plan(self, plan_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ci_test_plans WHERE id = ?", (plan_id,)
            ).fetchone()
        return self._test_plan_from_row(row) if row else None

    def upsert_test_plan(self, payload: CiTestPlanUpsert) -> dict:
        missing = [case_id for case_id in payload.case_ids if self.catalog_service.get_case(case_id) is None]
        if missing:
            raise ValueError(f"Unknown test case(s): {', '.join(missing)}")
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ci_test_plans (
                  id, name, description, case_ids, quality_gate, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  name = excluded.name,
                  description = excluded.description,
                  case_ids = excluded.case_ids,
                  quality_gate = excluded.quality_gate,
                  updated_at = excluded.updated_at
                """,
                (
                    payload.id,
                    payload.name,
                    payload.description,
                    json.dumps(payload.case_ids, ensure_ascii=False),
                    payload.quality_gate.model_dump_json(),
                    now,
                    now,
                ),
            )
        plan = self.get_test_plan(payload.id)
        assert plan is not None
        return plan

    def delete_test_plan(self, plan_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM ci_test_plans WHERE id = ?", (plan_id,))
        return cursor.rowcount > 0

    def _seed_default_test_plans(self) -> None:
        if not hasattr(self.catalog_service, "list_cases"):
            return
        if self.get_test_plan("android-smoke") is not None:
            return
        cases = self.catalog_service.list_cases(
            category_id="smoke", status="ready", target_platform="android"
        )
        if not cases:
            cases = [
                case
                for case in self.catalog_service.list_cases(
                    status="ready", target_platform="android"
                )
                if "smoke" in (case.get("tags") or [])
            ]
        case_ids = [case["id"] for case in cases]
        if not case_ids:
            return
        self.upsert_test_plan(
            CiTestPlanUpsert(
                id="android-smoke",
                name="Android 冒烟测试",
                description="每次 Android 构建完成后执行的快速质量门禁。",
                case_ids=case_ids,
                quality_gate=CiQualityGate(
                    max_failed_cases=0,
                    max_skipped_cases=0,
                    minimum_pass_rate=100,
                    require_tests=True,
                ),
            )
        )

    def request_cancel(self, pipeline_id: str) -> dict | None:
        pipeline = self.get_pipeline(pipeline_id)
        if pipeline is None:
            return None
        if pipeline["status"] in {"passed", "failed", "canceled", "dry_run"}:
            return pipeline
        if self.job_queue is not None:
            job = self.job_queue.get_by_key(self._execution_job_key(pipeline_id))
            if job is not None:
                self.job_queue.request_cancel(job["id"])
        now = self._now()
        if pipeline["status"] == "queued":
            self._update_pipeline(
                pipeline_id,
                cancel_requested=1,
                status="canceled",
                summary="Pipeline canceled before execution started.",
                finished_at=now,
            )
            self._skip_pending_stages(pipeline_id, "Pipeline canceled.")
        else:
            self._cancel_active_case_runs(pipeline.get("run_ids") or [])
            self._update_pipeline(
                pipeline_id,
                cancel_requested=1,
                summary="Cancellation requested for the pipeline and its active test case.",
            )
        return self.get_pipeline(pipeline_id)

    def _cancel_active_case_runs(self, run_ids: list[str]) -> None:
        if self.job_queue is None:
            return
        for run_id in run_ids:
            run = self.catalog_service.get_run(run_id)
            if run is None or run.get("status") not in {"queued", "running"}:
                continue
            job = self.job_queue.get_by_key(f"test-case-run:{run_id}")
            if job is not None:
                self.job_queue.request_cancel(job["id"])
            self.catalog_service.mark_run_canceled(run_id)

    def retry_pipeline(self, pipeline_id: str, background: bool = True) -> dict | None:
        pipeline = self.get_pipeline(pipeline_id)
        if pipeline is None:
            return None
        if pipeline["status"] in {"queued", "running"}:
            raise ValueError("An active CI pipeline cannot be retried.")
        artifact_data = pipeline.get("artifact") or {}
        artifact = CiArtifact(**artifact_data) if artifact_data.get("path") else None
        payload = CiPipelineCreate(
            provider=pipeline["provider"],
            external_id=f'{pipeline["external_id"]}-retry-{uuid.uuid4().hex[:8]}',
            repository=pipeline["repository"],
            branch=pipeline["branch"],
            commit_sha=pipeline["commit_sha"],
            commit_message=pipeline["commit_message"],
            author=pipeline["author"],
            artifact=artifact,
            test_plan="manual-selection",
            case_ids=pipeline["case_ids"],
            device_id=pipeline["device_id"],
            target_platform=pipeline["target_platform"],
            package_name=pipeline["package_name"],
            performance_tool=pipeline["performance_tool"],
            install_policy=pipeline["install_policy"],
            deploy_artifact=pipeline["deploy_requested"],
            execute=pipeline["execute_requested"],
            quality_gate=CiQualityGate(**pipeline["quality_gate"]),
            timeout_seconds=pipeline["timeout_seconds"],
        )
        return self.create_pipeline(payload, background=background)

    def list_device_leases(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT device_id, pipeline_id, acquired_at FROM ci_device_leases ORDER BY acquired_at"
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def verify_webhook_signature(raw_body: bytes, signature: str | None) -> bool:
        secret = os.getenv("CI_WEBHOOK_SECRET", "").strip()
        if not secret or not signature:
            return False
        expected = "sha256=" + hmac.new(
            secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature.strip())

    def junit_report(self, pipeline_id: str) -> str | None:
        pipeline = self.get_pipeline(pipeline_id)
        if pipeline is None:
            return None
        runs = [
            run
            for run_id in pipeline["run_ids"]
            if (run := self.catalog_service.get_run(run_id)) is not None
        ]
        failures = sum(run["status"] == "failed" for run in runs)
        skipped = sum(run["status"] == "skipped" for run in runs)
        errors = sum(run["status"] == "canceled" for run in runs)
        junit_cases = [self._junit_case(run) for run in runs]
        gate_result = pipeline.get("gate_result") or {}
        if gate_result and gate_result.get("passed") is False:
            message = xml_escape(str(gate_result.get("summary") or "Quality gate failed"))
            junit_cases.append(
                '  <testcase classname="ci.quality_gate" name="Multi-dimensional quality gate">\n'
                f'    <failure message="{message}">{message}</failure>\n'
                "  </testcase>"
            )
            failures += 1
        cases = "\n".join(junit_cases)
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuite name="CI {xml_escape(pipeline["external_id"])}" tests="{len(junit_cases)}" '
            f'failures="{failures}" skipped="{skipped}" errors="{errors}" '
            f'timestamp="{xml_escape(pipeline["created_at"])}">\n'
            "  <properties>\n"
            f'    <property name="pipeline_id" value="{xml_escape(pipeline_id)}" />\n'
            f'    <property name="git_commit" value="{xml_escape(pipeline.get("commit_sha") or "")}" />\n'
            f'    <property name="device_id" value="{xml_escape(pipeline.get("device_id") or "")}" />\n'
            f'    <property name="manifest_path" value="{xml_escape(pipeline.get("manifest_path") or "")}" />\n'
            "  </properties>\n"
            f"{cases}\n"
            "</testsuite>\n"
        )

    def _execute_pipeline(self, pipeline_id: str, payload: CiPipelineCreate) -> None:
        with self._device_execution_lock(payload.device_id):
            self._execute_pipeline_serial(pipeline_id, payload)

    def execute_pipeline_job(
        self, payload: dict, context: ExecutionContext
    ) -> dict:
        pipeline_id = str(payload.get("pipeline_id") or "")
        if not pipeline_id:
            raise ValueError("CI execution payload is missing pipeline_id")
        request = CiPipelineCreate.model_validate(payload.get("request") or {})
        context.raise_if_cancelled()
        with self._device_execution_lock(request.device_id):
            self._execute_pipeline_serial(pipeline_id, request, context=context)
        pipeline = self.get_pipeline(pipeline_id)
        if pipeline is None:
            raise RuntimeError(f"CI pipeline disappeared during execution: {pipeline_id}")
        if pipeline["status"] == "canceled":
            raise ExecutionCancelled(f"CI pipeline was canceled: {pipeline_id}")
        if pipeline["status"] != "passed":
            raise RuntimeError(pipeline["summary"])
        return {"pipeline_id": pipeline_id, "status": pipeline["status"]}

    def _device_execution_lock(self, device_id: str) -> threading.Lock:
        with self._execution_locks_guard:
            return self._execution_locks.setdefault(device_id, threading.Lock())

    def _execute_pipeline_serial(
        self,
        pipeline_id: str,
        payload: CiPipelineCreate,
        context: ExecutionContext | None = None,
    ) -> None:
        if self._is_cancel_requested(pipeline_id) or (
            context is not None and context.cancel_requested()
        ):
            self._update_pipeline(
                pipeline_id,
                status="canceled",
                summary="Pipeline canceled before execution started.",
                finished_at=self._now(),
                cancel_requested=1,
            )
            self._skip_pending_stages(pipeline_id, "Pipeline canceled.")
            return
        self._update_pipeline(
            pipeline_id,
            status="running",
            summary="Acquiring the selected test device.",
            started_at=self._now(),
        )
        run_ids: list[str] = []
        leased = False
        try:
            deadline = time.monotonic() + payload.timeout_seconds
            self._start_stage(pipeline_id, "acquire_device", "Acquiring CI device lease.")
            self._acquire_device_lease(payload.device_id, pipeline_id)
            leased = True
            self._finish_stage(
                pipeline_id,
                "acquire_device",
                "passed",
                f"Device {payload.device_id} reserved for this pipeline.",
            )
            self._raise_if_canceled(pipeline_id, context)

            if payload.deploy_artifact:
                self._start_stage(pipeline_id, "deploy", "Installing the selected CI APK.")
                self._update_pipeline(
                    pipeline_id,
                    summary="Deploying CI artifact to the selected Android device.",
                    deployment_status="running",
                    deployment_summary="Validating device and installing APK.",
                )
                try:
                    deployment_status, deployment_summary = self._deploy_artifact(payload)
                except Exception as exc:
                    self._update_pipeline(
                        pipeline_id,
                        deployment_status="failed",
                        deployment_summary=str(exc),
                        deployed_at=self._now(),
                    )
                    self._finish_stage(pipeline_id, "deploy", "failed", str(exc))
                    raise
                self._update_pipeline(
                    pipeline_id,
                    deployment_status=deployment_status,
                    deployment_summary=deployment_summary,
                    deployed_at=self._now(),
                    summary="APK deployment completed. Starting selected test cases.",
                )
                self._finish_stage(
                    pipeline_id, "deploy", deployment_status, deployment_summary
                )
            else:
                self._finish_stage(
                    pipeline_id, "deploy", "skipped", "No artifact deployment requested."
                )

            self._raise_if_canceled(pipeline_id, context)
            self._start_stage(
                pipeline_id,
                "test",
                f"Running {len(payload.case_ids)} selected test case(s).",
            )

            for case_id in payload.case_ids:
                self._raise_if_canceled(pipeline_id, context)
                run = self.catalog_service.run_case(
                    case_id,
                    TestCaseRunCreate(
                        device_id=payload.device_id,
                        target_platform=payload.target_platform,
                        package_name=payload.package_name,
                        performance_tool=payload.performance_tool,
                        # CI deployment already installed the selected artifact. Do
                        # not let recorded cases install the configured project APK.
                        install_policy="never" if payload.deploy_artifact else payload.install_policy,
                        build_path=(
                            str(Path(payload.artifact.path).expanduser().resolve())
                            if payload.deploy_artifact and payload.artifact
                            else None
                        ),
                        lease_owner=pipeline_id,
                    ),
                )
                run_ids.append(run["id"])
                self._update_pipeline(pipeline_id, run_ids=run_ids)
                while True:
                    self._raise_if_canceled(pipeline_id, context)
                    current = self.catalog_service.get_run(run["id"])
                    if current is not None and current["status"] in self.TERMINAL_RUN_STATUSES:
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"CI pipeline timed out after {payload.timeout_seconds} seconds."
                        )
                    time.sleep(self.poll_interval_seconds)
                self._raise_if_canceled(pipeline_id, context)

            self._finish_stage(
                pipeline_id,
                "test",
                "passed",
                f"{len(run_ids)} test case(s) reached a terminal state.",
            )

            final_runs = [self.catalog_service.get_run(run_id) for run_id in run_ids]
            self._start_stage(pipeline_id, "quality_gate", "Evaluating quality gate rules.")
            gate = payload.quality_gate or CiQualityGate(
                max_skipped_cases=0 if payload.fail_on_skipped else None
            )
            if gate.require_visual_analysis and self.visual_inspection_service is None:
                raise RuntimeError("Visual analysis is required but no visual inspection service is configured.")
            if self.visual_inspection_service is not None:
                if gate.require_visual_analysis:
                    visual_wait = self.visual_inspection_service.wait_for_runs(
                        run_ids,
                        timeout_seconds=min(gate.visual_timeout_seconds, max(1, int(deadline - time.monotonic()))),
                        poll_interval=self.poll_interval_seconds,
                    )
                else:
                    visual_wait = {
                        "timed_out": False,
                        "runs": [self.visual_inspection_service.run_summary(run_id) for run_id in run_ids],
                    }
                summaries_by_run = {item["run_id"]: item for item in visual_wait["runs"]}
                for run in final_runs:
                    if run is not None:
                        run["visual_summary"] = summaries_by_run.get(run["id"], {})
                        run["visual_summary"]["timed_out"] = visual_wait["timed_out"]
            gate_result = self._evaluate_quality_gate(final_runs, gate)
            gate_failed = not gate_result["passed"]
            status: CiPipelineStatus = "failed" if gate_failed else "passed"
            summary = gate_result["summary"]
            self._finish_stage(
                pipeline_id,
                "quality_gate",
                "failed" if gate_failed else "passed",
                summary,
            )
            self._start_stage(pipeline_id, "publish", "Publishing pipeline result and JUnit report.")
            self._update_pipeline(
                pipeline_id,
                status=status,
                summary=summary,
                finished_at=self._now(),
                run_ids=run_ids,
                gate_result=gate_result,
            )
            self._finish_stage(
                pipeline_id,
                "publish",
                "passed",
                "Pipeline status and JUnit report are available.",
            )
            self._publish_pipeline_artifacts(pipeline_id)
        except CiPipelineCancelled:
            self._cancel_active_stage(pipeline_id)
            self._update_pipeline(
                pipeline_id,
                status="canceled",
                summary="Pipeline canceled after the active operation completed.",
                finished_at=self._now(),
                run_ids=run_ids,
            )
            self._skip_pending_stages(pipeline_id, "Pipeline canceled.")
        except Exception as exc:
            self._fail_active_stage(pipeline_id, str(exc))
            self._update_pipeline(
                pipeline_id,
                status="failed",
                summary=f"CI execution failed: {exc}",
                finished_at=self._now(),
                run_ids=run_ids,
            )
            self._skip_pending_stages(pipeline_id, "Skipped after pipeline failure.")
        finally:
            if leased:
                self._release_device_lease(payload.device_id, pipeline_id)
            self._publish_pipeline_artifacts(pipeline_id)

    def _validate_payload(self, payload: CiPipelineCreate) -> None:
        if (
            payload.execute
            and payload.device_id.startswith("demo-")
            and not getattr(self.catalog_service.adb_service, "allow_demo", True)
        ):
            raise ValueError("Formal CI execution requires a real device; demo devices are dry-run only.")
        if payload.execute and not payload.case_ids:
            raise ValueError("Formal CI execution requires at least one test case.")
        get_device = getattr(self.catalog_service, "get_android_device", None)
        if payload.execute and callable(get_device) and not payload.device_id.startswith("demo-"):
            device = get_device(payload.device_id)
            if device is None:
                raise ValueError(f"CI device is not connected: {payload.device_id}")
            if device.state != "device":
                raise ValueError(f"CI device is not ready: {payload.device_id} state={device.state}")
        missing_cases = [
            case_id
            for case_id in payload.case_ids
            if self.catalog_service.get_case(case_id) is None
        ]
        if missing_cases:
            raise ValueError(f"Unknown test case(s): {', '.join(missing_cases)}")

        if payload.deploy_artifact:
            if payload.target_platform != "android":
                raise ValueError("Artifact deployment currently supports Android APKs only.")
            if payload.artifact is None or not payload.artifact.path:
                raise ValueError("artifact.path is required when deploy_artifact=true.")
            if payload.install_policy == "never":
                raise ValueError(
                    "install_policy must be if_missing or replace when deploy_artifact=true."
                )
            if Path(payload.artifact.path).suffix.lower() != ".apk":
                raise ValueError("Android deployment artifact must be an .apk file.")

        artifact = payload.artifact
        if artifact is None or not artifact.path:
            return
        artifact_path = Path(artifact.path).expanduser()
        if not artifact_path.is_file():
            raise ValueError(f"Build artifact not found: {artifact_path}")
        if artifact.sha256:
            actual = self._sha256(artifact_path)
            if actual.lower() != artifact.sha256.lower():
                raise ValueError(
                    "Build artifact SHA-256 mismatch."
                )

    def _resolve_test_plan(self, payload: CiPipelineCreate) -> CiPipelineCreate:
        if payload.test_plan in {"", "manual-selection"}:
            return payload
        plan = self.get_test_plan(payload.test_plan)
        if plan is None:
            raise ValueError(f"Unknown CI test plan: {payload.test_plan}")
        updates = {}
        if not payload.case_ids:
            updates["case_ids"] = plan["case_ids"]
        if payload.quality_gate is None:
            updates["quality_gate"] = CiQualityGate(**plan["quality_gate"])
        return payload.model_copy(update=updates)

    @staticmethod
    def _evaluate_quality_gate(
        runs: list[dict | None], gate: CiQualityGate
    ) -> dict:
        available = [run for run in runs if run is not None]
        passed = sum(run["status"] == "passed" for run in available)
        failed = sum(run["status"] == "failed" for run in available)
        skipped = sum(run["status"] == "skipped" for run in available)
        canceled = sum(run["status"] == "canceled" for run in available)
        total = len(available)
        executed = passed + failed
        pass_rate = round((passed / executed) * 100, 2) if executed else 0.0
        reasons: list[str] = []
        if gate.require_tests and total == 0:
            reasons.append("No test cases were executed.")
        if failed > gate.max_failed_cases:
            reasons.append(
                f"Failed cases {failed} exceeded limit {gate.max_failed_cases}."
            )
        if canceled:
            reasons.append(f"Canceled cases are incomplete: {canceled}.")
        if gate.max_skipped_cases is not None and skipped > gate.max_skipped_cases:
            reasons.append(
                f"Skipped cases {skipped} exceeded limit {gate.max_skipped_cases}."
            )
        if executed and pass_rate < gate.minimum_pass_rate:
            reasons.append(
                f"Pass rate {pass_rate}% was below {gate.minimum_pass_rate}%."
            )
        performance_summaries = [
            run.get("performance_summary") or {}
            for run in available
            if run.get("performance_summary")
        ]
        valid_performance_summaries = [
            summary for summary in performance_summaries
            if summary.get("data_quality") not in {None, "synthetic", "unavailable"}
            and int(
                (summary.get("metrics") or {}).get("sample_count")
                or summary.get("sample_count")
                or summary.get("trace_frame_count")
                or 0
            ) >= 30
        ]
        fps_values = [
            float(summary["avg_fps"])
            for summary in performance_summaries
            if summary.get("avg_fps") is not None and float(summary.get("avg_fps") or 0) > 0
        ]
        p95_values = [
            float(summary["p95_frame_time_ms"])
            for summary in performance_summaries
            if summary.get("p95_frame_time_ms") is not None
            and float(summary.get("p95_frame_time_ms") or 0) > 0
        ]
        memory_values = [
            float(summary["avg_memory_mb"])
            for summary in performance_summaries
            if summary.get("avg_memory_mb") is not None
            and float(summary.get("avg_memory_mb") or 0) > 0
        ]
        if gate.require_performance_samples and not valid_performance_summaries:
            reasons.append("No valid direct performance window with at least 30 frames was collected.")
        if gate.minimum_average_fps is not None and fps_values:
            minimum_fps = min(fps_values)
            if minimum_fps < gate.minimum_average_fps:
                reasons.append(
                    f"Minimum average FPS {minimum_fps:.2f} was below {gate.minimum_average_fps:.2f}."
                )
        if gate.maximum_p95_frame_time_ms is not None and p95_values:
            maximum_p95 = max(p95_values)
            if maximum_p95 > gate.maximum_p95_frame_time_ms:
                reasons.append(
                    f"Maximum P95 frame time {maximum_p95:.2f} ms exceeded {gate.maximum_p95_frame_time_ms:.2f} ms."
                )
        if gate.maximum_memory_mb is not None and memory_values:
            maximum_memory = max(memory_values)
            if maximum_memory > gate.maximum_memory_mb:
                reasons.append(
                    f"Maximum average memory {maximum_memory:.2f} MB exceeded {gate.maximum_memory_mb:.2f} MB."
                )
        visual_summaries = [run.get("visual_summary") or {} for run in available]
        visual = {
            "total": sum(int(summary.get("total") or 0) for summary in visual_summaries),
            "fail": sum(int(summary.get("fail") or 0) for summary in visual_summaries),
            "review": sum(int(summary.get("review") or 0) for summary in visual_summaries),
            "unavailable": sum(int(summary.get("unavailable") or 0) for summary in visual_summaries),
            "required_unavailable": sum(int(summary.get("required_unavailable") or 0) for summary in visual_summaries),
            "pending": sum(int(summary.get("pending") or 0) for summary in visual_summaries),
            "timed_out": any(bool(summary.get("timed_out")) for summary in visual_summaries),
        }
        if gate.require_visual_analysis:
            missing_runs = sum(1 for summary in visual_summaries if int(summary.get("total") or 0) == 0)
            if missing_runs:
                reasons.append(f"Required visual evidence is missing for {missing_runs} run(s).")
            if visual["pending"] or visual["timed_out"]:
                reasons.append("Required visual analysis did not reach a terminal state before the deadline.")
            if visual["required_unavailable"]:
                reasons.append(f"Required visual checkpoints unavailable: {visual['required_unavailable']}.")
            if visual["fail"] > gate.max_visual_failures:
                reasons.append(f"Visual failures {visual['fail']} exceeded limit {gate.max_visual_failures}.")
            if gate.block_on_visual_review and visual["review"]:
                reasons.append(f"Visual checkpoints awaiting review: {visual['review']}.")
        result = {
            "passed": not reasons,
            "total": total,
            "passed_cases": passed,
            "failed_cases": failed,
            "skipped_cases": skipped,
            "canceled_cases": canceled,
            "pass_rate": pass_rate,
            "rules": gate.model_dump(),
            "reasons": reasons,
            "performance": {
                "minimum_average_fps": min(fps_values) if fps_values else None,
                "maximum_p95_frame_time_ms": max(p95_values) if p95_values else None,
                "maximum_average_memory_mb": max(memory_values) if memory_values else None,
            },
            "visual": visual,
        }
        result["summary"] = (
            f"Quality gate passed: {passed}/{total} passed, {skipped} skipped."
            if not reasons
            else "Quality gate failed: " + " ".join(reasons)
        )
        return result

    def _create_stages(
        self, pipeline_id: str, deploy_requested: bool, execute_requested: bool
    ) -> None:
        now = self._now()
        stages = [
            ("validate", "校验请求"),
            ("acquire_device", "分配设备"),
            ("deploy", "部署 APK"),
            ("test", "执行测试"),
            ("quality_gate", "质量门禁"),
            ("publish", "发布结果"),
        ]
        with self._connect() as conn:
            for order, (name, display_name) in enumerate(stages, start=1):
                if name == "validate":
                    status = "passed"
                    summary = "CI request and artifact metadata validated."
                    started_at = finished_at = now
                elif not execute_requested:
                    status = "skipped"
                    summary = "Dry-run pipeline; execution was not requested."
                    started_at = finished_at = now
                elif name == "deploy" and not deploy_requested:
                    status = "skipped"
                    summary = "No artifact deployment requested."
                    started_at = finished_at = now
                else:
                    status = "pending"
                    summary = ""
                    started_at = finished_at = None
                conn.execute(
                    """
                    INSERT INTO ci_pipeline_stages (
                      id, pipeline_id, name, display_name, sort_order, status,
                      summary, started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()), pipeline_id, name, display_name, order,
                        status, summary, started_at, finished_at,
                    ),
                )

    def _start_stage(self, pipeline_id: str, name: str, summary: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE ci_pipeline_stages
                SET status = 'running', summary = ?, started_at = ?, finished_at = NULL
                WHERE pipeline_id = ? AND name = ? AND status NOT IN ('passed', 'failed')
                """,
                (summary, self._now(), pipeline_id, name),
            )

    def _finish_stage(
        self, pipeline_id: str, name: str, status: str, summary: str
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE ci_pipeline_stages
                SET status = ?, summary = ?,
                    started_at = COALESCE(started_at, ?), finished_at = ?
                WHERE pipeline_id = ? AND name = ?
                """,
                (status, summary, self._now(), self._now(), pipeline_id, name),
            )

    def _fail_active_stage(self, pipeline_id: str, summary: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE ci_pipeline_stages
                SET status = 'failed', summary = ?, finished_at = ?
                WHERE pipeline_id = ? AND status = 'running'
                """,
                (summary, self._now(), pipeline_id),
            )

    def _cancel_active_stage(self, pipeline_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE ci_pipeline_stages
                SET status = 'canceled', summary = 'Canceled after active operation completed.',
                    finished_at = ?
                WHERE pipeline_id = ? AND status = 'running'
                """,
                (self._now(), pipeline_id),
            )

    def _skip_pending_stages(self, pipeline_id: str, summary: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE ci_pipeline_stages
                SET status = 'skipped', summary = ?,
                    started_at = COALESCE(started_at, ?), finished_at = ?
                WHERE pipeline_id = ? AND status = 'pending'
                """,
                (summary, self._now(), self._now(), pipeline_id),
            )

    def _acquire_device_lease(self, device_id: str, pipeline_id: str) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO ci_device_leases (device_id, pipeline_id, acquired_at) VALUES (?, ?, ?)",
                    (device_id, pipeline_id, self._now()),
                )
        except IntegrityError as exc:
            raise RuntimeError(f"Device {device_id} is already leased by another CI pipeline.") from exc

    def _release_device_lease(self, device_id: str, pipeline_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM ci_device_leases WHERE device_id = ? AND pipeline_id = ?",
                (device_id, pipeline_id),
            )

    def _is_cancel_requested(self, pipeline_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT cancel_requested, status FROM ci_pipelines WHERE id = ?",
                (pipeline_id,),
            ).fetchone()
        return bool(row and (row["cancel_requested"] or row["status"] == "canceled"))

    def _raise_if_canceled(
        self, pipeline_id: str, context: ExecutionContext | None = None
    ) -> None:
        if self._is_cancel_requested(pipeline_id) or (
            context is not None and context.cancel_requested()
        ):
            raise CiPipelineCancelled()

    @staticmethod
    def _execution_job_key(pipeline_id: str) -> str:
        return f"ci-pipeline:{pipeline_id}"

    def reconcile_execution_jobs(self) -> int:
        """Bring interrupted CI domain records in line with durable queue state."""
        if self.job_queue is None:
            return 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, status FROM ci_pipelines WHERE status IN ('queued', 'running')"
            ).fetchall()
        reconciled = 0
        for row in rows:
            pipeline_id = row["id"]
            job = self.job_queue.get_by_key(self._execution_job_key(pipeline_id))
            if job is not None and job["status"] in {"queued", "dispatch_pending", "running", "recovering"}:
                continue
            status = "canceled" if job is not None and job["status"] == "canceled" else "failed"
            detail = (
                "The durable CI execution job was canceled."
                if status == "canceled"
                else (job or {}).get("error") or "No durable CI execution job was found."
            )
            self._update_pipeline(
                pipeline_id,
                status=status,
                summary=detail,
                finished_at=self._now(),
                cancel_requested=1 if status == "canceled" else 0,
            )
            if status == "canceled":
                self._cancel_active_stage(pipeline_id)
            else:
                self._fail_active_stage(pipeline_id, detail)
            self._skip_pending_stages(pipeline_id, detail)
            with self._connect() as conn:
                conn.execute(
                    "DELETE FROM ci_device_leases WHERE pipeline_id = ?", (pipeline_id,)
                )
            reconciled += 1
        return reconciled

    def _deploy_artifact(self, payload: CiPipelineCreate) -> tuple[str, str]:
        artifact = payload.artifact
        assert artifact is not None and artifact.path
        adb_service = self.catalog_service.adb_service
        apk_path = Path(artifact.path).expanduser().resolve()
        installed_before = adb_service.is_package_installed(
            payload.device_id, payload.package_name
        )
        if payload.install_policy == "if_missing" and installed_before:
            return "skipped", "Target package is already installed; deployment was skipped."

        detail = adb_service.install_apk(
            payload.device_id,
            apk_path,
            replace=payload.install_policy == "replace",
        )
        if not adb_service.is_package_installed(payload.device_id, payload.package_name):
            raise RuntimeError(
                f"APK installation finished but package {payload.package_name} was not found on the device."
            )
        return "passed", detail

    def _get_by_external_id(self, provider: str, external_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ci_pipelines WHERE provider = ? AND external_id = ?",
                (provider, external_id),
            ).fetchone()
        return self._enrich_pipeline(self._pipeline_from_row(row)) if row else None

    def _update_pipeline(self, pipeline_id: str, **values) -> None:
        allowed = {
            "status",
            "summary",
            "started_at",
            "finished_at",
            "run_ids",
            "deployment_status",
            "deployment_summary",
            "deployed_at",
            "gate_result",
            "cancel_requested",
            "manifest_path",
        }
        updates = {key: value for key, value in values.items() if key in allowed}
        if not updates:
            return
        if "run_ids" in updates:
            updates["run_ids"] = json.dumps(updates["run_ids"], ensure_ascii=False)
        if "gate_result" in updates:
            updates["gate_result"] = json.dumps(updates["gate_result"], ensure_ascii=False)
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE ci_pipelines SET {assignments} WHERE id = ?",
                (*updates.values(), pipeline_id),
            )
            if self.terminal_result_sink is not None and updates.get("status") in self.TERMINAL_RUN_STATUSES:
                row = conn.execute("SELECT * FROM ci_pipelines WHERE id = ?", (pipeline_id,)).fetchone()
                if row is not None:
                    self.terminal_result_sink.capture_runtime_result(
                        conn, namespace="ci_pipeline", task_id=pipeline_id, payload=dict(row)
                    )

    def _connect(self):
        return self.database.connect()

    def _init_db(self) -> None:
        self.database.initialize_schema()
        with self._connect() as conn:
            self._ensure_column(
                conn, "ci_pipelines", "deploy_requested", "INTEGER NOT NULL DEFAULT 0"
            )
            self._ensure_column(
                conn,
                "ci_pipelines",
                "deployment_status",
                "TEXT NOT NULL DEFAULT 'not_requested'",
            )
            self._ensure_column(
                conn, "ci_pipelines", "deployment_summary", "TEXT NOT NULL DEFAULT ''"
            )
            self._ensure_column(conn, "ci_pipelines", "deployed_at", "TEXT")
            self._ensure_column(
                conn, "ci_pipelines", "quality_gate", "TEXT NOT NULL DEFAULT '{}'"
            )
            self._ensure_column(
                conn, "ci_pipelines", "gate_result", "TEXT NOT NULL DEFAULT '{}'"
            )
            self._ensure_column(
                conn, "ci_pipelines", "cancel_requested", "INTEGER NOT NULL DEFAULT 0"
            )
            self._ensure_column(conn, "ci_pipelines", "manifest_path", "TEXT NOT NULL DEFAULT ''")
            if self.job_queue is not None:
                return
            now = self._now()
            conn.execute(
                """
                UPDATE ci_pipelines
                SET status = 'failed', summary = 'Backend restarted before CI execution completed.',
                    finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (now,),
            )
            conn.execute(
                """
                UPDATE ci_pipeline_stages
                SET status = 'failed', summary = 'Backend restarted during this stage.',
                    finished_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )
            conn.execute(
                """
                UPDATE ci_pipeline_stages
                SET status = 'skipped', summary = 'Skipped because the backend restarted.',
                    started_at = COALESCE(started_at, ?), finished_at = ?
                WHERE status = 'pending'
                """,
                (now, now),
            )
            conn.execute("DELETE FROM ci_device_leases")

    @staticmethod
    def _pipeline_from_row(row: DatabaseRow) -> dict:
        result = dict(row)
        result["case_ids"] = json.loads(result["case_ids"] or "[]")
        result["run_ids"] = json.loads(result["run_ids"] or "[]")
        result["execute_requested"] = bool(result["execute_requested"])
        result["deploy_requested"] = bool(result["deploy_requested"])
        result["fail_on_skipped"] = bool(result["fail_on_skipped"])
        result["cancel_requested"] = bool(result["cancel_requested"])
        result["quality_gate"] = json.loads(result["quality_gate"] or "{}")
        result["gate_result"] = json.loads(result["gate_result"] or "{}")
        result["artifact"] = {
            "path": result.pop("artifact_path"),
            "version": result.pop("artifact_version"),
            "build_number": result.pop("artifact_build_number"),
            "sha256": result.pop("artifact_sha256"),
        }
        return result

    def _enrich_pipeline(self, pipeline: dict) -> dict:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT name, display_name, sort_order, status, summary, started_at, finished_at
                FROM ci_pipeline_stages
                WHERE pipeline_id = ?
                ORDER BY sort_order
                """,
                (pipeline["id"],),
            ).fetchall()
        return {**pipeline, "stages": [dict(row) for row in rows]}

    @staticmethod
    def _test_plan_from_row(row: DatabaseRow) -> dict:
        result = dict(row)
        result["case_ids"] = json.loads(result["case_ids"] or "[]")
        result["quality_gate"] = json.loads(result["quality_gate"] or "{}")
        return result

    @staticmethod
    def _ensure_column(
        conn: DatabaseConnection,
        table: str,
        column: str,
        definition: str,
    ) -> None:
        columns = {row["name"] for row in conn.execute(
            "SELECT column_name AS name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = ?",
            (table,),
        )} if conn.dialect == "mysql" else {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    @staticmethod
    def _junit_case(run: dict) -> str:
        name = xml_escape(f'{run["case_name"]} [{run["device_id"]}]')
        classname = xml_escape(f'{run["target_platform"]}.{run["case_id"]}')
        body = ""
        if run["status"] == "failed":
            message = xml_escape(run.get("result_summary") or "Test failed")
            detail = xml_escape(run.get("log_excerpt") or message)
            body = f'\n    <failure message="{message}">{detail}</failure>\n  '
        elif run["status"] == "skipped":
            message = xml_escape(run.get("result_summary") or "Test skipped")
            body = f'\n    <skipped message="{message}" />\n  '
        elif run["status"] == "canceled":
            message = xml_escape(run.get("result_summary") or "Test canceled")
            body = f'\n    <error type="canceled" message="{message}" />\n  '
        return f'  <testcase classname="{classname}" name="{name}">{body}</testcase>'

    def _write_manifest(self, pipeline_id: str, payload: CiPipelineCreate) -> Path:
        artifact = payload.artifact or CiArtifact()
        artifact_path = Path(artifact.path).expanduser().resolve() if artifact.path else None
        list_devices = getattr(self.catalog_service.adb_service, "list_devices", None)
        devices = list_devices() if callable(list_devices) else []
        device = next((item for item in devices if item.id == payload.device_id), None)
        manifest = {
            "schema_version": 1,
            "pipeline_id": pipeline_id,
            "provider": payload.provider,
            "external_id": payload.external_id,
            "repository": payload.repository,
            "branch": payload.branch,
            "git_commit": payload.commit_sha,
            "build_number": artifact.build_number,
            "artifact": {
                "path": str(artifact_path) if artifact_path else "",
                "version": artifact.version,
                "sha256": artifact.sha256.lower() or (
                    self.artifacts.file_sha256(artifact_path) if artifact_path and artifact_path.is_file() else ""
                ),
            },
            "device": device.__dict__ if device else {"id": payload.device_id, "available": False},
            "test_plan": payload.test_plan,
            "case_ids": payload.case_ids,
            "target_platform": payload.target_platform,
            "package_name": payload.package_name,
            "performance_tool": payload.performance_tool,
            "execution_source": (
                "simulated" if not payload.execute or payload.device_id.startswith("demo-") else "real"
            ),
            "created_at": self.artifacts.now(),
        }
        return self.artifacts.write_json(pipeline_id, "manifest.json", manifest)

    def _publish_pipeline_artifacts(self, pipeline_id: str) -> None:
        pipeline = self.get_pipeline(pipeline_id)
        if not pipeline:
            return
        self.artifacts.write_json(pipeline_id, "pipeline.json", pipeline)
        junit = self.junit_report(pipeline_id)
        if junit is not None:
            (self.artifacts.pipeline_dir(pipeline_id) / "junit.xml").write_text(junit, encoding="utf-8")

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
