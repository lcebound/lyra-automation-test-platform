from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal

from sqlalchemy.exc import IntegrityError

from app.database import Database, DatabaseConnection, DatabaseRow
from app.services.telemetry import job_id_var, request_id_var, trace_id_var, measure_stage
from app.services.execution_results import reconcile_execution_result
from app.storage.transaction_retry import TransactionRetryTracker, retry_mysql_deadlock


ExecutionJobStatus = Literal["queued", "dispatch_pending", "running", "recovering", "passed", "failed", "canceled"]
ExecutionHandler = Callable[[dict[str, Any], "ExecutionContext"], dict[str, Any] | None]


class ExecutionCancelled(RuntimeError):
    pass


class RetryableExecutionError(RuntimeError):
    pass


@dataclass(frozen=True)
class LeaseRenewal:
    job_id: str
    worker_id: str
    fencing_token: int
    assignment_version: int


def target_resource_id(target_platform: str, target_id: str) -> str:
    platform = (target_platform or "unknown").strip().lower()
    identifier = (target_id or "local").strip()
    if platform in {"windows", "windows_client"}:
        return "windows:client"
    if platform == "windows_server":
        return "windows:server"
    if platform in {"windows_editor", "editor"}:
        return "windows:editor"
    if platform == "android":
        return f"android:{identifier}"
    return f"{platform}:{identifier}"


def node_scoped_resource_id(resource_id: str, node_id: str) -> str:
    """Scope host-local Windows locks while preserving logical/Android resources."""
    if node_id and resource_id.startswith("windows:"):
        return f"windows:{node_id}:{resource_id.removeprefix('windows:')}"
    return resource_id


class PersistentExecutionQueue(TransactionRetryTracker):
    """Database-backed dispatch queue with one active job per execution target."""

    def __init__(self, database: Database, lease_seconds: int = 90, *, enqueue_mode: str = "poll") -> None:
        self.database = database
        if enqueue_mode not in {"poll", "scheduler"}:
            raise ValueError("enqueue_mode must be poll or scheduler")
        self.enqueue_mode = enqueue_mode
        self.lease_seconds = max(15, lease_seconds)
        self._recovery_interval_seconds = 5.0
        self._last_recovery_monotonic = 0.0
        self._recovery_guard = threading.Lock()
        self._initialize_transaction_retries()
        self.database.initialize_schema()

    def enqueue(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        job_key: str,
        target_platform: str,
        target_id: str,
        priority: int = 50,
        max_attempts: int = 1,
        required_resources: list[tuple[str, str]] | None = None,
        connection: DatabaseConnection | None = None,
    ) -> dict[str, Any]:
        if not kind.strip():
            raise ValueError("Execution job kind is required")
        if not job_key.strip():
            raise ValueError("Execution job key is required")
        if connection is not None:
            return self._enqueue_in_transaction(
                connection,
                kind,
                payload,
                job_key=job_key,
                target_platform=target_platform,
                target_id=target_id,
                priority=priority,
                max_attempts=max_attempts,
                required_resources=required_resources,
            )
        try:
            with self.database.connect() as conn:
                return self._enqueue_in_transaction(
                    conn,
                    kind,
                    payload,
                    job_key=job_key,
                    target_platform=target_platform,
                    target_id=target_id,
                    priority=priority,
                    max_attempts=max_attempts,
                    required_resources=required_resources,
                )
        except IntegrityError:
            existing = self.get_by_key(job_key)
            if existing is None:
                raise
            return {**existing, "idempotent_replay": True}

    def _enqueue_in_transaction(
        self,
        conn: DatabaseConnection,
        kind: str,
        payload: dict[str, Any],
        *,
        job_key: str,
        target_platform: str,
        target_id: str,
        priority: int,
        max_attempts: int,
        required_resources: list[tuple[str, str]] | None,
    ) -> dict[str, Any]:
        """Create a queue job using a caller-owned business transaction."""
        resource_id = target_resource_id(target_platform, target_id)
        resource_ids = {resource_id}
        for platform, identifier in required_resources or []:
            resource_ids.add(target_resource_id(platform, identifier))
        job_id = str(uuid.uuid4())
        now = self._now()
        assigned_node_id, scheduler_reason, assignment_policy = self._resolve_assignment(
            conn,
            resource_ids,
            target_platform=target_platform,
            target_id=target_id,
        )
        resource_ids = {
            node_scoped_resource_id(item, assigned_node_id) for item in resource_ids
        }
        resource_id = node_scoped_resource_id(resource_id, assigned_node_id)
        conn.execute(
            """
            INSERT INTO execution_jobs (
              id, job_key, kind, target_platform, target_id,
              requested_target_id, assignment_policy, request_id, trace_id, payload,
              status, priority, attempt, max_attempts, lease_owner,
              assigned_node_id, fencing_token, dispatch_mode, available_at,
              lease_expires_at, heartbeat_at, cancel_requested, result,
              error, failure_class, scheduler_reason,
              created_at, updated_at, started_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, 0, ?, '', ?,
                      0, ?, NULL, NULL, NULL, 0, '{}', '', '', ?, ?, ?, NULL, NULL)
            """,
            (
                job_id,
                job_key,
                kind.strip(),
                target_platform.strip().lower(),
                resource_id,
                target_id.strip(),
                assignment_policy,
                request_id_var.get(),
                trace_id_var.get(),
                json.dumps(payload, ensure_ascii=False),
                max(0, min(int(priority), 100)),
                max(1, int(max_attempts)),
                assigned_node_id,
                self.enqueue_mode,
                scheduler_reason,
                now,
                now,
            ),
        )
        for required_id in sorted(resource_ids):
            conn.execute(
                """
                INSERT INTO execution_job_resources (job_id, target_id)
                VALUES (?, ?)
                """,
                (job_id, required_id),
            )
        row = conn.execute("SELECT * FROM execution_jobs WHERE id = ?", (job_id,)).fetchone()
        assert row is not None
        return self._job_from_row(row)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM execution_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_from_row(row) if row else None

    def get_many(self, job_ids, *, supervisor_only=False) -> dict[str, dict[str, Any]]:
        """Read supervisor snapshots in bounded batches instead of one transaction per child."""
        ids = list(dict.fromkeys(job_ids))
        result = {}
        if not ids:
            return result
        with self.database.connect() as conn:
            for start in range(0, len(ids), 256):
                batch = ids[start:start + 256]
                placeholders = ",".join("?" for _ in batch)
                columns = "id, status, assignment_version, cancel_requested, lease_owner" if supervisor_only else "*"
                for row in conn.execute(f"SELECT {columns} FROM execution_jobs WHERE id IN ({placeholders})", tuple(batch)).fetchall():
                    if supervisor_only:
                        value = dict(row)
                        value["cancel_requested"] = bool(value["cancel_requested"])
                        result[row["id"]] = value
                    else:
                        result[row["id"]] = self._job_from_row(row)
        return result

    def get_by_key(self, job_key: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM execution_jobs WHERE job_key = ?", (job_key,)).fetchone()
        return self._job_from_row(row) if row else None

    def reconcile_assignments(self) -> int:
        """Repair queued node assignments after discovery or node loss."""
        changed = 0
        now = self._now()
        with self.database.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM execution_jobs
                WHERE status = 'queued'
                  AND target_platform IN (
                    'android', 'windows', 'windows_client',
                    'windows_server', 'windows_editor', 'editor'
                  )
                ORDER BY created_at ASC
                """
            ).fetchall()
            for row in rows:
                changed_this_job = False
                assigned = str(row["assigned_node_id"] or "")
                policy = str(row["assignment_policy"] or "legacy")
                if assigned:
                    node = conn.execute(
                        "SELECT status, expires_at FROM worker_nodes WHERE id = ?",
                        (assigned,),
                    ).fetchone()
                    node_ready = bool(
                        node and node["status"] == "ready" and str(node["expires_at"]) >= now
                    )
                    owner_changed = False
                    if row["target_platform"] == "android":
                        serial = str(row["target_id"]).removeprefix("android:")
                        device = conn.execute("SELECT owner_node_id FROM devices WHERE id = ?", (serial,)).fetchone()
                        owner_changed = device is None or device["owner_node_id"] != assigned
                    if node_ready and not owner_changed:
                        continue
                    if not owner_changed and policy != "auto_unique":
                        conn.execute(
                            """
                            UPDATE execution_jobs SET scheduler_reason = ?, updated_at = ?
                            WHERE id = ? AND status = 'queued'
                            """,
                            (f"assigned node {assigned} is offline; assignment is pinned", now, row["id"]),
                        )
                        continue
                    self._rewrite_job_resources(conn, str(row["id"]), "")
                    conn.execute(
                        """
                        UPDATE execution_jobs SET assigned_node_id = '', target_id = ?, updated_at = ?
                        WHERE id = ? AND status = 'queued'
                        """,
                        (self._unscoped_resource(str(row["target_id"])), now, row["id"]),
                    )
                    changed_this_job = True
                    assigned = ""

                resources = self._job_resources(conn, str(row["id"]), fallback=str(row["target_id"]))
                unscoped_resources = {self._unscoped_resource(item) for item in resources}
                new_node, reason, new_policy = self._resolve_assignment(
                    conn,
                    unscoped_resources,
                    target_platform=str(row["target_platform"]),
                    target_id=str(row["requested_target_id"] or ""),
                )
                if not new_node:
                    conn.execute(
                        """
                        UPDATE execution_jobs
                        SET assigned_node_id = '', scheduler_reason = ?, assignment_policy = ?, updated_at = ?
                        WHERE id = ? AND status = 'queued'
                        """,
                        (reason, new_policy, now, row["id"]),
                    )
                    if changed_this_job:
                        changed += 1
                    continue
                scoped = {
                    node_scoped_resource_id(item, new_node) for item in unscoped_resources
                }
                self._replace_job_resources(conn, str(row["id"]), scoped)
                target = node_scoped_resource_id(
                    self._unscoped_resource(str(row["target_id"])), new_node
                )
                conn.execute(
                    """
                    UPDATE execution_jobs
                    SET assigned_node_id = ?, target_id = ?, scheduler_reason = ?,
                        assignment_policy = ?, updated_at = ?
                    WHERE id = ? AND status = 'queued'
                    """,
                    (new_node, target, reason, new_policy, now, row["id"]),
                )
                changed += 1
        return changed

    def list(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        target_platform: str | None = None,
        assigned_node_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("status", status),
            ("kind", kind),
            ("target_platform", target_platform),
            ("assigned_node_id", assigned_node_id),
        ):
            if value:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        page = max(1, page)
        page_size = max(1, min(page_size, 100))
        offset = (page - 1) * page_size
        with self.database.connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) AS total FROM execution_jobs {where}", params).fetchone()[0])
            rows = conn.execute(
                f"""
                SELECT * FROM execution_jobs {where}
                ORDER BY created_at DESC LIMIT ? OFFSET ?
                """,
                (*params, page_size, offset),
            ).fetchall()
        return {
            "items": [self._job_from_row(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def stats(self) -> dict[str, Any]:
        now = self._now()
        throughput_cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        with self.database.connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS total FROM execution_jobs GROUP BY status"
            ).fetchall()
            queued = conn.execute(
                """
                SELECT COUNT(*) AS total, MIN(created_at) AS oldest
                FROM execution_jobs WHERE status = 'queued'
                """
            ).fetchone()
            waiting_assignment = conn.execute(
                """
                SELECT COUNT(*) AS total FROM execution_jobs
                WHERE status = 'queued' AND target_platform = 'android'
                  AND assigned_node_id = ''
                """
            ).fetchone()
            waiting_node_assignment = conn.execute(
                """
                SELECT COUNT(*) AS total FROM execution_jobs
                WHERE status = 'queued'
                  AND target_platform IN (
                    'android', 'windows', 'windows_client',
                    'windows_server', 'windows_editor', 'editor'
                  )
                  AND assigned_node_id = ''
                """
            ).fetchone()
            expired = conn.execute(
                """
                SELECT COUNT(*) AS total FROM execution_jobs
                WHERE status = 'running' AND lease_expires_at IS NOT NULL
                  AND lease_expires_at < ?
                """,
                (now,),
            ).fetchone()
            recent_terminal = conn.execute(
                """
                SELECT status, attempt, started_at, finished_at
                FROM execution_jobs
                WHERE status IN ('passed', 'failed', 'canceled')
                  AND finished_at IS NOT NULL
                ORDER BY finished_at DESC LIMIT 1000
                """
            ).fetchall()
            recent_throughput = conn.execute(
                """
                SELECT status, COUNT(*) AS total
                FROM execution_jobs
                WHERE status IN ('passed', 'failed', 'canceled')
                  AND finished_at >= ?
                GROUP BY status
                """,
                (throughput_cutoff,),
            ).fetchall()
        oldest = queued["oldest"] if queued else None
        queue_age_seconds = 0.0
        if oldest:
            try:
                queue_age_seconds = max(
                    0.0,
                    (
                        datetime.now(timezone.utc)
                        - datetime.fromisoformat(str(oldest))
                    ).total_seconds(),
                )
            except ValueError:
                queue_age_seconds = 0.0
        duration_by_status: dict[str, list[float]] = {}
        retry_attempts = 0
        for row in recent_terminal:
            retry_attempts += max(0, int(row["attempt"] or 0) - 1)
            try:
                duration = max(
                    0.0,
                    (
                        datetime.fromisoformat(str(row["finished_at"]))
                        - datetime.fromisoformat(str(row["started_at"]))
                    ).total_seconds(),
                )
            except (TypeError, ValueError):
                continue
            duration_by_status.setdefault(str(row["status"]), []).append(duration)
        return {
            "counts": {str(row["status"]): int(row["total"]) for row in rows},
            "queued": int(queued["total"]) if queued else 0,
            "oldest_queued_age_seconds": round(queue_age_seconds, 3),
            "waiting_for_device_assignment": (
                int(waiting_assignment["total"]) if waiting_assignment else 0
            ),
            "waiting_for_node_assignment": (
                int(waiting_node_assignment["total"]) if waiting_node_assignment else 0
            ),
            "expired_running_leases": int(expired["total"]) if expired else 0,
            "recent_terminal_sample_size": len(recent_terminal),
            "recent_retry_attempts": retry_attempts,
            "duration_by_status": {
                status: {"count": len(values), "sum_seconds": round(sum(values), 6)}
                for status, values in duration_by_status.items()
            },
            "completed_last_5m": {
                str(row["status"]): int(row["total"]) for row in recent_throughput
            },
        }

    def request_cancel(self, job_id: str) -> dict[str, Any] | None:
        now = self._now()
        with self.database.connect() as conn:
            row = conn.execute("SELECT status FROM execution_jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            if row["status"] == "queued":
                conn.execute(
                    """
                    UPDATE execution_jobs
                    SET status = 'canceled', cancel_requested = 1, updated_at = ?, finished_at = ?
                    WHERE id = ?
                    """,
                    (now, now, job_id),
                )
            elif row["status"] in {"dispatch_pending", "running", "recovering"}:
                conn.execute(
                    "UPDATE execution_jobs SET cancel_requested = 1, updated_at = ? WHERE id = ?",
                    (now, job_id),
                )
        return self.get(job_id)

    def assign_node(self, job_id: str, node_id: str) -> dict[str, Any] | None:
        if not node_id.strip():
            raise ValueError("Execution node id is required")
        now = self._now()
        with self.database.connect() as conn:
            row = conn.execute(
                "SELECT * FROM execution_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return None
            if row["status"] != "queued" or row["cancel_requested"]:
                raise ValueError("Only an active queued execution job can be assigned")
            if str(row["target_platform"]) not in {
                "windows",
                "windows_client",
                "windows_server",
                "windows_editor",
                "editor",
            }:
                raise ValueError("Manual node assignment is only supported for Windows jobs")
            node = conn.execute(
                """
                SELECT capabilities FROM worker_nodes
                WHERE id = ? AND status = 'ready' AND expires_at >= ?
                """,
                (node_id, now),
            ).fetchone()
            if node is None:
                raise ValueError(f"Execution node is not ready: {node_id}")
            try:
                capabilities = json.loads(node["capabilities"] or "{}")
            except json.JSONDecodeError:
                capabilities = {}
            if not isinstance(capabilities, dict) or capabilities.get("windows") is not True:
                raise ValueError(f"Execution node does not advertise Windows capability: {node_id}")
            resources = self._job_resources(conn, job_id, fallback=str(row["target_id"]))
            scoped = {
                node_scoped_resource_id(self._unscoped_resource(item), node_id)
                for item in resources
            }
            self._replace_job_resources(conn, job_id, scoped)
            target = node_scoped_resource_id(
                self._unscoped_resource(str(row["target_id"])), node_id
            )
            conn.execute(
                """
                UPDATE execution_jobs
                SET assigned_node_id = ?, target_id = ?, assignment_policy = 'manual',
                    scheduler_reason = ?, updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (node_id, target, f"manually assigned to Windows node {node_id}", now, job_id),
            )
        return self.get(job_id)

    def list_resource_leases(self) -> list[dict[str, Any]]:
        with self.database.connect() as conn:
            rows = conn.execute(
                """
                SELECT target_id, job_id, worker_id, acquired_at, expires_at, heartbeat_at
                FROM execution_resource_claims
                UNION ALL
                SELECT legacy.target_id, legacy.job_id, legacy.worker_id,
                       legacy.acquired_at, legacy.expires_at, legacy.heartbeat_at
                FROM execution_resource_leases AS legacy
                WHERE NOT EXISTS (
                    SELECT 1 FROM execution_resource_claims AS current
                    WHERE current.target_id = legacy.target_id
                )
                ORDER BY target_id ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    @retry_mysql_deadlock
    def claim(
        self,
        worker_id: str,
        kinds: set[str] | None = None,
        *,
        node_id: str | None = None,
        job_id: str | None = None,
        reserve_only: bool = False,
    ) -> dict[str, Any] | None:
        now = self._now()
        lease_expires = self._after(self.lease_seconds)
        with self.database.connect() as conn:
            if reserve_only:
                if not node_id:
                    raise ValueError("Scheduler reservations require an execution node")
                if conn.dialect == "sqlite":
                    conn.execute("UPDATE worker_nodes SET id = id WHERE id = ?", (node_id,))
                node_lock = " FOR UPDATE" if conn.dialect == "mysql" else ""
                node = conn.execute(f"SELECT * FROM worker_nodes WHERE id = ?{node_lock}", (node_id,)).fetchone()
                if node is None or node["status"] != "ready" or str(node["expires_at"]) < now:
                    return None
                caps = json.loads(node["capabilities"] or "{}")
                coordinators = set(caps.get("coordinator_kinds", []))
                executors = set(caps.get("execution_kinds", []))
                coordinator_marks = ",".join("?" for _ in coordinators)
                coordinator_count_sql = (f"COALESCE(SUM(CASE WHEN kind IN ({coordinator_marks}) THEN 1 ELSE 0 END),0)"
                                         if coordinators else "0")
                # Count execution and coordinator occupancy in one scalar query;
                # never copy every active task kind just to count it in Python.
                occupied_slots = conn.execute(
                    f"SELECT COUNT(*) AS n, {coordinator_count_sql} AS coordinator_n FROM execution_jobs "
                    "WHERE assigned_node_id = ? AND status IN ('dispatch_pending', 'running', 'recovering')",
                    (*sorted(coordinators), node_id),
                ).fetchone()
                if int(occupied_slots["n"]) >= int(node["max_concurrency"]):
                    return None
                if (caps.get("lease_service") or {}).get("healthy") is False:
                    return None
                # Admission only: active jobs retain their leases and cleanup
                # capacity. This decision uses the locked current node row,
                # never the scheduler's cached candidate capabilities.
                if (caps.get("performance_delivery") or {}).get("pause_new_tasks") is True:
                    kinds = coordinators if kinds is None else kinds & coordinators
                    if not kinds:
                        return None
                if coordinators:
                    coordinator_count = int(occupied_slots["coordinator_n"])
                    coordinator_slots = min(int(caps.get("coordinator_slots", 1)), max(1, int(node["max_concurrency"]) - 1))
                    allowed = set()
                    if coordinator_count < coordinator_slots:
                        allowed.update(coordinators)
                    if int(occupied_slots["n"]) - coordinator_count < int(node["max_concurrency"]) - coordinator_slots:
                        allowed.update(executors)
                    kinds = allowed if kinds is None else kinds & allowed
                    if not kinds:
                        return None
            self._recover_expired_if_due(conn, now)
            clauses = [
                "j.status = 'queued'",
                "j.cancel_requested = 0",
                """NOT EXISTS (
                    SELECT 1 FROM execution_job_resources AS candidate_resource
                    JOIN execution_job_resources AS contaminated_resource
                      ON contaminated_resource.target_id = candidate_resource.target_id
                    JOIN chaos_runs AS interrupted_chaos
                      ON interrupted_chaos.job_id = contaminated_resource.job_id
                    WHERE candidate_resource.job_id = j.id
                      AND interrupted_chaos.status IN ('cleanup_failed', 'interrupted')
                )""",
                "(j.available_at IS NULL OR j.available_at <= ?)",
                """NOT EXISTS (
                    SELECT 1 FROM execution_job_resources AS busy_resource
                    INNER JOIN execution_resource_claims AS active_claim
                      ON active_claim.target_id = busy_resource.target_id
                    WHERE busy_resource.job_id = j.id
                )""",
                """NOT EXISTS (
                    SELECT 1 FROM execution_job_resources AS legacy_resource
                    INNER JOIN execution_resource_leases AS legacy_claim
                      ON legacy_claim.target_id = legacy_resource.target_id
                    WHERE legacy_resource.job_id = j.id
                )""",
                """NOT EXISTS (
                    SELECT 1 FROM execution_job_resources AS device_resource
                    INNER JOIN devices AS scheduled_device
                      ON scheduled_device.id = SUBSTR(device_resource.target_id, 9)
                    WHERE device_resource.job_id = j.id
                      AND device_resource.target_id LIKE 'android:%'
                      AND (
                        scheduled_device.state <> 'device'
                        OR scheduled_device.schedulable = 0
                        OR scheduled_device.health_status <> 'healthy'
                      )
                )""",
            ]
            params: list[Any] = [now]
            from app.services.device_health import health_guard_sql
            clauses.append(f"""NOT EXISTS (
                SELECT 1 FROM execution_job_resources AS monitored_resource
                JOIN devices AS monitored_device ON monitored_device.id = SUBSTR(monitored_resource.target_id, 9)
                WHERE monitored_resource.job_id = j.id AND monitored_resource.target_id LIKE 'android:%'
                  AND NOT ({health_guard_sql('monitored_device')}))""")
            params.extend([now, now])
            if not reserve_only:
                clauses.append("j.dispatch_mode = 'poll'")
            if job_id is not None:
                # Broker delivery narrows lookup to a primary key. All kind,
                # node, cancellation, device-health and resource guards remain.
                clauses.append("j.id = ?")
                params.append(job_id)
            if kinds:
                placeholders = ", ".join("?" for _ in kinds)
                clauses.append(f"j.kind IN ({placeholders})")
                params.extend(sorted(kinds))
            if node_id:
                clauses.append(
                    """EXISTS (
                        SELECT 1 FROM worker_nodes AS claiming_node
                        WHERE claiming_node.id = ? AND claiming_node.status = 'ready'
                          AND claiming_node.expires_at >= ?
                    )"""
                )
                params.extend([node_id, now])
                clauses.append(
                    """(j.assigned_node_id = ? OR (
                        j.assigned_node_id = ''
                        AND j.target_platform NOT IN (
                          'android', 'windows', 'windows_client',
                          'windows_server', 'windows_editor', 'editor'
                        )
                    ))"""
                )
                params.append(node_id)
                if reserve_only:
                    clauses.append("""NOT EXISTS (
                        SELECT 1 FROM execution_job_resources AS ownership_resource
                        LEFT JOIN devices AS owned_device ON owned_device.id = SUBSTR(ownership_resource.target_id, 9)
                        WHERE ownership_resource.job_id = j.id AND ownership_resource.target_id LIKE 'android:%'
                          AND (owned_device.id IS NULL OR owned_device.owner_node_id <> ?)
                    )""")
                    params.append(node_id)
            lock = " FOR UPDATE SKIP LOCKED" if conn.dialect == "mysql" else ""
            aging_5m = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            aging_15m = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
            aging_1h = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            aging_6h = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat()
            candidates = conn.execute(
                f"""
                SELECT j.* FROM execution_jobs AS j
                WHERE {' AND '.join(clauses)}
                ORDER BY (
                  j.priority + CASE
                    WHEN j.created_at <= ? THEN 100
                    WHEN j.created_at <= ? THEN 30
                    WHEN j.created_at <= ? THEN 15
                    WHEN j.created_at <= ? THEN 5
                    ELSE 0
                  END
                ) DESC, j.created_at ASC
                LIMIT 1{lock}
                """,
                [*params, aging_6h, aging_1h, aging_15m, aging_5m],
            ).fetchall()
            for row in candidates:
                resources = self._job_resources(conn, str(row["id"]), fallback=str(row["target_id"]))
                if row["assigned_node_id"]:
                    scoped = {
                        node_scoped_resource_id(self._unscoped_resource(item), str(row["assigned_node_id"]))
                        for item in resources
                    }
                    if scoped != set(resources):
                        self._replace_job_resources(conn, str(row["id"]), scoped)
                        resources = sorted(scoped)
                placeholders = ", ".join("?" for _ in resources)
                occupied = conn.execute(
                    f"""
                    SELECT target_id FROM execution_resource_claims
                    WHERE target_id IN ({placeholders})
                    UNION ALL
                    SELECT target_id FROM execution_resource_leases
                    WHERE target_id IN ({placeholders})
                    LIMIT 1
                    """,
                    (*resources, *resources),
                ).fetchone()
                if occupied:
                    continue
                try:
                    for required_id in resources:
                        conn.execute(
                            """
                            INSERT INTO execution_resource_claims (
                              target_id, job_id, worker_id, acquired_at, expires_at, heartbeat_at
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (required_id, row["id"], worker_id, now, lease_expires, now),
                        )
                except IntegrityError:
                    # A stale candidate can already be owned by another worker.
                    # Release only this attempt's partial multi-resource claims.
                    conn.execute(
                        "DELETE FROM execution_resource_claims WHERE job_id = ? AND worker_id = ?",
                        (row["id"], worker_id),
                    )
                    continue
                assignment_sql = (
                    ", assigned_node_id = CASE WHEN assigned_node_id = '' THEN ? ELSE assigned_node_id END"
                    if node_id
                    else ""
                )
                update_params: list[Any] = [worker_id]
                if node_id:
                    update_params.append(node_id)
                update_params.extend([lease_expires, now, now, now, row["id"]])
                updated = conn.execute(
                    f"""
                    UPDATE execution_jobs
                    SET status = 'running', attempt = attempt + 1, lease_owner = ?{assignment_sql},
                        fencing_token = fencing_token + 1,
                        lease_expires_at = ?, heartbeat_at = ?, updated_at = ?,
                        started_at = COALESCE(started_at, ?), error = '', failure_class = ''
                    WHERE id = ? AND status = 'queued' AND cancel_requested = 0
                    """,
                    update_params,
                )
                if updated.rowcount == 1:
                    if reserve_only:
                        android_resources = [resource for resource in resources if resource.startswith("android:")]
                        if len(android_resources) > 1:
                            conn.execute("UPDATE execution_jobs SET status = 'failed', error = 'Split multi-Android execution into per-device child jobs', finished_at = ? WHERE id = ?", (now, row["id"]))
                            conn.execute("DELETE FROM execution_resource_claims WHERE job_id = ?", (row["id"],))
                            return None
                        conn.execute(
                            """UPDATE execution_jobs SET status = 'dispatch_pending', dispatch_mode = 'scheduler',
                               assignment_version = fencing_token, attempt = attempt - 1,
                               dispatch_deadline = ?, started_at = NULL, execution_receipt = '{}' WHERE id = ?""",
                            (lease_expires, row["id"]),
                        )
                        version = int(row["fencing_token"]) + 1
                        resource_tokens = {}
                        for resource in sorted(resources):
                            conn.execute(
                                "INSERT INTO execution_resource_epochs (target_id, token) VALUES (?, 1) ON CONFLICT(target_id) DO UPDATE SET token=execution_resource_epochs.token + 1",
                                (resource,),
                            )
                            epoch = conn.execute("SELECT token FROM execution_resource_epochs WHERE target_id = ?", (resource,)).fetchone()
                            resource_tokens[resource] = int(epoch["token"])
                        message = {"job_id": str(row["id"]), "assignment_version": version,
                                   "node_id": node_id, "resource_tokens": resource_tokens}
                        conn.execute(
                            """INSERT INTO execution_dispatch_outbox
                               (id, job_id, assignment_version, node_id, payload, status, attempt, lease_owner,
                                lease_expires_at, next_attempt_at, created_at, published_at, error)
                               VALUES (?, ?, ?, ?, ?, 'pending', 0, '', NULL, ?, ?, NULL, '')""",
                            (str(uuid.uuid4()), row["id"], version, node_id, json.dumps(message), now, now),
                        )
                    claimed = conn.execute("SELECT * FROM execution_jobs WHERE id = ?", (row["id"],)).fetchone()
                    return self._job_from_row(claimed)
                conn.execute(
                    "DELETE FROM execution_resource_claims WHERE job_id = ? AND worker_id = ?",
                    (row["id"], worker_id),
                )
        return None

    @retry_mysql_deadlock
    def heartbeat(
        self, job_id: str, worker_id: str, fencing_token: int | None = None
    ) -> bool:
        now = self._now()
        expires = self._after(self.lease_seconds)
        with self.database.connect() as conn:
            token_clause = " AND fencing_token = ?" if fencing_token is not None else ""
            params: list[Any] = [now, expires, now, job_id, worker_id]
            if fencing_token is not None:
                params.append(int(fencing_token))
            updated = conn.execute(
                f"""
                UPDATE execution_jobs
                SET heartbeat_at = ?, lease_expires_at = ?, updated_at = ?
                WHERE id = ? AND status = 'running' AND lease_owner = ?{token_clause}
                """,
                params,
            )
            if updated.rowcount == 1:
                conn.execute(
                    """
                    UPDATE execution_resource_leases
                    SET heartbeat_at = ?, expires_at = ?
                    WHERE job_id = ? AND worker_id = ?
                    """,
                    (now, expires, job_id, worker_id),
                )
                conn.execute(
                    """
                    UPDATE execution_resource_claims
                    SET heartbeat_at = ?, expires_at = ?
                    WHERE job_id = ? AND worker_id = ?
                    """,
                    (now, expires, job_id, worker_id),
                )
        return updated.rowcount == 1

    def heartbeat_many(self, renewals, *, node_id: str, node_instance: str):
        renewals = tuple(dict.fromkeys(renewals))
        if len(renewals) > 128 or any(not isinstance(item, LeaseRenewal) for item in renewals):
            raise ValueError("A lease batch requires at most 128 LeaseRenewal records")
        if not renewals:
            return set()
        return self._heartbeat_many(renewals, node_id=node_id, node_instance=node_instance)

    @retry_mysql_deadlock
    def _heartbeat_many(self, renewals, *, node_id, node_instance):
        with measure_stage("node_lease_batch"), self.database.connect() as conn:
            if conn.dialect == "sqlite":
                conn.execute("UPDATE worker_nodes SET id=id WHERE id=?", (node_id,))
            lock = " FOR UPDATE" if conn.dialect == "mysql" else ""
            node = conn.execute(f"SELECT status, expires_at, capabilities FROM worker_nodes WHERE id=?{lock}",
                                (node_id,)).fetchone()
            if node is None:
                return set()
            capabilities = json.loads(node["capabilities"] or "{}")
            if not node_instance or capabilities.get("agent_instance") != node_instance:
                return set()
            ids = sorted({item.job_id for item in renewals})
            placeholders = ",".join("?" for _ in ids)
            rows = {row["id"]: row for row in conn.execute(f"""SELECT id, status, lease_owner,
                fencing_token, assignment_version, assigned_node_id, lease_expires_at, cancel_requested, dispatch_mode
                FROM execution_jobs WHERE id IN ({placeholders}) ORDER BY id{lock}""", ids).fetchall()}
            # Capture time after all lock waits: an expired assignment cannot
            # be revived using a timestamp taken before connection/lock waits.
            now = self._now()
            if node["status"] not in {"ready", "draining"} or str(node["expires_at"]) < now:
                return set()
            accepted = set()
            for item in renewals:
                row = rows.get(item.job_id)
                if (row is not None and row["status"] == "running" and row["dispatch_mode"] == "scheduler"
                        and row["assigned_node_id"] == node_id and row["lease_owner"] == item.worker_id
                        and int(row["fencing_token"]) == item.fencing_token
                        and int(row["assignment_version"]) == item.assignment_version
                        and not row["cancel_requested"] and str(row["lease_expires_at"]) >= now):
                    accepted.add(item)
            if accepted:
                accepted_ids = sorted({item.job_id for item in accepted})
                marks = ",".join("?" for _ in accepted_ids)
                expires = self._after(self.lease_seconds)
                conn.execute(f"UPDATE execution_jobs SET heartbeat_at=?, lease_expires_at=?, updated_at=? WHERE id IN ({marks})",
                             (now, expires, now, *accepted_ids))
                for table in ("execution_resource_claims", "execution_resource_leases"):
                    conn.execute(f"UPDATE {table} SET heartbeat_at=?, expires_at=? WHERE job_id IN ({marks})",
                                 (now, expires, *accepted_ids))
            return accepted

    @retry_mysql_deadlock
    def complete(
        self,
        job_id: str,
        worker_id: str,
        result: dict[str, Any] | None = None,
        *,
        fencing_token: int | None = None,
    ) -> None:
        now = self._now()
        with self.database.connect() as conn:
            token_clause = " AND fencing_token = ?" if fencing_token is not None else ""
            select_params: list[Any] = [job_id, worker_id]
            if fencing_token is not None:
                select_params.append(int(fencing_token))
            row = conn.execute(
                f"SELECT cancel_requested, dispatch_mode FROM execution_jobs WHERE id = ? AND lease_owner = ?{token_clause}",
                select_params,
            ).fetchone()
            if row is None:
                raise RuntimeError(f"Execution job lease was lost: {job_id}")
            if row["dispatch_mode"] == "scheduler":
                dirty = conn.execute("SELECT device_id FROM execution_device_sessions WHERE job_id = ? AND cleaned = 0 LIMIT 1", (job_id,)).fetchone()
                if dirty:
                    raise RuntimeError("Device cleanup must be verified before releasing an allocation")
            status = "canceled" if row["cancel_requested"] else "passed"
            update_token_clause = " AND fencing_token = ?" if fencing_token is not None else ""
            update_params: list[Any] = [
                status,
                json.dumps(result or {}, ensure_ascii=False),
                now,
                now,
                job_id,
                worker_id,
            ]
            if fencing_token is not None:
                update_params.append(int(fencing_token))
            conn.execute(
                f"""
                UPDATE execution_jobs
                SET status = ?, result = ?, updated_at = ?, finished_at = ?,
                    lease_owner = '', lease_expires_at = NULL, heartbeat_at = NULL
                WHERE id = ? AND lease_owner = ?{update_token_clause}
                """,
                update_params,
            )
            conn.execute("DELETE FROM execution_resource_leases WHERE job_id = ?", (job_id,))
            conn.execute("DELETE FROM execution_resource_claims WHERE job_id = ?", (job_id,))
            if row["dispatch_mode"] == "scheduler":
                completed = conn.execute("SELECT * FROM execution_jobs WHERE id = ?", (job_id,)).fetchone()
                reconcile_execution_result(conn, completed, status, now)

    @retry_mysql_deadlock
    def fail(
        self,
        job_id: str,
        worker_id: str,
        error: str,
        *,
        retryable: bool = False,
        failure_class: str = "execution",
        fencing_token: int | None = None,
    ) -> None:
        now = self._now()
        with self.database.connect() as conn:
            token_clause = " AND fencing_token = ?" if fencing_token is not None else ""
            select_params: list[Any] = [job_id, worker_id]
            if fencing_token is not None:
                select_params.append(int(fencing_token))
            row = conn.execute(
                f"""
                SELECT attempt, max_attempts, cancel_requested, dispatch_mode
                FROM execution_jobs WHERE id = ? AND lease_owner = ?{token_clause}
                """,
                select_params,
            ).fetchone()
            if row is None:
                return
            if row["dispatch_mode"] == "scheduler":
                dirty = conn.execute("SELECT device_id FROM execution_device_sessions WHERE job_id = ? AND cleaned = 0 LIMIT 1", (job_id,)).fetchone()
                if dirty:
                    raise RuntimeError("Device cleanup must be verified before releasing an allocation")
            if row["cancel_requested"]:
                status = "canceled"
            elif retryable and int(row["attempt"]) < int(row["max_attempts"]):
                status = "queued"
            else:
                status = "failed"
            finished_at = None if status == "queued" else now
            available_at = (
                self._after(min(300, 5 * (2 ** max(0, int(row["attempt"]) - 1))))
                if status == "queued"
                else None
            )
            update_token_clause = " AND fencing_token = ?" if fencing_token is not None else ""
            update_params: list[Any] = [
                status,
                error[-8000:],
                failure_class[:64],
                available_at,
                now,
                finished_at,
                job_id,
                worker_id,
            ]
            if fencing_token is not None:
                update_params.append(int(fencing_token))
            conn.execute(
                f"""
                UPDATE execution_jobs
                SET status = ?, error = ?, failure_class = ?, available_at = ?,
                    updated_at = ?, finished_at = ?,
                    lease_owner = '', lease_expires_at = NULL, heartbeat_at = NULL
                WHERE id = ? AND lease_owner = ?{update_token_clause}
                """,
                update_params,
            )
            conn.execute("DELETE FROM execution_resource_leases WHERE job_id = ?", (job_id,))
            conn.execute("DELETE FROM execution_resource_claims WHERE job_id = ?", (job_id,))
            if row["dispatch_mode"] == "scheduler":
                completed = conn.execute("SELECT * FROM execution_jobs WHERE id = ?", (job_id,)).fetchone()
                reconcile_execution_result(conn, completed, status, now)

    def is_cancel_requested(self, job_id: str) -> bool:
        with self.database.connect() as conn:
            row = conn.execute(
                "SELECT cancel_requested, status FROM execution_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return bool(row and (row["cancel_requested"] or row["status"] == "canceled"))

    @retry_mysql_deadlock
    def recover_expired(self) -> int:
        with self.database.connect() as conn:
            return self._recover_expired_in_transaction(conn, self._now())

    def _recover_expired_in_transaction(self, conn: DatabaseConnection, now: str) -> int:
        lock = " FOR UPDATE SKIP LOCKED" if conn.dialect == "mysql" else ""
        rows = conn.execute(
            f"""
            SELECT id, kind, attempt, max_attempts, cancel_requested
            FROM execution_jobs
            WHERE status = 'running' AND dispatch_mode = 'poll' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?
            {lock}
            """,
            (now,),
        ).fetchall()
        recovered = 0
        for row in rows:
            if row["kind"] == "chaos_run":
                status = "failed"
                error = "Chaos worker lease expired; environment recovery requires verification."
            elif row["cancel_requested"]:
                status = "canceled"
                error = "Execution canceled after its worker lease expired."
            elif int(row["attempt"]) < int(row["max_attempts"]):
                status = "queued"
                error = "Worker lease expired; execution was returned to the queue."
            else:
                status = "failed"
                error = "Worker lease expired and the maximum attempt count was reached."
            finished_at = None if status == "queued" else now
            updated = conn.execute(
                """
                UPDATE execution_jobs
                SET status = ?, error = ?, lease_owner = '', lease_expires_at = NULL,
                    heartbeat_at = NULL, failure_class = 'infrastructure',
                    updated_at = ?, finished_at = ?
                WHERE id = ? AND status = 'running'
                """,
                (status, error, now, finished_at, row["id"]),
            )
            if updated.rowcount != 1:
                continue
            if row["kind"] == "chaos_run":
                runs = conn.execute("SELECT id, result FROM chaos_runs WHERE job_id = ?", (row["id"],)).fetchall()
                for run in runs:
                    result = json.loads(run["result"] or "{}")
                    result.update(experiment_validity="inconclusive", business_outcome="inconclusive",
                                  cleanup_status="unconfirmed", outcome="inconclusive",
                                  message=error, progress={"phase": "interrupted", "percent": 100,
                                  "message": "Worker 失联，资源已隔离，需要核实环境恢复"})
                    conn.execute("""UPDATE chaos_runs SET status = 'interrupted', error = ?,
                                 result = ?, finished_at = ? WHERE id = ?""",
                                 (error, json.dumps(result, ensure_ascii=False), now, run["id"]))
            recovered += 1
            conn.execute("DELETE FROM execution_resource_leases WHERE job_id = ?", (row["id"],))
            conn.execute("DELETE FROM execution_resource_claims WHERE job_id = ?", (row["id"],))
        for table in ("execution_resource_leases", "execution_resource_claims"):
            # An unindexed expiry DELETE locks live rows while scanning InnoDB's
            # clustered index. Read candidates without locks, then delete only
            # those primary keys, rechecking expiry after a concurrent heartbeat.
            expired = conn.execute(
                f"""SELECT target_id FROM {table} AS expired_resource WHERE expires_at < ?
                    AND NOT EXISTS (SELECT 1 FROM execution_jobs AS protected_job
                        WHERE protected_job.id = expired_resource.job_id AND protected_job.dispatch_mode = 'scheduler'
                          AND protected_job.status IN ('dispatch_pending', 'running', 'recovering'))
                    ORDER BY target_id""", (now,)
            ).fetchall()
            for resource in expired:
                conn.execute(
                    f"DELETE FROM {table} WHERE target_id = ? AND expires_at < ?",
                    (resource["target_id"], now),
                )
        return recovered

    def _recover_expired_if_due(self, conn: DatabaseConnection, now: str) -> None:
        current = time.monotonic()
        if current - self._last_recovery_monotonic < self._recovery_interval_seconds:
            return
        with self._recovery_guard:
            current = time.monotonic()
            if current - self._last_recovery_monotonic < self._recovery_interval_seconds:
                return
            self._recover_expired_in_transaction(conn, now)
            self._last_recovery_monotonic = current

    @classmethod
    def _resolve_assignment(
        cls,
        conn: DatabaseConnection,
        resource_ids: set[str],
        *,
        target_platform: str,
        target_id: str,
    ) -> tuple[str, str, str]:
        android_ids = sorted(
            resource_id.removeprefix("android:")
            for resource_id in resource_ids
            if resource_id.startswith("android:")
        )
        if android_ids:
            placeholders = ", ".join("?" for _ in android_ids)
            rows = conn.execute(
                f"""
                SELECT id, owner_node_id, state, schedulable FROM devices
                WHERE id IN ({placeholders})
                """,
                android_ids,
            ).fetchall()
            owners = {
                str(row["owner_node_id"])
                for row in rows
                if row["owner_node_id"]
                and row["state"] == "device"
                and int(row["schedulable"])
            }
            if len(rows) != len(android_ids):
                missing = sorted(set(android_ids) - {str(row["id"]) for row in rows})
                return "", f"waiting for device discovery: {', '.join(missing)}", "pending_device"
            if len(owners) == 1:
                owner = next(iter(owners))
                return owner, f"assigned from Android device ownership to node {owner}", "device_owner"
            if not owners:
                return "", "waiting for a healthy schedulable Android device", "pending_device"
            return "", "required Android resources span multiple execution nodes", "pending_device"

        has_windows_resource = any(item.startswith("windows:") for item in resource_ids)
        if not has_windows_resource:
            return "", "logical resource; node selected at claim time", "logical"

        now = cls._now()
        rows = conn.execute(
            """
            SELECT id, capabilities FROM worker_nodes
            WHERE status = 'ready' AND expires_at >= ?
            ORDER BY active_jobs ASC, id ASC
            """,
            (now,),
        ).fetchall()
        windows_nodes: list[str] = []
        for row in rows:
            try:
                capabilities = json.loads(row["capabilities"] or "{}")
            except json.JSONDecodeError:
                capabilities = {}
            if isinstance(capabilities, dict) and capabilities.get("windows") is True:
                windows_nodes.append(str(row["id"]))

        requested_node = (target_id or "").strip()
        if requested_node in windows_nodes:
            return requested_node, f"assigned from explicit Windows node id {requested_node}", "explicit"
        preferred_node = os.getenv("LYRA_DEFAULT_WINDOWS_NODE_ID", "").strip()
        if preferred_node:
            if preferred_node in windows_nodes:
                return preferred_node, f"assigned from LYRA_DEFAULT_WINDOWS_NODE_ID={preferred_node}", "preferred"
            return "", f"configured Windows node is not ready: {preferred_node}", "preferred"
        if len(windows_nodes) == 1:
            return windows_nodes[0], f"assigned to the only ready Windows node {windows_nodes[0]}", "auto_unique"
        if not windows_nodes:
            return "", "waiting for a ready Windows execution node", "pending_windows"
        platform = (target_platform or "windows").strip().lower()
        return "", f"multiple Windows nodes are ready; specify a node id for {platform}", "pending_windows"

    @staticmethod
    def _unscoped_resource(resource_id: str) -> str:
        if resource_id.startswith("windows:"):
            return f"windows:{resource_id.rsplit(':', 1)[-1]}"
        return resource_id

    @staticmethod
    def _job_resources(
        conn: DatabaseConnection, job_id: str, *, fallback: str
    ) -> list[str]:
        resources = [
            str(item["target_id"])
            for item in conn.execute(
                "SELECT target_id FROM execution_job_resources WHERE job_id = ? ORDER BY target_id",
                (job_id,),
            ).fetchall()
        ]
        return resources or [fallback]

    @classmethod
    def _rewrite_job_resources(
        cls, conn: DatabaseConnection, job_id: str, node_id: str
    ) -> None:
        resources = cls._job_resources(conn, job_id, fallback="")
        rewritten = {
            node_scoped_resource_id(cls._unscoped_resource(item), node_id)
            for item in resources
            if item
        }
        cls._replace_job_resources(conn, job_id, rewritten)

    @staticmethod
    def _replace_job_resources(
        conn: DatabaseConnection, job_id: str, resources: set[str]
    ) -> None:
        conn.execute("DELETE FROM execution_job_resources WHERE job_id = ?", (job_id,))
        for resource_id in sorted(resources):
            conn.execute(
                "INSERT INTO execution_job_resources (job_id, target_id) VALUES (?, ?)",
                (job_id, resource_id),
            )

    @staticmethod
    def _job_from_row(row: DatabaseRow) -> dict[str, Any]:
        data = dict(row)
        for key in ("payload", "result"):
            try:
                value = json.loads(data.get(key) or "{}")
            except json.JSONDecodeError:
                value = {}
            data[key] = value if isinstance(value, dict) else {}
        data["cancel_requested"] = bool(data.get("cancel_requested"))
        return data

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _after(seconds: int) -> str:
        return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


@dataclass(frozen=True)
class ExecutionContext:
    queue: PersistentExecutionQueue
    job_id: str
    worker_id: str
    fencing_token: int = 0
    lease_lost: threading.Event | None = None

    def cancel_requested(self) -> bool:
        return self.queue.is_cancel_requested(self.job_id)

    def raise_if_cancelled(self) -> None:
        if self.lease_lost is not None and self.lease_lost.is_set():
            raise ExecutionCancelled(f"Execution job lease was lost: {self.job_id}")
        if self.cancel_requested():
            raise ExecutionCancelled(f"Execution job was canceled: {self.job_id}")


class ExecutionWorker:
    def __init__(
        self,
        queue: PersistentExecutionQueue,
        *,
        worker_id: str | None = None,
        node_id: str | None = None,
        poll_interval_seconds: float = 0.25,
    ) -> None:
        self.queue = queue
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.node_id = node_id
        self.poll_interval_seconds = max(0.05, poll_interval_seconds)
        self._handlers: dict[str, ExecutionHandler] = {}
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def register(self, kind: str, handler: ExecutionHandler) -> None:
        if kind in self._handlers:
            raise ValueError(f"Execution handler already registered: {kind}")
        self._handlers[kind] = handler

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.run_forever,
            name=f"execution-worker-{self.worker_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_seconds: float = 10.0) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=max(0.1, timeout_seconds))

    def run_forever(self) -> None:
        while not self._stop_event.is_set():
            if not self.run_once():
                self._stop_event.wait(self.poll_interval_seconds)

    def run_once(self, *, job_id: str | None = None) -> bool:
        if not self._handlers:
            return False
        claim_options = {"node_id": self.node_id}
        if job_id is not None:
            claim_options["job_id"] = job_id
        job = self.queue.claim(self.worker_id, set(self._handlers), **claim_options)
        if job is None:
            return False
        handler = self._handlers[job["kind"]]
        lease_lost = threading.Event()
        fencing_token = int(job.get("fencing_token") or 0)
        context = ExecutionContext(
            self.queue, job["id"], self.worker_id, fencing_token, lease_lost
        )
        heartbeat_stop = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat_loop,
            args=(job["id"], fencing_token, heartbeat_stop, lease_lost),
            name=f"execution-heartbeat-{job['id']}",
            daemon=True,
        )
        heartbeat.start()
        job_context_token = job_id_var.set(str(job["id"]))
        request_context_token = request_id_var.set(str(job.get("request_id") or ""))
        trace_context_token = trace_id_var.set(str(job.get("trace_id") or ""))
        try:
            context.raise_if_cancelled()
            result = handler(job["payload"], context)
            self.queue.complete(
                job["id"], self.worker_id, result, fencing_token=fencing_token
            )
        except ExecutionCancelled as exc:
            self.queue.fail(
                job["id"], self.worker_id, str(exc), fencing_token=fencing_token
            )
        except RetryableExecutionError as exc:
            self.queue.fail(
                job["id"], self.worker_id, str(exc), retryable=True,
                failure_class="infrastructure", fencing_token=fencing_token
            )
        except Exception as exc:
            self.queue.fail(
                job["id"], self.worker_id, f"{type(exc).__name__}: {exc}",
                fencing_token=fencing_token
            )
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=2)
            trace_id_var.reset(trace_context_token)
            request_id_var.reset(request_context_token)
            job_id_var.reset(job_context_token)
        return True

    def _heartbeat_loop(
        self,
        job_id: str,
        fencing_token: int,
        stop_event: threading.Event,
        lease_lost: threading.Event,
    ) -> None:
        interval = max(5.0, self.queue.lease_seconds / 3)
        while not stop_event.wait(interval):
            try:
                renewal = getattr(self, "lease_renewal", None) or self.queue.heartbeat
                renewed = renewal(job_id, self.worker_id, fencing_token)
            except Exception:
                lease_lost.set()
                return
            if not renewed:
                lease_lost.set()
                return
