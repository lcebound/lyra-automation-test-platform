from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pymysql.err import OperationalError as MysqlOperationalError
from sqlalchemy import event
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import OperationalError

from app.database import Database
from app.services.adb import AndroidDevice
from app.services.central_scheduler import CentralScheduler, DispatchOutbox
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import PersistentExecutionQueue
from app.services.performance_delivery import PerformanceSpool
from app.services.performance_ingest import PerformanceIngestStore
from app.services.performance_mq import PerformanceConsumer
from app.services.performance_process import PerformanceConsumerGroup, PerformanceConsumerProcess, consumer_process_service
from app.storage.schema import performance_worker_batches
from backend.tests.test_performance_progress import message


class CentralWriteOptimizationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = Database.for_sqlite(self.root / "platform.db")
        self.store = PerformanceIngestStore(self.database)

    def tearDown(self):
        self.database.engine.dispose()
        self.folder.cleanup()

    def raw_rows(self, count, payload="{}"):
        return [dict(stream_id="stream", sequence=index, session_id="session", job_id="job", node_id="node",
            device_id="device", is_final=0, sample_count=1, expected_batches=None,
            received_at="2026-11-08T00:00:00+00:00", payload=payload) for index in range(1, count+1)]

    def test_mysql_hundred_rows_are_one_multi_values_command_not_executemany(self):
        connection = Mock()
        connection.dialect.name = "mysql"
        self.store._insert_idempotent(connection, performance_worker_batches, self.raw_rows(100))
        connection.execute.assert_called_once()
        self.assertEqual(len(connection.execute.call_args.args), 1)
        statement = connection.execute.call_args.args[0].compile(dialect=mysql.dialect())
        self.assertEqual({value for key, value in statement.params.items() if key.startswith("sequence_m")}, set(range(1,101)))
        self.assertIn("ON DUPLICATE KEY UPDATE", str(statement))

    def test_bulk_pages_are_bounded_by_rows_and_utf8_payload_size(self):
        connection = Mock()
        connection.dialect.name = "mysql"
        self.store._insert_idempotent(connection, performance_worker_batches, self.raw_rows(129))
        self.assertEqual(connection.execute.call_count, 2)
        connection.reset_mock()
        self.store._insert_idempotent(connection, performance_worker_batches, self.raw_rows(3, "界" * 120000))
        self.assertEqual(connection.execute.call_count, 2)

    def test_many_streams_bulk_write_preserves_counts_and_duplicates(self):
        statements = []
        def observe(_conn, _cursor, sql, _params, _context, executemany):
            if sql.startswith("INSERT INTO performance_worker_batches"):
                self.assertFalse(executemany)
                statements.append(sql)
        messages = [message(stream=f"stream-{index:03}") for index in range(100)]
        event.listen(self.database.engine,"before_cursor_execute",observe)
        try:
            self.store.ingest_many(messages)
            self.store.ingest_many(messages)
        finally:
            event.remove(self.database.engine,"before_cursor_execute",observe)
        self.assertEqual(len(statements), 2)  # Conservative SQLite bind budget.
        states = self.store.worker_delivery_status("session")["streams"]
        self.assertEqual(len(states),100)
        self.assertTrue(all(state["persisted_batches"]==state["persisted_samples"]==1 for state in states))

    def prepare_outbox(self, count=4):
        queue = PersistentExecutionQueue(self.database, enqueue_mode="scheduler")
        registry = ExecutionNodeRegistry(self.database)
        registry.register("node",max_concurrency=count,capabilities={"execution_kinds":["probe"]})
        devices=[AndroidDevice(f"demo-opt-{i}","Synthetic","14","device","adb") for i in range(count)]
        registry.sync_android_devices("node",devices)
        for device in devices:
            queue.enqueue("probe",{},job_key=device.id,target_platform="android",target_id=device.id)
        self.assertEqual(len(CentralScheduler(queue).assign_batch(count)),count)
        return DispatchOutbox(queue)

    def test_outbox_batch_uses_two_transactions_and_never_holds_one_during_publish(self):
        outbox = self.prepare_outbox()
        active=[0]
        def begin(_conn): active[0]+=1
        def end(_conn): active[0]-=1
        for name, callback in [("begin",begin),("commit",end),("rollback",end)]:
            event.listen(self.database.engine,name,callback)
        publisher=Mock()
        publisher.publish.side_effect=lambda *_args:self.assertEqual(active[0],0)
        try:
            with patch.object(self.database,"connect",wraps=self.database.connect) as connections:
                self.assertEqual(outbox.publish_batch(publisher,"publisher"),4)
            self.assertEqual(connections.call_count,2)
        finally:
            for name, callback in [("begin",begin),("commit",end),("rollback",end)]:
                event.remove(self.database.engine,name,callback)
        with self.database.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM execution_dispatch_outbox WHERE status='published'").fetchone()[0],4)

    def test_retrying_confirmation_transaction_does_not_republish_messages(self):
        outbox = self.prepare_outbox()
        original=self.database.connect
        attempts=[]
        @contextmanager
        def flaky():
            attempts.append(1)
            with original() as conn:
                if len(attempts)==2:
                    raise OperationalError("record",{},MysqlOperationalError(1213,"deadlock"))
                yield conn
        outbox.database=SimpleNamespace(dialect="mysql",connect=flaky)
        publisher=Mock()
        with patch("app.storage.transaction_retry.time.sleep"):
            self.assertEqual(outbox.publish_batch(publisher,"publisher"),4)
        self.assertEqual(publisher.publish.call_count,4)
        self.assertEqual(len(attempts),3)
        self.assertEqual(outbox.transaction_retry_counts,{"_record_publish_results":1})

    def test_batch_confirmation_does_not_overwrite_a_newer_attempt_with_same_owner(self):
        outbox = self.prepare_outbox()
        items=outbox.claim_many("publisher")
        changed=items[1]["id"]
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_dispatch_outbox SET attempt=attempt+1 WHERE id=?",(changed,))
        self.assertEqual(outbox._publish_claimed(items,Mock(),"publisher"),4)
        with self.database.connect() as conn:
            rows=conn.execute("SELECT id,status FROM execution_dispatch_outbox").fetchall()
        self.assertEqual({row["status"] for row in rows if row["id"]==changed},{"publishing"})
        self.assertEqual({row["status"] for row in rows if row["id"]!=changed},{"published"})

    def test_consumer_acks_a_committed_batch_with_one_cumulative_frame(self):
        consumer=PerformanceConsumer(self.store,"unused",batch_size=3)
        connection=Mock()
        channel=connection.channel.return_value
        messages=[message(index) for index in (1,2,3)]
        channel.consume.return_value=iter((SimpleNamespace(delivery_tag=index),None,
            json.dumps(dict(kind=kind,payload=payload.model_dump())).encode())
            for index,(kind,payload) in enumerate(messages,1))
        def ack(tag, *, multiple):
            self.assertEqual((tag,multiple),(3,True))
            self.assertEqual(self.store.worker_delivery_status("session")["streams"][0]["persisted_batches"],3)
            consumer.stop_event.set()
        channel.basic_ack.side_effect=ack
        with patch("app.services.performance_mq.connect",return_value=connection):
            consumer._run()
        channel.basic_ack.assert_called_once_with(3,multiple=True)

    def test_attached_spool_uses_existing_wal_without_schema_writes(self):
        path=self.root/"设备 缓冲"/"spool.db"
        owner=PerformanceSpool(path)
        queries=[]
        original=sqlite3.connect
        def connect(*args,**kwargs):
            connection=original(*args,**kwargs)
            connection.set_trace_callback(queries.append)
            return connection
        with patch("app.services.performance_delivery.sqlite3.connect",side_effect=connect):
            attached=PerformanceSpool(path,initialize=False)
        self.assertFalse(any(sql.startswith(("CREATE ","INSERT ","PRAGMA journal_mode=")) for sql in queries))
        attached.append("one",dict(kind="unit"))
        self.assertEqual(owner.status()["pending"],1)
        owner.confirmed("one")
        self.assertEqual(attached.status()["pending_bytes"],0)

    def test_attached_spool_never_creates_missing_or_replacement_database(self):
        path=self.root/"missing.db"
        with self.assertRaises(FileNotFoundError): PerformanceSpool(path,initialize=False)
        self.assertFalse(path.exists())
        PerformanceSpool(path)
        attached=PerformanceSpool(path,initialize=False)
        path.unlink()
        with self.assertRaises(sqlite3.OperationalError): attached.status()
        self.assertFalse(path.exists())

    def test_scalar_occupancy_preserves_separate_coordinator_slots(self):
        queue=PersistentExecutionQueue(self.database,enqueue_mode="scheduler")
        registry=ExecutionNodeRegistry(self.database)
        registry.register("node",max_concurrency=3,capabilities={"execution_kinds":["probe"],
            "coordinator_kinds":["parent"],"coordinator_slots":1})
        registry.sync_android_devices("node",[AndroidDevice(f"demo-coord-{i}","S","14","device","adb") for i in range(2)])
        for i in range(2):
            queue.enqueue("parent",{},job_key=f"parent-{i}",priority=100,target_platform="analysis",target_id=f"parent-resource-{i}")
            queue.enqueue("probe",{},job_key=f"child-{i}",target_platform="android",target_id=f"demo-coord-{i}")
        assigned=CentralScheduler(queue).assign_batch(4)
        self.assertEqual(sorted(job["kind"] for job in assigned),["parent","probe","probe"])


class ConsumerGroupTests(unittest.TestCase):
    def test_group_has_distinct_health_paths_and_does_not_mask_unhealthy_child(self):
        with tempfile.TemporaryDirectory() as root:
            group=PerformanceConsumerGroup(root,2)
            self.assertNotEqual(group.children[0].health_path,group.children[1].health_path)
            for i,child in enumerate(group.children):
                child.status=Mock(return_value=dict(mode="process",healthy=i==0,restarts=i,last_error=""))
            self.assertFalse(group.status()["healthy"])
            self.assertEqual(group.status()["healthy_processes"],1)
            group.children[1].status.return_value["healthy"]=True
            self.assertTrue(group.status()["healthy"])

    def test_group_signals_all_children_and_attempts_all_stops_after_one_failure(self):
        group=PerformanceConsumerGroup("unused",3)
        group.children=[Mock(),Mock(),Mock()]
        def fail():
            self.assertTrue(all(child.stop_event.set.called for child in group.children))
            raise RuntimeError("stuck")
        group.children[-1].stop.side_effect=fail
        with self.assertRaisesRegex(RuntimeError,"not stopped"): group.stop()
        self.assertTrue(all(child.stop.called for child in group.children))

    def test_group_rolls_back_already_started_children_on_start_failure(self):
        group=PerformanceConsumerGroup("unused",3)
        group.children=[Mock(),Mock(),Mock()]
        group.children[1].start.side_effect=RuntimeError("start failed")
        with self.assertRaisesRegex(RuntimeError,"start failed"): group.start()
        group.children[0].stop.assert_called_once()
        group.children[2].start.assert_not_called()

    def test_single_process_default_and_explicit_count_validation(self):
        with patch.dict("os.environ",{"LYRA_PERFORMANCE_CONSUMER_PROCESSES":"1"}):
            self.assertIsInstance(consumer_process_service("unused"),PerformanceConsumerProcess)
        with patch.dict("os.environ",{"LYRA_PERFORMANCE_CONSUMER_PROCESSES":"2"}):
            self.assertIsInstance(consumer_process_service("unused"),PerformanceConsumerGroup)
        for value in ("0","9","bad"):
            with self.subTest(value=value),patch.dict("os.environ",{"LYRA_PERFORMANCE_CONSUMER_PROCESSES":value}):
                with self.assertRaises(ValueError): consumer_process_service("unused")


if __name__=="__main__":
    unittest.main()
