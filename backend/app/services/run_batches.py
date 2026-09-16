from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.config import get_unreal_project_config
from app.database import Database, DatabaseRow
from app.services.automation import PerformanceTool
from app.services.catalog import TestCatalogService, TestCaseRunCreate
from app.services.execution_queue import ExecutionCancelled, ExecutionContext, PersistentExecutionQueue


BatchStatus = Literal["dry_run", "queued", "running", "passed", "failed", "canceled"]
ItemStatus = Literal["pending", "queued", "running", "passed", "failed", "skipped", "canceled"]


class RunBatchTarget(BaseModel):
    platform: Literal["android", "windows", "windows_client", "windows_server"] = "android"
    device_id: str = Field(default="demo-device-001", min_length=1, max_length=255)
    package_name: str = Field(default_factory=lambda: get_unreal_project_config().package_name)
    build_path: str | None = None
    install_policy: Literal["never", "if_missing", "replace"] = "never"
    execution_mode: Literal["replay_bridge", "compatibility"] = "replay_bridge"


class RunBatchExecutionPolicy(BaseModel):
    repeat_count: int = Field(default=1, ge=1, le=20)
    stop_on_failure: bool = False
    default_retry_count: int = Field(default=0, ge=0, le=5)
    default_timeout_seconds: int = Field(default=600, ge=10, le=21600)
    case_interval_seconds: float = Field(default=0, ge=0, le=300)
    priority: int = Field(default=50, ge=0, le=100)


class RunBatchCollectionPolicy(BaseModel):
    performance_tool: PerformanceTool = "none"
    screenshot_on_failure: bool = True
    collect_logs: bool = True
    record_video: bool = False


class RunBatchCaseSelection(BaseModel):
    case_id: str = Field(min_length=1, max_length=255)
    order: int = Field(ge=1)
    enabled: bool = True
    repeat_count: int | None = Field(default=None, ge=1, le=20)
    timeout_seconds: int | None = Field(default=None, ge=10, le=21600)
    retry_count: int | None = Field(default=None, ge=0, le=5)


class TestRunBatchCreate(BaseModel):
    name: str = Field(min_length=1, max_length=512)
    target: RunBatchTarget = Field(default_factory=RunBatchTarget)
    execution: RunBatchExecutionPolicy = Field(default_factory=RunBatchExecutionPolicy)
    collection: RunBatchCollectionPolicy = Field(default_factory=RunBatchCollectionPolicy)
    cases: list[RunBatchCaseSelection] = Field(min_length=1, max_length=200)
    execute: bool = True

    @model_validator(mode="after")
    def validate_case_selection(self) -> "TestRunBatchCreate":
        case_ids = [item.case_id for item in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("A test case can only appear once in a run batch")
        orders = [item.order for item in self.cases if item.enabled]
        if len(orders) != len(set(orders)):
            raise ValueError("Enabled test cases must have unique order values")
        if not any(item.enabled for item in self.cases):
            raise ValueError("At least one test case must be enabled")
        return self


class TestRunBatchService:
    TERMINAL_RUN_STATUSES = {"passed", "failed", "skipped", "canceled"}

    def __init__(
        self,
        catalog_service: TestCatalogService,
        database: Database | None = None,
        job_queue: PersistentExecutionQueue | None = None,
        poll_interval_seconds: float = 0.5,
    ) -> None:
        self.catalog = catalog_service
        self.database = database or catalog_service.database
        self.job_queue = job_queue
        self.poll_interval_seconds = max(0.05, poll_interval_seconds)
        self.database.initialize_schema()

    def preview(self, payload: TestRunBatchCreate) -> dict[str, Any]:
        resolved = self._resolve(payload)
        return {
            "valid": True,
            "atomic_run_count": len(resolved["items"]),
            "selected_case_count": len(resolved["cases"]),
            "target_platform": resolved["target"]["platform"],
            "device_id": resolved["target"]["device_id"],
            "resolved_config": resolved,
        }

    def create(self, payload: TestRunBatchCreate) -> dict[str, Any]:
        resolved = self._resolve(payload)
        batch_id = str(uuid.uuid4())
        now = self._now()
        config_json = payload.model_dump_json()
        resolved_json = json.dumps(resolved, ensure_ascii=False, sort_keys=True)
        status: BatchStatus = "queued" if payload.execute else "dry_run"
        summary = (
            f"Queued {len(resolved['items'])} test case run(s)."
            if payload.execute
            else f"Validated {len(resolved['items'])} test case run(s) as a dry run."
        )
        with self.database.connect() as conn:
            conn.execute(
                """
                INSERT INTO test_run_batches (
                  id, name, target_platform, device_id, status, config, resolved_config,
                  config_hash, cancel_requested, summary, created_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    payload.name,
                    resolved["target"]["platform"],
                    resolved["target"]["device_id"],
                    status,
                    config_json,
                    resolved_json,
                    hashlib.sha256(resolved_json.encode("utf-8")).hexdigest(),
                    summary,
                    now,
                    now if not payload.execute else None,
                    now if not payload.execute else None,
                ),
            )
            for item in resolved["items"]:
                conn.execute(
                    """
                    INSERT INTO test_run_batch_items (
                      id, batch_id, case_id, case_name, sequence_number, repeat_index,
                      status, run_ids, resolved_config, error, created_at, started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, '', ?, NULL, NULL)
                    """,
                    (
                        str(uuid.uuid4()),
                        batch_id,
                        item["case_id"],
                        item["case_name"],
                        item["sequence_number"],
                        item["repeat_index"],
                        "pending" if payload.execute else "skipped",
                        json.dumps(item, ensure_ascii=False, sort_keys=True),
                        now,
                    ),
                )
        if payload.execute:
            if self.job_queue is None:
                raise RuntimeError("A persistent execution queue is required for run batches")
            try:
                self.job_queue.enqueue(
                    "test_run_batch",
                    {"batch_id": batch_id},
                    job_key=self._job_key(batch_id),
                    target_platform="coordinator",
                    target_id=f"test-run-batch:{resolved['target']['device_id']}",
                    priority=payload.execution.priority,
                )
            except Exception as exc:
                self._update_batch(
                    batch_id,
                    status="failed",
                    summary=f"Failed to enqueue run batch: {exc}",
                    finished_at=self._now(),
                )
                raise
        batch = self.get(batch_id)
        assert batch is not None
        return batch

    def list(self, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        page = max(1, page)
        page_size = max(1, min(page_size, 100))
        offset = (page - 1) * page_size
        with self.database.connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM test_run_batches").fetchone()[0])
            rows = conn.execute(
                "SELECT * FROM test_run_batches ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (page_size, offset),
            ).fetchall()
        return {
            "items": [self._enrich(self._batch_from_row(row)) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def get(self, batch_id: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM test_run_batches WHERE id = ?", (batch_id,)).fetchone()
        return self._enrich(self._batch_from_row(row)) if row else None

    def request_cancel(self, batch_id: str) -> dict[str, Any] | None:
        batch = self.get(batch_id)
        if batch is None or batch["status"] in {"passed", "failed", "canceled", "dry_run"}:
            return batch
        now = self._now()
        if self.job_queue is not None:
            coordinator = self.job_queue.get_by_key(self._job_key(batch_id))
            if coordinator:
                self.job_queue.request_cancel(coordinator["id"])
            for item in batch["items"]:
                for run_id in item["run_ids"]:
                    run = self.catalog.get_run(run_id)
                    if run and run["status"] in {"queued", "running"}:
                        job = self.job_queue.get_by_key(f"test-case-run:{run_id}")
                        if job:
                            self.job_queue.request_cancel(job["id"])
                        self.catalog.mark_run_canceled(run_id)
        fields: dict[str, Any] = {
            "cancel_requested": 1,
            "summary": "Cancellation requested for the run batch.",
        }
        if batch["status"] == "queued":
            fields.update(status="canceled", finished_at=now)
            self._finish_remaining_items(batch_id, "canceled", "Batch canceled before execution.")
        self._update_batch(batch_id, **fields)
        return self.get(batch_id)

    def execute_job(self, job_payload: dict[str, Any], context: ExecutionContext) -> dict[str, Any]:
        batch_id = job_payload["batch_id"]
        batch = self.get(batch_id)
        if batch is None:
            raise KeyError(batch_id)
        self._update_batch(
            batch_id,
            status="running",
            summary="Run batch is executing selected test cases in order.",
            started_at=self._now(),
        )
        resolved = batch["resolved_config"]
        failed = 0
        try:
            items = self.get(batch_id)["items"]
            index = 0
            while index < len(items):
                context.raise_if_cancelled()
                if self._cancel_requested(batch_id):
                    raise ExecutionCancelled("Run batch cancellation requested")
                group = self._shared_cqtest_group(items, index, resolved)
                if len(group) >= 2:
                    failed += self._execute_group(batch_id, group, resolved, context)
                    index += len(group)
                    continue
                item = items[index]
                result = self._execute_item(batch_id, item, resolved, context)
                index += 1
                if result == "failed":
                    failed += 1
                    if resolved["execution"]["stop_on_failure"]:
                        self._finish_remaining_items(
                            batch_id,
                            "skipped",
                            f"Skipped after {item['case_name']} failed.",
                        )
                        break
                interval = float(resolved["execution"]["case_interval_seconds"])
                if interval:
                    self._wait_with_cancellation(interval, context)
        except ExecutionCancelled:
            self._finish_remaining_items(batch_id, "canceled", "Batch canceled.")
            self._update_batch(
                batch_id,
                status="canceled",
                summary="Run batch was canceled.",
                finished_at=self._now(),
            )
            raise
        final_status: BatchStatus = "failed" if failed else "passed"
        self._update_batch(
            batch_id,
            status=final_status,
            summary=(
                f"Run batch completed with {failed} failed item(s)."
                if failed
                else "All run batch items passed."
            ),
            finished_at=self._now(),
        )
        result = {"batch_id": batch_id, "status": final_status, "failed_items": failed}
        if final_status != "passed":
            raise RuntimeError(f"Run batch completed with {failed} failed item(s).")
        return result

    def _shared_cqtest_group(
        self,
        items: list[dict[str, Any]],
        start: int,
        resolved: dict[str, Any],
    ) -> list[dict[str, Any]]:
        execution = resolved["execution"]
        if execution["stop_on_failure"] or float(execution["case_interval_seconds"]) != 0:
            return []
        first = items[start]
        first_config = first["resolved_config"]
        if not self._is_shareable_cqtest(first_config):
            return []
        key = self._shared_cqtest_key(first_config)
        group: list[dict[str, Any]] = []
        case_ids: set[str] = set()
        for item in items[start:]:
            config = item["resolved_config"]
            if (
                not self._is_shareable_cqtest(config)
                or self._shared_cqtest_key(config) != key
                or item["case_id"] in case_ids
            ):
                break
            group.append(item)
            case_ids.add(item["case_id"])
        return group if len(group) >= 2 else []

    @staticmethod
    def _is_shareable_cqtest(config: dict[str, Any]) -> bool:
        execution_config = config.get("execution_config") or {}
        return (
            config.get("framework") == "cqtest"
            and config.get("target_platform") == "windows_client"
            and config.get("performance_tool") in {"none", "unreal_insights"}
            and int(config.get("retry_count") or 0) == 0
            and execution_config.get("suite_id") == "automation_platform_cqtest"
        )

    @staticmethod
    def _shared_cqtest_key(config: dict[str, Any]) -> str:
        execution_config = config.get("execution_config") or {}
        runtime_config = {
            "target_platform": config.get("target_platform"),
            "device_id": config.get("device_id"),
            "map_name": config.get("map_name"),
            "performance_tool": config.get("performance_tool"),
            "suite_id": execution_config.get("suite_id"),
            "client_count": execution_config.get("client_count"),
            "server_address": execution_config.get("server_address"),
            "profile_seconds": execution_config.get("profile_seconds"),
            "profile_server": execution_config.get("profile_server"),
            "client_random_walk": execution_config.get("client_random_walk"),
            "random_walk_change_seconds": execution_config.get("random_walk_change_seconds"),
            "extra_args": execution_config.get("extra_args") or [],
        }
        return json.dumps(runtime_config, ensure_ascii=False, sort_keys=True)

    def _execute_group(
        self,
        batch_id: str,
        items: list[dict[str, Any]],
        resolved: dict[str, Any],
        context: ExecutionContext,
    ) -> int:
        started_at = self._now()
        for item in items:
            self._update_item(item["id"], status="running", started_at=started_at)
        target = resolved["target"]
        first_config = items[0]["resolved_config"]
        try:
            runs = self.catalog.run_cqtest_group(
                [item["resolved_config"] for item in items],
                TestCaseRunCreate(
                    device_id=first_config["device_id"],
                    target_platform=first_config["target_platform"],
                    package_name=target["package_name"],
                    performance_tool=first_config["performance_tool"],
                    install_policy="never",
                    execution_mode=target["execution_mode"],
                    build_path=target.get("build_path"),
                ),
                context,
            )
        except ExecutionCancelled:
            for item in items:
                self._update_item(
                    item["id"], status="canceled", finished_at=self._now(), error="Batch canceled."
                )
            raise
        except Exception as exc:
            for item in items:
                self._update_item(
                    item["id"], status="failed", finished_at=self._now(), error=str(exc)
                )
            return len(items)

        failed = 0
        for item, run in zip(items, runs):
            if run is None:
                status: ItemStatus = "failed"
                error = "Shared CQTest run result is missing."
            elif run["status"] == "passed":
                status = "passed"
                error = ""
            elif run["status"] == "skipped":
                status = "skipped"
                error = run.get("result_summary") or "Test case was skipped."
            else:
                status = "failed"
                error = run.get("result_summary") or f"Run ended as {run['status']}"
            if status == "failed":
                failed += 1
            self._update_item(
                item["id"],
                status=status,
                run_ids=[run["id"]] if run else [],
                finished_at=self._now(),
                error=error,
            )
        return failed

    def _execute_item(
        self,
        batch_id: str,
        item: dict[str, Any],
        resolved: dict[str, Any],
        context: ExecutionContext,
    ) -> str:
        item_config = item["resolved_config"]
        run_ids = list(item["run_ids"])
        attempts = int(item_config["retry_count"]) + 1
        last_error = ""
        self._update_item(item["id"], status="running", started_at=self._now())
        for _attempt in range(attempts):
            context.raise_if_cancelled()
            target = resolved["target"]
            run = self.catalog.run_case(
                item["case_id"],
                TestCaseRunCreate(
                    device_id=item_config["device_id"],
                    target_platform=item_config["target_platform"],
                    package_name=target["package_name"],
                    performance_tool=item_config["performance_tool"],
                    install_policy=target["install_policy"] if item_config["target_platform"] == "android" else "never",
                    execution_mode=target["execution_mode"],
                    build_path=target.get("build_path"),
                ),
            )
            run_ids.append(run["id"])
            self._update_item(item["id"], status="queued", run_ids=run_ids)
            terminal = self._wait_for_run(run["id"], int(item_config["timeout_seconds"]), context)
            if terminal["status"] == "passed":
                self._update_item(
                    item["id"], status="passed", run_ids=run_ids, finished_at=self._now(), error=""
                )
                return "passed"
            if terminal["status"] == "skipped":
                self._update_item(
                    item["id"],
                    status="skipped",
                    run_ids=run_ids,
                    finished_at=self._now(),
                    error=terminal.get("result_summary") or "Test case was skipped.",
                )
                return "skipped"
            last_error = terminal.get("result_summary") or f"Run ended as {terminal['status']}"
        self._update_item(
            item["id"], status="failed", run_ids=run_ids, finished_at=self._now(), error=last_error
        )
        return "failed"

    def _wait_for_run(self, run_id: str, timeout_seconds: int, context: ExecutionContext) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_seconds
        while True:
            context.raise_if_cancelled()
            run = self.catalog.get_run(run_id)
            if run is None:
                raise RuntimeError(f"Test case run disappeared: {run_id}")
            if run["status"] in self.TERMINAL_RUN_STATUSES:
                return run
            if time.monotonic() >= deadline:
                if self.job_queue is not None:
                    job = self.job_queue.get_by_key(f"test-case-run:{run_id}")
                    if job:
                        self.job_queue.request_cancel(job["id"])
                self.catalog.mark_run_canceled(run_id)
                timed_out = self.catalog.get_run(run_id)
                assert timed_out is not None
                timed_out["result_summary"] = f"Run batch item timed out after {timeout_seconds} seconds."
                return timed_out
            time.sleep(self.poll_interval_seconds)

    def _resolve(self, payload: TestRunBatchCreate) -> dict[str, Any]:
        target = payload.target.model_dump(mode="json")
        requested_platform = target["platform"]
        target["platform"] = "windows" if requested_platform.startswith("windows") else "android"
        target["device_id"] = (
            target["device_id"] if target["platform"] == "android" else "local-windows"
        )
        ordered = sorted((item for item in payload.cases if item.enabled), key=lambda item: item.order)
        resolved_cases: list[dict[str, Any]] = []
        atomic_items: list[dict[str, Any]] = []
        sequence_number = 0
        for selection in ordered:
            case = self.catalog.get_case(selection.case_id)
            if case is None:
                raise ValueError(f"Unknown test case: {selection.case_id}")
            if case["status"] != "ready":
                raise ValueError(f"Test case is not ready: {case['name']} ({case['status']})")
            concrete_platform = self._concrete_platform(
                case.get("target_platforms") or [], requested_platform
            )
            if concrete_platform is None:
                raise ValueError(f"Test case does not support {target['platform']}: {case['name']}")
            concrete_device_id = self._device_id_for_platform(concrete_platform, payload.target.device_id)
            execution_config = self._execution_config(case, concrete_platform)
            TestCaseRunCreate(
                device_id=concrete_device_id,
                target_platform=concrete_platform,
                package_name=target["package_name"],
                performance_tool=payload.collection.performance_tool,
                install_policy=target["install_policy"] if concrete_platform == "android" else "never",
                execution_mode=target["execution_mode"],
                build_path=target.get("build_path"),
            )
            repeat_count = selection.repeat_count or payload.execution.repeat_count
            item_base = {
                "case_id": case["id"],
                "case_name": case["name"],
                "order": selection.order,
                "framework": case["framework"],
                "suite": case["suite"],
                "map_name": execution_config.get("map_name", case.get("map_name", "")),
                "run_filter": execution_config.get("run_filter", case.get("run_filter", "")),
                "automation_path": execution_config.get("automation_path", case.get("automation_path", "")),
                "execution_config": execution_config,
                "target_platform": concrete_platform,
                "device_id": concrete_device_id,
                "repeat_count": repeat_count,
                "timeout_seconds": selection.timeout_seconds or payload.execution.default_timeout_seconds,
                "retry_count": selection.retry_count if selection.retry_count is not None else payload.execution.default_retry_count,
                "performance_tool": (
                    payload.collection.performance_tool
                    if case.get("supports_performance_capture", True)
                    else "none"
                ),
            }
            resolved_cases.append(item_base)
            for repeat_index in range(1, repeat_count + 1):
                sequence_number += 1
                atomic_items.append(
                    {**item_base, "sequence_number": sequence_number, "repeat_index": repeat_index}
                )
        return {
            "schema_version": 1,
            "name": payload.name,
            "target": target,
            "execution": payload.execution.model_dump(mode="json"),
            "collection": payload.collection.model_dump(mode="json"),
            "cases": resolved_cases,
            "items": atomic_items,
        }

    @staticmethod
    def _canonical_platform(platform: str) -> str:
        return "windows_client" if platform == "windows" else platform

    @classmethod
    def _supports_platform(cls, supported: list[str], target: str) -> bool:
        normalized = {cls._canonical_platform(value) for value in supported}
        return target in normalized

    @classmethod
    def _concrete_platform(cls, supported: list[str], requested: str) -> str | None:
        normalized = {cls._canonical_platform(value) for value in supported}
        if requested == "windows":
            if "windows_client" in normalized:
                return "windows_client"
            if "windows_server" in normalized:
                return "windows_server"
            return None
        concrete = cls._canonical_platform(requested)
        return concrete if concrete in normalized else None

    @classmethod
    def _execution_config(cls, case: dict[str, Any], target: str) -> dict[str, Any]:
        for config in case.get("execution_configs") or []:
            if cls._canonical_platform(config.get("target_platform", "")) == target:
                return dict(config)
        raise ValueError(f"Test case has no execution config for {target}: {case['name']}")

    @staticmethod
    def _device_id_for_platform(platform: str, device_id: str) -> str:
        if platform == "android":
            return device_id
        if platform == "windows_server":
            return "local-windows-server"
        return "local-windows-client"

    def _wait_with_cancellation(self, seconds: float, context: ExecutionContext) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            context.raise_if_cancelled()
            time.sleep(min(self.poll_interval_seconds, max(0, deadline - time.monotonic())))

    def _cancel_requested(self, batch_id: str) -> bool:
        with self.database.connect() as conn:
            row = conn.execute(
                "SELECT cancel_requested FROM test_run_batches WHERE id = ?", (batch_id,)
            ).fetchone()
        return bool(row and row["cancel_requested"])

    def _finish_remaining_items(self, batch_id: str, status: ItemStatus, reason: str) -> None:
        with self.database.connect() as conn:
            conn.execute(
                """
                UPDATE test_run_batch_items
                SET status = ?, error = ?, finished_at = ?
                WHERE batch_id = ? AND status IN ('pending', 'queued')
                """,
                (status, reason, self._now(), batch_id),
            )

    def _update_batch(self, batch_id: str, **fields: Any) -> None:
        self._update("test_run_batches", batch_id, fields)

    def _update_item(self, item_id: str, **fields: Any) -> None:
        if "run_ids" in fields:
            fields["run_ids"] = json.dumps(fields["run_ids"], ensure_ascii=False)
        self._update("test_run_batch_items", item_id, fields)

    def _update(self, table: str, row_id: str, fields: dict[str, Any]) -> None:
        if not fields:
            return
        allowed = {
            "test_run_batches": {"status", "summary", "cancel_requested", "started_at", "finished_at"},
            "test_run_batch_items": {"status", "run_ids", "error", "started_at", "finished_at"},
        }[table]
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Unsupported {table} update fields: {sorted(unknown)}")
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self.database.connect() as conn:
            conn.execute(
                f"UPDATE {table} SET {assignments} WHERE id = ?",
                (*fields.values(), row_id),
            )

    def _enrich(self, batch: dict[str, Any]) -> dict[str, Any]:
        with self.database.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM test_run_batch_items
                WHERE batch_id = ? ORDER BY sequence_number ASC, repeat_index ASC
                """,
                (batch["id"],),
            ).fetchall()
        batch["items"] = [self._item_from_row(row) for row in rows]
        counts: dict[str, int] = {}
        for item in batch["items"]:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        batch["counts"] = counts
        return batch

    @staticmethod
    def _batch_from_row(row: DatabaseRow) -> dict[str, Any]:
        data = dict(row)
        for field in ("config", "resolved_config"):
            try:
                data[field] = json.loads(data.get(field) or "{}")
            except json.JSONDecodeError:
                data[field] = {}
        data["cancel_requested"] = bool(data.get("cancel_requested"))
        return data

    @staticmethod
    def _item_from_row(row: DatabaseRow) -> dict[str, Any]:
        data = dict(row)
        for field, fallback in (("run_ids", []), ("resolved_config", {})):
            try:
                data[field] = json.loads(data.get(field) or json.dumps(fallback))
            except json.JSONDecodeError:
                data[field] = fallback
        return data

    @staticmethod
    def _job_key(batch_id: str) -> str:
        return f"test-run-batch:{batch_id}"

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
