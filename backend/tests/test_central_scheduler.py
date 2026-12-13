from concurrent.futures import ThreadPoolExecutor
import json
import os
import ctypes
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

from app.database import Database
from app.services.adb import AndroidDevice
from app.services.central_scheduler import CentralScheduler, DispatchOutbox
from app.services.device_access import DeviceAccessDenied, DeviceGateway, WindowsProcessGroup, device_scope
from app.services.device_access import subprocess as guarded_subprocess
from unittest.mock import patch
from unittest.mock import Mock
from types import SimpleNamespace
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import PersistentExecutionQueue
from app.services.runtime_store import RuntimeStore


class CentralSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = Database.for_sqlite(Path(self.folder.name) / "central.db")
        self.queue = PersistentExecutionQueue(self.db, lease_seconds=15)
        self.registry = ExecutionNodeRegistry(self.db)
        self.registry.register("windows-a", max_concurrency=1, capabilities={"execution_kinds": ["test"]})
        self.device = AndroidDevice("demo-d1", "Synthetic", "14", "device", "adb")
        self.registry.sync_android_devices("windows-a", [self.device])
        self.scheduler = CentralScheduler(self.queue)
        self.gateway = DeviceGateway(self.queue, "windows-a", None)

    def tearDown(self):
        self.db.engine.dispose()
        self.folder.cleanup()

    def enqueue(self, key="one", device="demo-d1", max_attempts=1):
        return self.queue.enqueue("test", {"package_name": "example.game"}, job_key=key,
                                  target_platform="android", target_id=device, max_attempts=max_attempts)

    def test_child_receipt_committed_after_poll_snapshot_is_not_treated_as_worker_loss(self):
        from app.services.node_runtime import NodeRuntime
        job = self.enqueue()
        self.scheduler.assign_once()
        accepted = self.accept(job["id"])
        stale = self.queue.get(job["id"])
        self.assertEqual(json.loads(stale["execution_receipt"]), {})
        with self.db.connect() as conn:
            conn.execute("UPDATE execution_jobs SET execution_receipt = ? WHERE id = ?",
                (json.dumps({"result": {"finished": True}, "error": "", "retryable": False}), job["id"]))
        adb = SimpleNamespace(adb_path=None)
        runtime = NodeRuntime(self.queue, self.registry, adb, node_id="windows-a",
            broker_url="amqp://guest:guest@127.0.0.1/%2F", artifact_root=Path(self.folder.name),
            worker_count=1, execution_kinds=["test"], coordinator_kinds=[])
        process = Mock()
        process.poll.return_value = 0
        runtime.actors["demo-d1"] = SimpleNamespace(job_id=job["id"], version=accepted["assignment_version"],
            process=process, stop=Mock(), envelopes=[])
        with patch.object(self.queue, "get_many", return_value={job["id"]: stale}), \
             patch.object(runtime.scheduler, "worker_lost", wraps=runtime.scheduler.worker_lost) as lost:
            runtime.poll_workers()
        lost.assert_not_called()
        self.assertEqual(self.queue.get(job["id"])["status"], "passed")
        self.assertEqual(runtime.actors, {})

    def test_ready_nodes_take_turns_instead_of_filling_the_first_node(self):
        self.registry.register("windows-a", max_concurrency=2, capabilities={"execution_kinds": ["test"]})
        self.registry.register("windows-b", max_concurrency=2, capabilities={"execution_kinds": ["test"]})
        self.registry.sync_android_devices("windows-a", [self.device,
            AndroidDevice("demo-a2", "Synthetic", "14", "device", "adb")])
        self.registry.sync_android_devices("windows-b", [
            AndroidDevice(serial, "Synthetic", "14", "device", "adb") for serial in ("demo-b1", "demo-b2")])
        for serial in ("demo-d1", "demo-a2", "demo-b1", "demo-b2"):
            self.enqueue(key=serial, device=serial)
        assigned = [job["assigned_node_id"] for job in self.scheduler.assign_batch(4)]
        self.assertEqual(assigned, ["windows-a", "windows-b", "windows-a", "windows-b"])

    def reserve_many(self, count=3):
        self.registry.register("windows-a", max_concurrency=count, capabilities={"execution_kinds": ["test"]})
        serials = [f"batch-{index}" for index in range(count)]
        self.registry.sync_android_devices("windows-a", [
            AndroidDevice(serial, "Synthetic", "14", "device", "adb") for serial in serials])
        for serial in serials:
            self.enqueue(key=serial, device=serial)
        return self.scheduler.assign_batch(count)

    def test_batch_assignment_reuses_node_list_but_checks_slots_each_time(self):
        from sqlalchemy import event
        reads = []
        def observe(_conn, _cursor, statement, *_args):
            if "SELECT * FROM worker_nodes WHERE status = 'ready'" in statement:
                reads.append(statement)
        event.listen(self.db.engine, "before_cursor_execute", observe)
        try:
            jobs = self.reserve_many()
        finally:
            event.remove(self.db.engine, "before_cursor_execute", observe)
        self.assertEqual(len(jobs), 3)
        self.assertEqual(len(reads), 1)
        self.assertIsNone(self.scheduler.assign_once())

    def test_locked_node_backpressure_overrides_scheduler_candidate_snapshot(self):
        self.enqueue()
        original = self.queue.claim
        def pause_before_claim(*args, **kwargs):
            self.registry.register("windows-a", max_concurrency=1, capabilities={
                "execution_kinds": ["test"], "performance_delivery": {"pause_new_tasks": True}})
            return original(*args, **kwargs)
        with patch.object(self.queue, "claim", side_effect=pause_before_claim):
            self.assertIsNone(self.scheduler.assign_once())
        self.registry.register("windows-a", max_concurrency=1, capabilities={"execution_kinds": ["test"]})
        self.assertIsNotNone(self.scheduler.assign_once())

    def test_partial_outbox_batch_failure_releases_unattempted_suffix(self):
        self.reserve_many()
        publisher = Mock()
        publisher.publish.side_effect = [None, ConnectionError("offline")]
        outbox = DispatchOutbox(self.queue)
        self.assertEqual(outbox.publish_batch(publisher, "publisher"), 1)
        with self.db.connect() as conn:
            rows = conn.execute("SELECT status, lease_owner FROM execution_dispatch_outbox ORDER BY created_at").fetchall()
        self.assertEqual([row["status"] for row in rows], ["published", "retry", "pending"])
        self.assertTrue(all(not row["lease_owner"] for row in rows))

    def test_concurrent_outbox_batches_have_disjoint_claims(self):
        self.reserve_many(6)
        with ThreadPoolExecutor(max_workers=2) as pool:
            batches = list(pool.map(lambda publisher: DispatchOutbox(self.queue).claim_many(publisher, 3),
                                    ["publisher-a", "publisher-b"]))
        identifiers = [item["id"] for items in batches for item in items]
        self.assertEqual(len(identifiers), 6)
        self.assertEqual(len(set(identifiers)), 6)

    def test_expired_publisher_cannot_mark_newer_attempt_as_published(self):
        self.enqueue()
        self.scheduler.assign_once()
        outbox = DispatchOutbox(self.queue)
        old = outbox.claim("publisher")
        with self.db.connect() as conn:
            conn.execute("UPDATE execution_dispatch_outbox SET lease_expires_at = '2000'")
        current = outbox.claim("publisher")
        self.assertGreater(current["attempt"], old["attempt"])
        outbox._publish_item(old, Mock(), "publisher")
        with self.db.connect() as conn:
            row = conn.execute("SELECT status, attempt FROM execution_dispatch_outbox").fetchone()
        self.assertEqual(row["status"], "publishing")
        self.assertEqual(row["attempt"], current["attempt"])

    def node_runtime(self):
        from app.services.node_runtime import NodeRuntime
        return NodeRuntime(self.queue, self.registry, SimpleNamespace(adb_path=None), node_id="windows-a",
            broker_url="amqp://unused", artifact_root=self.folder.name,
            worker_count=1, execution_kinds=["test"], coordinator_kinds=[])

    def test_local_lease_ticket_is_private_bootstrap_and_removed_with_child(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        job = self.queue.get(job["id"])
        with self.db.connect() as conn:
            original = json.loads(conn.execute("SELECT payload FROM execution_dispatch_outbox WHERE job_id=?",
                (job["id"],)).fetchone()["payload"])
        for local_transport in (True, False):
            with self.subTest(local_transport=local_transport):
                runtime = self.node_runtime()
                lease = Mock(address=("127.0.0.1", 12345))
                lease.register.return_value = "a" * 64
                runtime.lease_server = lease if local_transport else None
                # Broker content may never select a local endpoint or ticket.
                envelope = SimpleNamespace(message=dict(original, node_lease_address="malicious:1",
                    node_lease_ticket="invalid"), finish=Mock())
                process = Mock()
                process.poll.return_value = None
                with patch("app.services.node_runtime.subprocess.Popen", return_value=process), \
                     patch("app.services.node_runtime.WindowsProcessGroup"):
                    runtime._spawn(job, envelope)
                actor = runtime.actors["demo-d1"]
                self.assertEqual(envelope.message["node_lease_ticket"], "invalid")
                if local_transport:
                    self.assertEqual(actor.pending_message["node_lease_ticket"], "a" * 64)
                    self.assertEqual(actor.pending_message["node_lease_address"], "127.0.0.1:12345")
                else:
                    self.assertNotIn("node_lease_ticket", actor.pending_message)
                    self.assertNotIn("node_lease_address", actor.pending_message)
                actor.log.close()
                runtime._forget_actor("demo-d1")
                if local_transport:
                    lease.unregister.assert_called_once_with("a" * 64)
        with self.db.connect() as conn:
            stored = json.loads(conn.execute("SELECT payload FROM execution_dispatch_outbox WHERE job_id=?",
                (job["id"],)).fetchone()["payload"])
        self.assertEqual(stored, original)
        self.assertNotIn("node_lease_ticket", stored)

    def test_cached_supervision_still_checks_os_exit_and_rereads_receipt(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        accepted = self.accept(job["id"])
        runtime = self.node_runtime()
        process = Mock()
        process.poll.return_value = None
        actor = SimpleNamespace(job_id=job["id"], version=accepted["assignment_version"],
            process=process, stop=Mock(), envelopes=[])
        runtime.actors["demo-d1"] = actor
        with patch("app.services.node_runtime.time.monotonic", return_value=100), \
             patch.object(self.queue, "get_many", wraps=self.queue.get_many) as snapshots:
            runtime.poll_workers()
            runtime.poll_workers()
            self.assertEqual(snapshots.call_count, 1)
            with self.db.connect() as conn:
                conn.execute("UPDATE execution_jobs SET execution_receipt = ? WHERE id = ?",
                    (json.dumps({"result": {}, "error": "", "retryable": False}), job["id"]))
            process.poll.return_value = 0
            runtime.poll_workers()
            self.assertEqual(snapshots.call_count, 2)
        self.assertEqual(self.queue.get(job["id"])["status"], "passed")

    def test_cancel_is_observed_at_next_status_refresh(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        accepted = self.accept(job["id"])
        runtime = self.node_runtime()
        process = Mock()
        process.poll.return_value = None
        actor = SimpleNamespace(job_id=job["id"], version=accepted["assignment_version"],
            process=process, stop=Mock(), envelopes=[])
        runtime.actors["demo-d1"] = actor
        with patch("app.services.node_runtime.time.monotonic", return_value=100):
            runtime.poll_workers()
        self.queue.request_cancel(job["id"])
        with patch("app.services.node_runtime.time.monotonic", return_value=101):
            runtime.poll_workers()
        actor.stop.assert_called_once()
        self.assertEqual(self.queue.get(job["id"])["status"], "canceled")

    def test_node_spool_pressure_has_hysteresis_and_preserves_running_lease(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        accepted = self.accept(job["id"])
        runtime = self.node_runtime()
        runtime.performance_spool = Mock()
        for ratio, age, paused in [(.8, 0, True), (.6, 0, True), (.5, 10, False),
                                   (.1, 31, True), (.1, 12, True), (.1, 0, False)]:
            runtime.performance_spool.status.return_value = dict(utilization=ratio, oldest_age_seconds=age)
            runtime.refresh_performance_status()
            self.assertEqual(runtime.capabilities["performance_delivery"]["pause_new_tasks"], paused)
        self.assertTrue(self.queue.heartbeat(job["id"], "worker-1", accepted["fencing_token"]))

    def message(self, job_id):
        with self.db.connect() as conn:
            row = conn.execute("SELECT payload FROM execution_dispatch_outbox WHERE job_id = ? ORDER BY assignment_version DESC LIMIT 1", (job_id,)).fetchone()
        return json.loads(row["payload"])

    def accept(self, job_id):
        return self.scheduler.accept(self.message(job_id), node_id="windows-a", worker_id="worker-1", device_id="demo-d1")

    def finish(self, job):
        self.gateway.cleanup(job["id"])
        self.queue.complete(job["id"], job["lease_owner"], fencing_token=job["fencing_token"])

    def test_scheduler_reserves_and_writes_outbox_before_worker_acceptance(self):
        created = self.enqueue()
        assigned = self.scheduler.assign_once()
        self.assertEqual(assigned["id"], created["id"])
        self.assertEqual(assigned["status"], "dispatch_pending")
        self.assertEqual(assigned["attempt"], 0)
        self.assertIsNone(self.queue.claim("legacy-worker", {"test"}, job_id=created["id"]))
        self.assertEqual(self.message(created["id"])["resource_tokens"], {"android:demo-d1": 1})
        self.assertEqual(self.accept(created["id"])["status"], "running")
        self.assertIsNone(self.accept(created["id"]))

    def test_central_submissions_cannot_be_claimed_by_legacy_polling_workers(self):
        central_queue = PersistentExecutionQueue(self.db, enqueue_mode="scheduler")
        job = central_queue.enqueue("test", {}, job_key="central-only", target_platform="android", target_id="demo-d1")
        self.assertIsNone(self.queue.claim("legacy", {"test"}, node_id="windows-a", job_id=job["id"]))
        self.assertEqual(self.scheduler.assign_once()["id"], job["id"])

    def test_wrong_worker_binding_or_assignment_version_cannot_take_over(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        message = self.message(job["id"])
        with self.assertRaises(ValueError):
            self.scheduler.accept(message, node_id="windows-a", worker_id="bad", device_id="another-device")
        self.assertIsNone(self.scheduler.accept({**message, "assignment_version": 999}, node_id="windows-a", worker_id="bad", device_id="demo-d1"))
        self.assertIsNone(self.scheduler.accept(message, node_id="other-windows", worker_id="bad", device_id="demo-d1"))
        self.assertEqual(self.queue.get(job["id"])["status"], "dispatch_pending")

    def test_concurrent_schedulers_do_not_oversubscribe_node_slots(self):
        self.registry.sync_android_devices("windows-a", [self.device, AndroidDevice("demo-d2", "Synthetic", "14", "device", "adb")])
        self.enqueue()
        self.enqueue("two", "demo-d2")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: CentralScheduler(self.queue).assign_once(), range(2)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_terminal_commit_requires_verified_device_cleanup(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        accepted = self.accept(job["id"])
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            self.queue.complete(job["id"], "worker-1", fencing_token=accepted["fencing_token"])
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            self.queue.fail(job["id"], "worker-1", "error", fencing_token=accepted["fencing_token"])
        self.finish(accepted)
        self.assertEqual(self.queue.get(job["id"])["status"], "passed")

    def test_device_token_increases_across_different_tasks(self):
        first = self.enqueue()
        self.scheduler.assign_once()
        first = self.accept(first["id"])
        self.finish(first)
        second = self.enqueue("two")
        self.scheduler.assign_once()
        second = self.accept(second["id"])
        self.assertEqual(first["assignment_version"], second["assignment_version"])
        self.assertGreater(second["resource_tokens"]["android:demo-d1"], first["resource_tokens"]["android:demo-d1"])
        with self.assertRaises(DeviceAccessDenied):
            self.gateway.validate("demo-d1", first)

    def test_unaccepted_assignment_expiry_requeues_without_consuming_execution_attempt(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        old = self.message(job["id"])
        with self.db.connect() as conn:
            conn.execute("UPDATE execution_jobs SET dispatch_deadline = '2000' WHERE id = ?", (job["id"],))
        self.assertEqual(self.scheduler.recover(), 1)
        self.assertEqual(self.queue.get(job["id"])["status"], "queued")
        self.scheduler.assign_once()
        self.assertGreater(self.message(job["id"])["assignment_version"], old["assignment_version"])
        self.assertIsNone(self.scheduler.accept(old, node_id="windows-a", worker_id="old", device_id="demo-d1"))
        self.assertEqual(self.queue.get(job["id"])["attempt"], 0)

    def test_failed_local_lease_service_stops_new_assignment(self):
        job = self.enqueue()
        capabilities = {"execution_kinds": ["test"], "lease_service": {"healthy": False}}
        self.registry.register("windows-a", max_concurrency=1, capabilities=capabilities)
        self.assertIsNone(self.scheduler.assign_once())
        self.assertEqual(self.queue.get(job["id"])["status"], "queued")
        capabilities["lease_service"]["healthy"] = True
        self.registry.register("windows-a", max_concurrency=1, capabilities=capabilities)
        self.assertIsNotNone(self.scheduler.assign_once())

    def test_lost_worker_quarantines_device_until_owner_confirms_cleanup(self):
        job = self.enqueue(max_attempts=2)
        self.scheduler.assign_once()
        old = self.accept(job["id"])
        self.scheduler.worker_lost(job["id"], "windows-a", "worker-1")
        self.assertEqual(self.queue.get(job["id"])["status"], "recovering")
        self.queue.recover_expired()
        self.assertFalse(self.scheduler.cleanup_confirmed(job["id"], "windows-a"))
        self.assertIsNone(self.scheduler.assign_once())
        with self.assertRaises(DeviceAccessDenied):
            self.gateway.validate("demo-d1", old)
        self.gateway.cleanup(job["id"])
        self.assertTrue(self.scheduler.cleanup_confirmed(job["id"], "windows-a"))
        self.assertEqual(self.queue.get(job["id"])["status"], "queued")
        self.scheduler.assign_once()
        self.assertGreater(self.accept(job["id"])["fencing_token"], old["fencing_token"])

    def test_duplicate_discovery_cannot_steal_device_and_transfer_waits_for_cleanup(self):
        self.registry.register("windows-b", capabilities={"execution_kinds": ["test"]})
        self.assertEqual(self.registry.sync_android_devices("windows-b", [self.device]), 0)
        job = self.enqueue()
        self.scheduler.assign_once()
        accepted = self.accept(job["id"])
        self.registry.request_device_transfer("demo-d1", "windows-b")
        self.assertFalse(self.registry.release_transferred_device("demo-d1", "windows-a"))
        self.finish(accepted)
        self.assertTrue(self.registry.release_transferred_device("demo-d1", "windows-a"))
        with self.assertRaises(DeviceAccessDenied):
            self.gateway.validate("demo-d1")
        self.registry.sync_android_devices("windows-b", [self.device])
        self.assertEqual(self.registry.sync_android_devices("windows-a", [self.device]), 0)
        with self.db.connect() as conn:
            device = conn.execute("SELECT * FROM devices WHERE id = 'demo-d1'").fetchone()
            transfer = conn.execute("SELECT status FROM device_ownership_transfers WHERE device_id = 'demo-d1'").fetchone()
        self.assertEqual(device["owner_node_id"], "windows-b")
        self.assertEqual(device["schedulable"], 1)
        self.assertEqual(transfer["status"], "completed")

    def test_retried_task_can_move_to_the_new_device_owner(self):
        self.registry.register("windows-b", max_concurrency=1, capabilities={"execution_kinds": ["test"]})
        job = self.enqueue(max_attempts=2)
        self.scheduler.assign_once()
        self.accept(job["id"])
        self.scheduler.worker_lost(job["id"], "windows-a", "worker-1")
        self.gateway.cleanup(job["id"])
        self.scheduler.cleanup_confirmed(job["id"], "windows-a")
        self.registry.request_device_transfer("demo-d1", "windows-b")
        self.assertTrue(self.registry.release_transferred_device("demo-d1", "windows-a"))
        self.registry.sync_android_devices("windows-b", [self.device])
        self.scheduler.assign_once()
        accepted = self.scheduler.accept(self.message(job["id"]), node_id="windows-b", worker_id="new-worker", device_id="demo-d1")
        DeviceGateway(self.queue, "windows-b", None).cleanup(job["id"])
        self.queue.complete(job["id"], "new-worker", fencing_token=accepted["fencing_token"])
        self.assertEqual(self.queue.get(job["id"])["status"], "passed")

    def test_scheduler_never_reserves_for_a_stale_device_owner(self):
        self.registry.register("windows-b", capabilities={"execution_kinds": ["test"]})
        job = self.enqueue()
        self.registry.request_device_transfer("demo-d1", "windows-b")
        self.registry.release_transferred_device("demo-d1", "windows-a")
        self.registry.sync_android_devices("windows-b", [self.device])
        with self.db.connect() as conn:
            conn.execute("UPDATE execution_jobs SET assigned_node_id = 'windows-a' WHERE id = ?", (job["id"],))
        self.assertIsNone(self.scheduler.assign_once())
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM execution_resource_claims").fetchone()["n"], 0)
        self.queue.reconcile_assignments()
        self.assertEqual(self.scheduler.assign_once()["assigned_node_id"], "windows-b")

    def test_worker_loss_converges_persisted_basic_run_status(self):
        self.registry.register("windows-a", max_concurrency=1, capabilities={"execution_kinds": ["basic_run"]})
        store = RuntimeStore(self.db)
        store.save("basic_run", "run-id", {"id": "run-id", "status": "running", "steps": []})
        job = self.queue.enqueue("basic_run", {"run": {"id": "run-id"}, "package_name": "example.game"},
                                 job_key="basic-recovery", target_platform="android", target_id="demo-d1")
        self.scheduler.assign_once()
        self.accept(job["id"])
        self.scheduler.worker_lost(job["id"], "windows-a", "worker-1")
        self.gateway.cleanup(job["id"])
        self.scheduler.cleanup_confirmed(job["id"], "windows-a")
        persisted = store.load("basic_run")[0]
        self.assertEqual(persisted["status"], "failed")
        self.assertEqual(persisted["steps"][-1]["name"], "execution_recovery")

    def test_outbox_retries_failed_publish_and_fences_duplicate_takeover(self):
        self.enqueue()
        self.scheduler.assign_once()
        outbox = DispatchOutbox(self.queue)
        messages = []

        class Publisher:
            fail = True
            def publish(self, node_id, message, event_id):
                if self.fail:
                    raise ConnectionError("broker unavailable")
                messages.append(message)

        publisher = Publisher()
        self.assertFalse(outbox.publish_once(publisher, "publisher"))
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT status FROM execution_dispatch_outbox").fetchone()["status"], "retry")
            conn.execute("UPDATE execution_dispatch_outbox SET next_attempt_at = '2000'")
        publisher.fail = False
        self.assertTrue(outbox.publish_once(publisher, "publisher"))
        first = self.scheduler.accept(messages[0], node_id="windows-a", worker_id="worker-1", device_id="demo-d1")
        self.assertIsNotNone(first)
        self.assertIsNone(self.scheduler.accept(messages[0], node_id="windows-a", worker_id="worker-2", device_id="demo-d1"))

    def test_pending_cancel_invalidates_outbox_and_releases_reserved_slot(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        self.queue.request_cancel(job["id"])
        self.scheduler.recover()
        self.assertEqual(self.queue.get(job["id"])["status"], "canceled")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM execution_resource_claims").fetchone()["n"], 0)
            self.assertEqual(conn.execute("SELECT status FROM execution_dispatch_outbox").fetchone()["status"], "obsolete")

    def test_stale_token_prevents_adb_from_reaching_the_operating_system(self):
        job = self.enqueue()
        self.scheduler.assign_once()
        accepted = self.accept(job["id"])
        self.scheduler.worker_lost(job["id"], "windows-a", "worker-1")
        with device_scope(self.gateway, accepted), patch("app.services.device_access.native_subprocess.run") as run:
            with self.assertRaises(DeviceAccessDenied):
                guarded_subprocess.run(["adb.exe", "-s", "demo-d1", "shell", "input", "tap", "1", "1"])
            run.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows process isolation test")
    def test_windows_batch_resume_contains_each_venv_interpreter(self):
        from ctypes import wintypes
        groups, processes = [], []
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        try:
            for _ in range(2):
                process = subprocess.Popen([sys.executable, "-c", "import os,time; print(os.getpid(),flush=True); time.sleep(60)"],
                    stdout=subprocess.PIPE, text=True, creationflags=WindowsProcessGroup.startup_flags())
                processes.append(process)
                groups.append(WindowsProcessGroup(process))
            WindowsProcessGroup.resume_many(groups)
            for process, group in zip(processes, groups):
                interpreter_pid = int(process.stdout.readline())
                handle = kernel.OpenProcess(0x400, False, interpreter_pid)
                self.assertTrue(handle)
                try:
                    contained = wintypes.BOOL()
                    self.assertTrue(kernel.IsProcessInJob(handle, group.handle, ctypes.byref(contained)))
                    self.assertTrue(contained.value)
                finally:
                    kernel.CloseHandle(handle)
        finally:
            for group in groups:
                group.close()
            for process in processes:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                process.stdout.close()

    @unittest.skipUnless(os.name == "nt", "Windows process isolation test")
    def test_windows_worker_group_terminates_its_child_processes(self):
        from ctypes import wintypes
        script = "import subprocess,sys,time;sys.stdin.readline();p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']);print(p.pid,flush=True);time.sleep(60)"
        process = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   text=True, creationflags=WindowsProcessGroup.startup_flags())
        # Deliberately delay Job Object assignment: the venv launcher must not
        # start an uncontained interpreter during this interval.
        import time
        time.sleep(.1)
        group = WindowsProcessGroup(process)
        child_handle = None
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        try:
            group.resume_suspended()
            process.stdin.write("start\n")
            process.stdin.flush()
            child_pid = int(process.stdout.readline())
            child_handle = kernel.OpenProcess(0x100400, False, child_pid)
            self.assertTrue(child_handle)
            contained = wintypes.BOOL()
            self.assertTrue(kernel.IsProcessInJob(child_handle, group.handle, ctypes.byref(contained)))
            self.assertTrue(contained.value)
            group.close()
            process.wait(timeout=5)
            self.assertEqual(kernel.WaitForSingleObject(child_handle, 5000), 0)
        finally:
            group.close()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdin.close()
            process.stdout.close()
            if child_handle:
                kernel.CloseHandle(child_handle)


if __name__ == "__main__":
    unittest.main()
