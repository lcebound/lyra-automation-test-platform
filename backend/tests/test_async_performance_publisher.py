"""Protocol callback tests with a local fake IO loop, never a network broker."""
import heapq
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pika

from app.services.performance_delivery import PerformanceSpool, SpoolPublisher
from app.services.performance_publisher import AsyncPerformancePublisher, PublishResult


class FakeLoop:
    def __init__(self):
        self.condition = threading.Condition()
        self.tasks = []
        self.sequence = 0
        self.stopped = False
        self.closed = False

    def call_later(self, delay, callback):
        with self.condition:
            if self.closed:
                raise RuntimeError("loop closed")
            self.sequence += 1
            heapq.heappush(self.tasks, (time.monotonic() + delay, self.sequence, callback))
            self.condition.notify_all()

    def add_callback_threadsafe(self, callback):
        self.call_later(0, callback)

    def start(self):
        while True:
            with self.condition:
                if self.stopped:
                    return
                if not self.tasks:
                    self.condition.wait(.05)
                    continue
                delay = self.tasks[0][0] - time.monotonic()
                if delay > 0:
                    self.condition.wait(delay)
                    continue
                callback = heapq.heappop(self.tasks)[2]
            callback()

    def stop(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self.tasks.clear()


class FakeChannel:
    def __init__(self, connection):
        self.connection = connection
        self.records = []
        self.declarations = []
        self.confirm_callback = self.return_callback = self.close_callback = None

    def add_on_close_callback(self, callback):
        self.close_callback = callback

    def add_on_return_callback(self, callback):
        self.return_callback = callback

    def _declare(self, name, callback, arguments):
        self.declarations.append((name, arguments))
        self.connection.ioloop.call_later(0, lambda: callback(None))

    def exchange_declare(self, callback, **arguments):
        self._declare("exchange_declare", callback, arguments)

    def queue_declare(self, callback, **arguments):
        self._declare("queue_declare", callback, arguments)

    def queue_bind(self, callback, **arguments):
        self._declare("queue_bind", callback, arguments)

    def confirm_delivery(self, ack_nack_callback, callback):
        self.confirm_callback = ack_nack_callback
        self.connection.ioloop.call_later(0, lambda: callback(None))

    def basic_publish(self, **arguments):
        self.records.append(arguments)
        self.connection.factory.behavior(self, len(self.records))

    def confirm(self, tag, *, multiple=False, nack=False, after=None):
        method = pika.spec.Basic.Nack(delivery_tag=tag, multiple=multiple) if nack else pika.spec.Basic.Ack(
            delivery_tag=tag, multiple=multiple)
        def deliver():
            self.confirm_callback(SimpleNamespace(method=method))
            if after:
                after()
        self.connection.ioloop.call_later(0, deliver)

    def returned(self, index):
        arguments = self.records[index - 1]
        self.connection.ioloop.call_later(0, lambda: self.return_callback(self, None,
            arguments["properties"], arguments["body"]))


class FakeConnection:
    def __init__(self, factory, parameters, on_open_callback, on_open_error_callback, on_close_callback):
        self.factory, self.parameters = factory, parameters
        self.ioloop = FakeLoop()
        self.is_open = False
        self.is_closed = False
        self.is_closing = False
        self.channel_object = FakeChannel(self)
        self.on_close_callback = on_close_callback
        self.blocked_callback = self.unblocked_callback = None
        self.heartbeats = 0
        factory.connections.append(self)
        def opened():
            if factory.open_error:
                self.is_closed = True
                on_open_error_callback(self, factory.open_error)
            else:
                self.is_open = True
                on_open_callback(self)
                self._heartbeat()
        self.ioloop.call_later(0, opened)

    def _heartbeat(self):
        self.heartbeats += 1
        if self.factory.on_heartbeat:
            self.factory.on_heartbeat(self)
        if self.is_open:
            self.ioloop.call_later(.01, self._heartbeat)

    def add_on_connection_blocked_callback(self, callback):
        self.blocked_callback = callback

    def add_on_connection_unblocked_callback(self, callback):
        self.unblocked_callback = callback

    def channel(self, on_open_callback):
        if self.factory.initially_blocked:
            self.ioloop.call_later(0, lambda: self.blocked_callback(self, None))
            def unblock():
                self.factory.blocked_record_count = len(self.channel_object.records)
                self.unblocked_callback(self, None)
            self.ioloop.call_later(.03, unblock)
        self.ioloop.call_later(0, lambda: on_open_callback(self.channel_object))

    def disconnect(self):
        self.is_open = False
        self.is_closed = True
        self.on_close_callback(self, ConnectionResetError())

    def close(self):
        self.is_open = False
        self.is_closing = True
        def closed():
            self.is_closed = True
            self.is_closing = False
            self.on_close_callback(self, pika.exceptions.ConnectionClosedByClient(200, "closed"))
        self.ioloop.call_later(0, closed)


class FakeBroker:
    def __init__(self):
        self.connections = []
        self.behavior = lambda channel, tag: channel.confirm(tag)
        self.open_error = None
        self.initially_blocked = False
        self.blocked_record_count = None
        self.on_heartbeat = None

    def connect(self, *args, **kwargs):
        return FakeConnection(self, *args, **kwargs)


class AsyncPerformancePublisherTests(unittest.TestCase):
    def setUp(self):
        self.broker = FakeBroker()
        self.patch = patch("app.services.performance_publisher.pika.SelectConnection", side_effect=self.broker.connect)
        self.patch.start()
        self.publishers = []

    def tearDown(self):
        try:
            for publisher in self.publishers:
                publisher.close()
                self.assertFalse(publisher.status()["io_thread_alive"])
            self.assertTrue(all(connection.ioloop.closed for connection in self.broker.connections))
        finally:
            self.patch.stop()

    def publisher(self, **kwargs):
        publisher = AsyncPerformancePublisher("amqp://guest:guest@127.0.0.1/%2F", **kwargs)
        self.publishers.append(publisher)
        return publisher

    @staticmethod
    def rows(count=3):
        return [(str(index), b"{}") for index in range(count)]

    def test_fills_bounded_window_before_waiting_for_confirms(self):
        publisher = self.publisher(window=2)
        peak = []
        def publish(channel, tag):
            peak.append(publisher.status()["in_flight"])
            if tag == 2:
                channel.confirm(2, multiple=True)
            elif tag == 3:
                channel.confirm(3)
        self.broker.behavior = publish
        result = publisher.publish_batch(self.rows())
        self.assertEqual(result.confirmed, ("0", "1", "2"))
        self.assertEqual(result.error, "")
        self.assertEqual(max(peak), 2)

    def test_out_of_order_confirms_report_exact_message_ids(self):
        def publish(channel, tag):
            if tag == 3:
                for delivery_tag in (2, 1, 3):
                    channel.confirm(delivery_tag)
        self.broker.behavior = publish
        publisher = self.publisher(window=3)
        result = publisher.publish_batch(self.rows())
        self.assertEqual(result.confirmed, ("1", "0", "2"))
        self.assertEqual(publisher.status()["confirmed"], 3)

    def test_cumulative_ack_settles_all_outstanding_messages(self):
        self.broker.behavior = lambda channel, tag: channel.confirm(3, multiple=True) if tag == 3 else None
        result = self.publisher().publish_batch(self.rows())
        self.assertEqual(result.confirmed, ("0", "1", "2"))

    def test_nack_keeps_nonprefix_unconfirmed_messages(self):
        def publish(channel, tag):
            if tag == 3:
                channel.confirm(2)
                channel.confirm(3, multiple=True, nack=True)
        self.broker.behavior = publish
        publisher = self.publisher()
        result = publisher.publish_batch(self.rows())
        self.assertEqual(result.confirmed, ("1",))
        self.assertEqual(result.error, "Nack")
        self.assertEqual(publisher.status()["nacked"], 2)

    def test_mandatory_return_followed_by_ack_is_never_confirmed(self):
        def publish(channel, tag):
            if tag == 2:
                channel.confirm(1)
                channel.returned(2)
                channel.confirm(2)
        self.broker.behavior = publish
        publisher = self.publisher()
        result = publisher.publish_batch(self.rows(2))
        self.assertEqual(result.confirmed, ("0",))
        self.assertEqual(result.error, "Returned")
        self.assertEqual(publisher.status()["returned"], 1)

    def test_connection_loss_preserves_acknowledged_subset_only(self):
        def publish(channel, tag):
            if tag == 3:
                channel.confirm(2)
                channel.connection.ioloop.call_later(0, channel.connection.disconnect)
        self.broker.behavior = publish
        result = self.publisher().publish_batch(self.rows())
        self.assertEqual(result.confirmed, ("1",))
        self.assertEqual(result.error, "ConnectionResetError")

    def test_publish_exception_does_not_claim_unsent_message_confirmed(self):
        def publish(channel, tag):
            if tag == 1:
                channel.confirm(tag)
            else:
                raise ConnectionError("transport failed")
        self.broker.behavior = publish
        result = self.publisher(window=1).publish_batch(self.rows())
        self.assertEqual(result.confirmed, ("0",))
        self.assertEqual(result.error, "ConnectionError")

    def test_timeout_preserves_all_unconfirmed_and_bounds_number_sent(self):
        self.broker.behavior = lambda _channel, _tag: None
        publisher = self.publisher(window=2, timeout=1)
        result = publisher.publish_batch(self.rows())
        self.assertEqual(result.confirmed, ())
        self.assertEqual(result.error, "ConfirmTimeout")
        self.assertEqual(len(self.broker.connections[0].channel_object.records), 2)
        self.assertEqual(publisher.status()["timeouts"], 1)

    def test_preexisting_stop_does_not_create_connection(self):
        stop = threading.Event()
        stop.set()
        result = self.publisher().publish_batch(self.rows(), stop_event=stop)
        self.assertEqual(result.error, "Stopped")
        self.assertEqual(self.broker.connections, [])

    def test_stop_during_batch_preserves_unconfirmed_data(self):
        stop = threading.Event()
        self.broker.behavior = lambda _channel, _tag: stop.set()
        result = self.publisher(window=1).publish_batch(self.rows(), stop_event=stop)
        self.assertEqual(result.error, "Stopped")
        self.assertEqual(result.confirmed, ())

    def test_reuses_connection_and_keeps_sequence_numbers_across_batches(self):
        publisher = self.publisher()
        self.assertFalse(publisher.publish_batch(self.rows(2)).error)
        self.assertFalse(publisher.publish_batch([("third", b"{}")]).error)
        self.assertEqual(len(self.broker.connections), 1)
        self.assertEqual(publisher.status()["confirmed"], 3)

    def test_old_channel_ack_cannot_confirm_new_connection_message(self):
        def publish(channel, tag):
            if len(self.broker.connections) == 1:
                channel.connection.ioloop.call_later(0, channel.connection.disconnect)
            else:
                old = self.broker.connections[0].channel_object
                frame = SimpleNamespace(method=pika.spec.Basic.Ack(delivery_tag=1))
                channel.connection.ioloop.call_later(0, lambda: old.confirm_callback(frame))
                channel.confirm(tag, nack=True)
        self.broker.behavior = publish
        publisher = self.publisher()
        self.assertEqual(publisher.publish_batch(self.rows(1)).error, "ConnectionResetError")
        result = publisher.publish_batch(self.rows(1))
        self.assertEqual(result.confirmed, ())
        self.assertEqual(result.error, "Nack")
        self.assertEqual(publisher.status()["connection_attempts"], 2)

    def test_broker_blocking_pauses_sending_until_unblocked(self):
        self.broker.initially_blocked = True
        result = self.publisher().publish_batch(self.rows())
        self.assertFalse(result.error)
        self.assertEqual(self.broker.blocked_record_count, 0)

    def test_open_error_is_redacted_to_exception_type(self):
        self.broker.open_error = ConnectionError("amqp://private:password@broker/")
        publisher = self.publisher()
        result = publisher.publish_batch(self.rows())
        self.assertEqual(result.error, "ConnectionError")
        self.assertNotIn("password", str(publisher.status()))

    def test_unknown_confirmation_does_not_delete_any_message(self):
        self.broker.behavior = lambda channel, _tag: channel.confirm(999)
        result = self.publisher().publish_batch(self.rows(1))
        self.assertEqual(result.error, "UnknownConfirm")
        self.assertEqual(result.confirmed, ())

    def test_duplicate_confirmation_is_not_counted_twice(self):
        def publish(channel, tag):
            channel.confirm(tag)
            if tag == 1:
                channel.confirm(tag)
        self.broker.behavior = publish
        publisher = self.publisher()
        result = publisher.publish_batch(self.rows(2))
        self.assertEqual(result.confirmed, ("0", "1"))
        self.assertEqual(publisher.status()["confirmed"], 2)

    def test_declares_existing_topology_and_persistent_mandatory_messages(self):
        self.publisher().publish_batch(self.rows(1))
        channel = self.broker.connections[0].channel_object
        self.assertEqual([name for name, _args in channel.declarations],
            ["exchange_declare", "queue_declare", "queue_bind", "queue_declare"])
        self.assertEqual(channel.records[0]["properties"].delivery_mode, 2)
        self.assertEqual(channel.records[0]["properties"].message_id, "0")
        self.assertTrue(channel.records[0]["mandatory"])

    def test_rejects_invalid_window_timeout_and_batches_before_network(self):
        for args in (dict(window=0), dict(window=129), dict(window=True), dict(timeout=float("nan"))):
            with self.assertRaises(ValueError):
                self.publisher(**args)
        publisher = self.publisher()
        for rows in (self.rows(129), [("a", b"{}"), ("a", b"{}")], [("a", "text")]):
            with self.assertRaises(ValueError):
                publisher.publish_batch(rows)
        self.assertEqual(self.broker.connections, [])

    def test_publish_mode_and_bounds_are_validated_without_starting_services(self):
        for values in ({"LYRA_PERFORMANCE_PUBLISH_MODE": "unknown"},
                       {"LYRA_PERFORMANCE_PUBLISH_WINDOW": "129"},
                       {"LYRA_PERFORMANCE_CONFIRM_TIMEOUT_SECONDS": "nan"}):
            with patch.dict("os.environ", values), self.assertRaises(ValueError):
                SpoolPublisher(None, "unused")
        serial = SpoolPublisher(None, "unused", mode="serial")
        self.assertEqual(serial.status()["window"], 1)

    def test_spool_deletes_only_confirmed_nonprefix_subset(self):
        with tempfile.TemporaryDirectory() as folder:
            spool = PerformanceSpool(Path(folder) / "spool.db")
            for index in range(3):
                spool.append(str(index), dict(n=index))
            service = SpoolPublisher(spool, "amqp://guest:guest@127.0.0.1/%2F", mode="async")
            def publish(channel, tag):
                if tag == 3:
                    channel.confirm(2)
                    channel.confirm(3, multiple=True, nack=True, after=service.stop_event.set)
            self.broker.behavior = publish
            service.start()
            service.thread.join(3)
            service.stop()
            self.assertEqual([row[0] for row in spool.peek_many()], ["0", "2"])
            self.assertEqual(service.status()["last_error"], "Nack")

    def test_io_loop_keeps_running_during_local_sqlite_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            spool = PerformanceSpool(Path(folder) / "spool.db")
            spool.append("one", dict(n=1))
            service = SpoolPublisher(spool, "amqp://guest:guest@127.0.0.1/%2F", mode="async")
            deleting, observed = threading.Event(), threading.Event()
            def heartbeat(_connection):
                if deleting.is_set():
                    observed.set()
            self.broker.on_heartbeat = heartbeat
            original = spool.confirmed_many
            def delete(ids):
                deleting.set()
                if not observed.wait(2):
                    raise AssertionError("IO loop stopped during SQLite work")
                original(ids)
                service.stop_event.set()
            with patch.object(spool, "confirmed_many", side_effect=delete):
                service.start()
                service.thread.join(3)
                service.stop()
            self.assertTrue(observed.is_set())
            self.assertEqual(spool.status()["pending"], 0)

    def test_failed_local_delete_keeps_broker_confirmed_records_for_safe_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            spool = PerformanceSpool(Path(folder) / "spool.db")
            spool.append("one", dict(n=1))
            service = SpoolPublisher(spool, "amqp://guest:guest@127.0.0.1/%2F", mode="async")
            def fail(_ids):
                service.stop_event.set()
                raise OSError("local commit failed")
            with patch.object(spool, "confirmed_many", side_effect=fail):
                service.start()
                service.thread.join(3)
                service.stop()
            self.assertEqual(spool.status()["pending"], 1)
            self.assertEqual(service.status()["transport"]["confirmed"], 1)

    def test_stuck_io_shutdown_refuses_a_second_connection(self):
        publisher = self.publisher()
        thread = Mock()
        thread.is_alive.return_value = True
        publisher._thread = thread
        with self.assertRaises(RuntimeError):
            publisher.close()
        with self.assertRaises(RuntimeError):
            publisher.publish_batch(self.rows(1))
        self.assertEqual(thread.join.call_count, 1)
        self.assertEqual(self.broker.connections, [])
        thread.is_alive.return_value = False
        publisher.close()

    def test_spool_stop_reports_transport_shutdown_error(self):
        with tempfile.TemporaryDirectory() as folder:
            spool = PerformanceSpool(Path(folder) / "spool.db")
            spool.append("one", dict(n=1))
            service = SpoolPublisher(spool, "unused", mode="async")
            publisher = Mock()
            def publish(*_args, **_kwargs):
                service.stop_event.set()
                return PublishResult(("one",))
            publisher.publish_batch.side_effect = publish
            publisher.close.side_effect = RuntimeError("shutdown failed")
            with patch("app.services.performance_publisher.AsyncPerformancePublisher", return_value=publisher):
                service.start()
                service.thread.join(3)
                with self.assertRaisesRegex(RuntimeError, "transport did not stop"):
                    service.stop()
                with self.assertRaisesRegex(RuntimeError, "Previous publisher"):
                    service.start()
            self.assertEqual(service.last_error, "PublisherShutdownError")


if __name__ == "__main__":
    unittest.main()
