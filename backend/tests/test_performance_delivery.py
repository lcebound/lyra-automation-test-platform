from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.database import Database
from app.services.performance import PerformanceCollector
from app.services.performance_delivery import PerformanceSpool, SpoolPublisher, WorkerSampleSink, worker_sample_delivery
from app.services.performance_ingest import PerfBatch, PerformanceIngestStore
from app.services.performance_mq import validate_envelope


def batch():
    return PerfBatch(session_id="session", device_id="android-1", platform="android", batch_time_us=123,
                     memory={}, frames=[dict(fps=50, frame_time_ms=20, timestamp_us=123)])


class PerformanceDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.spool = PerformanceSpool(self.root / "spool.db")
        self.db = Database.for_sqlite(self.root / "platform.db")
        self.store = PerformanceIngestStore(self.db)

    def tearDown(self):
        self.db.engine.dispose()
        self.temp.cleanup()

    def test_spool_survives_restart_and_only_confirm_deletes(self):
        result = self.spool.accept_batch(batch())
        self.assertFalse(result["persisted"])
        reopened = PerformanceSpool(self.spool.path)
        row = reopened.peek()
        self.assertEqual(validate_envelope(row[1])[1].session_id, "session")
        reopened.accept_batch(batch())
        self.assertEqual(reopened.status()["pending"], 1)
        reopened.confirmed(row[0])
        reopened.confirmed(row[0])
        self.assertEqual(reopened.status()["pending_bytes"], 0)

    def test_full_spool_rejects_instead_of_silently_dropping(self):
        small = PerformanceSpool(self.root / "small.db", max_bytes=10)
        with self.assertRaises(BufferError):
            small.accept_batch(batch())
        self.assertEqual(small.status()["pending"], 0)

    def test_group_append_is_atomic_on_full_and_does_not_charge_duplicates(self):
        small = PerformanceSpool(self.root / "group.db", max_bytes=20)
        small.append("existing", {"n": 1})
        small.append_many([("existing", {"n": 1}), ("new", {"n": 2}), ("new", {"n": 2})])
        self.assertEqual(small.status()["pending"], 2)
        self.assertEqual(small.status()["pending_bytes"], 14)
        with self.assertRaises(BufferError):
            small.append_many([("a", {"n": 3}), ("b", {"n": 4})])
        self.assertEqual([row[0] for row in small.peek_many()], ["existing", "new"])
        self.assertEqual(small.status()["pending_bytes"], 14)

    def test_group_validation_and_worker_retry_do_not_leave_sequence_holes(self):
        job = dict(id="group-job", fencing_token=1, payload={})
        sink = WorkerSampleSink(self.spool, job, "node", "device")
        from app.services.performance import PerformanceSample
        sample = PerformanceSample(timestamp="2026-10-31T00:00:00+00:00", platform="android",
            source="unit", fps=60, frame_time_ms=16, cpu_percent=1, memory_mb=1, temperature_c=1)
        with patch.object(self.spool, "append_many", side_effect=BufferError("full")):
            with self.assertRaises(BufferError):
                sink.emit([sample] * 51)
        self.assertEqual(sink.sequence, 0)
        with patch.object(self.spool, "connect", wraps=self.spool.connect) as connections:
            sink.emit([sample] * 51)
            self.assertEqual(connections.call_count, 1)
        sink.finish()
        messages = [validate_envelope(row[1]) for row in self.spool.peek_many()]
        self.assertEqual([message[1].sequence for message in messages], [1, 2, 3])
        self.store.ingest_many(list(reversed(messages)) + messages)
        status = self.store.worker_delivery_status("group-job")
        self.assertTrue(status["complete"])
        self.assertEqual(status["streams"][0]["persisted_samples"], 51)

    def test_invalid_group_never_partially_persists(self):
        with self.assertRaises(ValueError):
            self.spool.append_many([("good", {"n": 1}), ("bad", {"n": float("nan")})])
        self.assertEqual(self.spool.status()["pending"], 0)

    def test_consumer_health_distinguishes_idle_stalled_and_old_instance(self):
        from app.services.performance_health import read_health, write_health
        path = self.root / "health.json"
        state = dict(connected=True, thread_alive=True, last_error="", pending_age_seconds=0,
                     committed_messages=5, last_commit_at=None)
        with patch("app.services.performance_health.time.time", return_value=100):
            write_health(path, "current", state)
            self.assertTrue(read_health(path, "current")["healthy"])
            self.assertFalse(read_health(path, "previous")["healthy"])
            write_health(path, "current", dict(state, pending_age_seconds=6))
            self.assertFalse(read_health(path, "current")["healthy"])
            write_health(path, "current", state)
        with patch("app.services.performance_health.time.time", return_value=106):
            self.assertFalse(read_health(path, "current")["fresh"])
        path.write_text("broken", encoding="utf-8")
        self.assertFalse(read_health(path, "current")["healthy"])

    def test_supervisor_exposes_consumer_progress_without_starting_processes(self):
        from app.services.performance_health import write_health
        from app.services.performance_process import PerformanceConsumerProcess
        from unittest.mock import Mock
        service = PerformanceConsumerProcess(self.root / "health")
        service.process = Mock(pid=123)
        service.process.poll.return_value = None
        service.health_instance = "current"
        write_health(service.health_path, "current", dict(connected=True, thread_alive=True,
            last_error="", pending_age_seconds=0, committed_messages=42))
        self.assertTrue(service.status()["healthy"])
        self.assertEqual(service.status()["progress"]["committed_messages"], 42)
        service.process.poll.return_value = 1
        self.assertFalse(service.status()["healthy"])

    def test_consumer_only_acks_after_commit_and_reports_progress(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from app.services.performance_mq import PerformanceConsumer
        consumer = PerformanceConsumer(self.store, "unused", batch_size=1)
        connection = Mock()
        channel = connection.channel.return_value
        body = json.dumps(dict(kind="perf_batch", payload=batch().model_dump())).encode()
        channel.consume.return_value = iter([(SimpleNamespace(delivery_tag=1), None, body)])
        def ack(_tag, *, multiple):
            self.assertTrue(multiple)
            self.assertEqual(len(self.store.samples_for_session("session")), 1)
            consumer.stop_event.set()
        channel.basic_ack.side_effect = ack
        with patch("app.services.performance_mq.connect", return_value=connection):
            consumer._run()
        channel.basic_ack.assert_called_once_with(1, multiple=True)
        self.assertEqual(consumer.status()["committed_messages"], 1)
        self.assertIsNotNone(consumer.status()["last_commit_at"])
        self.assertEqual(consumer.status()["pending_messages"], 0)

    def test_database_failure_reports_error_and_keeps_message_unacked(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from app.services.performance_mq import PerformanceConsumer
        store = Mock()
        consumer = PerformanceConsumer(store, "unused", batch_size=1)
        connection = Mock()
        channel = connection.channel.return_value
        body = json.dumps(dict(kind="perf_batch", payload=batch().model_dump())).encode()
        channel.consume.return_value = iter([(SimpleNamespace(delivery_tag=1), None, body)])
        def fail(_messages):
            consumer.stop_event.set()
            raise RuntimeError("database unavailable")
        store.ingest_many.side_effect = fail
        with patch("app.services.performance_mq.connect", return_value=connection):
            consumer._run()
        channel.basic_ack.assert_not_called()
        self.assertEqual(consumer.status()["last_error"], "RuntimeError")
        self.assertFalse(consumer.status()["connected"])
        self.assertIsNone(consumer.status()["last_commit_at"])

    def test_standalone_health_snapshot_and_parent_shutdown_without_network(self):
        import threading
        from unittest.mock import Mock
        from app import performance_consumer as cli
        from app.services.performance_health import read_health, write_health
        ready = threading.Event()
        path = self.root / "standalone.json"
        consumer = Mock()
        consumer.status.return_value = dict(connected=True, thread_alive=True,
            last_error="", pending_age_seconds=0, committed_messages=7)
        stdin = Mock()
        stdin.readline.side_effect = lambda: ready.wait(2)
        def snapshot(*args):
            write_health(*args)
            ready.set()
        with patch.dict("os.environ", {"LYRA_PERFORMANCE_SUPERVISED": "1",
                "LYRA_PERFORMANCE_HEALTH_PATH": str(path), "LYRA_PERFORMANCE_HEALTH_INSTANCE": "child"}), \
             patch.object(cli, "Database"), patch.object(cli, "PerformanceIngestStore"), \
             patch.object(cli, "PerformanceConsumer", return_value=consumer), \
             patch.object(cli, "broker_url", return_value="unused"), \
             patch.object(cli, "configure_structured_logging"), patch.object(cli.sys, "stdin", stdin), \
             patch.object(cli, "write_health", side_effect=snapshot):
            cli.main()
        self.assertEqual(read_health(path, "child")["committed_messages"], 7)
        consumer.start.assert_called_once()
        consumer.stop.assert_called_once()

    def test_concurrent_spool_writers_preserve_all_unique_messages(self):
        def write(index):
            self.spool.append(str(index), {"test": index})
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write, range(100)))
        self.assertEqual(self.spool.status()["pending"], 100)
        self.assertEqual(self.spool.status()["pending_bytes"], sum(len(json.dumps({"test": n}, separators=(",", ":")).encode()) for n in range(100)))

    def test_redelivery_is_idempotent_in_one_batch_and_after_commit(self):
        messages = [("perf_batch", batch())] * 5
        self.store.ingest_many(messages)
        self.store.ingest_many(messages)
        self.assertEqual(len(self.store.samples_for_session("session")), 1)

    def test_commit_failure_rolls_back_entire_mixed_batch(self):
        job = dict(id="job", fencing_token=1, payload={"run_id": "session"})
        sink = WorkerSampleSink(self.spool, job, "node", "android-1")
        sink.emit(PerformanceCollector().capture_demo_samples(3))
        worker = validate_envelope(self.spool.peek()[1])
        original = self.store._insert_idempotent
        def fail_second(connection, table, rows):
            if table.name == "performance_worker_batches":
                raise RuntimeError("database failed")
            return original(connection, table, rows)
        with patch.object(self.store, "_insert_idempotent", side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                self.store.ingest_many([("perf_batch", batch()), worker])
        self.assertEqual(self.store.samples_for_session("session"), [])

    def test_worker_capture_emits_data_and_counted_final_marker(self):
        job = dict(id="job", fencing_token=2, payload={"run_id": "worker-session"})
        with patch.dict("os.environ", {"LYRA_PERFORMANCE_SPOOL_PATH": str(self.spool.path)}):
            with worker_sample_delivery(job, "node", "android-1"):
                samples = PerformanceCollector().capture_demo_samples(3)
        messages = []
        while row := self.spool.peek():
            messages.append(validate_envelope(row[1]))
            self.spool.confirmed(row[0])
        self.assertEqual(len(messages), 2)
        # A final marker arriving first must not imply complete delivery.
        self.store.ingest_many([messages[-1]])
        self.assertFalse(self.store.worker_delivery_status("worker-session")["complete"])
        self.store.ingest_many([messages[0], messages[0]])
        status = self.store.worker_delivery_status("worker-session")
        self.assertTrue(status["complete"])
        self.assertEqual(status["streams"][0]["persisted_samples"], 3)
        self.assertEqual(self.store.samples_for_session("worker-session"), samples)

    def test_invalid_envelopes_are_rejected_before_database(self):
        for body in [b"[]", b"null", b"{}", b'{"kind":"unknown","payload":{}}']:
            with self.subTest(body=body), self.assertRaises((ValueError, KeyError, TypeError)):
                validate_envelope(body)

    def test_delivery_summary_does_not_read_sample_json(self):
        sink = WorkerSampleSink(self.spool, dict(id="job", fencing_token=1, payload={"run_id": "summary"}), "node", "device")
        sink.emit(PerformanceCollector().capture_demo_samples(3))
        sink.finish()
        self.store.ingest_many([validate_envelope(row[1]) for row in self.spool.peek_many()])
        # Even an unreadable payload cannot affect the metadata-only status path.
        with self.db.connect() as conn:
            conn.execute("UPDATE performance_worker_batches SET payload = ?", ("not-json",))
        with patch.object(self.store, "_worker_batches", side_effect=AssertionError("read full payload")):
            status = self.store.worker_delivery_status("summary")
        self.assertTrue(status["complete"])
        self.assertEqual(status["streams"][0]["persisted_samples"], 3)

    def test_bulk_confirm_only_removes_confirmed_prefix_and_keeps_byte_counter(self):
        for index in range(5):
            self.spool.append(str(index), {"n": index})
        self.spool.confirmed_many(["0", "1", "1", "missing"])
        self.assertEqual([row[0] for row in self.spool.peek_many()], ["2", "3", "4"])
        self.assertEqual(self.spool.status()["pending_bytes"], sum(len(row[1]) for row in self.spool.peek_many()))

    def test_batched_publish_failure_keeps_unconfirmed_suffix(self):
        from unittest.mock import Mock
        for index in range(4):
            self.spool.append(str(index), {"n": index})
        service = SpoolPublisher(self.spool, "unused", mode="serial")
        publisher = Mock()
        count = 0
        def publish(body, message_id):
            nonlocal count
            count += 1
            if count == 2:
                service.stop_event.set()
                raise ConnectionError("broker lost")
        publisher.publish.side_effect = publish
        with patch("app.services.performance_mq.PerformancePublisher", return_value=publisher):
            service.start()
            service.thread.join(timeout=3)
            self.assertFalse(service.thread.is_alive())
        self.assertEqual([row[0] for row in self.spool.peek_many()], ["1", "2", "3"])

    def test_consumer_supervisor_reports_local_startup_failure_and_stops(self):
        from app.services.performance_process import PerformanceConsumerProcess
        import threading
        service = PerformanceConsumerProcess(self.root / "consumer-log")
        failed = threading.Event()
        def deny(*args, **kwargs):
            failed.set()
            raise PermissionError("Cannot create consumer log directory")
        with patch.object(Path, "mkdir", side_effect=deny):
            service.start()
            self.assertTrue(failed.wait(2))
            service.stop()
        self.assertGreaterEqual(service.restarts, 1)
        self.assertIn("Cannot create", service.status()["last_error"])
        self.assertFalse(service.thread.is_alive())

    def test_upgrade_backfills_existing_worker_batch_metadata(self):
        sink = WorkerSampleSink(self.spool, dict(id="old", fencing_token=1, payload={"run_id": "upgraded"}), "node", "device")
        sink.emit(PerformanceCollector().capture_demo_samples(3))
        sink.finish()
        self.store.ingest_many([validate_envelope(row[1]) for row in self.spool.peek_many()])
        with self.db.connect() as conn:
            conn.execute("DELETE FROM schema_migrations WHERE version = ?", ("20261028_003_worker_performance_metadata",))
            conn.execute("DROP INDEX idx_perf_worker_delivery")
            for name in ("is_final", "sample_count", "expected_batches"):
                conn.execute(f"ALTER TABLE performance_worker_batches DROP COLUMN {name}")
        upgraded = Database.for_sqlite(self.db.sqlite_path)
        try:
            store = PerformanceIngestStore(upgraded)
            self.assertTrue(store.worker_delivery_status("upgraded")["complete"])
            self.assertEqual(store.worker_delivery_status("upgraded")["streams"][0]["persisted_samples"], 3)
        finally:
            upgraded.engine.dispose()


if __name__ == "__main__":
    unittest.main()
