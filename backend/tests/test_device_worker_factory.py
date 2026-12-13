from dataclasses import asdict
import builtins
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.config import get_unreal_project_config
from app.database import Database
from app.device_worker import create_device_execution_worker
from app.services.automation import AutomationRun, AutomationService, BuildGraphRun
from app.services.execution_queue import PersistentExecutionQueue
from app.services.runtime_store import RuntimeStore


class DeviceWorkerFactoryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = Database.for_sqlite(self.root / "worker.db")
        self.queue = PersistentExecutionQueue(self.database, enqueue_mode="scheduler")

    def tearDown(self):
        self.database.engine.dispose()
        self.folder.cleanup()

    def create_worker(self, kind, *, expects_runtime_store=True):
        job = self.queue.enqueue(kind, {}, job_key=kind, target_platform="android", target_id="demo-unit")
        original_import = builtins.__import__
        def reject_application(name, *args, **kwargs):
            if name == "app.main":
                raise AssertionError("worker loaded full API application")
            return original_import(name, *args, **kwargs)
        with patch.dict(os.environ, dict(DATABASE_URL=self.database.engine.url.render_as_string(hide_password=False),
                LYRA_NODE_ID="unit-node", LYRA_BOUND_ANDROID="demo-unit", LYRA_ARTIFACT_ROOT=str(self.root / "artifacts"))), \
             patch("builtins.__import__", side_effect=reject_application), \
             patch("app.services.adb.AdbService", return_value=SimpleNamespace(adb_path=None)), \
             patch.object(RuntimeStore, "load", side_effect=AssertionError("worker restored global run history")), \
             patch("app.database.apply_schema_migrations", side_effect=AssertionError("worker ran DDL")):
            worker, gateway = create_device_execution_worker(dict(job_id=job["id"]))
        self.assertEqual(set(worker._handlers), {kind})
        self.assertEqual(gateway.node_id, "unit-node")
        if expects_runtime_store:
            self.assertIsNotNone(worker._handlers[kind].__self__.store.terminal_result_sink)
        return worker

    def test_every_other_job_kind_avoids_api_history_seeding_and_recovery(self):
        from app.services.agent.task_store import AgentTaskStore
        from app.services.catalog import TestCatalogService
        from app.services.ci import CiPipelineService
        from app.services.worker_services import WorkerServices
        kinds = set(WorkerServices.HANDLERS) - {"basic_run", "automation_run", "buildgraph_run"}
        with patch.object(AgentTaskStore, "load_all", side_effect=AssertionError("restored agent history")), \
             patch.object(AgentTaskStore, "_migrate_legacy_sqlite_tasks", side_effect=AssertionError("legacy migration")), \
             patch.object(TestCatalogService, "_seed_categories", side_effect=AssertionError("catalog seed")), \
             patch.object(CiPipelineService, "_seed_default_test_plans", side_effect=AssertionError("CI seed")), \
             patch.object(PersistentExecutionQueue, "recover_expired", side_effect=AssertionError("child recovered other jobs")):
            for kind in sorted(kinds):
                with self.subTest(kind=kind):
                    worker = self.create_worker(kind, expects_runtime_store=False)
                    try:
                        service = worker._handlers[kind].__self__
                        # All services share this one job-scoped queue/database;
                        # no fallback API singleton may leak into the child.
                        self.assertIsNotNone(service)
                        if kind in {"agent_execution", "agent_generation"}:
                            self.assertEqual(service.agent._records, {})
                    finally:
                        worker.queue.database.engine.dispose()

    def test_unknown_kind_fails_without_importing_application(self):
        with self.assertRaisesRegex(ValueError, "Unsupported execution kind"):
            self.create_worker("unsupported-kind", expects_runtime_store=False)

    def test_lazy_services_do_not_construct_unrelated_dependencies(self):
        from app.services.worker_services import WorkerServices
        services = WorkerServices(self.database, self.queue, SimpleNamespace(adb_path=None))
        handler = services.handler("basic_run")
        self.assertEqual(handler.__name__, "execute_job")
        self.assertNotIn("catalog", services.__dict__)
        self.assertNotIn("config", services.__dict__)
        self.assertNotIn("bridge", services.__dict__)
        self.assertIs(services.runner, handler.__self__)

    def test_basic_worker_still_avoids_application_and_history_loading(self):
        worker = self.create_worker("basic_run")
        try:
            self.assertEqual(worker._handlers["basic_run"].__self__.runs, {})
        finally:
            worker.queue.database.engine.dispose()

    def test_automation_worker_loads_only_automation_service_and_current_payload(self):
        worker = self.create_worker("automation_run")
        try:
            service = worker._handlers["automation_run"].__self__
            self.assertEqual(service.runs, {})
            self.assertEqual(service.buildgraph_runs, {})
            # Windows TEMP can contain an 8.3 alias for the same user directory.
            self.assertEqual(
                service.report_root.resolve(),
                (self.root / "artifacts" / "automation_reports").resolve(),
            )
            run = AutomationRun(id="payload-run", suite_id="unit", suite_name="Unit", kind="gauntlet",
                target_id="android_device", target_name="Android", device_id="demo-unit", report_path="",
                command="", status="queued", created_at="2026-11-08T00:00:00+00:00")
            def finish(current, _context):
                current.status = "passed"
                current.exit_code = 0
            with patch.object(service, "_execute", side_effect=finish), \
                 patch.object(RuntimeStore, "load", side_effect=AssertionError("read unrelated history")):
                result = worker._handlers["automation_run"](dict(run=asdict(run)), Mock())
            self.assertEqual(result["run_id"], "payload-run")
            self.assertEqual(result["status"], "passed")
        finally:
            worker.queue.database.engine.dispose()

    def test_buildgraph_worker_avoids_full_application(self):
        worker = self.create_worker("buildgraph_run")
        try:
            service = worker._handlers["buildgraph_run"].__self__
            self.assertEqual(service.buildgraph_runs, {})
            self.assertEqual(service.runs, {})
            run = BuildGraphRun(id="payload-build", target_id="android_device", target_name="Android",
                device_id="demo-unit", script_path="", command="", status="queued",
                created_at="2026-11-08T00:00:00+00:00")
            def finish(current, _context):
                current.status = "passed"
                current.exit_code = 0
            with patch.object(service, "_execute_buildgraph", side_effect=finish), \
                 patch.object(RuntimeStore, "load", side_effect=AssertionError("read unrelated history")):
                result = worker._handlers["buildgraph_run"](dict(run=asdict(run)), Mock())
            self.assertEqual(result["run_id"], "payload-build")
            self.assertEqual(result["status"], "passed")
        finally:
            worker.queue.database.engine.dispose()

    def test_normal_automation_service_still_restores_persisted_history(self):
        run = AutomationRun(id="historical", suite_id="unit", suite_name="Unit", kind="gauntlet",
            target_id="android_device", target_name="Android", device_id="demo-unit", report_path="",
            command="", status="passed", created_at="2026-11-08T00:00:00+00:00")
        RuntimeStore(self.database).save("automation_run", run.id, asdict(run))
        config = get_unreal_project_config()
        restored = AutomationService(config, database=self.database, job_queue=self.queue)
        self.assertIn("historical", restored.runs)
        isolated = AutomationService(config, database=self.database, job_queue=self.queue, restore_runs=False)
        self.assertEqual(isolated.runs, {})


if __name__ == "__main__":
    unittest.main()
