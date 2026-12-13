from __future__ import annotations

import hashlib
import json
import math
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.database import Database, DatabaseConnection
from app.services.catalog import TestCatalogService, TestCaseRunCreate
from app.services.execution_queue import PersistentExecutionQueue
from app.services.integrations.auth import IntegrationPrincipal
from app.services.integrations.schemas import RunComparisonRequest, RunSubmit


class IntegrationError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        retryable: bool = False,
        retry_after_ms: int | None = None,
        action_id: str | None = None,
        side_effect_status: str = "none",
        run_ref: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after_ms = retry_after_ms
        self.action_id = action_id
        self.side_effect_status = side_effect_status
        self.run_ref = run_ref

    def payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": str(self),
                "retryable": self.retryable,
                "retry_after_ms": self.retry_after_ms,
                "action_id": self.action_id,
                "side_effect_status": self.side_effect_status,
                "run_ref": self.run_ref,
            }
        }


class IntegrationRunFacade:
    def __init__(
        self,
        database: Database,
        catalog: TestCatalogService,
        queue: PersistentExecutionQueue,
        *,
        provider_id: str | None = None,
        automation: Any | None = None,
        ci: Any | None = None,
    ) -> None:
        self.database = database
        self.catalog = catalog
        self.queue = queue
        self.automation = automation
        self.ci = ci
        self.provider_id = (
            provider_id or os.getenv("AGENT_PLATFORM_ID", "platform-local")
        ).strip() or "platform-local"

    def submit(self, request: RunSubmit, principal: IntegrationPrincipal) -> dict[str, Any]:
        self._require_project(principal, request.project_id)
        request_json = request.model_dump(mode="json", exclude_none=False)
        request_hash = self._json_hash(request_json)
        try:
            with self.database.connect() as conn:
                existing = self._command_by_key(
                    conn, principal.principal_id, request.project_id, request.idempotency_key
                )
                if existing is not None:
                    return self._command_replay(existing, request_hash, request.action_id)

                action_row = conn.execute(
                    """
                    SELECT external_run_id FROM integration_runs
                    WHERE service_principal = ? AND project_id = ? AND action_id = ?
                    """,
                    (principal.principal_id, request.project_id, request.action_id),
                ).fetchone()
                if action_row is not None:
                    raise IntegrationError(
                        "IDEMPOTENCY_CONFLICT",
                        "action_id is already bound to a different idempotency key",
                        status_code=409,
                        action_id=request.action_id,
                    )

                self._assert_admission(conn, request, principal)

                command_id = str(uuid.uuid4())
                now = self._now()
                conn.execute(
                    """
                    INSERT INTO integration_commands (
                      id, service_principal, project_id, idempotency_key,
                      request_hash, action_id, status, response, error,
                      created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'processing', '{}', '{}', ?, ?)
                    """,
                    (
                        command_id,
                        principal.principal_id,
                        request.project_id,
                        request.idempotency_key,
                        request_hash,
                        request.action_id,
                        now,
                        now,
                    ),
                )
                test_kind, test_id = request.test_ref.test_id.split(":", 1)
                if test_kind in {"suite", "pipeline"}:
                    return self._submit_delegated(
                        conn, command_id, request, principal, test_kind, test_id, now
                    )
                if test_kind != "case":
                    raise IntegrationError(
                        "CAPABILITY_UNAVAILABLE",
                        f"Submitting {test_kind} references is not enabled by this provider version",
                        status_code=422,
                        action_id=request.action_id,
                    )
                case = self.catalog.get_case(test_id)
                if case is None:
                    raise IntegrationError(
                        "INVALID_ARGUMENT",
                        "The referenced test case does not exist",
                        status_code=404,
                        action_id=request.action_id,
                    )
                if request.test_ref.version and request.test_ref.version != case.get("updated_at"):
                    raise IntegrationError(
                        "CAPABILITY_UNAVAILABLE",
                        "The requested test version is no longer current",
                        status_code=409,
                        action_id=request.action_id,
                    )

                run_payload = self._catalog_request(request)
                try:
                    native_run = self.catalog.run_case(
                        test_id, run_payload, connection=conn
                    )
                except KeyError as exc:
                    raise IntegrationError(
                        "INVALID_ARGUMENT", "The referenced test case does not exist", status_code=404
                    ) from exc
                except ValueError as exc:
                    raise IntegrationError(
                        "INVALID_ARGUMENT", str(exc), status_code=422, action_id=request.action_id
                    ) from exc

                external_run_id = f"run-{uuid.uuid4()}"
                job_rows = conn.execute(
                    "SELECT id FROM execution_jobs WHERE job_key = ? ORDER BY created_at",
                    (f"test-case-run:{native_run['id']}",),
                ).fetchall()
                job_ids = [str(row["id"]) for row in job_rows]
                context = self._context_snapshot(request, case, native_run)
                conn.execute(
                    """
                    INSERT INTO integration_runs (
                      external_run_id, provider_id, service_principal, project_id,
                      action_id, native_kind, native_id, execution_job_ids,
                      origin, investigation_id, root_event_id, causation_id,
                      investigation_depth, context_snapshot, normalization_version,
                      created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'test_case', ?, ?, ?, ?, ?, ?, ?, ?, '1.0', ?, ?)
                    """,
                    (
                        external_run_id,
                        self.provider_id,
                        principal.principal_id,
                        request.project_id,
                        request.action_id,
                        native_run["id"],
                        json.dumps(job_ids, ensure_ascii=False),
                        request.origin,
                        request.investigation_id,
                        request.root_event_id,
                        request.causation_id,
                        request.investigation_depth,
                        json.dumps(context, ensure_ascii=False, sort_keys=True),
                        now,
                        now,
                    ),
                )
                run_ref = self._run_ref(request.project_id, external_run_id)
                response = {
                    "schema_version": "1.0",
                    "accepted": True,
                    "idempotent_replay": False,
                    "run_ref": run_ref,
                    "operation_id": job_ids[0] if job_ids else None,
                    "execution_status": "queued",
                    "suggested_poll_interval_ms": 2000,
                }
                conn.execute(
                    """
                    UPDATE integration_commands
                    SET status = 'completed', response = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(response, ensure_ascii=False), now, command_id),
                )
                result = self._normalize_result(
                    self._mapping_from_values(
                        external_run_id=external_run_id,
                        project_id=request.project_id,
                        native_id=native_run["id"],
                        context=context,
                        job_ids=job_ids,
                    ),
                    native_run,
                    revision=1,
                )
                self._insert_snapshot(conn, result)
                return response
        except IntegrityError:
            replay = self._replay_after_conflict(request, principal, request_hash)
            if replay is not None:
                return replay
            raise

    def get(
        self, external_run_id: str, project_id: str, principal: IntegrationPrincipal
    ) -> dict[str, Any]:
        mapping = self._get_mapping(external_run_id, project_id, principal, allow_platform_read=True)
        if mapping["native_kind"] == "chaos_run":
            with self.database.connect() as conn:
                row = conn.execute(
                    "SELECT result FROM integration_result_snapshots WHERE external_run_id=? ORDER BY revision DESC LIMIT 1",
                    (external_run_id,),
                ).fetchone()
            if row is None:
                raise IntegrationError("NOT_FOUND", "Chaos terminal snapshot is unavailable", status_code=404)
            return json.loads(str(row["result"]))
        if str(mapping["native_kind"]).startswith("pending_"):
            return self._pending_result(mapping)
        native_run = self._native_get(mapping)
        if native_run is None:
            raise IntegrationError(
                "NOT_FOUND", "The native run no longer exists", status_code=404
            )
        revision = self._next_revision(mapping["external_run_id"], native_run)
        result = self._normalize_result(mapping, native_run, revision=revision)
        self._save_snapshot_if_changed(result)
        return result

    def find_by_action(
        self, action_id: str, project_id: str, principal: IntegrationPrincipal
    ) -> dict[str, Any]:
        self._require_project(principal, project_id)
        with self.database.connect() as conn:
            row = conn.execute(
                """
                SELECT external_run_id FROM integration_runs
                WHERE service_principal = ? AND project_id = ? AND action_id = ?
                """,
                (principal.principal_id, project_id, action_id),
            ).fetchone()
        if row is None:
            raise IntegrationError("NOT_FOUND", "No run exists for this action", status_code=404)
        return self.get(str(row["external_run_id"]), project_id, principal)

    def cancel(
        self, external_run_id: str, project_id: str, principal: IntegrationPrincipal
    ) -> dict[str, Any]:
        mapping = self._get_mapping(external_run_id, project_id, principal)
        jobs = mapping.get("execution_job_ids") or []
        for job_id in jobs:
            job = self.queue.request_cancel(job_id)
            if job and job["kind"] == "test_case_run":
                self.catalog.mark_run_canceled(mapping["native_id"])
        if mapping["native_kind"] == "automation_run" and self.automation:
            self.automation.mark_automation_canceled(mapping["native_id"])
        elif mapping["native_kind"] == "ci_pipeline" and self.ci:
            self.ci.request_cancel(mapping["native_id"])
        return self.get(external_run_id, project_id, principal)

    def bind_delegates(self, *, automation: Any, ci: Any) -> None:
        self.automation = automation
        self.ci = ci

    def execute_delegated_submit(self, payload: dict[str, Any], _context: Any) -> dict[str, Any]:
        """Durable dispatcher for legacy services that do not share caller transactions."""
        kind = payload["kind"]
        request = RunSubmit.model_validate(payload["request"])
        test_id = payload["test_id"]
        if kind == "suite":
            if self.automation is None:
                raise RuntimeError("Automation service is unavailable")
            from app.services.automation import AutomationRunCreate
            target_map = {
                "android": "android_device", "windows_client": "windows_client",
                "windows_server": "windows_server",
            }
            stable_native_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"integration-suite:{request.action_id}"))
            native = self.automation.get_run(stable_native_id) or self.automation.create_run(AutomationRunCreate(
                suite_id=test_id, target_id=target_map[request.target_selector.target_kind],
                device_id=request.target_selector.target_id or "auto", execute=True,
                run_test=request.parameters.get("run_test"), map_name=request.parameters.get("map_name"),
                performance_tool={"none": "none", "frame_csv": "csv_profiler", "standard": "csv_profiler"}.get(
                    str(request.parameters.get("capture_profile", "standard")), "csv_profiler"
                ),
            ), background=True, run_id=stable_native_id)
            native_kind = "automation_run"
        elif kind == "pipeline":
            if self.ci is None:
                raise RuntimeError("CI service is unavailable")
            from app.services.ci import CiPipelineCreate
            native = self.ci.create_pipeline(CiPipelineCreate(
                provider="game-test-agent", external_id=request.action_id,
                repository=str(request.parameters.get("repository", "")),
                branch=str(request.parameters.get("branch", "")),
                commit_sha=(request.build_ref.revision if request.build_ref else "") or "",
                test_plan=test_id, device_id=request.target_selector.target_id or "auto",
                target_platform=request.target_selector.target_kind,
                package_name=str(request.parameters.get("package_name") or os.getenv("UNREAL_PACKAGE_NAME", "com.epicgames.lyra")),
                performance_tool={"none": "none", "frame_csv": "csv_profiler", "standard": "csv_profiler"}.get(
                    str(request.parameters.get("capture_profile", "standard")), "csv_profiler"
                ), execute=True, timeout_seconds=request.constraints.timeout_seconds,
            ), background=True)
            native_kind = "ci_pipeline"
        else:
            raise RuntimeError(f"Unsupported delegated test kind: {kind}")
        native_id = str(native["id"])
        child_job_ids: list[str] = []
        job_key = f"automation-run:{native_id}" if kind == "suite" else f"ci-pipeline:{native_id}"
        child = self.queue.get_by_key(job_key)
        if child:
            child_job_ids.append(str(child["id"]))
        with self.database.connect() as conn:
            conn.execute(
                """UPDATE integration_runs SET native_kind = ?, native_id = ?, execution_job_ids = ?, updated_at = ?
                   WHERE external_run_id = ?""",
                (native_kind, native_id, json.dumps(child_job_ids), self._now(), payload["external_run_id"]),
            )
        return {"external_run_id": payload["external_run_id"], "native_kind": native_kind, "native_id": native_id}

    def _submit_delegated(
        self, conn: DatabaseConnection, command_id: str, request: RunSubmit,
        principal: IntegrationPrincipal, kind: str, test_id: str, now: str,
    ) -> dict[str, Any]:
        if kind == "suite":
            suites = self.automation.list_suites() if self.automation is not None else []
            suite = next((item for item in suites if item["id"] == test_id), None)
            if suite is None:
                raise IntegrationError("INVALID_ARGUMENT", "The referenced automation suite does not exist", status_code=404)
            if request.test_ref.version:
                raise IntegrationError("CAPABILITY_UNAVAILABLE", "Automation suite does not expose a version", status_code=409)
        else:
            plan = self.ci.get_test_plan(test_id) if self.ci is not None else None
            if plan is None:
                raise IntegrationError("INVALID_ARGUMENT", "The referenced CI test plan does not exist", status_code=404)
            if request.test_ref.version and request.test_ref.version != plan.get("updated_at"):
                raise IntegrationError("CAPABILITY_UNAVAILABLE", "The requested CI plan version is no longer current", status_code=409)
        external_run_id = f"run-{uuid.uuid4()}"
        context = {
            "project_id": request.project_id,
            "build": request.build_ref.model_dump(mode="json") if request.build_ref else None,
            "test_ref": request.test_ref.model_dump(mode="json"),
            "environment": request.target_selector.model_dump(mode="json"),
            "parameters": request.parameters, "captured_at": now,
        }
        job = self.queue.enqueue(
            "integration_submit", {
                "kind": kind, "test_id": test_id, "request": request.model_dump(mode="json"),
                "external_run_id": external_run_id,
            }, job_key=f"integration-submit:{request.action_id}", target_platform="coordinator",
            target_id=f"integration:{request.project_id}", priority=65, max_attempts=3, connection=conn,
        )
        conn.execute(
            """INSERT INTO integration_runs (
              external_run_id, provider_id, service_principal, project_id, action_id, native_kind,
              native_id, execution_job_ids, origin, investigation_id, root_event_id, causation_id,
              investigation_depth, context_snapshot, normalization_version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '1.0', ?, ?)""",
            (external_run_id, self.provider_id, principal.principal_id, request.project_id, request.action_id,
             f"pending_{kind}", command_id, json.dumps([job["id"]]), request.origin,
             request.investigation_id, request.root_event_id, request.causation_id,
             request.investigation_depth, json.dumps(context, ensure_ascii=False, sort_keys=True), now, now),
        )
        response = {
            "schema_version": "1.0", "accepted": True, "idempotent_replay": False,
            "run_ref": self._run_ref(request.project_id, external_run_id), "operation_id": job["id"],
            "execution_status": "queued", "suggested_poll_interval_ms": 2000,
        }
        conn.execute(
            "UPDATE integration_commands SET status = 'completed', response = ?, updated_at = ? WHERE id = ?",
            (json.dumps(response, ensure_ascii=False), now, command_id),
        )
        return response

    def _native_get(self, mapping: dict[str, Any]) -> dict[str, Any] | None:
        if mapping["native_kind"] == "test_case":
            return self.catalog.get_run(mapping["native_id"])
        if mapping["native_kind"] == "automation_run" and self.automation:
            return self.automation.get_run(mapping["native_id"])
        if mapping["native_kind"] == "ci_pipeline" and self.ci:
            return self.ci.get_pipeline(mapping["native_id"])
        return None

    def _pending_result(self, mapping: dict[str, Any]) -> dict[str, Any]:
        job = self.queue.get(mapping["execution_job_ids"][0]) if mapping.get("execution_job_ids") else None
        status_map = {"queued": "queued", "running": "running", "passed": "succeeded",
                      "failed": "failed", "canceled": "canceled"}
        context = mapping.get("context_snapshot") or {}
        return {
            "schema_version": "1.0", "normalization_version": "1.0",
            "run_ref": self._run_ref(mapping["project_id"], mapping["external_run_id"]), "revision": 1,
            "execution_status": status_map.get((job or {}).get("status"), "unknown"),
            "test_verdict": "not_evaluated", "execution_source": "real",
            "raw_status": (job or {}).get("status", "unknown"), "started_at": (job or {}).get("started_at"),
            "finished_at": (job or {}).get("finished_at"), "build": context.get("build"),
            "test_ref": context.get("test_ref"), "environment": context.get("environment") or {},
            "findings": [], "metrics": {}, "missing_fields": ["native_run"],
            "native_reference": {"kind": mapping["native_kind"], "id": mapping["native_id"],
                                 "execution_job_ids": mapping.get("execution_job_ids") or []},
        }

    def compare(
        self, request: RunComparisonRequest, principal: IntegrationPrincipal
    ) -> dict[str, Any]:
        baseline = self.get(request.baseline_run_id, request.project_id, principal)
        candidate = self.get(request.candidate_run_id, request.project_id, principal)
        left_fingerprint = baseline["environment"].get("environment_fingerprint")
        right_fingerprint = candidate["environment"].get("environment_fingerprint")
        if left_fingerprint and right_fingerprint and left_fingerprint != right_fingerprint:
            return {
                "schema_version": "1.0",
                "comparison_status": "not_comparable",
                "reason": "environment_fingerprint_mismatch",
                "baseline_run_ref": baseline["run_ref"],
                "candidate_run_ref": candidate["run_ref"],
                "metrics": [],
            }
        baseline_metrics = baseline.get("metrics") or {}
        candidate_metrics = candidate.get("metrics") or {}
        names = request.metrics or sorted(set(baseline_metrics) & set(candidate_metrics))
        comparisons = []
        for name in names:
            left = baseline_metrics.get(name)
            right = candidate_metrics.get(name)
            if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
                continue
            comparisons.append(
                {
                    "metric": name,
                    "baseline_value": left,
                    "candidate_value": right,
                    "absolute_delta": right - left,
                    "relative_delta": ((right - left) / left) if left else None,
                }
            )
        return {
            "schema_version": "1.0",
            "comparison_status": "comparable",
            "baseline_run_ref": baseline["run_ref"],
            "candidate_run_ref": candidate["run_ref"],
            "metrics": comparisons,
        }

    def _catalog_request(self, request: RunSubmit) -> TestCaseRunCreate:
        target = request.target_selector
        if target.target_kind == "android":
            device_id = target.target_id or "auto"
            selector = {
                key: value
                for key, value in {
                    "labels": target.labels,
                    "capabilities": target.capabilities,
                }.items()
                if value
            } or None
        elif target.target_kind == "windows_server":
            device_id = target.target_id or "local-windows-server"
            selector = None
        else:
            device_id = target.target_id or "local-windows-client"
            selector = None
        capture = str(request.parameters.get("capture_profile") or "standard")
        capture_tools = {"standard": "csv_profiler", "frame_csv": "csv_profiler", "none": "none"}
        if capture not in capture_tools:
            raise IntegrationError(
                "INVALID_ARGUMENT",
                f"Unsupported capture_profile: {capture}",
                status_code=422,
                action_id=request.action_id,
            )
        return TestCaseRunCreate(
            device_id=device_id,
            device_selector=selector,
            target_platform=target.target_kind,
            performance_tool=capture_tools[capture],
            install_policy="never",
        )

    def _assert_admission(
        self,
        conn: DatabaseConnection,
        request: RunSubmit,
        principal: IntegrationPrincipal,
    ) -> None:
        max_timeout = self._bounded_env_int("AGENT_MAX_ACTION_TIMEOUT_SECONDS", 3600, 1, 21600)
        if request.constraints.timeout_seconds > max_timeout:
            raise IntegrationError(
                "INVALID_ARGUMENT",
                f"Requested timeout exceeds the platform limit of {max_timeout} seconds",
                status_code=422,
                action_id=request.action_id,
            )
        required_minutes = max(1, math.ceil(request.constraints.timeout_seconds / 60))
        max_minutes = self._bounded_env_int("AGENT_MAX_DEVICE_MINUTES_PER_ACTION", 60, 1, 1440)
        requested_minutes = request.constraints.max_device_minutes
        if requested_minutes is not None and required_minutes > requested_minutes:
            raise IntegrationError(
                "INVALID_ARGUMENT",
                "The timeout cannot fit within max_device_minutes",
                status_code=422,
                action_id=request.action_id,
            )
        if required_minutes > max_minutes:
            raise IntegrationError(
                "PERMISSION_DENIED",
                f"Action would exceed the platform limit of {max_minutes} device minutes",
                status_code=403,
                action_id=request.action_id,
            )
        max_depth = self._bounded_env_int("AGENT_MAX_INVESTIGATION_DEPTH", 4, 0, 32)
        if request.investigation_depth > max_depth:
            raise IntegrationError(
                "PERMISSION_DENIED",
                f"Investigation depth exceeds the platform limit of {max_depth}",
                status_code=403,
                action_id=request.action_id,
            )
        if request.origin == "agent" and request.investigation_id:
            if not request.root_event_id or not request.causation_id or request.investigation_depth < 1:
                raise IntegrationError(
                    "INVALID_ARGUMENT",
                    "Agent investigation child runs require root_event_id, causation_id, and depth >= 1",
                    status_code=422,
                    action_id=request.action_id,
                )
        allowed_pools = {
            value.strip()
            for value in os.getenv("AGENT_ALLOWED_RESOURCE_POOLS", "").split(",")
            if value.strip()
        }
        resource_pool = request.target_selector.resource_pool
        if allowed_pools and resource_pool and resource_pool not in allowed_pools:
            raise IntegrationError(
                "PERMISSION_DENIED",
                "The requested resource pool is not authorized for this integration",
                status_code=403,
                action_id=request.action_id,
            )
        max_concurrent = self._bounded_env_int("AGENT_MAX_CONCURRENT_RUNS", 4, 1, 100)
        active = conn.execute(
            """
            SELECT COUNT(*) FROM integration_runs ir
            JOIN test_case_runs tr ON ir.native_kind = 'test_case' AND ir.native_id = tr.id
            WHERE ir.service_principal = ? AND ir.project_id = ?
              AND tr.status IN ('queued', 'running')
            """,
            (principal.principal_id, request.project_id),
        ).fetchone()
        if active is not None and int(active[0] or 0) >= max_concurrent:
            raise IntegrationError(
                "RATE_LIMITED",
                "The integration has reached its concurrent run quota",
                status_code=429,
                retryable=True,
                retry_after_ms=5000,
                action_id=request.action_id,
            )

    @staticmethod
    def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(os.getenv(name, str(default)))
        except ValueError:
            value = default
        return max(minimum, min(value, maximum))

    def _get_mapping(
        self, external_run_id: str, project_id: str, principal: IntegrationPrincipal,
        *, allow_platform_read: bool = False,
    ) -> dict[str, Any]:
        self._require_project(principal, project_id)
        with self.database.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM integration_runs
                WHERE external_run_id = ? AND project_id = ?
                  AND (service_principal = ? OR (? = 1 AND service_principal = 'platform-system'))
                """,
                (external_run_id, project_id, principal.principal_id, int(allow_platform_read)),
            ).fetchone()
        if row is None:
            raise IntegrationError("NOT_FOUND", "Run not found", status_code=404)
        mapping = dict(row)
        mapping["execution_job_ids"] = self._json(mapping.get("execution_job_ids"), [])
        mapping["context_snapshot"] = self._json(mapping.get("context_snapshot"), {})
        return mapping

    def _normalize_result(
        self, mapping: dict[str, Any], native: dict[str, Any], *, revision: int
    ) -> dict[str, Any]:
        native_status = str(native.get("status") or "unknown")
        statuses = {
            "queued": ("queued", "not_evaluated"),
            "running": ("running", "not_evaluated"),
            "passed": ("succeeded", "passed"),
            "failed": ("failed", "failed"),
            "skipped": ("succeeded", "inconclusive"),
            "canceled": ("canceled", "not_evaluated"),
        }
        execution_status, verdict = statuses.get(native_status, ("unknown", "not_evaluated"))
        summary = native.get("performance_summary") or {}
        context = mapping.get("context_snapshot") or {}
        findings = []
        if native_status == "failed":
            findings.append(
                {
                    "finding_id": f"finding-{mapping['external_run_id']}-test-failure",
                    "kind": "test_failure",
                    "severity": "high",
                    "summary": native.get("result_summary") or "Test run failed",
                    "fact_source": "platform_native_result",
                }
            )
        environment = {
            **(context.get("environment") or {}),
            "target_os": native.get("target_platform"),
            "device_id": native.get("device_id"),
        }
        missing_fields = sorted(
            key
            for key, value in {
                "build.hash": (context.get("build") or {}).get("sha256"),
                "build.revision": (context.get("build") or {}).get("revision"),
                "environment.environment_fingerprint": environment.get("environment_fingerprint"),
                "environment.device_model": environment.get("device_model"),
            }.items()
            if value in {None, ""}
        )
        return {
            "schema_version": "1.0",
            "normalization_version": mapping.get("normalization_version", "1.0"),
            "run_ref": self._run_ref(mapping["project_id"], mapping["external_run_id"]),
            "revision": revision,
            "execution_status": execution_status,
            "test_verdict": verdict,
            "execution_source": summary.get("execution_source", "real"),
            "raw_status": native_status,
            "started_at": native.get("started_at"),
            "finished_at": native.get("finished_at"),
            "build": context.get("build"),
            "test_ref": context.get("test_ref"),
            "environment": environment,
            "findings": findings,
            "evidence_manifest_ref": (
                f"/api/integrations/v1/runs/{mapping['external_run_id']}/evidence"
            ),
            "metrics": summary.get("metrics") or {},
            "missing_fields": missing_fields,
            "native_reference": {
                "kind": mapping.get("native_kind"),
                "id": mapping.get("native_id"),
                "execution_job_ids": mapping.get("execution_job_ids") or [],
            },
        }

    def _context_snapshot(
        self, request: RunSubmit, case: dict[str, Any], native: dict[str, Any]
    ) -> dict[str, Any]:
        build = request.build_ref.model_dump(mode="json") if request.build_ref else {
            "id": None, "sha256": None, "revision": None, "configuration": None
        }
        return {
            "project_id": request.project_id,
            "build": build,
            "test_ref": {
                "test_id": request.test_ref.test_id,
                "version": case.get("updated_at"),
            },
            "environment": {
                "target_kind": request.target_selector.target_kind,
                "target_id": native.get("device_id"),
                "resource_pool": request.target_selector.resource_pool,
                "environment_fingerprint": request.target_selector.environment_fingerprint,
                "device_model": None,
            },
            "parameters": request.parameters,
            "captured_at": self._now(),
        }

    def _next_revision(self, external_run_id: str, native: dict[str, Any]) -> int:
        with self.database.connect() as conn:
            row = conn.execute(
                """
                SELECT revision, result FROM integration_result_snapshots
                WHERE external_run_id = ? ORDER BY revision DESC LIMIT 1
                """,
                (external_run_id,),
            ).fetchone()
        if row is None:
            return 1
        previous = self._json(row["result"], {})
        previous_raw = previous.get("raw_status")
        previous_finished = previous.get("finished_at")
        if previous_raw == native.get("status") and previous_finished == native.get("finished_at"):
            return int(row["revision"])
        return int(row["revision"]) + 1

    def _save_snapshot_if_changed(self, result: dict[str, Any]) -> None:
        digest = self._json_hash(result)
        with self.database.connect() as conn:
            existing = conn.execute(
                """
                SELECT result_hash FROM integration_result_snapshots
                WHERE external_run_id = ? AND revision = ?
                """,
                (result["run_ref"]["run_id"], result["revision"]),
            ).fetchone()
            if existing is None:
                self._insert_snapshot(conn, result, digest=digest)

    def _insert_snapshot(
        self, conn: DatabaseConnection, result: dict[str, Any], *, digest: str | None = None
    ) -> None:
        conn.execute(
            """
            INSERT INTO integration_result_snapshots (
              id, external_run_id, revision, result_hash, result, snapshotted_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                result["run_ref"]["run_id"],
                result["revision"],
                digest or self._json_hash(result),
                json.dumps(result, ensure_ascii=False, sort_keys=True),
                self._now(),
            ),
        )

    def _replay_after_conflict(
        self, request: RunSubmit, principal: IntegrationPrincipal, request_hash: str
    ) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = self._command_by_key(
                conn, principal.principal_id, request.project_id, request.idempotency_key
            )
        return self._command_replay(row, request_hash, request.action_id) if row else None

    @staticmethod
    def _command_by_key(
        conn: DatabaseConnection, principal_id: str, project_id: str, key: str
    ):
        return conn.execute(
            """
            SELECT * FROM integration_commands
            WHERE service_principal = ? AND project_id = ? AND idempotency_key = ?
            """,
            (principal_id, project_id, key),
        ).fetchone()

    @staticmethod
    def _command_replay(row, request_hash: str, action_id: str) -> dict[str, Any]:
        if str(row["request_hash"]) != request_hash:
            raise IntegrationError(
                "IDEMPOTENCY_CONFLICT",
                "The idempotency key was already used with different parameters",
                status_code=409,
                action_id=action_id,
            )
        response = IntegrationRunFacade._json(row["response"], {})
        if not response:
            raise IntegrationError(
                "CONNECTION_LOST",
                "The original command has not reached a durable result",
                status_code=503,
                retryable=True,
                retry_after_ms=1000,
                action_id=action_id,
                side_effect_status="unknown",
            )
        response["idempotent_replay"] = True
        return response

    @staticmethod
    def _mapping_from_values(
        *, external_run_id: str, project_id: str, native_id: str,
        context: dict[str, Any], job_ids: list[str]
    ) -> dict[str, Any]:
        return {
            "external_run_id": external_run_id,
            "project_id": project_id,
            "native_kind": "test_case",
            "native_id": native_id,
            "execution_job_ids": job_ids,
            "context_snapshot": context,
            "normalization_version": "1.0",
        }

    def _run_ref(self, project_id: str, external_run_id: str) -> dict[str, str]:
        return {
            "provider_id": self.provider_id,
            "project_id": project_id,
            "run_id": external_run_id,
        }

    @staticmethod
    def _require_project(principal: IntegrationPrincipal, project_id: str) -> None:
        if not principal.permits_project(project_id):
            raise IntegrationError(
                "PERMISSION_DENIED", "The service identity cannot access this project", status_code=403
            )

    @staticmethod
    def _json_hash(value: Any) -> str:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _json(value: str | None, default: Any) -> Any:
        try:
            return json.loads(value or "")
        except (json.JSONDecodeError, TypeError):
            return default

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
