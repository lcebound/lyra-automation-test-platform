import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from app.database import Database
from app.services.adb import AdbService, AndroidDevice
from app.services.central_scheduler import CentralScheduler, SchedulerService
from app.services.execution_broker import ExecutionPublisher
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import PersistentExecutionQueue
from app.services.node_runtime import NodeRuntime
from app.services.runner import RunCreate, TestRunner as BasicRunner
from app.storage.schema import metadata
from sqlalchemy.engine import make_url


@unittest.skipUnless(os.getenv("CENTRAL_TEST_AMQP_URL"), "CENTRAL_TEST_AMQP_URL is not configured")
class CentralEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        mysql_url = os.getenv("CENTRAL_TEST_DATABASE_URL")
        if mysql_url:
            if not (make_url(mysql_url).database or "").endswith("_central_test"):
                raise RuntimeError("CENTRAL_TEST_DATABASE_URL must use a dedicated _central_test database")
            self.db = Database(self.root / "central.db", mysql_url)
            metadata.drop_all(self.db.engine)
        else:
            self.db = Database.for_sqlite(self.root / "central.db")
        self.queue = PersistentExecutionQueue(self.db, lease_seconds=15)
        self.registry = ExecutionNodeRegistry(self.db)
        self.url = os.environ["CENTRAL_TEST_AMQP_URL"]
        self.env = patch.dict(os.environ, {"DATABASE_URL": self.db.engine.url.render_as_string(hide_password=False), "LYRA_MODE": "demo",
            "LYRA_EXECUTION_DISPATCH": "central", "LYRA_WORKER_MODE": "external",
            "LYRA_EXECUTION_BROKER_URL": self.url, "CENTRAL_TEST_DB_PATH": str(self.root / "central.db"),
            "LYRA_PERFORMANCE_SPOOL_ROOT": str(self.root / "spool"),
            "LYRA_ARTIFACT_ROOT": str(self.root / "artifacts"), "LYRA_ALLOW_UNSAFE_LLM_URLS": "false"})
        self.env.start()
        self.serial = "demo-central-device"
        self.devices_a = [AndroidDevice(self.serial, "Synthetic", "14", "device", "adb")]
        self.devices_b = []
        self.nodes = []
        self.service = SchedulerService(CentralScheduler(self.queue), ExecutionPublisher(self.url))

    def tearDown(self):
        self.service.stop()
        for node in reversed(self.nodes):
            node.stop()
        self.env.stop()
        self.db.engine.dispose()
        self.folder.cleanup()

    def wait(self, predicate, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            for log in (self.root / "artifacts" / "workers").glob("**/*.log"):
                content = log.read_text(encoding="utf-8", errors="replace")
                if "Traceback (most recent call last)" in content:
                    self.fail("Worker process failed:\n" + content[-5000:])
            time.sleep(0.05)
        self.fail("Central execution condition timed out")

    def node(self, node_id="central-node-a", *, fixture=True):
        devices = self.devices_a if node_id.endswith("a") else self.devices_b
        class Adb:
            adb_path = None
            def list_devices(_self):
                return list(devices)
        runtime = NodeRuntime(self.queue, self.registry, Adb(), node_id=node_id, broker_url=self.url,
            artifact_root=self.root / "artifacts", worker_count=2, execution_kinds=["probe" if fixture else "basic_run"], coordinator_kinds=[])
        if fixture:
            runtime.worker_command = lambda: [sys.executable, str(Path(__file__).parent / "helpers" / "central_worker.py")]
        runtime.start()
        self.nodes.append(runtime)
        return runtime

    def create(self, key="first", seconds=0.2, attempts=1):
        return self.queue.enqueue("probe", {"seconds": seconds}, job_key=key, target_platform="android",
                                  target_id=self.serial, max_attempts=attempts)

    def terminal(self, job_id):
        job = self.queue.get(job_id)
        return job if job["status"] in {"passed", "failed", "canceled"} else None

    def test_real_node_ingress_uses_actual_application_worker_factory(self):
        self.node(fixture=False)
        self.service.start()
        case = self.root / "case.yaml"
        case.write_text("steps:\n  - action: launch\n  - action: collect_logcat\n", encoding="utf-8")
        runner = BasicRunner(AdbService(allow_demo=True), database=self.db, job_queue=self.queue)
        run = runner.create_run(RunCreate(name="central e2e", device_id=self.serial, package_name="example.game", case_file=str(case)), background=True)
        job = self.queue.get_by_key(f"basic-run:{run['id']}")
        result = self.wait(lambda: self.terminal(job["id"]), timeout=90)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["attempt"], 1)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM execution_resource_claims").fetchone()["n"], 0)

    def test_worker_process_crash_is_replaced_without_overlapping_device_owners(self):
        node = self.node()
        self.service.start()
        job = self.create(seconds=2, attempts=2)
        self.wait(lambda: self.queue.get(job["id"])["status"] == "running")
        actor = node.actors[self.serial]
        first_pid = actor.process.pid
        actor.process.kill()
        actor.process.wait(timeout=5)
        result = self.wait(lambda: self.terminal(job["id"]), timeout=60)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["attempt"], 2)
        self.assertNotEqual(result["result"]["worker_pid"], first_pid)
        self.assertGreater(result["fencing_token"], 1)

    def test_real_worker_persists_performance_after_task_exit_through_mq(self):
        from app.services.performance_ingest import PerformanceIngestStore
        from app.services.performance_mq import PerformanceConsumer
        store = PerformanceIngestStore(self.db)
        node = self.node(fixture=False)
        self.service.start()
        case = self.root / "performance.yaml"
        case.write_text("steps:\n  - action: capture_performance\n    duration_seconds: 3\n", encoding="utf-8")
        runner = BasicRunner(AdbService(allow_demo=True), database=self.db, job_queue=self.queue)
        run = runner.create_run(RunCreate(name="worker telemetry e2e", device_id=self.serial,
            package_name="example.game", case_file=str(case)), background=True)
        job = self.queue.get_by_key(f"basic-run:{run['id']}")
        result = self.wait(lambda: self.terminal(job["id"]), timeout=90)
        self.assertEqual(result["status"], "passed", result)
        self.assertFalse(store.worker_delivery_status(run["id"])["complete"])
        # Start the platform consumer only AFTER the short-lived worker exits.
        consumer = PerformanceConsumer(store, self.url)
        consumer.start()
        try:
            status = self.wait(lambda: (value if (value := store.worker_delivery_status(run["id"]))["complete"] else None))
            self.assertEqual(status["streams"][0]["persisted_samples"], 3)
            self.assertEqual(len(store.samples_for_session(run["id"])), 3)
            self.wait(lambda: node.performance_spool.status()["pending"] == 0)
        finally:
            consumer.stop()

    def test_device_transfer_allows_new_windows_worker_after_old_owner_releases(self):
        old = self.node()
        new = self.node("central-node-b")
        self.service.start()
        first = self.create()
        self.assertEqual(self.wait(lambda: self.terminal(first["id"]))["status"], "passed")
        self.registry.request_device_transfer(self.serial, new.node_id)
        old.process_transfers()
        self.devices_b[:] = self.devices_a
        new.monitor.refresh()
        old.monitor.refresh()
        second = self.create("second")
        result = self.wait(lambda: self.terminal(second["id"]))
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["assigned_node_id"], new.node_id)
        with self.db.connect() as conn:
            owner = conn.execute("SELECT owner_node_id FROM devices WHERE id = ?", (self.serial,)).fetchone()
            transfer = conn.execute("SELECT status FROM device_ownership_transfers WHERE device_id = ?", (self.serial,)).fetchone()
        self.assertEqual(owner["owner_node_id"], new.node_id)
        self.assertEqual(transfer["status"], "completed")

    def test_hot_added_android_gets_a_separate_bound_worker(self):
        node = self.node()
        self.service.start()
        self.devices_a.append(AndroidDevice("demo-hot-added", "Synthetic", "14", "device", "adb"))
        node.monitor.refresh()
        first = self.create(seconds=0.5)
        second = self.queue.enqueue("probe", {"seconds": 0.5}, job_key="hot-added",
                                    target_platform="android", target_id="demo-hot-added")
        results = [self.wait(lambda: self.terminal(first["id"])), self.wait(lambda: self.terminal(second["id"]))]
        self.assertTrue(all(result["status"] == "passed" for result in results), results)
        self.assertNotEqual(results[0]["result"]["worker_pid"], results[1]["result"]["worker_pid"])

    def test_same_windows_node_cannot_start_two_supervisors(self):
        first = self.node()
        with self.assertRaisesRegex(RuntimeError, "active supervisor"):
            self.node()
        self.assertEqual(self.registry.get(first.node_id)["status"], "ready")


if __name__ == "__main__":
    unittest.main()
