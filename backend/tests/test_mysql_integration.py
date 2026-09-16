from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from sqlalchemy.engine import make_url

from app.database import Database
from app.services.adb import AdbService
from app.services.agent.task_store import AgentTaskStore
from app.services.catalog import (
    TestCatalogService as CatalogService,
    TestCaseRunCreate as CaseRunCreate,
)
from app.services.ci import CiPipelineService
from app.services.execution_queue import PersistentExecutionQueue
from app.services.runtime_store import RuntimeStore
from app.storage.schema import metadata


@unittest.skipUnless(os.getenv("MYSQL_TEST_DATABASE_URL"), "MYSQL_TEST_DATABASE_URL is not configured")
class MysqlIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.url = os.environ["MYSQL_TEST_DATABASE_URL"]
        database_name = make_url(cls.url).database or ""
        if not (database_name.endswith("_test") or database_name.endswith("_smoke")):
            raise RuntimeError("MYSQL_TEST_DATABASE_URL must point to a database ending in _test or _smoke")
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.database = Database(Path(cls.temp_dir.name) / "unused.db", cls.url)
        metadata.drop_all(cls.database.engine)
        cls.database.initialize_schema()

    @classmethod
    def tearDownClass(cls) -> None:
        metadata.drop_all(cls.database.engine)
        cls.database.engine.dispose()
        cls.temp_dir.cleanup()

    def test_all_runtime_services_share_mysql_and_upsert_safely(self) -> None:
        runtime = RuntimeStore(self.database)
        runtime.save("mysql-smoke", "run-1", {"version": 1})
        runtime.save("mysql-smoke", "run-1", {"version": 2})
        self.assertEqual(runtime.load("mysql-smoke"), [{"version": 2}])

        tasks = AgentTaskStore(self.database)
        tasks.save("task-1", "2026-07-14T00:00:00+00:00", {"id": "task-1", "version": 1})
        tasks.save("task-1", "2026-07-14T00:00:01+00:00", {"id": "task-1", "version": 2})
        self.assertEqual(
            tasks.load_all(),
            [{"id": "task-1", "version": 2, "record_version": 2}],
        )

        catalog = CatalogService(AdbService(), database=self.database)
        self.assertGreater(len(catalog.list_cases()), 0)
        self.assertEqual(catalog.list_runs()["total"], 0)

        ci = CiPipelineService(catalog)
        self.assertEqual(ci.summary()["total"], 0)

        with self.database.connect() as connection:
            connection.execute(
                "INSERT INTO ci_device_leases(device_id, pipeline_id, acquired_at) VALUES (?, ?, ?)",
                ("mysql-device", "pipeline-1", "2026-07-14T00:00:00+00:00"),
            )
        payload = CaseRunCreate(device_id="mysql-device", target_platform="android")
        with self.assertRaisesRegex(ValueError, "reserved by CI pipeline"):
            catalog._assert_device_lease(payload)
        catalog._assert_device_lease(payload.model_copy(update={"lease_owner": "pipeline-1"}))

        queue = PersistentExecutionQueue(self.database)
        android_job = queue.enqueue(
            "mysql-smoke",
            {"platform": "android"},
            job_key="mysql-android-job",
            target_platform="android",
            target_id="mysql-device",
        )
        windows_job = queue.enqueue(
            "mysql-smoke",
            {"platform": "windows_client"},
            job_key="mysql-windows-job",
            target_platform="windows_client",
            target_id="local-windows-client",
        )
        first = queue.claim("mysql-worker-a", {"mysql-smoke"})
        second = queue.claim("mysql-worker-b", {"mysql-smoke"})
        self.assertEqual({first["id"], second["id"]}, {android_job["id"], windows_job["id"]})
        queue.complete(first["id"], "mysql-worker-a", {"ok": True})
        queue.complete(second["id"], "mysql-worker-b", {"ok": True})
        self.assertEqual(queue.get(android_job["id"])["status"], "passed")
        self.assertEqual(queue.get(windows_job["id"])["status"], "passed")

        with self.database.connect() as connection:
            versions = connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        self.assertIn(
            "20260722_001_persistent_execution_queue",
            [row["version"] for row in versions],
        )

        self.assertEqual(self.database.dialect, "mysql")


if __name__ == "__main__":
    unittest.main()
