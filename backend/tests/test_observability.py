from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database import Database
from app.services.artifact_storage import ArtifactStorage
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import PersistentExecutionQueue
from app.services.observability import platform_readiness, prometheus_metrics


class ObservabilityTests(unittest.TestCase):
    def test_stage_summary_preserves_histogram_bounds_and_failure_outcomes(self):
        from unittest.mock import patch
        from app.services import telemetry
        metrics = telemetry.RuntimeMetrics()
        metrics.observe("unrelated", 1)
        metrics.observe("lyra_pipeline_stage_seconds", .02, stage="commit", outcome="ok")
        metrics.observe("lyra_pipeline_stage_seconds", .04, stage="commit", outcome="ok")
        with patch.object(telemetry, "runtime_metrics", metrics), \
             patch.object(telemetry.time, "perf_counter", side_effect=[0, .1]):
            with self.assertRaises(RuntimeError):
                with telemetry.measure_stage("commit"):
                    raise RuntimeError("failed")
        summary = {row["outcome"]: row for row in metrics.stage_summary()}
        self.assertEqual(summary["ok"]["count"], 2)
        self.assertAlmostEqual(summary["ok"]["mean_seconds"], .03)
        self.assertEqual(summary["ok"]["p95_upper_bound_seconds"], .05)
        self.assertEqual(summary["error"]["count"], 1)

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.database = Database.for_sqlite(root / "platform.db")
        self.queue = PersistentExecutionQueue(self.database)
        self.registry = ExecutionNodeRegistry(self.database)
        self.artifacts = ArtifactStorage(root / "artifacts")

    def tearDown(self) -> None:
        self.database.engine.dispose()
        self.temp_dir.cleanup()

    def test_readiness_requires_node_only_when_configured(self) -> None:
        optional, optional_status = platform_readiness(
            self.database, self.registry, self.artifacts, require_execution_node=False
        )
        required, required_status = platform_readiness(
            self.database, self.registry, self.artifacts, require_execution_node=True
        )

        self.assertEqual(optional_status, 200)
        self.assertEqual(optional["status"], "ready")
        self.assertEqual(required_status, 503)
        self.assertEqual(required["checks"]["execution_nodes"]["status"], "error")

    def test_metrics_expose_bounded_platform_aggregates(self) -> None:
        self.registry.register("node-a", capabilities={"windows": True})
        self.queue.enqueue(
            "test",
            {},
            job_key="metrics-job",
            target_platform="windows_client",
            target_id="node-a",
        )

        metrics = prometheus_metrics(self.queue, self.registry, self.artifacts)

        self.assertIn('lyra_execution_jobs{status="queued"} 1', metrics)
        self.assertIn('lyra_execution_nodes{status="ready"} 1', metrics)
        self.assertIn("lyra_artifact_free_bytes", metrics)
        self.assertIn("lyra_execution_recent_retry_attempts", metrics)
        self.assertIn("lyra_execution_job_duration_seconds", metrics)
        self.assertIn("lyra_execution_device_stability_ratio", metrics)
        self.assertIn("lyra_database_operation_duration_seconds", metrics)
        self.assertNotIn("metrics-job", metrics)

    def test_readiness_rejects_execution_node_with_different_artifact_root(self) -> None:
        self.registry.register(
            "node-a",
            capabilities={"windows": True, "artifact_root": "Z:\\different-root"},
        )

        readiness, status = platform_readiness(
            self.database,
            self.registry,
            self.artifacts,
            require_execution_node=True,
        )

        self.assertEqual(status, 503)
        self.assertEqual(
            readiness["checks"]["execution_nodes"]["artifact_root_mismatch"],
            ["node-a"],
        )


if __name__ == "__main__":
    unittest.main()
