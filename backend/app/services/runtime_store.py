from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.database import Database


class RuntimeStore:
    """Thread-safe restart state backed by the platform's shared database."""

    def __init__(self, database: Database | Path) -> None:
        self.database = database if isinstance(database, Database) else Database.for_sqlite(database)
        self.path = self.database.sqlite_path
        self._lock = threading.RLock()
        self.terminal_result_sink = None
        self.database.initialize_schema()

    def save(self, namespace: str, task_id: str, payload: dict[str, Any]) -> None:
        serialized = json.dumps(payload, ensure_ascii=False)
        updated_at = datetime.now(timezone.utc).isoformat()
        with self._lock, self.database.connect() as conn:
            conn.execute(
                """
                INSERT INTO runtime_tasks(namespace, id, updated_at, payload) VALUES (?, ?, ?, ?)
                ON CONFLICT(namespace, id) DO UPDATE SET
                    payload=excluded.payload,
                    updated_at=excluded.updated_at
                """,
                (namespace, task_id, updated_at, serialized),
            )
            if (
                self.terminal_result_sink is not None
                and payload.get("status") in {"passed", "failed", "canceled", "skipped"}
            ):
                self.terminal_result_sink.capture_runtime_result(
                    conn, namespace=namespace, task_id=task_id, payload=payload
                )

    def load(self, namespace: str) -> list[dict[str, Any]]:
        with self._lock, self.database.connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM runtime_tasks WHERE namespace=? ORDER BY updated_at",
                (namespace,),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]
