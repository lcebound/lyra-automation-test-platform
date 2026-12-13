from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pymysql.err import OperationalError as MysqlOperationalError
from sqlalchemy.exc import OperationalError

from app.database import Database, DatabaseConnection
from app.services.adb import AdbService
from app.services.adb import AndroidDevice
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import (
    ExecutionCancelled,
    ExecutionContext,
    ExecutionWorker,
    PersistentExecutionQueue,
    target_resource_id,
)
from app.services.runner import RunCreate, TestRunner as BasicTestRunner
from app.services.telemetry import job_id_var, request_id_var, trace_id_var


class PersistentExecutionQueueTests(unittest.TestCase):
    def test_supervisor_snapshot_skips_payload_parsing(self):
        job = self.enqueue("supervisor-lightweight")
        with patch.object(self.queue, "_job_from_row", side_effect=AssertionError("parsed full job")):
            result = self.queue.get_many([job["id"]], supervisor_only=True)[job["id"]]
        self.assertEqual(result["status"], "queued")
        self.assertNotIn("payload", result)
        self.assertNotIn("execution_receipt", result)
        self.assertFalse(result["cancel_requested"])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database.for_sqlite(Path(self.temp_dir.name) / "queue.db")
        self.queue = PersistentExecutionQueue(self.database, lease_seconds=15)

    def tearDown(self) -> None:
        self.database.engine.dispose()
        self.temp_dir.cleanup()

    def enqueue(self, key: str, platform: str = "android", target: str = "device-a") -> dict:
        return self.queue.enqueue(
            "test",
            {"key": key},
            job_key=key,
            target_platform=platform,
            target_id=target,
        )

    def test_enqueue_is_idempotent_by_job_key(self) -> None:
        first = self.enqueue("same-run")
        second = self.enqueue("same-run")

        self.assertEqual(second["id"], first["id"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(self.queue.list()["total"], 1)

    def test_get_many_uses_one_query_and_preserves_decoded_jobs(self) -> None:
        from sqlalchemy import event
        first, second = self.enqueue("batch-a"), self.enqueue("batch-b")
        statements = []
        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        event.listen(self.database.engine, "before_cursor_execute", capture)
        try:
            jobs = self.queue.get_many([first["id"], second["id"], first["id"], "missing"])
            self.assertEqual(self.queue.get_many([]), {})
        finally:
            event.remove(self.database.engine, "before_cursor_execute", capture)
        self.assertEqual(set(jobs), {first["id"], second["id"]})
        self.assertEqual(jobs[first["id"]]["payload"], {"key": "batch-a"})
        self.assertEqual(len(statements), 1)

    def test_request_and_trace_ids_are_persisted_and_restored_for_worker(self) -> None:
        request_token = request_id_var.set("request-123")
        trace_token = trace_id_var.set("a" * 32)
        try:
            job = self.enqueue("correlated")
        finally:
            trace_id_var.reset(trace_token)
            request_id_var.reset(request_token)

        observed = {}
        worker = ExecutionWorker(self.queue, worker_id="correlation-worker")
        worker.register(
            "test",
            lambda _payload, _context: observed.update(
                request_id=request_id_var.get(),
                trace_id=trace_id_var.get(),
                job_id=job_id_var.get(),
            ),
        )

        self.assertTrue(worker.run_once())
        self.assertEqual(observed["request_id"], "request-123")
        self.assertEqual(observed["trace_id"], "a" * 32)
        self.assertEqual(observed["job_id"], job["id"])

    def test_target_resource_ids_cover_android_and_windows_roles(self) -> None:
        self.assertEqual(target_resource_id("android", "serial-1"), "android:serial-1")
        self.assertEqual(target_resource_id("windows_client", "ignored"), "windows:client")
        self.assertEqual(target_resource_id("windows_server", "ignored"), "windows:server")
        self.assertEqual(target_resource_id("windows_editor", "ignored"), "windows:editor")

    def test_claim_serializes_jobs_for_the_same_target(self) -> None:
        first = self.enqueue("first")
        second = self.enqueue("second")

        claimed = self.queue.claim("worker-a", {"test"})
        self.assertEqual(claimed["id"], first["id"])
        self.assertIsNone(self.queue.claim("worker-b", {"test"}))

        self.queue.complete(first["id"], "worker-a", {"ok": True})
        next_job = self.queue.claim("worker-b", {"test"})
        self.assertEqual(next_job["id"], second["id"])

    def test_losing_claim_race_does_not_delete_winning_workers_device_lock(self) -> None:
        first = self.enqueue("race-winner")
        second = self.enqueue("race-waiter")
        with self.database.connect() as conn:
            stale_candidate = conn.execute("SELECT * FROM execution_jobs WHERE id = ?", (first["id"],)).fetchone()
        winner = self.queue.claim("winning-worker", {"test"})
        original_execute = DatabaseConnection.execute

        def stale_reads(connection, sql, parameters=None):
            # Both losing SELECTs happened before the winner committed. The INSERT
            # sees its unique resource claim and must preserve that worker's lock.
            if "SELECT j.* FROM execution_jobs AS j" in sql:
                return SimpleNamespace(fetchall=lambda: [stale_candidate])
            if "SELECT target_id FROM execution_resource_claims" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            return original_execute(connection, sql, parameters)

        with patch.object(DatabaseConnection, "execute", new=stale_reads):
            self.assertIsNone(self.queue.claim("losing-worker", {"test"}))
        with self.database.connect() as conn:
            claims = conn.execute("SELECT * FROM execution_resource_claims WHERE job_id = ?", (first["id"],)).fetchall()
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["worker_id"], "winning-worker")
        self.assertIsNone(self.queue.claim("third-worker", {"test"}))
        self.queue.complete(first["id"], "winning-worker", fencing_token=winner["fencing_token"])
        self.assertEqual(self.queue.claim("third-worker", {"test"})["id"], second["id"])

    def test_deadlock_retries_whole_claim_and_completion_transactions(self) -> None:
        job = self.enqueue("transaction-retry")
        original_execute = DatabaseConnection.execute
        remaining = {"claim": 1, "complete": 1}

        def inject_after_write(connection, sql, parameters=None):
            result = original_execute(connection, sql, parameters)
            operation = ("claim" if "SET status = 'running'" in sql else
                         "complete" if "SET status = ?, result = ?" in sql else "")
            if remaining.get(operation, 0):
                remaining[operation] -= 1
                raise OperationalError(sql, parameters, MysqlOperationalError(1213, "injected deadlock"))
            return result

        # Keep real SQLite transactions for checking rollback and persisted state;
        # only the retry policy sees MySQL, while connections keep SQLite SQL.
        proxy = SimpleNamespace(dialect="mysql", connect=self.database.connect)
        with patch.object(self.queue, "database", proxy), patch.object(DatabaseConnection, "execute", new=inject_after_write), patch("app.storage.transaction_retry.time.sleep"):
            claimed = self.queue.claim("retry-worker", {"test"})
            self.queue.complete(job["id"], "retry-worker", {"ok": True}, fencing_token=claimed["fencing_token"])
        self.assertEqual(claimed["attempt"], 1)
        self.assertEqual(self.queue.transaction_retry_counts, {"claim": 1, "complete": 1})
        self.assertEqual(self.queue.get(job["id"])["status"], "passed")
        with self.database.connect() as conn:
            self.assertEqual(conn.execute("SELECT * FROM execution_resource_claims").fetchall(), [])

    def test_deadlock_retry_is_bounded_and_other_database_errors_propagate(self) -> None:
        for dialect, code, expected_attempts in (("mysql", 1213, 5), ("mysql", 2013, 1), ("sqlite", 1213, 1)):
            with self.subTest(dialect=dialect, code=code):
                proxy = SimpleNamespace(dialect=dialect, connect=self.database.connect)
                error = OperationalError("SELECT", {}, MysqlOperationalError(code, "injected failure"))
                with patch.object(self.queue, "database", proxy), patch.object(DatabaseConnection, "execute", side_effect=error) as execute, patch("app.storage.transaction_retry.time.sleep"):
                    with self.assertRaises(OperationalError):
                        self.queue.claim("retry-worker", {"test"})
                self.assertEqual(execute.call_count, expected_attempts)

    def test_device_sync_deadlock_rolls_back_and_retries_the_complete_batch(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("sync-node")
        devices = [AndroidDevice(f"sync-device-{i}", "Synthetic", "14", "device", "adb") for i in range(2)]
        original_execute = DatabaseConnection.execute
        injected = False

        def inject_after_insert(connection, sql, parameters=None):
            nonlocal injected
            result = original_execute(connection, sql, parameters)
            if not injected and "INSERT INTO devices" in sql:
                injected = True
                raise OperationalError(sql, parameters, MysqlOperationalError(1213, "injected deadlock"))
            return result

        proxy = SimpleNamespace(dialect="mysql", connect=self.database.connect)
        with patch.object(registry, "database", proxy), patch.object(DatabaseConnection, "execute", new=inject_after_insert), patch("app.storage.transaction_retry.time.sleep"):
            self.assertEqual(registry.sync_android_devices("sync-node", devices), 2)
        self.assertEqual(registry.transaction_retry_counts, {"sync_android_devices": 1})
        self.assertEqual({device["id"] for device in registry.list_devices()}, {device.id for device in devices})

    def test_repeated_device_sync_preserves_unchanged_job_assignment(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("stable-node")
        device = AndroidDevice("stable-device", "Synthetic", "14", "device", "adb")
        registry.sync_android_devices("stable-node", [device])
        job = self.enqueue("stable-job", target=device.id)
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_jobs SET updated_at = ?, scheduler_reason = ? WHERE id = ?",
                         ("2026-01-01T00:00:00+00:00", "original assignment", job["id"]))
        original_execute = DatabaseConnection.execute
        job_updates = []

        def capture_updates(connection, sql, parameters=None):
            if "UPDATE execution_jobs" in sql:
                job_updates.append(sql)
            return original_execute(connection, sql, parameters)

        with patch.object(DatabaseConnection, "execute", new=capture_updates):
            registry.sync_android_devices("stable-node", [device])
        self.assertEqual(job_updates, [])
        unchanged = self.queue.get(job["id"])
        self.assertEqual(unchanged["updated_at"], "2026-01-01T00:00:00+00:00")
        self.assertEqual(unchanged["scheduler_reason"], "original assignment")
        registry.register("replacement-node")
        registry.sync_android_devices("replacement-node", [device])
        self.assertEqual(self.queue.get(job["id"])["assigned_node_id"], "stable-node")
        registry.request_device_transfer(device.id, "replacement-node")
        self.assertTrue(registry.release_transferred_device(device.id, "stable-node"))
        registry.sync_android_devices("replacement-node", [device])
        self.assertEqual(self.queue.get(job["id"])["assigned_node_id"], "replacement-node")

    def test_expired_claim_cleanup_preserves_a_concurrently_renewed_claim(self) -> None:
        job = self.enqueue("renewed-claim")
        claimed = self.queue.claim("claim-owner", {"test"})
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_resource_claims SET expires_at = ? WHERE job_id = ?",
                         ("2000-01-01T00:00:00+00:00", job["id"]))
        original_execute = DatabaseConnection.execute

        def renew_before_delete(connection, sql, parameters=None):
            if "DELETE FROM execution_resource_claims WHERE target_id = ? AND expires_at < ?" in sql:
                original_execute(connection, "UPDATE execution_resource_claims SET expires_at = ? WHERE target_id = ?",
                                 ("2999-01-01T00:00:00+00:00", parameters[0]))
            return original_execute(connection, sql, parameters)

        with patch.object(DatabaseConnection, "execute", new=renew_before_delete):
            self.assertEqual(self.queue.recover_expired(), 0)
        with self.database.connect() as conn:
            claims = conn.execute("SELECT * FROM execution_resource_claims WHERE job_id = ?", (job["id"],)).fetchall()
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["worker_id"], "claim-owner")
        self.queue.complete(job["id"], "claim-owner", fencing_token=claimed["fencing_token"])

    def test_different_windows_roles_can_run_concurrently(self) -> None:
        client = self.enqueue("client", "windows_client", "local-windows-client")
        server = self.enqueue("server", "windows_server", "local-windows-server")

        first = self.queue.claim("worker-a", {"test"})
        second = self.queue.claim("worker-b", {"test"})

        self.assertEqual({first["id"], second["id"]}, {client["id"], server["id"]})

    def test_windows_job_is_scoped_to_explicit_execution_node(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", capabilities={"windows": True}, max_concurrency=2)
        registry.register("node-b", capabilities={"windows": True}, max_concurrency=2)

        job = self.enqueue("windows-affinity", "windows_client", "node-a")

        self.assertEqual(job["assigned_node_id"], "node-a")
        self.assertEqual(job["target_id"], "windows:node-a:client")
        self.assertIsNone(self.queue.claim("worker-b", {"test"}, node_id="node-b"))
        claimed = self.queue.claim("worker-a", {"test"}, node_id="node-a")
        self.assertEqual(claimed["id"], job["id"])

    def test_same_windows_role_can_run_on_different_nodes(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", capabilities={"windows": True}, max_concurrency=2)
        registry.register("node-b", capabilities={"windows": True}, max_concurrency=2)
        first = self.enqueue("client-a", "windows_client", "node-a")
        second = self.enqueue("client-b", "windows_client", "node-b")

        claimed_a = self.queue.claim("worker-a", {"test"}, node_id="node-a")
        claimed_b = self.queue.claim("worker-b", {"test"}, node_id="node-b")

        self.assertEqual(claimed_a["id"], first["id"])
        self.assertEqual(claimed_b["id"], second["id"])

    def test_ambiguous_windows_job_waits_for_node_assignment(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", capabilities={"windows": True})
        registry.register("node-b", capabilities={"windows": True})

        job = self.enqueue("ambiguous-client", "windows_client", "local-windows")

        self.assertEqual(job["assigned_node_id"], "")
        self.assertIn("multiple Windows nodes", job["scheduler_reason"])
        self.assertIsNone(self.queue.claim("worker-a", {"test"}, node_id="node-a"))
        self.assertIsNone(self.queue.claim("worker-b", {"test"}, node_id="node-b"))
        self.assertEqual(self.queue.stats()["waiting_for_node_assignment"], 1)

    def test_ambiguous_windows_job_can_be_manually_assigned(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", capabilities={"windows": True})
        registry.register("node-b", capabilities={"windows": True})
        job = self.enqueue("manual-client", "windows_client", "local-windows")

        assigned = self.queue.assign_node(job["id"], "node-b")

        self.assertEqual(assigned["assignment_policy"], "manual")
        self.assertEqual(assigned["assigned_node_id"], "node-b")
        self.assertEqual(assigned["target_id"], "windows:node-b:client")
        self.assertIsNone(self.queue.claim("worker-a", {"test"}, node_id="node-a"))
        self.assertEqual(
            self.queue.claim("worker-b", {"test"}, node_id="node-b")["id"],
            job["id"],
        )

    def test_android_job_cannot_bypass_device_ownership_with_manual_assignment(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", capabilities={"windows": True})
        job = self.enqueue("android-manual-rejected", "android", "unknown-device")

        with self.assertRaisesRegex(ValueError, "only supported for Windows"):
            self.queue.assign_node(job["id"], "node-a")

    def test_auto_assigned_windows_job_moves_after_node_goes_offline(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", capabilities={"windows": True})
        job = self.enqueue("auto-client", "windows_client", "local-windows")
        self.assertEqual(job["assignment_policy"], "auto_unique")
        self.assertEqual(job["target_id"], "windows:node-a:client")
        registry.update_node_status("node-a", "offline")
        registry.register("node-b", capabilities={"windows": True})

        self.assertEqual(self.queue.reconcile_assignments(), 1)

        reassigned = self.queue.get(job["id"])
        self.assertEqual(reassigned["assigned_node_id"], "node-b")
        self.assertEqual(reassigned["target_id"], "windows:node-b:client")
        claimed = self.queue.claim("worker-b", {"test"}, node_id="node-b")
        self.assertEqual(claimed["id"], job["id"])

    def test_draining_node_stops_claims_and_heartbeat_does_not_resume_it(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", capabilities={"windows": True})
        job = self.enqueue("drained-client", "windows_client", "node-a")
        registry.update_node_status("node-a", "draining")
        registry.register("node-a", capabilities={"windows": True})

        self.assertEqual(registry.get("node-a")["status"], "draining")
        self.assertIsNone(self.queue.claim("worker-a", {"test"}, node_id="node-a"))
        registry.update_node_status("node-a", "ready")
        self.assertEqual(
            self.queue.claim("worker-a", {"test"}, node_id="node-a")["id"],
            job["id"],
        )

    def test_duplicate_active_node_id_on_another_host_is_rejected(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", hostname="host-a")

        with self.assertRaisesRegex(RuntimeError, "already active on host host-a"):
            registry.register("node-a", hostname="host-b")

    def test_priority_aging_prevents_old_low_priority_job_starvation(self) -> None:
        old = self.queue.enqueue(
            "test",
            {},
            job_key="old-low-priority",
            target_platform="android",
            target_id="old-device",
            priority=0,
        )
        high = self.queue.enqueue(
            "test",
            {},
            job_key="new-high-priority",
            target_platform="android",
            target_id="new-device",
            priority=100,
        )
        with self.database.connect() as conn:
            conn.execute(
                "UPDATE execution_jobs SET created_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", old["id"]),
            )

        claimed = self.queue.claim("fair-worker", {"test"})

        self.assertEqual(claimed["id"], old["id"])
        self.assertNotEqual(claimed["id"], high["id"])

    def test_multi_resource_job_claims_entire_topology_atomically(self) -> None:
        topology = self.queue.enqueue(
            "chaos",
            {},
            job_key="chaos-topology",
            target_platform="windows_server",
            target_id="local-windows-server",
            required_resources=[
                ("windows_client", "local-windows-client"),
                ("android", "device-a"),
            ],
        )
        blocked_android = self.enqueue("blocked-android", "android", "device-a")
        blocked_windows = self.enqueue(
            "blocked-windows", "windows_client", "local-windows-client"
        )

        claimed = self.queue.claim("worker-a", {"chaos", "test"})

        self.assertEqual(claimed["id"], topology["id"])
        self.assertEqual(
            {item["target_id"] for item in self.queue.list_resource_leases()},
            {"windows:server", "windows:client", "android:device-a"},
        )
        self.assertIsNone(self.queue.claim("worker-b", {"test"}))

        self.queue.complete(topology["id"], "worker-a")
        first_released = self.queue.claim("worker-b", {"test"})
        second_released = self.queue.claim("worker-c", {"test"})
        self.assertEqual(
            {first_released["id"], second_released["id"]},
            {blocked_android["id"], blocked_windows["id"]},
        )

    def test_multi_resource_job_waits_when_any_required_resource_is_occupied(self) -> None:
        blocker = self.enqueue("server-blocker", "windows_server", "server")
        topology = self.queue.enqueue(
            "chaos",
            {},
            job_key="waiting-topology",
            target_platform="windows_server",
            target_id="server",
            required_resources=[("android", "device-b")],
        )
        free = self.enqueue("free-job", "android", "device-c")
        self.assertEqual(self.queue.claim("worker-a", {"test"})["id"], blocker["id"])

        claimed = self.queue.claim("worker-b", {"chaos", "test"})

        self.assertEqual(claimed["id"], free["id"])
        self.assertEqual(self.queue.get(topology["id"])["status"], "queued")

    def test_queued_job_can_be_canceled_without_execution(self) -> None:
        job = self.enqueue("cancel-me")

        canceled = self.queue.request_cancel(job["id"])

        self.assertEqual(canceled["status"], "canceled")
        self.assertIsNone(self.queue.claim("worker-a", {"test"}))

    def test_worker_records_handler_result(self) -> None:
        job = self.enqueue("handled")
        worker = ExecutionWorker(self.queue, worker_id="test-worker")
        worker.register("test", lambda payload, context: {"handled": payload["key"]})

        self.assertTrue(worker.run_once())

        completed = self.queue.get(job["id"])
        self.assertEqual(completed["status"], "passed")
        self.assertEqual(completed["result"], {"handled": "handled"})

    def test_basic_runner_executes_end_to_end_through_persistent_queue(self) -> None:
        case_file = Path(self.temp_dir.name) / "queued-basic.yaml"
        case_file.write_text(
            "steps:\n  - action: capture_performance\n    duration_seconds: 1\n",
            encoding="utf-8",
        )
        runner = BasicTestRunner(
            AdbService(allow_demo=True),
            database=self.database,
            job_queue=self.queue,
        )
        created = runner.create_run(
            RunCreate(
                name="queued-basic",
                device_id="demo-device-queue",
                case_file=str(case_file),
            ),
            background=True,
        )
        worker = ExecutionWorker(self.queue, worker_id="basic-worker")
        worker.register("basic_run", runner.execute_job)

        self.assertEqual(created["status"], "queued")
        self.assertTrue(worker.run_once())
        self.assertEqual(runner.get_run(created["id"])["status"], "passed")
        job = self.queue.get_by_key(f"basic-run:{created['id']}")
        self.assertEqual(job["status"], "passed")

    def test_expired_lease_fails_after_max_attempts(self) -> None:
        job = self.enqueue("expired")
        claimed = self.queue.claim("dead-worker", {"test"})
        self.assertEqual(claimed["id"], job["id"])
        with self.database.connect() as conn:
            conn.execute(
                "UPDATE execution_jobs SET lease_expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", job["id"]),
            )
            conn.execute(
                "UPDATE execution_resource_claims SET expires_at = ? WHERE job_id = ?",
                ("2000-01-01T00:00:00+00:00", job["id"]),
            )

        self.assertEqual(self.queue.recover_expired(), 1)
        recovered = self.queue.get(job["id"])
        self.assertEqual(recovered["status"], "failed")
        self.assertIn("maximum attempt", recovered["error"])

    def test_expired_lease_is_requeued_when_an_attempt_remains(self) -> None:
        job = self.queue.enqueue(
            "retry",
            {},
            job_key="retry-after-expired-lease",
            target_platform="windows_server",
            target_id="local-windows-server",
            max_attempts=2,
        )
        claimed = self.queue.claim("worker-first", {"retry"})
        self.assertEqual(claimed["id"], job["id"])
        with self.database.connect() as conn:
            conn.execute(
                "UPDATE execution_jobs SET lease_expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", job["id"]),
            )
            conn.execute(
                "UPDATE execution_resource_claims SET expires_at = ? WHERE job_id = ?",
                ("2000-01-01T00:00:00+00:00", job["id"]),
            )

        self.assertEqual(self.queue.recover_expired(), 1)
        self.assertEqual(self.queue.get(job["id"])["status"], "queued")
        retried = self.queue.claim("worker-second", {"retry"})
        self.assertEqual(retried["attempt"], 2)

    def test_running_cancellation_is_observed_by_execution_context(self) -> None:
        job = self.queue.enqueue(
            "cancel-running",
            {},
            job_key="cancel-running-job",
            target_platform="android",
            target_id="device-cancel",
        )
        claimed = self.queue.claim("cancel-worker", {"cancel-running"})
        self.assertEqual(claimed["id"], job["id"])
        self.queue.request_cancel(job["id"])
        context = ExecutionContext(self.queue, job["id"], "cancel-worker")

        with self.assertRaises(ExecutionCancelled):
            context.raise_if_cancelled()
        self.queue.fail(job["id"], "cancel-worker", "canceled")
        self.assertEqual(self.queue.get(job["id"])["status"], "canceled")

    def test_node_affinity_routes_android_job_to_owning_node(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", max_concurrency=4)
        registry.register("node-b", max_concurrency=4)
        registry.sync_android_devices(
            "node-a",
            [AndroidDevice("serial-a", "Pixel", "14", "device", "adb")],
        )
        job = self.enqueue("affinity", target="serial-a")

        self.assertEqual(job["assigned_node_id"], "node-a")
        self.assertIsNone(self.queue.claim("worker-b", {"test"}, node_id="node-b"))
        claimed = self.queue.claim("worker-a", {"test"}, node_id="node-a")
        self.assertEqual(claimed["id"], job["id"])

    def test_quarantined_device_is_not_schedulable_until_reenabled(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-a", max_concurrency=2)
        registry.sync_android_devices(
            "node-a",
            [AndroidDevice("serial-quarantine", "Pixel", "14", "device", "adb")],
        )
        registry.update_device_scheduling(
            "serial-quarantine", health_status="quarantined", labels={"rack": "r1"}
        )
        job = self.enqueue("quarantined", target="serial-quarantine")

        self.assertIsNone(self.queue.claim("worker-a", {"test"}, node_id="node-a"))
        registry.update_device_scheduling(
            "serial-quarantine", health_status="healthy", schedulable=True
        )
        claimed = self.queue.claim("worker-a", {"test"}, node_id="node-a")
        self.assertEqual(claimed["id"], job["id"])

    def test_device_selector_matches_region_labels_and_capabilities(self) -> None:
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node-hk", region="hongkong", max_concurrency=2)
        registry.register("node-us", region="us-west", max_concurrency=2)
        registry.sync_android_devices(
            "node-hk", [AndroidDevice("hk-pixel", "Pixel 8", "14", "device", "adb")]
        )
        registry.sync_android_devices(
            "node-us", [AndroidDevice("us-pixel", "Pixel 8", "14", "device", "adb")]
        )
        registry.update_device_scheduling("hk-pixel", labels={"tier": "high"})

        selected = registry.select_device(
            {
                "region": "hongkong",
                "labels": {"tier": "high"},
                "capabilities": {"android_version": "14"},
            }
        )

        self.assertEqual(selected["id"], "hk-pixel")

    def test_unknown_android_device_is_not_claimed_by_distributed_worker(self) -> None:
        job = self.enqueue("unknown-device", target="not-discovered")

        self.assertEqual(job["assigned_node_id"], "")
        self.assertIsNone(self.queue.claim("node-worker", {"test"}, node_id="node-a"))
        self.assertEqual(self.queue.claim("legacy-worker", {"test"})["id"], job["id"])

    def test_busy_queue_head_does_not_hide_free_device_job(self) -> None:
        blocker = self.enqueue("head-blocker", target="busy-device")
        self.assertEqual(self.queue.claim("busy-worker", {"test"})["id"], blocker["id"])
        for index in range(30):
            self.enqueue(f"busy-waiter-{index}", target="busy-device")
        free = self.enqueue("free-behind-busy-head", target="free-device")

        claimed = self.queue.claim("free-worker", {"test"})

        self.assertEqual(claimed["id"], free["id"])

    def test_fencing_token_rejects_stale_worker_after_lease_recovery(self) -> None:
        job = self.queue.enqueue(
            "test",
            {},
            job_key="fenced-retry",
            target_platform="android",
            target_id="fenced-device",
            max_attempts=2,
        )
        first = self.queue.claim("old-worker", {"test"})
        with self.database.connect() as conn:
            conn.execute(
                "UPDATE execution_jobs SET lease_expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", job["id"]),
            )
            conn.execute(
                "UPDATE execution_resource_claims SET expires_at = ? WHERE job_id = ?",
                ("2000-01-01T00:00:00+00:00", job["id"]),
            )
        self.queue.recover_expired()
        second = self.queue.claim("new-worker", {"test"})

        self.assertGreater(second["fencing_token"], first["fencing_token"])
        self.assertFalse(
            self.queue.heartbeat(job["id"], "old-worker", first["fencing_token"])
        )
        with self.assertRaisesRegex(RuntimeError, "lease was lost"):
            self.queue.complete(
                job["id"], "old-worker", fencing_token=first["fencing_token"]
            )
        self.queue.complete(
            job["id"], "new-worker", fencing_token=second["fencing_token"]
        )
        self.assertEqual(self.queue.get(job["id"])["status"], "passed")


if __name__ == "__main__":
    unittest.main()
