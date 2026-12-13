from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import Database
from app.services.execution_queue import PersistentExecutionQueue
from app.services.platform_capacity import CapacityConfig, run_capacity_stage


class PlatformCapacityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.database = Database.for_sqlite(Path(self.directory.name) / "capacity.db")

    def tearDown(self) -> None:
        self.database.engine.dispose()
        self.directory.cleanup()

    def test_concurrent_workers_preserve_device_exclusion_and_persist_results(self) -> None:
        report = run_capacity_stage(self.database, CapacityConfig(
            devices=4, nodes=2, workers_per_node=3, jobs_per_device=3, job_seconds=0.1,
        ))
        self.assertTrue(report["passed"], report)
        self.assertGreater(report["peak_active_handlers"], 1)
        self.assertLessEqual(report["peak_active_handlers"], 4)
        self.assertEqual(report["device_overlap_violations"], 0)
        self.assertEqual(report["duplicate_executions"], 0)
        with self.database.connect() as conn:
            jobs = conn.execute("SELECT * FROM execution_jobs").fetchall()
            claims = conn.execute("SELECT * FROM execution_resource_claims").fetchall()
            nodes = conn.execute("SELECT status FROM worker_nodes").fetchall()
        self.assertEqual(len(jobs), 12)
        self.assertEqual(claims, [])
        self.assertTrue(all(node["status"] == "offline" for node in nodes))
        for job in jobs:
            result = json.loads(job["result"])
            self.assertEqual(job["target_id"], f"android:{result['device_id']}")
            self.assertEqual(json.loads(job["payload"])["node_id"], job["assigned_node_id"])
            self.assertEqual(len(result["data"]), 1024)

    def test_deadline_reports_incomplete_work_and_releases_running_resources(self) -> None:
        report = run_capacity_stage(self.database, CapacityConfig(
            devices=4, nodes=1, workers_per_node=2, jobs_per_device=3,
            job_seconds=10, timeout_seconds=0.2,
        ))
        self.assertFalse(report["passed"])
        self.assertTrue(report["timed_out"])
        self.assertLess(report["statuses"].get("passed", 0), report["expected_jobs"])
        with self.database.connect() as conn:
            claims = conn.execute("SELECT * FROM execution_resource_claims").fetchall()
            running = conn.execute("SELECT id FROM execution_jobs WHERE status = 'running'").fetchall()
        self.assertEqual(claims, [])
        self.assertEqual(running, [])

    def test_result_commit_failure_cannot_be_reported_as_success(self) -> None:
        with patch.object(PersistentExecutionQueue, "complete", side_effect=RuntimeError("injected write failure")):
            report = run_capacity_stage(self.database, CapacityConfig(
                devices=2, nodes=1, workers_per_node=2, jobs_per_device=1, job_seconds=0.01,
            ))
        self.assertFalse(report["passed"])
        self.assertEqual(report["statuses"], {"failed": 2})
        self.assertEqual(report["operation_errors"]["result_commit:RuntimeError"], 2)
        self.assertEqual(report["completed_jobs_per_second"], 0)

    def test_preloaded_workload_measures_execution_and_utilization_separately(self) -> None:
        report = run_capacity_stage(self.database, CapacityConfig(
            devices=4, nodes=2, workers_per_node=2, jobs_per_device=2,
            job_seconds=0.1, preload=True,
        ))
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["workload_mode"], "preloaded_drain")
        self.assertGreater(report["preload_seconds"], 0)
        self.assertGreater(report["average_active_handlers"], 0)
        self.assertLessEqual(report["average_active_handlers"], report["peak_active_handlers"])
        self.assertGreater(report["slot_utilization_rate"], 0)
        self.assertLessEqual(report["slot_utilization_rate"], 1)
        self.assertEqual(report["dispatch_wait_ms"]["count"], 8)
        self.assertLessEqual(report["dispatch_wait_ms"]["p95"], report["queue_wait_ms"]["p95"])


if __name__ == "__main__":
    unittest.main()
