"""Bounded streaming publisher confirms; disk operations stay off the IO loop."""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
import queue
import threading
import time

import pika

from app.services.execution_broker import connection_parameters
from app.services.performance_delivery import MAX_MESSAGE_BYTES
from app.services.performance_mq import QUEUE, topology_declarations
from app.services.telemetry import runtime_metrics


@dataclass(frozen=True)
class PublishResult:
    confirmed: tuple[str, ...]
    error: str = ""


@dataclass
class _Batch:
    rows: tuple
    deadline: float
    future: Future = field(default_factory=Future)
    confirmed: list = field(default_factory=list)
    todo: deque = field(init=False)

    def __post_init__(self):
        self.todo = deque(self.rows)


class AsyncPerformancePublisher:
    """One IO thread and connection per spool publisher, never per device.

    A caller submits one bounded batch and receives its exact confirmed IDs,
    including on failure. Callbacks never read/write SQLite. All protocol state
    is guarded because a caller can cancel while an ACK callback is running.
    """

    def __init__(self, url, *, window=32, timeout=15.0):
        if type(window) is not int or not 1 <= window <= 128:
            raise ValueError("Publish window must be between 1 and 128")
        if not 1 <= timeout <= 30:
            raise ValueError("Publish timeout must be between 1 and 30 seconds")
        self.url, self.window, self.timeout = url, window, float(timeout)
        self._guard = threading.RLock()
        self._calls = threading.Lock()
        self._stop = threading.Event()
        self._commands = queue.Queue(maxsize=1)
        self._thread = self._connection = self._channel = self._batch = None
        self._pending = {}
        self._sequence = 0
        self._ready = self._blocked = self._pumping = False
        self._last_error = ""
        self._close_failed = False
        self._confirmed = self._nacked = self._returned = self._timeouts = self._attempts = 0

    def publish_batch(self, rows, *, stop_event=None):
        rows = tuple(rows)
        if len(rows) > 128 or len({key for key, _body in rows}) != len(rows):
            raise ValueError("Publish at most 128 unique messages per batch")
        if any(not isinstance(key, str) or not 1 <= len(key) <= 255 or not isinstance(body, bytes)
               or len(body) > MAX_MESSAGE_BYTES for key, body in rows):
            raise ValueError("Invalid performance message ID or body")
        if not rows:
            return PublishResult(())
        if stop_event is not None and stop_event.is_set():
            return PublishResult((), "Stopped")
        with self._calls:
            if self._thread and (not self._thread.is_alive() or self._stop.is_set()):
                self.close()
            batch = _Batch(rows, time.monotonic() + self.timeout)
            with self._guard:
                if self._thread is not None and self._stop.is_set():
                    return PublishResult((), self._last_error or "ConnectionClosed")
                self._commands.put_nowait(batch)
                if self._thread is None:
                    self._stop.clear()
                    self._last_error = ""
                    self._thread = threading.Thread(target=self._run, name="performance-publish-io", daemon=True)
                    self._thread.start()
                else:
                    connection = self._connection
                    if connection is not None:
                        connection.ioloop.add_callback_threadsafe(self._advance)
            while True:
                try:
                    return batch.future.result(timeout=.05)
                except FutureTimeout:
                    reason = ("Stopped" if self._stop.is_set() or stop_event is not None and stop_event.is_set()
                              else "ConfirmTimeout" if time.monotonic() >= batch.deadline else "")
                    if reason:
                        with self._guard:
                            if not batch.future.done():
                                self._fail(reason)

    def _run(self):
        connection = None
        try:
            with self._guard:
                self._attempts += 1
                self._sequence = 0
                self._pending.clear()
                self._ready = self._blocked = False
            connection = pika.SelectConnection(connection_parameters(self.url, heartbeat=10),
                on_open_callback=self._on_open, on_open_error_callback=self._on_open_error,
                on_close_callback=self._on_close)
            self._connection = connection
            connection.ioloop.call_later(0, self._tick)
            connection.ioloop.start()
        except Exception as exc:
            self._fail(type(exc).__name__)
        finally:
            self._fail(self._last_error or "ConnectionClosed")
            with self._guard:
                self._ready = False
                self._pending.clear()
                self._channel = None
            if connection is not None:
                connection.ioloop.close()

    def _finish(self, batch, error=""):
        # Called with _guard held. Positive IDs are immutable after completion.
        if batch is not None and not batch.future.done():
            batch.future.set_result(PublishResult(tuple(batch.confirmed), error))
        if self._batch is batch:
            self._batch = None

    def _fail(self, reason):
        with self._guard:
            first = not self._stop.is_set()
            self._last_error = self._last_error or reason
            if first and reason == "ConfirmTimeout":
                self._timeouts += 1
            self._stop.set()
            self._finish(self._batch, reason)
            while True:
                try:
                    self._finish(self._commands.get_nowait(), reason)
                except queue.Empty:
                    break

    def _tick(self):
        self._advance()
        connection = self._connection
        if connection is None:
            return
        if self._stop.is_set():
            if not connection.is_closed and not connection.is_closing:
                connection.close()
            elif connection.is_closed:
                connection.ioloop.stop()
        else:
            connection.ioloop.call_later(.05, self._tick)

    def _advance(self):
        with self._guard:
            if self._stop.is_set():
                return
            if self._batch is None:
                try:
                    self._batch = self._commands.get_nowait()
                except queue.Empty:
                    return
                self._last_error = ""
            if time.monotonic() >= self._batch.deadline:
                self._fail("ConfirmTimeout")
                return
            self._pump()

    def _pump(self):
        if self._pumping or not self._ready or self._blocked or self._stop.is_set():
            return
        self._pumping = True
        try:
            batch = self._batch
            while batch is not None and self._batch is batch and batch.todo and len(self._pending) < self.window:
                key, body = batch.todo.popleft()
                self._sequence += 1
                self._pending[self._sequence] = (key, time.monotonic())
                self._channel.basic_publish(exchange="", routing_key=QUEUE, body=body, mandatory=True,
                    properties=pika.BasicProperties(delivery_mode=2, content_type="application/json", message_id=key))
        except Exception as exc:
            self._fail(type(exc).__name__)
        finally:
            self._pumping = False

    def _on_open(self, connection):
        if connection is not self._connection or self._stop.is_set():
            return
        connection.add_on_connection_blocked_callback(self._on_blocked)
        connection.add_on_connection_unblocked_callback(self._on_unblocked)
        connection.channel(on_open_callback=self._on_channel)

    def _on_channel(self, channel):
        self._channel = channel
        channel.add_on_close_callback(self._on_channel_closed)
        channel.add_on_return_callback(self._on_return)
        self._declare_next(channel, 0)

    def _declare_next(self, channel, index):
        if channel is not self._channel or self._stop.is_set():
            return
        declarations = topology_declarations()
        if index == len(declarations):
            channel.confirm_delivery(lambda frame: self._on_confirmation(channel, frame),
                callback=lambda _frame: self._on_confirm_ready(channel))
            return
        operation, arguments = declarations[index]
        getattr(channel, operation)(callback=lambda _frame: self._declare_next(channel, index + 1), **arguments)

    def _on_confirm_ready(self, channel):
        with self._guard:
            if channel is self._channel and not self._stop.is_set():
                self._ready = True
                self._advance()

    def _on_confirmation(self, channel, frame):
        with self._guard:
            if channel is not self._channel or self._stop.is_set():
                return
            method = frame.method
            tag = method.delivery_tag
            if type(tag) is not int or tag < 0 or tag > self._sequence:
                self._fail("UnknownConfirm")
                return
            tags = ([seq for seq in self._pending if tag == 0 or seq <= tag] if method.multiple
                    else [tag] if tag in self._pending else [])
            if method.NAME == "Basic.Nack":
                self._nacked += len(tags)
                self._fail("Nack")
                return
            if method.NAME != "Basic.Ack":
                self._fail("UnknownConfirm")
                return
            batch = self._batch
            for seq in tags:
                key, sent_at = self._pending.pop(seq)
                if batch is None:
                    self._fail("UnknownConfirm")
                    return
                batch.confirmed.append(key)
                self._confirmed += 1
                runtime_metrics.observe("lyra_pipeline_stage_seconds", time.monotonic() - sent_at,
                    stage="performance_publish_confirm", outcome="ok")
            if batch is not None and not batch.todo and not self._pending:
                self._finish(batch)
            self._advance()

    def _on_return(self, channel, _method, _properties, _body):
        # RabbitMQ sends mandatory Return before Ack. Abort conservatively;
        # even a following positive ACK must not delete an unroutable message.
        if channel is self._channel:
            with self._guard:
                self._returned += 1
                self._fail("Returned")

    def _on_blocked(self, connection, _frame):
        if connection is self._connection:
            with self._guard:
                self._blocked = True

    def _on_unblocked(self, connection, _frame):
        if connection is self._connection:
            with self._guard:
                self._blocked = False
                self._advance()

    def _on_open_error(self, connection, error):
        if connection is self._connection:
            self._fail(type(error).__name__)
            connection.ioloop.stop()

    def _on_close(self, connection, reason):
        if connection is self._connection:
            self._fail(type(reason).__name__)
            connection.ioloop.stop()

    def _on_channel_closed(self, channel, reason):
        if channel is self._channel:
            self._fail(type(reason).__name__)

    def idle(self):
        # The dedicated IO loop keeps heartbeats alive during SQLite commits.
        pass

    def status(self):
        with self._guard:
            return dict(mode="async", window=self.window, in_flight=len(self._pending),
                connected=self._ready and not self._stop.is_set(), blocked=self._blocked,
                io_thread_alive=bool(self._thread and self._thread.is_alive()),
                confirmed=self._confirmed, nacked=self._nacked, returned=self._returned,
                timeouts=self._timeouts, connection_attempts=self._attempts, last_error=self._last_error)

    def close(self):
        self._fail("Stopped")
        thread = self._thread
        if thread is not None:
            if self._close_failed and thread.is_alive():
                raise RuntimeError("Performance publisher IO thread has not stopped")
            thread.join(timeout=25)
            if thread.is_alive():
                self._close_failed = True
                raise RuntimeError("Performance publisher IO thread has not stopped")
        self._close_failed = False
        self._thread = self._connection = self._channel = None
