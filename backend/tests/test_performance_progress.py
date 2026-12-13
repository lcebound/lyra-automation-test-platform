from concurrent.futures import ThreadPoolExecutor
import base64
import copy
import gzip
import hashlib
import json
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from sqlalchemy import event
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import OperationalError
from pymysql.err import OperationalError as MysqlOperationalError

from app.database import Database
from app.performance_export import export_worker_session
from app.services.performance import PerformanceSample
from app.services.performance_ingest import InvalidPerformanceStream, PerformanceIngestStore
from app.services.performance_mq import PerformanceConsumer, WorkerSamples


def message(sequence=1, *, stream="stream", session="session", final=False):
    sample = PerformanceSample(timestamp="2026-11-08T00:00:00+00:00", platform="android",
        source="unit", fps=60, frame_time_ms=16, cpu_percent=1, memory_mb=1, temperature_c=1)
    return "worker_samples", WorkerSamples(stream_id=stream, session_id=session, job_id="job", node_id="node",
        device_id="device", sequence=sequence, samples=[] if final else [sample], is_final=final,
        expected_batches=sequence - 1 if final else None)


class PerformanceProgressTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = Database.for_sqlite(self.root / "progress.db")
        self.store = PerformanceIngestStore(self.database)

    def tearDown(self):
        self.database.engine.dispose()
        self.folder.cleanup()

    def test_final_before_gap_and_duplicate_deliveries_remains_incomplete_until_gap_filled(self):
        self.store.ingest_many([message(4, final=True), message(3), message(1), message(1)])
        self.assertFalse(self.store.worker_delivery_status("session")["complete"])
        self.store.ingest_many([message(2), message(3), message(4, final=True)])
        state = self.store.worker_delivery_status("session")
        self.assertTrue(state["complete"])
        self.assertEqual(state["streams"][0]["persisted_batches"], 3)
        self.assertEqual(state["streams"][0]["persisted_samples"], 3)

    def test_empty_stream_final_is_complete_but_unknown_session_is_not(self):
        self.store.ingest_many([message(1, final=True)])
        self.assertTrue(self.store.worker_delivery_status("session")["complete"])
        self.assertFalse(self.store.worker_delivery_status("unknown")["complete"])

    def test_query_uses_progress_rows_without_reading_batch_history(self):
        self.store.ingest_many([message(), message(2, final=True)])
        def reject_history(_conn, _cursor, statement, *_args):
            if "FROM performance_worker_batches" in statement:
                raise AssertionError("delivery status scanned batch history")
        event.listen(self.database.engine, "before_cursor_execute", reject_history)
        try:
            self.assertTrue(self.store.worker_delivery_status("session")["complete"])
        finally:
            event.remove(self.database.engine, "before_cursor_execute", reject_history)

    def test_progress_and_batches_roll_back_together(self):
        original = self.store._write_worker_rows
        def fail_after_write(connection, rows):
            original(connection, rows)
            raise RuntimeError("rollback")
        with patch.object(self.store, "_write_worker_rows", side_effect=fail_after_write):
            with self.assertRaises(RuntimeError):
                self.store.ingest_many([message()])
        self.assertEqual(self.store.worker_delivery_status("session")["streams"], [])
        self.assertEqual(self.store.recent_worker_batches("session"), [])

    def test_two_independent_writers_do_not_double_count_overlapping_batches(self):
        other_database = Database.for_sqlite(self.database.sqlite_path)
        other = PerformanceIngestStore(other_database)
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(self.store.ingest_many, [message(1), message(2), message(3)])
                second = executor.submit(other.ingest_many, [message(2), message(3), message(4, final=True)])
                first.result()
                second.result()
            state = self.store.worker_delivery_status("session")
            self.assertTrue(state["complete"])
            self.assertEqual(state["streams"][0]["persisted_samples"], 3)
        finally:
            other_database.engine.dispose()

    def test_deadlock_retry_preserves_generator_input(self):
        attempts = []
        def write(_connection, messages):
            attempts.append(list(messages))
            if len(attempts) == 1:
                raise OperationalError("insert", {}, MysqlOperationalError(1213, "deadlock"))
        database = SimpleNamespace(dialect="mysql", engine=MagicMock())
        with patch.object(self.store, "database", database), \
             patch.object(self.store, "_write_many", side_effect=write), \
             patch("app.storage.transaction_retry.time.sleep"):
            self.store.ingest_many(item for item in [message(), message(2)])
        self.assertEqual([len(items) for items in attempts], [2, 2])
        self.assertEqual(self.store.transaction_retry_counts, {"_ingest_many": 1})

    def test_stream_session_conflict_rolls_back_new_batch_but_duplicate_keeps_original(self):
        self.store.ingest_many([message()])
        self.store.ingest_many([message(session="changed")])
        with self.assertRaises(InvalidPerformanceStream):
            self.store.ingest_many([message(2, session="changed")])
        self.assertEqual(self.store.worker_delivery_status("changed")["streams"], [])
        self.assertEqual(self.store.worker_delivery_status("session")["streams"][0]["persisted_batches"], 1)

    def test_mysql_write_statements_compile_with_locked_stream_and_batch_reads(self):
        connection = Mock()
        connection.dialect.name = "mysql"
        statements = []
        state = dict(stream_id="stream", session_id="session", persisted_batches=0, persisted_samples=0,
            expected_batches=None, has_final=0, first_sequence=None, last_sequence=None)
        def execute(statement, *_args):
            statements.append(str(statement.compile(dialect=mysql.dialect())))
            if str(statement).startswith("SELECT performance_worker_streams"):
                result = Mock()
                result.mappings.return_value.all.return_value = [state]
                return result
            return []
        connection.execute.side_effect = execute
        self.store._write_many(connection, [message()])
        self.assertEqual(len(statements), 5)
        self.assertIn("FOR UPDATE", statements[1])
        self.assertIn("FOR UPDATE", statements[2])
        self.assertIn("ON DUPLICATE KEY UPDATE", statements[-1])

    def test_upgrade_backfills_scalar_metadata_without_decoding_payload(self):
        self.store.ingest_many([message(1), message(3), message(4, final=True)])
        with self.database.connect() as conn:
            conn.execute("UPDATE performance_worker_batches SET payload = 'not-json'")
            conn.execute("DROP TABLE performance_worker_streams")
            conn.execute("DELETE FROM schema_migrations WHERE version = '20261108_001_worker_delivery_progress'")
        upgraded = Database.for_sqlite(self.database.sqlite_path)
        try:
            store = PerformanceIngestStore(upgraded)
            self.assertFalse(store.worker_delivery_status("session")["complete"])
            store.ingest_many([message(2)])
            self.assertTrue(store.worker_delivery_status("session")["complete"])
            self.assertEqual(store.worker_delivery_status("session")["streams"][0]["persisted_samples"], 3)
        finally:
            upgraded.engine.dispose()

    def test_paging_tied_receive_times_has_no_duplicates_or_missing_rows(self):
        self.store.ingest_many([message(index, stream=stream) for stream in ("a", "b") for index in range(1, 4)])
        cursor, identities = None, []
        while True:
            page = self.store.worker_batches_page("session", limit=2, cursor=cursor)
            identities.extend((batch["stream_id"], batch["sequence"]) for batch in page["batches"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(identities, [(stream, index) for stream in ("b", "a") for index in (3, 2, 1)])

    def test_time_window_is_half_open_and_cursor_cannot_change_scope(self):
        self.store.ingest_many([message(index) for index in (1, 2, 3)])
        with self.database.connect() as conn:
            for index in (1, 2, 3):
                conn.execute("UPDATE performance_worker_batches SET received_at = ? WHERE sequence = ?",
                    (f"2026-11-08T00:00:0{index}+00:00", index))
        filters = dict(received_after="2026-11-08T00:00:01Z", received_before="2026-11-08T00:00:03Z")
        page = self.store.worker_batches_page("session", limit=1, **filters)
        self.assertEqual(page["batches"][0]["sequence"], 2)
        second = self.store.worker_batches_page("session", limit=1, cursor=page["next_cursor"], **filters)
        self.assertEqual(second["batches"][0]["sequence"], 1)
        for scope in ({}, dict(filters, received_before="2026-11-08T00:00:04Z")):
            with self.assertRaises(ValueError):
                self.store.worker_batches_page("session", cursor=page["next_cursor"], **scope)
        with self.assertRaises(ValueError):
            self.store.worker_batches_page("another-session", cursor=page["next_cursor"], **filters)

    def test_invalid_cursor_and_naive_time_bound_are_rejected(self):
        malformed = base64.urlsafe_b64encode(json.dumps(["session", "x", "stream", True, None, None]).encode()).decode()
        for cursor in ("not-base64!", malformed, "a" * 2049):
            with self.subTest(cursor=cursor[:10]), self.assertRaises(ValueError):
                self.store.worker_batches_page("session", cursor=cursor)
        with self.assertRaises(ValueError):
            self.store.worker_batches_page("session", received_after="2026-11-08T00:00:00")

    def test_export_is_compressed_checksummed_and_keeps_source_data(self):
        self.store.ingest_many([message(), message(2, final=True)])
        target = self.root / "archive"
        manifest = export_worker_session(self.store, "session", target, page_size=1)
        archive = target / manifest["archive"]
        self.assertTrue(manifest["consistent"])
        self.assertTrue(manifest["delivery_complete"])
        self.assertFalse(manifest["source_deleted"])
        self.assertEqual(manifest["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        with gzip.open(archive, "rt", encoding="utf-8") as source:
            self.assertEqual(len(list(source)), 2)
        self.assertEqual(len(self.store.recent_worker_batches("session")), 2)
        self.assertEqual(json.loads((target / "manifest.json").read_text(encoding="utf-8")), manifest)
        with self.assertRaises(FileExistsError):
            export_worker_session(self.store, "session", target)

    def test_export_marks_a_changing_session_as_inconsistent(self):
        self.store.ingest_many([message()])
        before = self.store.worker_delivery_status("session")
        after = copy.deepcopy(before)
        after["streams"][0]["persisted_batches"] += 1
        with patch.object(self.store, "worker_delivery_status", side_effect=[before, after]):
            manifest = export_worker_session(self.store, "session", self.root / "changing")
        self.assertFalse(manifest["consistent"])
        self.assertFalse(manifest["delivery_complete"])

    def test_export_cli_checks_schema_without_running_migrations(self):
        from app import performance_export
        self.store.ingest_many([message(), message(2, final=True)])
        stdout = io.StringIO()
        with patch.dict("os.environ", {"DATABASE_URL": self.database.engine.url.render_as_string(hide_password=False)}), \
             patch("sys.argv", ["performance_export", "--session-id", "session", "--output", str(self.root / "cli")]), \
             patch("sys.stdout", stdout), \
             patch("app.database.apply_schema_migrations", side_effect=AssertionError("export ran DDL")):
            performance_export.main()
        self.assertTrue(json.loads(stdout.getvalue())["delivery_complete"])

    def test_consumer_isolates_conflicting_stream_without_rejecting_good_messages(self):
        consumer = PerformanceConsumer(self.store, "unused", batch_size=3)
        connection = Mock()
        channel = connection.channel.return_value
        messages = [message(), message(2, session="bad-session"), message(stream="another")]
        channel.consume.return_value = iter([(SimpleNamespace(delivery_tag=index), None,
            json.dumps(dict(kind=kind, payload=payload.model_dump())).encode())
            for index, (kind, payload) in enumerate(messages, 1)])
        channel.basic_ack.side_effect = lambda tag, **_kwargs: consumer.stop_event.set() if tag == 3 else None
        with patch("app.services.performance_mq.connect", return_value=connection):
            consumer._run()
        self.assertEqual([call.args[0] for call in channel.basic_ack.call_args_list], [1, 3])
        channel.basic_reject.assert_called_once_with(2, requeue=False)
        self.assertEqual(consumer.committed, 2)
        self.assertEqual(consumer.invalid, 1)
        self.assertEqual(self.store.worker_delivery_status("bad-session")["streams"], [])
        self.assertEqual(len(self.store.worker_delivery_status("session")["streams"]), 2)

    def test_database_error_during_conflict_isolation_keeps_uncommitted_suffix_unacked(self):
        store = Mock()
        consumer = PerformanceConsumer(store, "unused", batch_size=2)
        connection = Mock()
        channel = connection.channel.return_value
        channel.consume.return_value = iter([(SimpleNamespace(delivery_tag=index), None,
            json.dumps(dict(kind=kind, payload=payload.model_dump())).encode())
            for index, (kind, payload) in enumerate([message(), message(2)], 1)])
        def fail(*_args):
            consumer.stop_event.set()
            raise RuntimeError("database unavailable")
        outcomes = iter(["conflict", "ok", "database"])
        def ingest(_messages):
            outcome = next(outcomes)
            if outcome == "conflict":
                raise InvalidPerformanceStream()
            if outcome == "database":
                fail()
        store.ingest_many.side_effect = ingest
        with patch("app.services.performance_mq.connect", return_value=connection):
            consumer._run()
        channel.basic_ack.assert_called_once_with(1, multiple=True)
        channel.basic_reject.assert_not_called()
        self.assertEqual(consumer.last_error, "RuntimeError")


if __name__ == "__main__":
    unittest.main()
