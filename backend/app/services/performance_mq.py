"""Separate telemetry queue: confirmed publishing, batched commits, then ACK."""
from __future__ import annotations

import json
import logging
import threading
import time

import pika
from pydantic import BaseModel, Field, model_validator

from app.services.execution_broker import connect
from app.services.performance import PerformanceSample
from app.services.performance_delivery import MAX_MESSAGE_BYTES
from app.services.performance_ingest import InvalidPerformanceStream, PerfBatch
from app.services.telemetry import measure_stage, runtime_metrics

LOGGER = logging.getLogger(__name__)
QUEUE = "lyra.performance.v1"
INVALID = "lyra.performance.invalid.v1"


class WorkerSamples(BaseModel):
    stream_id: str = Field(min_length=1, max_length=255)
    session_id: str = Field(min_length=1, max_length=255)
    job_id: str = Field(min_length=1, max_length=255)
    node_id: str = Field(min_length=1, max_length=255)
    device_id: str = Field(min_length=1, max_length=255)
    sequence: int = Field(ge=1, le=2147483647)
    samples: list[PerformanceSample] = Field(default_factory=list, max_length=50)
    sample_metadata: list[dict] = Field(default_factory=list, max_length=50)
    is_final: bool = False
    expected_batches: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_manifest(self):
        if self.sample_metadata and len(self.sample_metadata) != len(self.samples):
            raise ValueError("Sample metadata must match the sample count")
        if any(set(metadata).intersection(PerformanceSample.__dataclass_fields__) for metadata in self.sample_metadata):
            raise ValueError("Sample metadata cannot overwrite measured values")
        if any(key.startswith("_") for metadata in self.sample_metadata for key in metadata):
            raise ValueError("Private sample metadata keys are not accepted")
        if self.is_final:
            if self.samples or self.expected_batches != self.sequence - 1:
                raise ValueError("Final marker must declare the preceding batch count")
        elif not self.samples or self.expected_batches is not None:
            raise ValueError("Data batch requires samples and cannot declare completion")
        return self


def validate_envelope(body):
    if len(body) > MAX_MESSAGE_BYTES:
        raise ValueError("Performance message too large")
    envelope = json.loads(body)
    if not isinstance(envelope, dict):
        raise ValueError("Expected performance envelope object")
    kind = envelope["kind"]
    if kind == "perf_batch":
        payload = PerfBatch.model_validate(envelope["payload"])
    elif kind == "worker_samples":
        payload = WorkerSamples.model_validate(envelope["payload"])
    else:
        raise ValueError("Unknown performance message kind")
    # Reject non-finite floats before a poison message enters a DB transaction.
    json.dumps(payload.model_dump(), allow_nan=False)
    return kind, payload


def topology_declarations():
    return [
        ("exchange_declare", dict(exchange=INVALID, exchange_type="fanout", durable=True)),
        ("queue_declare", dict(queue=INVALID, durable=True,
                              arguments={"x-max-length-bytes": 64 * 1024 * 1024})),
        ("queue_bind", dict(queue=INVALID, exchange=INVALID)),
        ("queue_declare", dict(queue=QUEUE, durable=True, arguments={
            "x-queue-type": "classic", "x-dead-letter-exchange": INVALID,
            "x-max-length-bytes": 512 * 1024 * 1024, "x-overflow": "reject-publish"})),
    ]


def declare(channel):
    for operation, arguments in topology_declarations():
        getattr(channel, operation)(**arguments)


class PerformancePublisher:
    def __init__(self, url):
        self.url, self.connection, self.channel = url, None, None

    def publish(self, body, message_id):
        if self.connection is None or not self.connection.is_open:
            self.connection = connect(self.url, heartbeat=10)
            self.channel = self.connection.channel()
            declare(self.channel)
            self.channel.confirm_delivery()
        with measure_stage("performance_publish_confirm"):
            self.channel.basic_publish(exchange="", routing_key=QUEUE, body=body, mandatory=True,
                properties=pika.BasicProperties(delivery_mode=2, content_type="application/json", message_id=message_id))

    def idle(self):
        if self.connection is not None and self.connection.is_open:
            self.connection.process_data_events(time_limit=0)

    def status(self):
        return dict(mode="serial", connected=bool(self.connection and self.connection.is_open), in_flight=0)

    def close(self):
        if self.connection is not None and self.connection.is_open:
            try:
                self.connection.close()
            except pika.exceptions.AMQPError:
                pass
        self.connection = self.channel = None


class PerformanceConsumer:
    def __init__(self, store, url, *, batch_size=100, flush_seconds=.2):
        self.store, self.url = store, url
        self.batch_size, self.flush_seconds = batch_size, flush_seconds
        self.stop_event = threading.Event()
        self.thread = None
        self.committed = self.invalid = 0
        self.last_error = ""
        self.connected = False
        self.last_commit_at = self.last_received_at = None
        self.pending_messages = 0
        self.pending_since = None
        self.last_commit_seconds = 0.0

    def status(self):
        return dict(connected=self.connected, committed_messages=self.committed,
                    invalid_messages=self.invalid, last_error=self.last_error,
                    last_commit_at=self.last_commit_at, last_received_at=self.last_received_at,
                    pending_messages=self.pending_messages,
                    pending_age_seconds=max(0, time.monotonic() - self.pending_since) if self.pending_since is not None else 0,
                    last_commit_seconds=self.last_commit_seconds,
                    pipeline_stages=runtime_metrics.stage_summary(),
                    thread_alive=bool(self.thread and self.thread.is_alive()))

    def _run(self):
        while not self.stop_event.is_set():
            connection = None
            try:
                connection = connect(self.url, heartbeat=10)
                channel = connection.channel()
                declare(channel)
                channel.basic_qos(prefetch_count=self.batch_size)
                self.connected = True
                self.last_error = ""
                pending, flushed_at = [], time.monotonic()

                def flush():
                    nonlocal flushed_at
                    def commit(items):
                        began = time.monotonic()
                        self.store.ingest_many([payload for _tag, payload in items])
                        self.last_commit_seconds = time.monotonic()-began
                        self.last_commit_at = time.time()
                        runtime_metrics.observe("lyra_performance_commit_seconds", self.last_commit_seconds)
                        runtime_metrics.observe("lyra_pipeline_stage_seconds", self.last_commit_seconds,
                                                stage="performance_db_commit", outcome="ok")
                        runtime_metrics.increment("lyra_performance_committed_messages_total", len(items))
                        # Commit returns before any ACK. Redelivery after an ACK
                        # failure is safe because both tables have unique identities.
                        # This channel has one ordered consumer; all earlier
                        # deliveries are committed or already rejected. Settle
                        # the committed prefix with one frame, never future tags.
                        channel.basic_ack(items[-1][0], multiple=True)
                        self.committed += len(items)
                    if pending:
                        try:
                            commit(pending)
                        except InvalidPerformanceStream:
                            # The batch transaction rolled back. Isolate only
                            # semantic conflicts, never discard DB/network errors.
                            for item in pending:
                                try:
                                    commit([item])
                                except InvalidPerformanceStream:
                                    channel.basic_reject(item[0], requeue=False)
                                    self.invalid += 1
                                    runtime_metrics.increment("lyra_performance_invalid_messages_total")
                        pending.clear()
                        self.pending_messages = 0
                        self.pending_since = None
                    flushed_at = time.monotonic()

                for method, _properties, body in channel.consume(QUEUE, inactivity_timeout=.1, auto_ack=False):
                    if method:
                        self.last_received_at = time.time()
                        try:
                            payload = validate_envelope(body)
                        except (ValueError, TypeError, KeyError):
                            self.invalid += 1
                            runtime_metrics.increment("lyra_performance_invalid_messages_total")
                            channel.basic_reject(method.delivery_tag, requeue=False)
                        else:
                            pending.append((method.delivery_tag, payload))
                            self.pending_messages = len(pending)
                            if self.pending_since is None:
                                self.pending_since = time.monotonic()
                    if len(pending) >= self.batch_size or time.monotonic()-flushed_at >= self.flush_seconds:
                        flush()
                        self.last_error = ""
                    if self.stop_event.is_set():
                        flush()
                        break
                channel.cancel()
            except Exception as exc:
                self.last_error = type(exc).__name__
                runtime_metrics.increment("lyra_performance_consumer_retries_total")
                LOGGER.warning("Performance consumer retrying; uncommitted messages remain unacked (%s)", self.last_error)
                self.stop_event.wait(1)
            finally:
                self.connected = False
                self.pending_messages = 0
                self.pending_since = None
                if connection is not None and connection.is_open:
                    try:
                        connection.close()
                    except pika.exceptions.AMQPError:
                        pass

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="performance-consumer", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=35)
            if self.thread.is_alive():
                raise RuntimeError("Performance consumer has not stopped")
