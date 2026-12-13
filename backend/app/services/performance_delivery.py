"""Durable node telemetry spool. Child workers never open a broker connection."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time

from app.services.telemetry import measure_stage, runtime_metrics

LOGGER = logging.getLogger(__name__)
_sample_sink = None  # A supervised worker executes exactly one job per process.
MAX_MESSAGE_BYTES = 512 * 1024


def broker_url():
    return (os.getenv("LYRA_PERFORMANCE_BROKER_URL", "").strip()
            or os.getenv("LYRA_EXECUTION_BROKER_URL", "").strip()
            or os.getenv("AGENT_BROKER_URL", "").strip())


def enabled():
    mode = os.getenv("LYRA_PERFORMANCE_TRANSPORT", "auto").strip().lower()
    if mode not in {"auto", "mq", "direct"}:
        raise ValueError("LYRA_PERFORMANCE_TRANSPORT must be auto, mq or direct")
    if mode == "mq" and not broker_url():
        raise ValueError("MQ performance delivery requires a broker URL")
    return mode == "mq" or (mode == "auto" and bool(broker_url()))


def spool_path(identity):
    # This must be local disk, not the shared artifact mount.
    base = Path(os.getenv("LYRA_PERFORMANCE_SPOOL_ROOT", "").strip() or
                str(Path(__file__).resolve().parents[3] / "data" / "performance_spool"))
    return base / (hashlib.sha256(identity.encode()).hexdigest()[:24] + ".sqlite3")


class PerformanceSpool:
    def __init__(self, path, *, max_bytes=None, initialize=True):
        self.path = Path(path)
        self.initialize = initialize
        self.max_bytes = int(max_bytes or os.getenv("LYRA_PERFORMANCE_SPOOL_MAX_BYTES", str(256 * 1024 * 1024)))
        if self.max_bytes <= 0:
            raise ValueError("Performance spool byte limit must be positive")
        if not initialize:
            if not self.path.is_file():
                raise FileNotFoundError("The owning node must initialize its telemetry spool before spawning workers")
            with self.connect() as conn:
                if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    raise RuntimeError("The owning node telemetry spool must use WAL")
                conn.execute("SELECT id,body,created FROM pending LIMIT 0")
                if conn.execute("SELECT bytes FROM counters WHERE id=1").fetchone() is None:
                    raise RuntimeError("The owning node telemetry spool is not initialized")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY, body BLOB NOT NULL, created REAL NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS counters (id INTEGER PRIMARY KEY CHECK(id=1), bytes INTEGER NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO counters VALUES (1, 0)")

    @contextmanager
    def connect(self):
        # Attached workers fail closed if the node's file disappears; they must
        # never silently create a new empty database or contend on schema DDL.
        target = self.path if self.initialize else self.path.resolve().as_uri() + "?mode=rw"
        conn = sqlite3.connect(target, timeout=10, uri=not self.initialize)
        try:
            conn.execute("PRAGMA synchronous=FULL")
            with conn:
                yield conn
        finally:
            conn.close()

    def append(self, message_id, envelope):
        self.append_many([(message_id, envelope)])

    def append_many(self, messages):
        """Accept a bounded group atomically; return only after durable commit."""
        rows = {}
        for message_id, envelope in messages:
            if len(rows) >= 128 and message_id not in rows:
                raise ValueError("At most 128 performance messages per spool transaction")
            body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            if len(body) > MAX_MESSAGE_BYTES:
                raise ValueError("Performance message exceeds 512 KiB; split the batch")
            rows.setdefault(message_id, body)
        if not rows:
            return
        with measure_stage("spool_append"), self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in rows)
            existing = {row[0] for row in conn.execute(
                f"SELECT id FROM pending WHERE id IN ({placeholders})", list(rows))}
            new = [(key, body, time.time()) for key, body in rows.items() if key not in existing]
            if not new:
                return
            size = conn.execute("SELECT bytes FROM counters WHERE id=1").fetchone()[0]
            added = sum(len(body) for _, body, _ in new)
            if size + added > self.max_bytes:
                raise BufferError("Performance spool is full; telemetry was not accepted")
            conn.executemany("INSERT INTO pending VALUES (?, ?, ?)", new)
            conn.execute("UPDATE counters SET bytes=bytes+? WHERE id=1", (added,))
        runtime_metrics.increment("lyra_performance_spooled_messages_total", len(new))

    def peek(self):
        rows = self.peek_many(1)
        return rows[0] if rows else None

    def peek_many(self, limit=50):
        with self.connect() as conn:
            return conn.execute("SELECT id, body FROM pending ORDER BY rowid LIMIT ?", (limit,)).fetchall()

    def confirmed(self, message_id):
        self.confirmed_many([message_id])

    def confirmed_many(self, message_ids):
        ids = list(dict.fromkeys(message_ids))
        if not ids:
            return
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in ids)
            size = conn.execute(f"SELECT COALESCE(SUM(length(body)),0) FROM pending WHERE id IN ({placeholders})", ids).fetchone()[0]
            conn.execute(f"DELETE FROM pending WHERE id IN ({placeholders})", ids)
            conn.execute("UPDATE counters SET bytes=bytes-? WHERE id=1", (size,))

    def status(self):
        with self.connect() as conn:
            count, oldest = conn.execute("SELECT COUNT(*), MIN(created) FROM pending").fetchone()
            size = conn.execute("SELECT bytes FROM counters WHERE id=1").fetchone()[0]
        return dict(pending=count, pending_bytes=size, max_bytes=self.max_bytes,
                    utilization=size / self.max_bytes,
                    oldest_age_seconds=max(0, time.time()-oldest) if oldest else 0)

    def accept_batch(self, batch):
        key = json.dumps([batch.session_id, batch.device_id, batch.batch_time_us], separators=(",", ":"))
        self.append(hashlib.sha256(key.encode()).hexdigest(),
                    {"kind": "perf_batch", "payload": batch.model_dump(exclude_none=True)})
        return {"accepted": True, "delivery": "local_spool", "persisted": False,
                "session_id": batch.session_id, "frame_count": len(batch.frames)}


class PublishBatchError(RuntimeError):
    """Contains a protocol error code, never a broker URL or message body."""


class SpoolPublisher:
    def __init__(self, spool, url, *, mode=None):
        self.spool, self.url = spool, url
        self.mode = (mode or os.getenv("LYRA_PERFORMANCE_PUBLISH_MODE", "async")).strip().lower()
        if self.mode not in {"async", "serial"}:
            raise ValueError("LYRA_PERFORMANCE_PUBLISH_MODE must be async or serial")
        self.window = int(os.getenv("LYRA_PERFORMANCE_PUBLISH_WINDOW", "32"))
        self.confirm_timeout = float(os.getenv("LYRA_PERFORMANCE_CONFIRM_TIMEOUT_SECONDS", "15"))
        if not 1 <= self.window <= 128 or not 1 <= self.confirm_timeout <= 30:
            raise ValueError("Publish window must be 1..128 and confirmation timeout 1..30 seconds")
        self.stop_event = threading.Event()
        self.thread = None
        self.last_error = ""
        self._publisher = None
        self._shutdown_error = None

    def _run(self):
        from app.services.performance_mq import PerformancePublisher
        from app.services.performance_publisher import AsyncPerformancePublisher
        publisher = (AsyncPerformancePublisher(self.url, window=self.window, timeout=self.confirm_timeout)
                     if self.mode == "async" else PerformancePublisher(self.url))
        self._publisher = publisher
        try:
            while not self.stop_event.is_set():
                try:
                    rows = self.spool.peek_many()
                    if not rows:
                        # Keep the long-lived connection's heartbeat serviced while idle.
                        publisher.idle()
                        self.stop_event.wait(.05)
                        continue
                    confirmed = []
                    try:
                        if self.mode == "async":
                            result = publisher.publish_batch(rows, stop_event=self.stop_event)
                            confirmed.extend(result.confirmed)
                            if result.error and not (result.error == "Stopped" and self.stop_event.is_set()):
                                raise PublishBatchError(result.error)
                        else:
                            for message_id, body in rows:
                                if self.stop_event.is_set():
                                    break
                                publisher.publish(body, message_id)
                                confirmed.append(message_id)
                    finally:
                        # Amortize local fsync/connection cost. A failure in the
                        # middle retains every message without a broker confirm.
                        self.spool.confirmed_many(confirmed)
                    self.last_error = ""
                except Exception as exc:
                    self.last_error = str(exc) if isinstance(exc, PublishBatchError) else type(exc).__name__
                    LOGGER.warning("Performance publish failed; keeping local data (%s)", self.last_error)
                    publisher.close()
                    self.stop_event.wait(1)
        finally:
            try:
                publisher.close()
            except Exception as exc:
                self._shutdown_error = exc
                self.last_error = "PublisherShutdownError"

    def status(self):
        return dict(mode=self.mode, window=self.window if self.mode == "async" else 1,
            confirm_timeout_seconds=self.confirm_timeout if self.mode == "async" else None, last_error=self.last_error,
            thread_alive=bool(self.thread and self.thread.is_alive()),
            transport=self._publisher.status() if self._publisher is not None else None)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        if self._shutdown_error is not None:
            raise RuntimeError("Previous publisher transport did not stop") from self._shutdown_error
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="performance-publisher", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=35)
            if self.thread.is_alive():
                raise RuntimeError("Performance publisher has not stopped")
        if self._shutdown_error is not None:
            raise RuntimeError("Performance publisher transport did not stop") from self._shutdown_error


class WorkerSampleSink:
    def __init__(self, spool, job, node_id, device_id):
        self.spool, self.job, self.node_id, self.device_id = spool, job, node_id, device_id
        payload = job["payload"]
        self.session_id = str((payload.get("run") or {}).get("id") or payload.get("run_id") or job["id"])
        self.stream_id = f"{job['id']}:{job['fencing_token']}"
        self.sequence = 0
        self.closed = False
        self.lock = threading.Lock()

    def _message(self, samples, seq, final=False):
        records = [asdict(sample) for sample in samples]
        metadata = [{key: value for key, value in vars(sample).items() if key not in record}
                    for sample, record in zip(samples, records)]
        payload = dict(stream_id=self.stream_id, session_id=self.session_id, job_id=self.job["id"],
                       node_id=self.node_id, device_id=self.device_id or "host", sequence=seq,
                       samples=records, is_final=final, sample_metadata=metadata,
                       expected_batches=seq - 1 if final else None)
        key = hashlib.sha256(f"{self.stream_id}:{seq}".encode()).hexdigest()
        return key, {"kind": "worker_samples", "payload": payload}

    def emit(self, samples):
        with self.lock:
            if self.closed:
                raise RuntimeError("Performance stream has already ended")
            # Group only already-collected samples. There is no extra timer or
            # acknowledgement before disk commit, and failed groups use no IDs.
            for start in range(0, len(samples), 50 * 128):
                group = samples[start:start + 50 * 128]
                messages = [self._message(group[offset:offset+50], self.sequence + index + 1)
                            for index, offset in enumerate(range(0, len(group), 50))]
                self.spool.append_many(messages)
                self.sequence += len(messages)

    def finish(self):
        with self.lock:
            if not self.closed:
                self.spool.append(*self._message([], self.sequence + 1, final=True))
                self.sequence += 1
                self.closed = True


@contextmanager
def worker_sample_delivery(job, node_id, device_id):
    global _sample_sink
    path = os.getenv("LYRA_PERFORMANCE_SPOOL_PATH", "")
    sink = WorkerSampleSink(PerformanceSpool(path, initialize=False), job, node_id, device_id) if path else None
    previous, _sample_sink = _sample_sink, sink
    try:
        yield
    finally:
        _sample_sink = previous
        if sink:
            sink.finish()  # Missing marker after a crash means an incomplete stream.


def emit_samples(samples):
    sink = _sample_sink
    if sink is not None and samples:
        sink.emit(samples)
    return samples
