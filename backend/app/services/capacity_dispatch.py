"""Experimental dispatch transports for capacity comparisons, not production outbox wiring."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import queue
import threading
from typing import Any

import pika


@dataclass(frozen=True)
class Delivery:
    node_id: str
    job_id: str
    tag: int = 0


class DirectIdDispatch:
    """Diagnostic control: isolate primary-key lookup from broker overhead."""
    def __init__(self, node_ids: list[str]):
        self.pending: dict[str, queue.Queue] = {node: queue.Queue() for node in node_ids}
        self.lock = threading.Lock()
        self.counters: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()

    def _count(self, key: str, amount: int = 1) -> None:
        with self.lock:
            self.counters[key] += amount

    def publish(self, node_id: str, job_id: str) -> None:
        self.pending[node_id].put(Delivery(node_id, job_id))
        self._count("published")

    def close_publisher(self) -> None:
        pass

    def start(self) -> None:
        pass

    def get(self, node_id: str) -> Delivery | None:
        try:
            delivery = self.pending[node_id].get(timeout=0.1)
        except queue.Empty:
            return None
        self._count("delivered")
        return delivery

    def finish(self, delivery: Delivery, *, requeue: bool) -> None:
        if requeue:
            self.pending[delivery.node_id].put(delivery)
        self._count("requeued" if requeue else "acknowledged")

    def stats(self) -> dict[str, Any]:
        with self.lock:
            return {"counters": dict(self.counters), "errors": dict(self.errors)}

    def close(self) -> None:
        pass


class RabbitMqDispatch(DirectIdDispatch):
    """One I/O connection per node; ACK only after the worker's DB terminal commit.

    Publishers and consumer channels are always used on their owner threads.
    Callers must persist jobs before publishing and reconcile queued DB jobs on
    restart. This experiment does not implement a transactional outbox.
    """
    def __init__(self, broker_url: str, node_ids: list[str], *, prefix: str, prefetch: int):
        super().__init__(node_ids)
        if not prefix.startswith("capacity-"):
            raise ValueError("Benchmark queues require a capacity- namespace")
        self.broker_url = broker_url
        self.queues = {node: f"{prefix}.{node}" for node in node_ids}
        self.prefetch = prefetch
        self.publisher = threading.local()
        self.consumers: dict[str, tuple[Any, Any]] = {}
        self.threads: list[threading.Thread] = []
        self.ready = {node: threading.Event() for node in node_ids}
        connection = self._connect()
        try:
            channel = connection.channel()
            for name in self.queues.values():
                channel.queue_declare(queue=name, durable=True, arguments={"x-queue-type": "classic"})
        finally:
            connection.close()

    def _connect(self):
        parameters = pika.URLParameters(self.broker_url)
        parameters.heartbeat = 60
        parameters.socket_timeout = 5
        parameters.stack_timeout = 10
        parameters.blocked_connection_timeout = 10
        return pika.BlockingConnection(parameters)

    def publish(self, node_id: str, job_id: str) -> None:
        if not hasattr(self.publisher, "channel"):
            connection = self._connect()
            channel = connection.channel()
            channel.confirm_delivery()
            self.publisher.connection = connection
            self.publisher.channel = channel
        self.publisher.channel.basic_publish(
            exchange="", routing_key=self.queues[node_id], body=job_id.encode("utf-8"), mandatory=True,
            properties=pika.BasicProperties(delivery_mode=2, content_type="text/plain", message_id=job_id),
        )
        self._count("published")

    def close_publisher(self) -> None:
        connection = getattr(self.publisher, "connection", None)
        if connection is not None:
            if connection.is_open:
                connection.close()
            del self.publisher.connection
            del self.publisher.channel

    def _consume(self, node_id: str) -> None:
        connection = None
        try:
            connection = self._connect()
            channel = connection.channel()
            channel.basic_qos(prefetch_count=self.prefetch)

            def received(_channel, method, _properties, body):
                delivery = Delivery(node_id, body.decode("utf-8"), method.delivery_tag)
                self.pending[node_id].put(delivery)
                if method.redelivered:
                    self._count("redelivered")

            channel.basic_consume(queue=self.queues[node_id], on_message_callback=received, auto_ack=False)
            self.consumers[node_id] = (connection, channel)
            self.ready[node_id].set()
            channel.start_consuming()
        except Exception as exc:
            with self.lock:
                self.errors[f"consumer:{type(exc).__name__}"] += 1
            self.ready[node_id].set()
        finally:
            if connection is not None and connection.is_open:
                connection.close()

    def start(self) -> None:
        for node_id in self.pending:
            self.ready[node_id].clear()
            thread = threading.Thread(target=self._consume, args=(node_id,), name=f"rabbit-{node_id}", daemon=True)
            self.threads.append(thread)
            thread.start()
        for ready in self.ready.values():
            if not ready.wait(15):
                raise RuntimeError("RabbitMQ consumer startup timed out")
        if self.stats()["errors"]:
            raise RuntimeError("RabbitMQ consumer startup failed")

    def finish(self, delivery: Delivery, *, requeue: bool) -> None:
        connection, channel = self.consumers[delivery.node_id]
        done = threading.Event()
        errors = []

        def acknowledge():
            try:
                if requeue:
                    channel.basic_nack(delivery_tag=delivery.tag, requeue=True)
                else:
                    channel.basic_ack(delivery_tag=delivery.tag)
                self._count("requeued" if requeue else "acknowledged")
            except Exception as exc:
                errors.append(exc)
            finally:
                done.set()

        connection.add_callback_threadsafe(acknowledge)
        if not done.wait(10):
            raise RuntimeError("RabbitMQ acknowledgement timed out")
        if errors:
            raise errors[0]

    def stop_consumers(self) -> None:
        for connection, channel in self.consumers.values():
            if connection.is_open:
                connection.add_callback_threadsafe(channel.stop_consuming)
        for thread in self.threads:
            thread.join(timeout=15)
            if thread.is_alive():
                raise RuntimeError("RabbitMQ consumer did not stop")
        self.threads.clear()
        self.consumers.clear()
        # Unacknowledged messages return to RabbitMQ when connections close.
        # Discard local delivery tags from those closed channels before restart.
        for pending in self.pending.values():
            while True:
                try:
                    pending.get_nowait()
                except queue.Empty:
                    break

    def close(self) -> None:
        self.close_publisher()
        self.stop_consumers()
        connection = self._connect()
        try:
            channel = connection.channel()
            for name in self.queues.values():
                channel.queue_delete(queue=name)
        finally:
            connection.close()
