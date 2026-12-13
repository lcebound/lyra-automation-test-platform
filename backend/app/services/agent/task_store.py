from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.database import Database


class AgentTaskStore:
    def __init__(self, database: Database | Path, *, migrate_legacy: bool = True) -> None:
        self.database = database if isinstance(database, Database) else Database.for_sqlite(database)
        self.path = self.database.sqlite_path
        self._lock = threading.RLock()
        self.database.initialize_schema()
        if migrate_legacy:
            self._migrate_legacy_sqlite_tasks()

    def _migrate_legacy_sqlite_tasks(self) -> None:
        if self.database.dialect != "sqlite":
            return
        if not {"id", "updated_at", "payload"} <= self.database.columns("agent_tasks"):
            return
        with self.database.connect() as connection:
            legacy = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='agent_tasks'"
            ).fetchone()
            if legacy is None:
                return
            connection.execute(
                """
                INSERT INTO agent_orchestrator_tasks(id, updated_at, payload)
                SELECT id, updated_at, payload FROM agent_tasks WHERE true
                ON CONFLICT(id) DO UPDATE SET
                    updated_at=excluded.updated_at,
                    payload=excluded.payload
                """
            )

    def save(
        self,
        task_id: str,
        updated_at: str,
        payload: dict[str, Any],
        *,
        expected_version: int | None = None,
        queue_lease: tuple[str, str, int] | None = None,
    ) -> int:
        with self._lock, self.database.connect() as connection:
            self._assert_lease(connection, queue_lease)
            row = connection.execute(
                "SELECT version FROM agent_orchestrator_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                if expected_version not in {None, 0}:
                    raise ConcurrentTaskUpdate(task_id, expected_version, None)
                new_version = 1
                stored_payload = {**payload, "record_version": new_version}
                connection.execute(
                    "INSERT INTO agent_orchestrator_tasks(id, updated_at, payload, version) VALUES (?, ?, ?, ?)",
                    (task_id, updated_at, json.dumps(stored_payload, ensure_ascii=False), new_version),
                )
                return new_version
            current_version = int(row[0] or 0)
            if expected_version is not None and expected_version != current_version:
                raise ConcurrentTaskUpdate(task_id, expected_version, current_version)
            new_version = current_version + 1
            stored_payload = {**payload, "record_version": new_version}
            updated = connection.execute(
                """
                UPDATE agent_orchestrator_tasks
                SET updated_at = ?, payload = ?, version = ?
                WHERE id = ? AND version = ?
                """,
                (updated_at, json.dumps(stored_payload, ensure_ascii=False), new_version, task_id, current_version),
            )
            if updated.rowcount != 1:
                raise ConcurrentTaskUpdate(task_id, current_version, None)
            return new_version

    def load_all(self) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT payload, version FROM agent_orchestrator_tasks ORDER BY updated_at DESC"
            ).fetchall()
        values: list[dict[str, Any]] = []
        for row in rows:
            value = json.loads(str(row[0]))
            if isinstance(value, dict):
                value["record_version"] = int(row[1] or value.get("record_version") or 0)
                values.append(value)
        return values

    def load(self, task_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT payload, version FROM agent_orchestrator_tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        return {**json.loads(str(row[0])), "record_version": int(row[1])}

    @staticmethod
    def _assert_lease(connection: Any, lease: tuple[str, str, int] | None) -> None:
        if lease is None:
            return
        lock = " FOR UPDATE" if connection.dialect == "mysql" else ""
        row = connection.execute(
            "SELECT id FROM execution_jobs WHERE id = ? AND status = 'running' AND lease_owner = ? "
            "AND fencing_token = ? AND lease_expires_at >= ?" + lock,
            (*lease, datetime.now(timezone.utc).isoformat()),
        ).fetchone()
        if row is None:
            raise RuntimeError("Worker 租约已失效，不能发布生成结果。")

    def append_checkpoint(
        self,
        task_id: str,
        *,
        step_name: str,
        status: str,
        idempotency_key: str,
        payload: dict[str, Any],
        queue_lease: tuple[str, str, int] | None = None,
    ) -> dict[str, Any]:
        with self._lock, self.database.connect() as connection:
            self._assert_lease(connection, queue_lease)
            existing = connection.execute(
                """
                SELECT id, sequence, payload FROM agent_orchestrator_checkpoints
                WHERE task_id = ? AND idempotency_key = ?
                """,
                (task_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return {
                    "id": str(existing[0]),
                    "sequence": int(existing[1]),
                    "payload": json.loads(str(existing[2])),
                    "reused": True,
                }
            latest = connection.execute(
                "SELECT MAX(sequence) FROM agent_orchestrator_checkpoints WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            sequence = int(latest[0] or 0) + 1 if latest is not None else 1
            checkpoint_id = str(uuid.uuid4())
            connection.execute(
                """
                INSERT INTO agent_orchestrator_checkpoints(
                    id, task_id, sequence, step_name, status, idempotency_key, payload, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    checkpoint_id,
                    task_id,
                    sequence,
                    step_name,
                    status,
                    idempotency_key,
                    json.dumps(payload, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            return {"id": checkpoint_id, "sequence": sequence, "payload": payload, "reused": False}

    def load_latest_checkpoint(self, task_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT payload, sequence, step_name, status
                FROM agent_orchestrator_checkpoints
                WHERE task_id = ? ORDER BY sequence DESC LIMIT 1
                """,
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "payload": json.loads(str(row[0])),
            "sequence": int(row[1]),
            "step_name": str(row[2]),
            "status": str(row[3]),
        }


class ConcurrentTaskUpdate(RuntimeError):
    def __init__(self, task_id: str, expected: int | None, actual: int | None) -> None:
        super().__init__(f"Task {task_id} version conflict: expected={expected}, actual={actual}")
        self.task_id = task_id
        self.expected = expected
        self.actual = actual
