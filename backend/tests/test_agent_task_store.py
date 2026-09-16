from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.database import Database
from app.services.agent.task_store import AgentTaskStore, ConcurrentTaskUpdate


class AgentTaskStoreTests(unittest.TestCase):
    def test_legacy_agent_tasks_are_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "agent-state.sqlite3"
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    "CREATE TABLE agent_tasks(id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, payload TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO agent_tasks(id, updated_at, payload) VALUES (?, ?, ?)",
                    ("legacy", "2026-01-01T00:00:00+00:00", json.dumps({"id": "legacy"})),
                )
                connection.commit()
            finally:
                connection.close()

            store = AgentTaskStore(Database.for_sqlite(path))

            self.assertEqual(store.load_all(), [{"id": "legacy", "record_version": 0}])
            store.database.engine.dispose()

    def test_compare_and_swap_rejects_stale_task_writer(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = AgentTaskStore(Database.for_sqlite(Path(temp) / "state.sqlite3"))
            version = store.save("task", "t1", {"id": "task"}, expected_version=0)
            self.assertEqual(version, 1)
            version = store.save("task", "t2", {"id": "task"}, expected_version=1)
            self.assertEqual(version, 2)
            with self.assertRaises(ConcurrentTaskUpdate):
                store.save("task", "stale", {"id": "task"}, expected_version=1)

    def test_checkpoint_is_idempotent_and_latest_state_is_loadable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = AgentTaskStore(Database.for_sqlite(Path(temp) / "state.sqlite3"))
            first = store.append_checkpoint(
                "task",
                step_name="plan",
                status="completed",
                idempotency_key="operation:plan",
                payload={"id": "task", "status": "PLAN_READY"},
            )
            repeated = store.append_checkpoint(
                "task",
                step_name="plan",
                status="completed",
                idempotency_key="operation:plan",
                payload={"id": "task", "status": "SHOULD_NOT_OVERWRITE"},
            )
            self.assertFalse(first["reused"])
            self.assertTrue(repeated["reused"])
            self.assertEqual(store.load_latest_checkpoint("task")["payload"]["status"], "PLAN_READY")


if __name__ == "__main__":
    unittest.main()
