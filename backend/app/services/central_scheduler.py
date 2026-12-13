"""Transactional resource allocation, durable dispatch and fenced takeover."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone

from app.services.execution_queue import PersistentExecutionQueue
from app.services.execution_results import reconcile_execution_result
from app.services.device_health import health_guard_sql
from app.services.telemetry import measure_stage, runtime_metrics
from app.storage.transaction_retry import TransactionRetryTracker, retry_mysql_deadlock


LOGGER = logging.getLogger(__name__)


class CentralScheduler(TransactionRetryTracker):
    def __init__(self, queue: PersistentExecutionQueue):
        self.queue = queue
        self.database = queue.database
        self._last_node_id = None
        self._initialize_transaction_retries()

    def assign_once(self):
        jobs = self.assign_batch(limit=1)
        return jobs[0] if jobs else None

    def assign_batch(self, limit=16):
        """Reuse candidates within a bounded pass; claim still locks each node."""
        if not 1 <= limit <= 128:
            raise ValueError("Assignment batch limit must be between 1 and 128")
        now = self.queue._now()
        with self.database.connect() as conn:
            nodes = conn.execute("SELECT * FROM worker_nodes WHERE status = 'ready' AND expires_at >= ? ORDER BY id", (now,)).fetchall()
        ids = [node["id"] for node in nodes]
        if self._last_node_id in ids:
            start = (ids.index(self._last_node_id) + 1) % len(nodes)
            nodes = nodes[start:] + nodes[:start]
        candidates = []
        for node in nodes:
            capabilities = json.loads(node["capabilities"] or "{}")
            kinds = set(capabilities.get("execution_kinds", [])) | set(capabilities.get("coordinator_kinds", []))
            if kinds:
                candidates.append((node["id"], kinds))
        assigned = []
        with measure_stage("scheduler_assign"):
            while candidates and len(assigned) < limit:
                next_round = []
                for node_id, kinds in candidates:
                    with measure_stage("scheduler_claim"):
                        result = self.queue.claim("central-scheduler", kinds, node_id=node_id, reserve_only=True)
                    if result is not None:
                        self._last_node_id = node_id
                        assigned.append(result)
                        _observe_age("task_queue", result["created_at"])
                        next_round.append((node_id, kinds))
                        if len(assigned) == limit:
                            break
                candidates = next_round
        return assigned

    @retry_mysql_deadlock
    def accept(self, message: dict, *, node_id: str, worker_id: str, device_id: str | None = None):
        """CAS an existing assignment; never select a task or acquire a new device."""
        now = self.queue._now()
        with measure_stage("worker_accept"), self.database.connect() as conn:
            lock = " FOR UPDATE" if conn.dialect == "mysql" else ""
            row = conn.execute(f"SELECT * FROM execution_jobs WHERE id = ?{lock}", (message["job_id"],)).fetchone()
            if row is None or row["dispatch_mode"] != "scheduler":
                return None
            if row["assigned_node_id"] != node_id or message.get("node_id") != node_id:
                return None
            if int(row["assignment_version"]) != int(message["assignment_version"]):
                return None
            if row["status"] != "dispatch_pending" or row["cancel_requested"] or str(row["dispatch_deadline"]) < now:
                return None
            node = conn.execute("SELECT status, expires_at FROM worker_nodes WHERE id = ?", (node_id,)).fetchone()
            if node is None or node["status"] != "ready" or str(node["expires_at"]) < now:
                return None
            outbox = conn.execute("SELECT payload FROM execution_dispatch_outbox WHERE job_id = ? AND assignment_version = ?",
                                  (row["id"], row["assignment_version"])).fetchone()
            if outbox is None:
                return None
            allocation = json.loads(outbox["payload"])
            android = [key.removeprefix("android:") for key in allocation["resource_tokens"] if key.startswith("android:")]
            if android and (len(android) != 1 or device_id != android[0]):
                raise ValueError("An Android worker must be bound to exactly its assigned device")
            for resource, token in allocation["resource_tokens"].items():
                claim = conn.execute("SELECT job_id FROM execution_resource_claims WHERE target_id = ?", (resource,)).fetchone()
                epoch = conn.execute("SELECT token FROM execution_resource_epochs WHERE target_id = ?", (resource,)).fetchone()
                if claim is None or claim["job_id"] != row["id"] or epoch is None or int(epoch["token"]) != token:
                    return None
                if resource.startswith("android:"):
                    device = conn.execute("SELECT owner_node_id, state, health_status, schedulable FROM devices WHERE id = ?", (resource[8:],)).fetchone()
                    if device is None or device["owner_node_id"] != node_id or device["state"] != "device" or device["health_status"] != "healthy" or not device["schedulable"]:
                        return None
                    observed = conn.execute(f"SELECT id FROM devices WHERE id=? AND {health_guard_sql('devices')}",
                                            (resource[8:], now, now)).fetchone()
                    if observed is None:
                        return None
            expires = self.queue._after(self.queue.lease_seconds)
            changed = conn.execute("""UPDATE execution_jobs SET status = 'running', lease_owner = ?, attempt = attempt + 1,
                heartbeat_at = ?, lease_expires_at = ?, started_at = ?, updated_at = ?
                WHERE id = ? AND status = 'dispatch_pending' AND assignment_version = ?""",
                (worker_id, now, expires, now, now, row["id"], row["assignment_version"]))
            if changed.rowcount != 1:
                return None
            conn.execute("UPDATE execution_resource_claims SET worker_id = ?, heartbeat_at = ?, expires_at = ? WHERE job_id = ?",
                         (worker_id, now, expires, row["id"]))
            packages = sorted(self._packages(json.loads(row["payload"])))
            for serial in android:
                conn.execute("""INSERT INTO execution_device_sessions
                    (job_id, device_id, node_id, assignment_version, resource_token, packages, cleaned)
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                    ON CONFLICT(job_id, device_id) DO UPDATE SET node_id=excluded.node_id, assignment_version=excluded.assignment_version,
                    resource_token=excluded.resource_token, packages=excluded.packages, cleaned=0""",
                    (row["id"], serial, node_id, row["assignment_version"], allocation["resource_tokens"][f"android:{serial}"], json.dumps(packages)))
            result = self.queue._job_from_row(conn.execute("SELECT * FROM execution_jobs WHERE id = ?", (row["id"],)).fetchone())
            result["resource_tokens"] = allocation["resource_tokens"]
        _observe_age("assignment_takeover", allocation.get("assigned_at") or row["updated_at"])
        return result

    @staticmethod
    def _packages(value):
        result = set()
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"package_name", "packageName"} and isinstance(child, str) and child:
                    result.add(child)
                else:
                    result.update(CentralScheduler._packages(child))
        elif isinstance(value, list):
            for child in value:
                result.update(CentralScheduler._packages(child))
        return result

    @retry_mysql_deadlock
    def recover(self) -> int:
        now = self.queue._now()
        recovered = 0
        with self.database.connect() as conn:
            lock = " FOR UPDATE SKIP LOCKED" if conn.dialect == "mysql" else ""
            rows = conn.execute(f"""SELECT * FROM execution_jobs WHERE dispatch_mode = 'scheduler' AND (
                (status = 'dispatch_pending' AND (dispatch_deadline < ? OR cancel_requested = 1)) OR
                (status = 'running' AND lease_expires_at < ?)) ORDER BY id{lock}""", (now, now)).fetchall()
            for row in rows:
                if row["status"] == "dispatch_pending":
                    status = "canceled" if row["cancel_requested"] else "queued"
                    conn.execute("""UPDATE execution_jobs SET status = ?, fencing_token = fencing_token + 1,
                        lease_owner = '', lease_expires_at = NULL, dispatch_deadline = NULL, updated_at = ?,
                        finished_at = ? WHERE id = ?""", (status, now, now if status == "canceled" else None, row["id"]))
                    conn.execute("DELETE FROM execution_resource_claims WHERE job_id = ?", (row["id"],))
                else:
                    conn.execute("""UPDATE execution_jobs SET status = 'recovering', fencing_token = fencing_token + 1,
                        error = 'Execution lease lost; device cleanup must be confirmed before reuse',
                        failure_class = 'infrastructure', updated_at = ? WHERE id = ?""", (now, row["id"]))
                    resources = self.queue._job_resources(conn, row["id"], fallback=row["target_id"])
                    for resource in resources:
                        if resource.startswith("android:"):
                            conn.execute("UPDATE devices SET schedulable = 0, health_status = 'quarantined', updated_at = ? WHERE id = ?",
                                         (now, resource[8:]))
                conn.execute("UPDATE execution_dispatch_outbox SET status = 'obsolete' WHERE job_id = ? AND status IN ('pending', 'publishing', 'retry')", (row["id"],))
                recovered += 1
        return recovered

    def worker_lost(self, job_id: str, node_id: str, worker_id: str):
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_jobs SET lease_expires_at = ? WHERE id = ? AND assigned_node_id = ? AND lease_owner = ? AND status = 'running'",
                         ("2000-01-01T00:00:00+00:00", job_id, node_id, worker_id))
        self.recover()

    def acknowledge_environment_cleanup(self, job_id: str, node_id: str, evidence: str):
        if len(evidence.strip()) < 10:
            raise ValueError("Provide a cleanup verification note of at least 10 characters")
        with self.database.connect() as conn:
            job = conn.execute("SELECT status, assigned_node_id, execution_receipt FROM execution_jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None or job["status"] != "recovering" or job["assigned_node_id"] != node_id:
                raise ValueError("Only the recovering assignment's owning node can be confirmed")
            receipt = json.loads(job["execution_receipt"] or "{}")
            receipt.update(environment_cleanup_confirmed=True, cleanup_evidence=evidence.strip())
            conn.execute("UPDATE execution_jobs SET execution_receipt = ? WHERE id = ? AND status = 'recovering' AND assigned_node_id = ?",
                         (json.dumps(receipt), job_id, node_id))
        return {"job_id": job_id, "status": "recovering", "cleanup_confirmation": "awaiting_node_verification"}

    @retry_mysql_deadlock
    def cleanup_confirmed(self, job_id: str, node_id: str) -> bool:
        """Called by the owning node only after stopping old workers and device apps."""
        with self.database.connect() as conn:
            lock = " FOR UPDATE" if conn.dialect == "mysql" else ""
            job = conn.execute(f"SELECT * FROM execution_jobs WHERE id = ?{lock}", (job_id,)).fetchone()
            if job is None or job["assigned_node_id"] != node_id or job["status"] != "recovering":
                return False
            dirty = conn.execute("SELECT device_id FROM execution_device_sessions WHERE job_id = ? AND cleaned = 0", (job_id,)).fetchone()
            if dirty is not None:
                return False
            status = "canceled" if job["cancel_requested"] else "queued" if int(job["attempt"]) < int(job["max_attempts"]) else "failed"
            now = self.queue._now()
            conn.execute("""UPDATE execution_jobs SET status = ?, lease_owner = '', lease_expires_at = NULL,
                dispatch_deadline = NULL, finished_at = ?, updated_at = ? WHERE id = ?""",
                (status, None if status == "queued" else now, now, job_id))
            reconcile_execution_result(conn, job, status, now)
            resources = self.queue._job_resources(conn, job_id, fallback=job["target_id"])
            for resource in resources:
                if resource.startswith("android:"):
                    conn.execute("""UPDATE devices SET health_status = 'healthy', schedulable = CASE WHEN state = 'device' THEN 1 ELSE 0 END
                        WHERE id = ? AND owner_node_id = ? AND NOT EXISTS (
                            SELECT 1 FROM device_ownership_transfers WHERE device_id = devices.id AND status <> 'completed')""",
                                 (resource[8:], node_id))
            conn.execute("DELETE FROM execution_resource_claims WHERE job_id = ?", (job_id,))
            return True


class DispatchOutbox(TransactionRetryTracker):
    def __init__(self, queue: PersistentExecutionQueue):
        self.queue, self.database = queue, queue.database
        self._initialize_transaction_retries()

    def claim(self, publisher_id: str):
        items = self.claim_many(publisher_id, limit=1)
        return items[0] if items else None

    @retry_mysql_deadlock
    def claim_many(self, publisher_id: str, limit=16):
        if not 1 <= limit <= 128:
            raise ValueError("Outbox batch limit must be between 1 and 128")
        now = self.queue._now()
        with self.database.connect() as conn:
            if conn.dialect == "sqlite":
                # SQLite has no SKIP LOCKED. Acquire its write reservation
                # before reading, avoiding a concurrent WAL snapshot upgrade.
                conn.execute("UPDATE execution_dispatch_outbox SET attempt = attempt WHERE 0")
            lock = " FOR UPDATE SKIP LOCKED" if conn.dialect == "mysql" else ""
            rows = conn.execute(f"""SELECT * FROM execution_dispatch_outbox WHERE
                (status IN ('pending', 'retry') AND next_attempt_at <= ?) OR
                (status = 'publishing' AND lease_expires_at < ?) ORDER BY created_at LIMIT ?{lock}""", (now, now, limit)).fetchall()
            if not rows:
                return []
            job_ids = sorted({row["job_id"] for row in rows})
            marks = ",".join("?" for _ in job_ids)
            jobs = {row["id"]: row for row in conn.execute(
                f"SELECT id, status, assignment_version FROM execution_jobs WHERE id IN ({marks})", job_ids).fetchall()}
            valid, obsolete = [], []
            for row in rows:
                job = jobs.get(row["job_id"])
                if job is None or job["status"] != "dispatch_pending" or int(job["assignment_version"]) != int(row["assignment_version"]):
                    obsolete.append(row["id"])
                else:
                    valid.append(row)
            if obsolete:
                marks = ",".join("?" for _ in obsolete)
                conn.execute(f"UPDATE execution_dispatch_outbox SET status='obsolete', lease_owner='', lease_expires_at=NULL WHERE id IN ({marks})", obsolete)
            if valid:
                # All selected Outbox rows are locked (SQLite reserved its
                # writer first). No other publisher can change these attempts.
                ids = [row["id"] for row in valid]
                marks = ",".join("?" for _ in ids)
                changed = conn.execute(f"""UPDATE execution_dispatch_outbox SET status='publishing',
                    lease_owner=?, lease_expires_at=?, attempt=attempt+1 WHERE id IN ({marks})""",
                    (publisher_id, self.queue._after(60), *ids))
                if changed.rowcount != len(valid):
                    raise RuntimeError("Outbox claim changed while its rows were locked")
            return [dict(row, attempt=int(row["attempt"])+1) for row in valid]

    def publish_once(self, publisher, publisher_id: str) -> bool:
        item = self.claim(publisher_id)
        if item is None:
            return False
        return self._publish_item(item, publisher, publisher_id)

    def publish_batch(self, publisher, publisher_id: str, limit=16):
        items = self.claim_many(publisher_id, limit)
        return self._publish_claimed(items, publisher, publisher_id)

    def _publish_item(self, item, publisher, publisher_id):
        return bool(self._publish_claimed([item], publisher, publisher_id))

    def _publish_claimed(self, items, publisher, publisher_id):
        confirmed, failure, pending = [], None, []
        for index, item in enumerate(items):
            try:
                with measure_stage("task_publish_confirm"):
                    publisher.publish(item["node_id"], json.loads(item["payload"]), item["id"])
            except Exception as exc:
                failure = (item, type(exc).__name__)
                pending = items[index+1:]
                break
            confirmed.append(item)
        if items:
            # Record all confirms in one short transaction, outside network IO.
            # Retrying this DB transaction never republishes Broker messages.
            self._record_publish_results(tuple(confirmed), failure, tuple(pending), publisher_id)
        for item in confirmed:
            _observe_age("outbox_confirmed_age", item["created_at"])
        return len(confirmed)

    @retry_mysql_deadlock
    def _record_publish_results(self, confirmed, failure, pending, publisher_id):
        with self.database.connect() as conn:
            def update_items(items, values_sql, parameters):
                if not items:
                    return
                ordered = sorted(items, key=lambda item: item["id"])
                marks = ",".join("(?,?)" for _ in ordered)
                identities = [value for item in ordered for value in (item["id"], item["attempt"])]
                conn.execute(f"""UPDATE execution_dispatch_outbox SET {values_sql}
                    WHERE status='publishing' AND lease_owner=? AND (id,attempt) IN ({marks})""",
                    (*parameters, publisher_id, *identities))
            update_items(confirmed, "status='published', published_at=?, lease_owner='', lease_expires_at=NULL, error=''",
                         (self.queue._now(),))
            if failure:
                item, error = failure
                update_items([item], "status='retry', error=?, next_attempt_at=?, lease_owner='', lease_expires_at=NULL",
                    (error, self.queue._after(min(60, 2 ** min(int(item["attempt"]), 5)))))
            update_items(pending, "status='pending', lease_owner='', lease_expires_at=NULL", ())


class SchedulerService:
    def __init__(self, scheduler: CentralScheduler, publisher, *, reconcilers=()):
        self.scheduler, self.publisher = scheduler, publisher
        self.outbox = DispatchOutbox(scheduler.queue)
        self.publisher_id = f"scheduler-{uuid.uuid4()}"
        self.reconcilers = reconcilers
        self.stop_event = threading.Event()
        self.thread = None

    def _publish_forever(self):
        try:
            while not self.stop_event.is_set():
                try:
                    if not self.outbox.publish_batch(self.publisher, self.publisher_id):
                        self.stop_event.wait(0.2)
                except Exception:
                    LOGGER.exception("Execution Outbox publisher iteration failed")
                    self.stop_event.wait(1)
        finally:
            self.publisher.close()

    def run_forever(self):
        publisher_thread = threading.Thread(target=self._publish_forever, name="execution-outbox", daemon=True)
        publisher_thread.start()
        maintenance_at = 0.0
        metrics_at = 0.0
        try:
            while not self.stop_event.is_set():
                try:
                    if time.monotonic() >= maintenance_at:
                        self.scheduler.recover()
                        self.scheduler.queue.recover_expired()
                        self.scheduler.queue.reconcile_assignments()
                        for reconcile in self.reconcilers:
                            reconcile()
                        maintenance_at = time.monotonic() + 5
                    if time.monotonic() >= metrics_at:
                        LOGGER.info("Scheduler pipeline stages", extra={"structured_fields": {
                            "pipeline_stages": runtime_metrics.stage_summary()}})
                        metrics_at = time.monotonic() + 30
                    did_work = bool(self.scheduler.assign_batch())
                    if not did_work:
                        self.stop_event.wait(0.2)
                except Exception:
                    LOGGER.exception("Central scheduler iteration failed")
                    self.stop_event.wait(1)
        finally:
            self.stop_event.set()
            publisher_thread.join(timeout=15)

    def start(self):
        self.thread = threading.Thread(target=self.run_forever, name="central-scheduler", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=15)


def _observe_age(stage, timestamp):
    if timestamp:
        instant = datetime.fromisoformat(str(timestamp))
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        runtime_metrics.observe("lyra_pipeline_stage_seconds",
            max(0, (datetime.now(timezone.utc) - instant).total_seconds()), stage=stage, outcome="ok")
