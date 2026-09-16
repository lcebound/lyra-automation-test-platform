from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database import Database
from app.security import record_audit_event


class SecurityAuditTests(unittest.TestCase):
    def test_audit_event_is_persisted_in_shared_database(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = Database.for_sqlite(root / "platform.db")
            database.initialize_schema()

            persisted = record_audit_event(
                database,
                root / "fallback.jsonl",
                {
                    "method": "PATCH",
                    "path": "/api/execution/nodes/node-a",
                    "status_code": 200,
                    "client": "127.0.0.1",
                    "role": "admin",
                },
            )

            with database.connect() as connection:
                row = connection.execute("SELECT * FROM audit_events").fetchone()
            self.assertTrue(persisted)
            self.assertEqual(row["method"], "PATCH")
            self.assertEqual(row["role"], "admin")
            self.assertFalse((root / "fallback.jsonl").exists())
            database.engine.dispose()


if __name__ == "__main__":
    unittest.main()
