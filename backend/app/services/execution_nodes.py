from __future__ import annotations

import json
import os
import socket
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from app.database import Database
from app.services.adb import AdbService, AndroidDevice
from app.services.device_health import DeviceHealthStore, health_guard_sql
from app.storage.transaction_retry import TransactionRetryTracker, retry_mysql_deadlock


class ExecutionNodeRegistry(TransactionRetryTracker):
    """Durable registry for execution nodes and the Android devices they own."""

    def __init__(self, database: Database, *, node_ttl_seconds: int = 45) -> None:
        self.database = database
        self.node_ttl_seconds = max(15, int(node_ttl_seconds))
        self._initialize_transaction_retries()
        self.database.initialize_schema()

    @retry_mysql_deadlock
    def register(
        self,
        node_id: str,
        *,
        hostname: str | None = None,
        region: str = "",
        labels: dict[str, Any] | None = None,
        capabilities: dict[str, Any] | None = None,
        max_concurrency: int = 1,
        device_monitor_required: bool = False,
    ) -> dict[str, Any]:
        if not node_id.strip():
            raise ValueError("Execution node id is required")
        now = self._now()
        expires_at = self._after(self.node_ttl_seconds)
        resolved_hostname = hostname or socket.gethostname()
        with self.database.connect() as conn:
            existing = conn.execute(
                "SELECT hostname, status, expires_at, capabilities FROM worker_nodes WHERE id = ?",
                (node_id,),
            ).fetchone()
            if existing and existing["hostname"] != resolved_hostname:
                attached = conn.execute("SELECT id FROM devices WHERE owner_node_id = ? LIMIT 1", (node_id,)).fetchone()
                if attached is not None:
                    raise RuntimeError("A Windows node id with owned devices cannot be reused on another host; transfer the devices to a new node id")
            if existing and existing["status"] in {"ready", "draining"} and str(existing["expires_at"]) >= now:
                previous_instance = json.loads(existing["capabilities"] or "{}").get("agent_instance")
                requested_instance = (capabilities or {}).get("agent_instance")
                if previous_instance and requested_instance and previous_instance != requested_instance:
                    raise RuntimeError("Another node agent instance is still active")
            if (
                existing
                and existing["hostname"] != resolved_hostname
                and existing["status"] in {"ready", "draining"}
                and str(existing["expires_at"]) >= now
            ):
                raise RuntimeError(
                    f"Execution node id {node_id} is already active on host {existing['hostname']}"
                )
            conn.execute(
                """
                INSERT INTO worker_nodes (
                  id, hostname, region, labels, capabilities, status,
                  max_concurrency, active_jobs, started_at, heartbeat_at, expires_at, device_monitor_required
                ) VALUES (?, ?, ?, ?, ?, 'ready', ?, 0, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  hostname=excluded.hostname,
                  region=excluded.region,
                  labels=excluded.labels,
                  capabilities=excluded.capabilities,
                  status=CASE
                    WHEN worker_nodes.status = 'draining' THEN 'draining'
                    ELSE 'ready'
                  END,
                  max_concurrency=excluded.max_concurrency,
                  heartbeat_at=excluded.heartbeat_at,
                  expires_at=excluded.expires_at,
                  device_monitor_required=excluded.device_monitor_required
                """,
                (
                    node_id,
                    resolved_hostname,
                    region,
                    json.dumps(labels or {}, ensure_ascii=False, sort_keys=True),
                    json.dumps(capabilities or {}, ensure_ascii=False, sort_keys=True),
                    max(1, int(max_concurrency)),
                    now,
                    now,
                    expires_at,
                    int(device_monitor_required),
                ),
            )
            conn.execute(
                """
                UPDATE worker_nodes
                SET active_jobs = (
                  SELECT COUNT(*) FROM execution_jobs
                  WHERE status IN ('dispatch_pending', 'running', 'recovering') AND assigned_node_id = ?
                )
                WHERE id = ?
                """,
                (node_id, node_id),
            )
        node = self.get(node_id)
        assert node is not None
        return node

    def update_node_status(self, node_id: str, status: str) -> dict[str, Any] | None:
        if status not in {"ready", "draining", "offline"}:
            raise ValueError(f"Unsupported execution node status: {status}")
        now = self._now()
        with self.database.connect() as conn:
            updated = conn.execute(
                "UPDATE worker_nodes SET status = ?, heartbeat_at = ? WHERE id = ?",
                (status, now, node_id),
            )
        if updated.rowcount != 1:
            return None
        return self.get(node_id)

    @retry_mysql_deadlock
    def heartbeat(self, node_id: str, *, active_jobs: int = 0, status: str = "ready") -> bool:
        now = self._now()
        with self.database.connect() as conn:
            updated = conn.execute(
                """
                UPDATE worker_nodes
                SET status = ?, active_jobs = ?, heartbeat_at = ?, expires_at = ?
                WHERE id = ?
                """,
                (status, max(0, int(active_jobs)), now, self._after(self.node_ttl_seconds), node_id),
            )
        return updated.rowcount == 1

    @retry_mysql_deadlock
    def sync_android_devices(self, node_id: str, devices: list[AndroidDevice]) -> int:
        now = self._now()
        seen: set[str] = set()
        with self.database.connect() as conn:
            for device in devices:
                owner = conn.execute("SELECT owner_node_id FROM devices WHERE id = ?", (device.id,)).fetchone()
                if owner is not None and owner["owner_node_id"] not in {"", node_id}:
                    continue
                seen.add(device.id)
                capabilities = {
                    "platform": "android",
                    "android_version": device.android_version,
                    "model": device.model,
                }
                conn.execute(
                    """
                    INSERT INTO devices (
                      id, model, android_version, state, source, owner_node_id,
                      labels, capabilities, health_status, schedulable,
                      last_seen_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '{}', ?, 'healthy', ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                      model=CASE WHEN owner_node_id IN ('', excluded.owner_node_id) THEN excluded.model ELSE model END,
                      android_version=CASE WHEN owner_node_id IN ('', excluded.owner_node_id) THEN excluded.android_version ELSE android_version END,
                      state=CASE WHEN owner_node_id IN ('', excluded.owner_node_id) THEN excluded.state ELSE state END,
                      source=CASE WHEN owner_node_id IN ('', excluded.owner_node_id) THEN excluded.source ELSE source END,
                      capabilities=CASE WHEN owner_node_id IN ('', excluded.owner_node_id) THEN excluded.capabilities ELSE capabilities END,
                      schedulable=CASE
                        WHEN owner_node_id NOT IN ('', excluded.owner_node_id) THEN schedulable
                        WHEN health_status = 'healthy' THEN excluded.schedulable ELSE 0
                      END,
                      last_seen_at=CASE WHEN owner_node_id IN ('', excluded.owner_node_id) THEN excluded.last_seen_at ELSE last_seen_at END,
                      updated_at=CASE WHEN owner_node_id IN ('', excluded.owner_node_id) THEN excluded.updated_at ELSE updated_at END,
                      owner_node_id=CASE WHEN owner_node_id = '' THEN excluded.owner_node_id ELSE owner_node_id END
                    """,
                    (
                        device.id,
                        device.model,
                        device.android_version,
                        device.state,
                        device.source,
                        node_id,
                        json.dumps(capabilities, ensure_ascii=False, sort_keys=True),
                        1 if device.state == "device" else 0,
                        now,
                        now,
                    ),
                )
                actual = conn.execute("SELECT owner_node_id FROM devices WHERE id = ?", (device.id,)).fetchone()
                if actual["owner_node_id"] != node_id:
                    seen.discard(device.id)
                    continue
                transfer = conn.execute("SELECT status FROM device_ownership_transfers WHERE device_id = ? AND destination_node_id = ?", (device.id, node_id)).fetchone()
                if transfer and transfer["status"] == "awaiting_attachment" and device.state == "device":
                    conn.execute("UPDATE device_ownership_transfers SET status = 'completed', updated_at = ? WHERE device_id = ?", (now, device.id))
                    conn.execute("UPDATE devices SET health_status = 'healthy', schedulable = 1 WHERE id = ?", (device.id,))
                # A no-op UPDATE can still lock queued jobs in InnoDB. Discover
                # changed assignments with a nonlocking read, then update by PK.
                pending = conn.execute(
                    """SELECT id FROM execution_jobs
                       WHERE status = 'queued' AND target_id = ? AND assigned_node_id <> ?
                       ORDER BY id""",
                    (f"android:{device.id}", node_id),
                ).fetchall()
                for job in pending:
                    conn.execute(
                        """UPDATE execution_jobs
                           SET assigned_node_id = ?, scheduler_reason = ?, updated_at = ?
                           WHERE id = ? AND status = 'queued' AND assigned_node_id <> ?""",
                        (node_id, f"device {device.id} discovered on node {node_id}", now, job["id"], node_id),
                    )

            rows = conn.execute(
                "SELECT id FROM devices WHERE owner_node_id = ? AND source = 'adb'",
                (node_id,),
            ).fetchall()
            for row in rows:
                if row["id"] not in seen:
                    conn.execute(
                        """
                        UPDATE devices
                        SET state = 'offline', schedulable = 0, updated_at = ?
                        WHERE id = ? AND owner_node_id = ?
                        """,
                        (now, row["id"], node_id),
                    )
        return len(seen)

    @retry_mysql_deadlock
    def request_device_transfer(self, device_id: str, destination_node_id: str):
        now = self._now()
        with self.database.connect() as conn:
            lock = " FOR UPDATE" if conn.dialect == "mysql" else ""
            device = conn.execute(f"SELECT * FROM devices WHERE id = ?{lock}", (device_id,)).fetchone()
            destination = conn.execute("SELECT id FROM worker_nodes WHERE id = ?", (destination_node_id,)).fetchone()
            if device is None or destination is None:
                raise ValueError("Device and destination Windows node must be registered")
            if device["owner_node_id"] == destination_node_id:
                raise ValueError("Device already belongs to the destination node")
            previous = conn.execute("SELECT status FROM device_ownership_transfers WHERE device_id = ?", (device_id,)).fetchone()
            if previous and previous["status"] not in {"completed"}:
                raise ValueError("A device ownership transfer is already in progress")
            conn.execute("""INSERT INTO device_ownership_transfers
                (device_id, source_node_id, destination_node_id, status, created_at, updated_at)
                VALUES (?, ?, ?, 'requested', ?, ?) ON CONFLICT(device_id) DO UPDATE SET
                source_node_id=excluded.source_node_id, destination_node_id=excluded.destination_node_id,
                status='requested', created_at=excluded.created_at, updated_at=excluded.updated_at""",
                (device_id, device["owner_node_id"], destination_node_id, now, now))
            conn.execute("UPDATE devices SET schedulable = 0, health_status = 'maintenance' WHERE id = ?", (device_id,))
            return {"device_id": device_id, "source_node_id": device["owner_node_id"],
                    "destination_node_id": destination_node_id, "status": "requested"}

    @retry_mysql_deadlock
    def release_transferred_device(self, device_id: str, source_node_id: str):
        """Owning node calls under its device mutex after stopping its device worker."""
        with self.database.connect() as conn:
            lock = " FOR UPDATE" if conn.dialect == "mysql" else ""
            transfer = conn.execute(f"SELECT * FROM device_ownership_transfers WHERE device_id = ?{lock}", (device_id,)).fetchone()
            if transfer is None or transfer["status"] != "requested" or transfer["source_node_id"] != source_node_id:
                return False
            claim = conn.execute("SELECT job_id FROM execution_resource_claims WHERE target_id = ?", (f"android:{device_id}",)).fetchone()
            dirty = conn.execute("SELECT job_id FROM execution_device_sessions WHERE device_id = ? AND cleaned = 0", (device_id,)).fetchone()
            if claim is not None or dirty is not None:
                return False
            changed = conn.execute("UPDATE devices SET owner_node_id = ?, state = 'offline', schedulable = 0 WHERE id = ? AND owner_node_id = ?",
                                   (transfer["destination_node_id"], device_id, source_node_id))
            if changed.rowcount != 1:
                return False
            conn.execute("UPDATE device_ownership_transfers SET status = 'awaiting_attachment', updated_at = ? WHERE device_id = ?", (self._now(), device_id))
            return True

    def mark_stale(self) -> int:
        now = self._now()
        with self.database.connect() as conn:
            stale = conn.execute(
                "UPDATE worker_nodes SET status = 'offline' WHERE status <> 'offline' AND expires_at < ?",
                (now,),
            )
            conn.execute(
                """
                UPDATE devices SET schedulable = 0, state = 'offline', updated_at = ?
                WHERE owner_node_id IN (SELECT id FROM worker_nodes WHERE status = 'offline')
                """,
                (now,),
            )
            conn.execute(
                """
                UPDATE execution_jobs SET scheduler_reason = ?
                WHERE status = 'queued' AND assigned_node_id IN (
                    SELECT id FROM worker_nodes WHERE status = 'offline'
                )
                """,
                ("assigned execution node is offline; reconciliation pending",),
            )
        return max(0, stale.rowcount)

    def get(self, node_id: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM worker_nodes WHERE id = ?", (node_id,)).fetchone()
        return self._decode_node(row) if row else None

    def list_nodes(self) -> list[dict[str, Any]]:
        self.mark_stale()
        with self.database.connect() as conn:
            rows = conn.execute("SELECT * FROM worker_nodes ORDER BY id").fetchall()
        return [self._decode_node(row) for row in rows]

    def list_devices(self) -> list[dict[str, Any]]:
        self.mark_stale()
        with self.database.connect() as conn:
            rows = conn.execute("SELECT * FROM devices ORDER BY owner_node_id, id").fetchall()
        return DeviceHealthStore(self.database).decorate([self._decode_device(row) for row in rows])

    def update_device_scheduling(
        self,
        device_id: str,
        *,
        schedulable: bool | None = None,
        health_status: str | None = None,
        labels: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        params: list[Any] = []
        if schedulable is not None:
            fields.append("schedulable = ?")
            params.append(1 if schedulable else 0)
        if health_status is not None:
            if health_status not in {"healthy", "degraded", "quarantined", "maintenance"}:
                raise ValueError(f"Unsupported device health status: {health_status}")
            fields.append("health_status = ?")
            params.append(health_status)
            if health_status != "healthy":
                fields.append("schedulable = 0")
        if labels is not None:
            fields.append("labels = ?")
            params.append(json.dumps(labels, ensure_ascii=False, sort_keys=True))
        if not fields:
            return self.get_device(device_id)
        fields.append("updated_at = ?")
        params.extend([self._now(), device_id])
        with self.database.connect() as conn:
            if schedulable is True or health_status == "healthy":
                transfer = conn.execute("SELECT device_id FROM device_ownership_transfers WHERE device_id = ? AND status <> 'completed'", (device_id,)).fetchone()
                if transfer:
                    raise ValueError("Device ownership transfer must finish before enabling scheduling")
            updated = conn.execute(
                f"UPDATE devices SET {', '.join(fields)} WHERE id = ?", params
            )
        if updated.rowcount != 1:
            return None
        device = self.get_device(device_id)
        if (
            device is not None
            and device["health_status"] == "healthy"
            and device["schedulable"]
            and device["state"] == "device"
            and device["owner_node_id"]
        ):
            now = self._now()
            with self.database.connect() as conn:
                conn.execute(
                    """
                    UPDATE execution_jobs
                    SET assigned_node_id = ?, scheduler_reason = ?, updated_at = ?
                    WHERE status = 'queued' AND target_id = ?
                    """,
                    (
                        device["owner_node_id"],
                        f"device {device_id} was returned to service",
                        now,
                        f"android:{device_id}",
                    ),
                )
        return device

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        return DeviceHealthStore(self.database).decorate([self._decode_device(row)])[0] if row else None

    def select_device(self, selector: dict[str, Any] | None = None) -> dict[str, Any]:
        self.mark_stale()
        selector = selector or {}
        required_region = str(selector.get("region") or "")
        required_labels = selector.get("labels") or {}
        required_capabilities = selector.get("capabilities") or {}
        with self.database.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT d.*, n.region AS node_region, n.status AS node_status
                FROM devices AS d
                INNER JOIN worker_nodes AS n ON n.id = d.owner_node_id
                WHERE d.state = 'device' AND d.schedulable = 1
                  AND d.health_status = 'healthy' AND n.status = 'ready'
                  AND {health_guard_sql('d')}
                ORDER BY d.id
                """, (self._now(), self._now())
            ).fetchall()
            occupied = {
                str(row["target_id"])
                for row in conn.execute(
                    """
                    SELECT target_id FROM execution_resource_claims
                    UNION SELECT target_id FROM execution_resource_leases
                    """
                ).fetchall()
            }
            queued_rows = conn.execute(
                """
                SELECT target_id, COUNT(*) AS total FROM execution_jobs
                WHERE status = 'queued' AND target_platform = 'android'
                GROUP BY target_id
                """
            ).fetchall()
        queue_depth = {str(row["target_id"]): int(row["total"]) for row in queued_rows}
        matches: list[dict[str, Any]] = []
        for row in rows:
            device = self._decode_device(row)
            resource_id = f"android:{device['id']}"
            if resource_id in occupied:
                continue
            if required_region and device.get("node_region") != required_region:
                continue
            if not self._contains(device.get("labels") or {}, required_labels):
                continue
            if not self._contains(device.get("capabilities") or {}, required_capabilities):
                continue
            device["queued_jobs"] = queue_depth.get(resource_id, 0)
            matches.append(device)
        if not matches:
            raise ValueError("No healthy schedulable Android device matches the selector")
        return min(matches, key=lambda item: (int(item["queued_jobs"]), str(item["id"])))

    @staticmethod
    def _contains(actual: dict[str, Any], required: dict[str, Any]) -> bool:
        return all(key in actual and actual[key] == value for key, value in required.items())

    @staticmethod
    def default_node_id() -> str:
        return os.getenv("LYRA_NODE_ID", "").strip() or socket.gethostname().lower()

    @staticmethod
    def _decode_node(row) -> dict[str, Any]:
        data = dict(row)
        for key in ("labels", "capabilities"):
            try:
                data[key] = json.loads(data.get(key) or "{}")
            except json.JSONDecodeError:
                data[key] = {}
        return data

    @staticmethod
    def _decode_device(row) -> dict[str, Any]:
        data = dict(row)
        for key in ("labels", "capabilities"):
            try:
                data[key] = json.loads(data.get(key) or "{}")
            except json.JSONDecodeError:
                data[key] = {}
        data["schedulable"] = bool(data.get("schedulable"))
        return data

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _after(seconds: int) -> str:
        return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


class ExecutionNodeMonitor:
    """Keeps one node and its locally attached devices fresh in the registry."""

    def __init__(
        self,
        registry: ExecutionNodeRegistry,
        adb: AdbService,
        *,
        node_id: str,
        max_concurrency: int,
        artifact_root: Path | None = None,
        interval_seconds: float = 10.0,
        extra_capabilities: dict | None = None,
    ) -> None:
        self.registry = registry
        self.adb = adb
        self.node_id = node_id
        self.max_concurrency = max(1, int(max_concurrency))
        self.artifact_root = artifact_root.resolve() if artifact_root else None
        self.interval_seconds = max(2.0, float(interval_seconds))
        self.extra_capabilities = extra_capabilities or {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._device_monitor = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.refresh()
        if os.getenv("LYRA_DEVICE_MONITOR", "process").strip().lower() == "process" and self.adb.adb_path:
            from app.services.device_monitor_process import DeviceMonitorProcess
            self._device_monitor = DeviceMonitorProcess(self.node_id, self.adb.adb_path,
                (self.artifact_root or Path("data")) / "device_monitor",
                node_instance=self.extra_capabilities.get("agent_instance", ""))
            self._device_monitor.start()
        self._thread = threading.Thread(target=self._run, name=f"node-monitor-{self.node_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._device_monitor:
            self._device_monitor.stop()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        self.registry.heartbeat(self.node_id, status="offline")

    def refresh(self) -> None:
        self.registry.register(
            self.node_id,
            region=os.getenv("LYRA_NODE_REGION", "").strip(),
            labels=self._json_env("LYRA_NODE_LABELS"),
            capabilities={
                "android": True,
                "windows": os.name == "nt",
                "artifact_root": str(self.artifact_root) if self.artifact_root else "",
                **self.extra_capabilities,
            },
            max_concurrency=self.max_concurrency,
            device_monitor_required=(os.getenv("LYRA_DEVICE_MONITOR", "process").strip().lower() == "process" and bool(self.adb.adb_path)),
        )
        self.registry.sync_android_devices(self.node_id, self.adb.list_devices())

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                self.refresh()
            except Exception:
                # A transient ADB or database failure must not terminate execution workers.
                continue

    @staticmethod
    def _json_env(name: str) -> dict[str, Any]:
        try:
            value = json.loads(os.getenv(name, "{}"))
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}


class ExecutionMaintenanceMonitor:
    """Runs lease recovery and domain reconciliation independently of claims."""

    def __init__(
        self,
        recover: Callable[[], int],
        reconcilers: list[Callable[[], int]],
        *,
        interval_seconds: float = 5.0,
    ) -> None:
        self.recover = recover
        self.reconcilers = list(reconcilers)
        self.interval_seconds = max(2.0, float(interval_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.run_once()
        self._thread = threading.Thread(
            target=self._run, name="execution-maintenance", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def run_once(self) -> None:
        self.recover()
        for reconcile in self.reconcilers:
            reconcile()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                self.run_once()
            except Exception:
                # The next pass retries maintenance; execution remains lease guarded.
                continue
