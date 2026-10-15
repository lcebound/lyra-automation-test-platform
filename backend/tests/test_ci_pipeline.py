from __future__ import annotations

import hashlib
import hmac
import json
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from app.database import Database
from app.services.ci import (
    CiArtifact,
    CiPipelineCreate,
    CiPipelineService,
    CiQualityGate,
    CiTestPlanUpsert,
)
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue


class FakeAdbService:
    def __init__(self) -> None:
        self.installed = False
        self.install_calls: list[dict] = []
        self.install_error: Exception | None = None

    def is_package_installed(self, device_id: str, package_name: str) -> bool:
        return self.installed

    def install_apk(self, device_id: str, apk_path: Path, replace: bool) -> str:
        self.install_calls.append(
            {"device_id": device_id, "apk_path": apk_path, "replace": replace}
        )
        if self.install_error:
            raise self.install_error
        self.installed = True
        return "APK replaced successfully" if replace else "APK installed successfully"


class FakeCatalogService:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.cases = {
            "smoke": {"id": "smoke", "name": "Android smoke", "status": "ready"}
        }
        self.runs: dict[str, dict] = {}
        self.adb_service = FakeAdbService()
        self.run_status = "passed"
        self.performance_summary: dict = {}

    def get_case(self, case_id: str):
        return self.cases.get(case_id)

    def run_case(self, case_id: str, payload):
        run_id = f"run-{len(self.runs) + 1}"
        self.runs[run_id] = {
            "id": run_id,
            "case_id": case_id,
            "case_name": self.cases[case_id]["name"],
            "device_id": payload.device_id,
            "target_platform": payload.target_platform,
            "status": self.run_status,
            "result_summary": "Smoke test passed.",
            "log_excerpt": "",
            "performance_summary": self.performance_summary,
        }
        return self.runs[run_id]

    def get_run(self, run_id: str):
        return self.runs.get(run_id)

    def mark_run_canceled(self, run_id: str):
        if run_id in self.runs:
            self.runs[run_id]["status"] = "canceled"


class CiPipelineServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "ci-test.db"
        self.catalog = FakeCatalogService(db_path)
        self.service = CiPipelineService(
            self.catalog,
            db_path=db_path,
            poll_interval_seconds=0.001,
        )

    def tearDown(self) -> None:
        self.service.close()
        self.temp_dir.cleanup()

    def test_dry_run_is_persisted_without_starting_test_cases(self):
        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                provider="jenkins",
                external_id="lyra-main-12",
                case_ids=["smoke"],
            ),
            background=False,
        )

        self.assertEqual(pipeline["status"], "dry_run")
        self.assertEqual(pipeline["case_ids"], ["smoke"])
        self.assertEqual(pipeline["run_ids"], [])
        self.assertEqual(self.catalog.runs, {})
        manifest_path = Path(pipeline["manifest_path"])
        self.assertTrue(manifest_path.exists())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["pipeline_id"], pipeline["id"])
        self.assertEqual(manifest["execution_source"], "simulated")

    def test_same_provider_and_external_id_is_idempotent(self):
        payload = CiPipelineCreate(provider="jenkins", external_id="build-42")
        first = self.service.create_pipeline(payload, background=False)
        second = self.service.create_pipeline(payload, background=False)

        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(self.service.list_pipelines()["total"], 1)

    def test_execute_runs_existing_case_and_exports_pipeline_junit(self):
        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                provider="generic",
                external_id="execute-1",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
            ),
            background=False,
        )

        self.assertEqual(pipeline["status"], "passed")
        self.assertEqual(pipeline["run_ids"], ["run-1"])
        report = self.service.junit_report(pipeline["id"])
        self.assertIsNotNone(report)
        self.assertIn('tests="1"', report)
        self.assertIn("Android smoke", report)

    def test_background_execution_uses_durable_queue(self):
        db_path = Path(self.temp_dir.name) / "queued-ci.db"
        catalog = FakeCatalogService(db_path)
        queue = PersistentExecutionQueue(Database.for_sqlite(db_path))
        service = CiPipelineService(
            catalog,
            db_path=db_path,
            poll_interval_seconds=0.001,
            job_queue=queue,
        )

        pipeline = service.create_pipeline(
            CiPipelineCreate(
                external_id="queued-ci-1",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
            ),
            background=True,
        )
        job = queue.get_by_key(f"ci-pipeline:{pipeline['id']}")
        self.assertIsNotNone(job)
        self.assertEqual(job["kind"], "ci_pipeline")
        self.assertEqual(job["target_id"], "coordinator:ci:demo-device-001")
        self.assertEqual(catalog.runs, {})

        worker = ExecutionWorker(queue, worker_id="ci-test-worker")
        worker.register("ci_pipeline", service.execute_pipeline_job)
        self.assertTrue(worker.run_once())
        self.assertEqual(service.get_pipeline(pipeline["id"])["status"], "passed")
        self.assertEqual(queue.get(job["id"])["status"], "passed")

    def test_queued_ci_cancel_updates_pipeline_and_execution_job(self):
        db_path = Path(self.temp_dir.name) / "cancel-ci.db"
        catalog = FakeCatalogService(db_path)
        queue = PersistentExecutionQueue(Database.for_sqlite(db_path))
        service = CiPipelineService(catalog, db_path=db_path, job_queue=queue)
        pipeline = service.create_pipeline(
            CiPipelineCreate(
                external_id="queued-ci-cancel",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
            ),
            background=True,
        )

        canceled = service.request_cancel(pipeline["id"])
        job = queue.get_by_key(f"ci-pipeline:{pipeline['id']}")
        self.assertEqual(canceled["status"], "canceled")
        self.assertEqual(job["status"], "canceled")

    def test_running_ci_cancel_propagates_to_active_case_job(self):
        db_path = Path(self.temp_dir.name) / "cancel-active-ci.db"
        catalog = FakeCatalogService(db_path)
        queue = PersistentExecutionQueue(Database.for_sqlite(db_path))
        service = CiPipelineService(catalog, db_path=db_path, job_queue=queue)
        pipeline = service.create_pipeline(
            CiPipelineCreate(
                external_id="active-ci-cancel",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
            ),
            background=True,
        )
        catalog.runs["run-active"] = {
            "id": "run-active",
            "case_id": "smoke",
            "case_name": "Android smoke",
            "device_id": "demo-device-001",
            "target_platform": "android",
            "status": "running",
            "result_summary": "running",
            "log_excerpt": "",
            "performance_summary": {},
        }
        case_job = queue.enqueue(
            "test_case_run",
            {"run_id": "run-active"},
            job_key="test-case-run:run-active",
            target_platform="android",
            target_id="demo-device-001",
        )
        service._update_pipeline(pipeline["id"], status="running", run_ids=["run-active"])

        canceled = service.request_cancel(pipeline["id"])

        self.assertTrue(canceled["cancel_requested"])
        self.assertEqual(queue.get(case_job["id"])["status"], "canceled")
        self.assertEqual(catalog.get_run("run-active")["status"], "canceled")

    def test_unknown_case_is_rejected_before_pipeline_is_created(self):
        with self.assertRaisesRegex(ValueError, "Unknown test case"):
            self.service.create_pipeline(
                CiPipelineCreate(external_id="bad-case", case_ids=["missing"]),
                background=False,
            )

        self.assertEqual(self.service.list_pipelines()["total"], 0)

    def test_artifact_checksum_is_verified(self):
        artifact_path = Path(self.temp_dir.name) / "Lyra.apk"
        artifact_path.write_bytes(b"fake apk")
        digest = hashlib.sha256(b"fake apk").hexdigest()

        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="artifact-1",
                artifact=CiArtifact(path=str(artifact_path), sha256=digest),
            ),
            background=False,
        )

        self.assertEqual(pipeline["artifact"]["sha256"], digest)

    def test_explicit_android_deployment_installs_ci_apk_before_tests(self):
        artifact_path = Path(self.temp_dir.name) / "Lyra.apk"
        artifact_path.write_bytes(b"fake apk")

        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="deploy-1",
                artifact=CiArtifact(path=str(artifact_path)),
                case_ids=["smoke"],
                device_id="android-001",
                install_policy="replace",
                deploy_artifact=True,
                execute=True,
                performance_tool="none",
            ),
            background=False,
        )

        self.assertEqual(pipeline["status"], "passed")
        self.assertEqual(pipeline["deployment_status"], "passed")
        self.assertTrue(pipeline["deploy_requested"])
        self.assertEqual(len(self.catalog.adb_service.install_calls), 1)
        self.assertEqual(
            self.catalog.adb_service.install_calls[0]["apk_path"],
            artifact_path.resolve(),
        )

    def test_deployment_failure_stops_pipeline_before_tests(self):
        artifact_path = Path(self.temp_dir.name) / "Lyra.apk"
        artifact_path.write_bytes(b"fake apk")
        self.catalog.adb_service.install_error = RuntimeError("USB install denied")

        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="deploy-failed",
                artifact=CiArtifact(path=str(artifact_path)),
                case_ids=["smoke"],
                device_id="android-001",
                install_policy="replace",
                deploy_artifact=True,
                execute=True,
            ),
            background=False,
        )

        self.assertEqual(pipeline["status"], "failed")
        self.assertEqual(pipeline["deployment_status"], "failed")
        self.assertIn("USB install denied", pipeline["deployment_summary"])
        self.assertEqual(self.catalog.runs, {})

    def test_deployment_requires_apk_and_explicit_install_policy(self):
        with self.assertRaisesRegex(ValueError, "artifact.path is required"):
            self.service.create_pipeline(
                CiPipelineCreate(
                    external_id="missing-apk",
                    deploy_artifact=True,
                    install_policy="replace",
                ),
                background=False,
            )

    def test_pipeline_exposes_ordered_stage_timeline(self):
        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="stages-1",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
            ),
            background=False,
        )

        self.assertEqual(
            [stage["name"] for stage in pipeline["stages"]],
            ["validate", "acquire_device", "deploy", "test", "quality_gate", "publish"],
        )
        self.assertTrue(all(stage["status"] in {"passed", "skipped"} for stage in pipeline["stages"]))
        self.assertEqual(self.service.list_device_leases(), [])

    def test_test_plan_resolves_cases_and_quality_gate(self):
        plan = self.service.upsert_test_plan(
            CiTestPlanUpsert(
                id="android-smoke",
                name="Android 冒烟",
                case_ids=["smoke"],
                quality_gate=CiQualityGate(require_tests=True, minimum_pass_rate=95),
            )
        )
        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="plan-1",
                test_plan="android-smoke",
            ),
            background=False,
        )

        self.assertEqual(plan["case_ids"], ["smoke"])
        self.assertEqual(pipeline["case_ids"], ["smoke"])
        self.assertTrue(pipeline["quality_gate"]["require_tests"])

    def test_quality_gate_failure_is_persisted(self):
        self.catalog.run_status = "failed"
        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="gate-failed",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
                quality_gate=CiQualityGate(max_failed_cases=0),
            ),
            background=False,
        )

        self.assertEqual(pipeline["status"], "failed")
        self.assertFalse(pipeline["gate_result"]["passed"])
        self.assertEqual(pipeline["gate_result"]["failed_cases"], 1)
        junit = self.service.junit_report(pipeline["id"])
        self.assertIn('classname="ci.quality_gate"', junit)
        self.assertIn('tests="2"', junit)
        self.assertIn('failures="2"', junit)

    def test_queued_pipeline_can_be_canceled_before_device_use(self):
        execution_lock = self.service._device_execution_lock("demo-device-001")
        execution_lock.acquire()
        try:
            pipeline = self.service.create_pipeline(
                CiPipelineCreate(
                    external_id="cancel-queued",
                    case_ids=["smoke"],
                    execute=True,
                    performance_tool="none",
                ),
                background=True,
            )
            canceled = self.service.request_cancel(pipeline["id"])
        finally:
            execution_lock.release()
        time.sleep(0.02)

        self.assertEqual(canceled["status"], "canceled")
        self.assertEqual(self.catalog.runs, {})

    def test_webhook_signature_uses_configured_hmac_secret(self):
        body = b'{"external_id":"signed-1"}'
        digest = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
        with patch.dict("os.environ", {"CI_WEBHOOK_SECRET": "secret"}):
            self.assertTrue(
                self.service.verify_webhook_signature(body, f"sha256={digest}")
            )
            self.assertFalse(
                self.service.verify_webhook_signature(body, "sha256=wrong")
            )

    def test_webhook_signature_rejects_missing_or_blank_secret(self):
        body = b"{}"
        digest = hmac.new(b"12345678", body, hashlib.sha256).hexdigest()
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(
                self.service.verify_webhook_signature(body, f"sha256={digest}")
            )
        with patch.dict("os.environ", {"CI_WEBHOOK_SECRET": "  "}):
            self.assertFalse(self.service.verify_webhook_signature(body, f"sha256={digest}"))

    def test_performance_quality_gate_detects_fps_regression(self):
        self.catalog.performance_summary = {
            "avg_fps": 47.5,
            "p95_frame_time_ms": 28.0,
            "avg_memory_mb": 2100,
        }
        pipeline = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="performance-gate",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
                quality_gate=CiQualityGate(minimum_average_fps=55),
            ),
            background=False,
        )

        self.assertEqual(pipeline["status"], "failed")
        self.assertIn("Minimum average FPS", pipeline["gate_result"]["reasons"][0])

    def test_terminal_pipeline_can_be_retried_with_new_external_id(self):
        original = self.service.create_pipeline(
            CiPipelineCreate(
                external_id="retry-source",
                case_ids=["smoke"],
                execute=True,
                performance_tool="none",
            ),
            background=False,
        )
        retried = self.service.retry_pipeline(original["id"], background=False)

        self.assertIsNotNone(retried)
        self.assertEqual(retried["status"], "passed")
        self.assertTrue(retried["external_id"].startswith("retry-source-retry-"))
        self.assertNotEqual(retried["id"], original["id"])


if __name__ == "__main__":
    unittest.main()
