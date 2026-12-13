"""Durable node queues with confirmed publishing and reconnecting consumers."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import queue
import threading

import pika


LOGGER = logging.getLogger(__name__)


def node_queue(node_id):
    return "lyra.execution.node." + hashlib.sha256(node_id.encode()).hexdigest()[:32]


def connection_parameters(url, *, heartbeat=60):
    params = pika.URLParameters(url)
    params.heartbeat = heartbeat
    params.socket_timeout = 5
    params.stack_timeout = 10
    params.blocked_connection_timeout = 10
    return params


def connect(url, *, heartbeat=60):
    return pika.BlockingConnection(connection_parameters(url, heartbeat=heartbeat))


def declare(channel, node_id):
    channel.exchange_declare(exchange="lyra.execution.invalid", exchange_type="fanout", durable=True)
    channel.queue_declare(queue="lyra.execution.invalid", durable=True)
    channel.queue_bind(queue="lyra.execution.invalid", exchange="lyra.execution.invalid")
    channel.queue_declare(queue=node_queue(node_id), durable=True,
                          arguments={"x-queue-type": "classic", "x-dead-letter-exchange": "lyra.execution.invalid"})


class ExecutionPublisher:
    def __init__(self, url):
        self.url = url
        self.connection = None
        self.channel = None
        self.declared = set()

    def publish(self, node_id, message, event_id):
        try:
            if self.connection is None or not self.connection.is_open:
                self.connection = connect(self.url)
                self.channel = self.connection.channel()
                self.channel.confirm_delivery()
                self.declared.clear()
            if node_id not in self.declared:
                declare(self.channel, node_id)
                self.declared.add(node_id)
            self.channel.basic_publish(exchange="", routing_key=node_queue(node_id),
                body=json.dumps(message).encode(), mandatory=True,
                properties=pika.BasicProperties(delivery_mode=2, content_type="application/json", message_id=event_id))
        except Exception:
            self.close()
            raise

    def close(self):
        if self.connection is not None and self.connection.is_open:
            try:
                self.connection.close()
            except pika.exceptions.AMQPError:
                pass
        self.connection = self.channel = None


@dataclass
class DispatchEnvelope:
    message: dict
    connection: object
    channel: object
    tag: int

    def finish(self, *, requeue=False):
        if not self.connection.is_open:
            return False  # Broker will redeliver; the next CAS is idempotent.
        done = threading.Event()

        def callback():
            try:
                if requeue:
                    self.channel.basic_nack(delivery_tag=self.tag, requeue=True)
                else:
                    self.channel.basic_ack(delivery_tag=self.tag)
            finally:
                done.set()

        try:
            self.connection.add_callback_threadsafe(callback)
            return done.wait(10)
        except pika.exceptions.AMQPError:
            return False


class NodeInbox:
    def __init__(self, url, node_id, prefetch):
        self.url, self.node_id, self.prefetch = url, node_id, prefetch
        self.pending = queue.Queue()
        self.stop_event = threading.Event()
        self.connection = self.channel = self.thread = None

    def _run(self):
        while not self.stop_event.is_set():
            connection = None
            try:
                connection = connect(self.url)
                channel = connection.channel()
                declare(channel, self.node_id)
                channel.basic_qos(prefetch_count=self.prefetch)
                self.connection, self.channel = connection, channel

                def receive(_channel, method, _properties, body):
                    try:
                        message = json.loads(body)
                        if (not isinstance(message, dict) or message.get("node_id") != self.node_id
                                or not isinstance(message.get("job_id"), str)
                                or not isinstance(message.get("assignment_version"), int)):
                            raise ValueError("Invalid execution assignment")
                    except (ValueError, TypeError):
                        channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
                        return
                    self.pending.put(DispatchEnvelope(message, connection, channel, method.delivery_tag))

                channel.basic_consume(queue=node_queue(self.node_id), on_message_callback=receive, auto_ack=False)
                channel.start_consuming()
            except Exception:
                if not self.stop_event.is_set():
                    LOGGER.warning("Execution broker connection lost; reconnecting", exc_info=True)
                    self.stop_event.wait(1)
            finally:
                if connection is not None and connection.is_open:
                    connection.close()

    def start(self):
        self.thread = threading.Thread(target=self._run, name=f"node-inbox-{self.node_id}", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.connection is not None and self.connection.is_open:
            try:
                self.connection.add_callback_threadsafe(self.channel.stop_consuming)
            except pika.exceptions.AMQPError:
                pass
        if self.thread:
            self.thread.join(timeout=15)
