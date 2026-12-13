"""Synthetic Android load against the real device registry and execution queue.

This measures the persistence/scheduling path in one process, not HTTP, ADB,
emulators, APK performance, or the capacity of a distributed deployment.
"""
from __future__ import annotations

import math
import threading
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from app.database import Database
from app.services.adb import AndroidDevice
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import ExecutionCancelled, ExecutionContext, ExecutionWorker, PersistentExecutionQueue
from app.services.capacity_dispatch import DirectIdDispatch, RabbitMqDispatch


@dataclass(frozen=True)
class CapacityConfig:
    devices: int = 10
    nodes: int = 2
    workers_per_node: int = 4
    jobs_per_device: int = 3
    job_seconds: float = 0.25
    result_bytes: int = 1024
    timeout_seconds: float = 120
    preload: bool = False
    dispatch: str = "poll"

    def __post_init__(self) -> None:
        if self.dispatch not in {"poll", "direct", "rabbitmq"}:
            raise ValueError("dispatch must be poll, direct or rabbitmq")
        for name in ("devices", "nodes", "workers_per_node", "jobs_per_device"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be positive")
        if self.result_bytes < 0:
            raise ValueError("result_bytes must be nonnegative")
        if not math.isfinite(self.job_seconds) or self.job_seconds < 0:
            raise ValueError("job_seconds must be finite and nonnegative")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")


def distribution(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        **{
            name: round(ordered[max(0, math.ceil(len(ordered) * p) - 1)], 3) if ordered else None
            for name, p in (("p50", 0.50), ("p95", 0.95), ("p99", 0.99), ("max", 1.0))
        },
    }


class _Timings:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.values: dict[str, list[float]] = defaultdict(list)
        self.errors: Counter[str] = Counter()

    def call(self, name, function, *args, **kwargs):
        started = time.perf_counter()
        try:
            return function(*args, **kwargs)
        except Exception as exc:
            original = getattr(exc, "orig", None)
            original_args = getattr(original, "args", ())
            code = f":{original_args[0]}" if original_args and isinstance(original_args[0], int) else ""
            with self.lock:
                self.errors[f"{name}:{type(exc).__name__}{code}"] += 1
            raise
        finally:
            with self.lock:
                self.values[name].append((time.perf_counter() - started) * 1000)


class _MeasuredQueue(PersistentExecutionQueue):
    def __init__(self, database: Database, timings: _Timings) -> None:
        super().__init__(database)
        self.timings = timings

    def claim(self, *args, **kwargs):
        return self.timings.call("claim", super().claim, *args, **kwargs)

    def complete(self, *args, **kwargs):
        return self.timings.call("result_commit", super().complete, *args, **kwargs)

    def heartbeat(self, *args, **kwargs):
        return self.timings.call("job_heartbeat", super().heartbeat, *args, **kwargs)


def run_capacity_stage(database: Database, config: CapacityConfig, *, broker_url: str | None = None) -> dict[str, Any]:
    """Run a burst and drain it; retain namespaced rows for offline inspection."""
    prefix = f"capacity-{uuid.uuid4().hex[:12]}"
    kind = f"{prefix}-job"
    timings = _Timings()
    if config.dispatch == "rabbitmq" and not broker_url:
        raise ValueError("RabbitMQ dispatch requires a broker URL")
    queue = _MeasuredQueue(database, timings)
    registry = ExecutionNodeRegistry(database)
    node_devices: dict[str, list[AndroidDevice]] = {}
    for index in range(min(config.nodes, config.devices)):
        node_id = f"{prefix}-node-{index}"
        timings.call("node_register", registry.register, node_id,
                     hostname="synthetic-capacity", capabilities={"android": True, "synthetic": True},
                     max_concurrency=config.workers_per_node)
        devices = [AndroidDevice(f"{prefix}-android-{i}", "Synthetic Android", "14", "device", "adb")
                   for i in range(index, config.devices, min(config.nodes, config.devices))]
        node_devices[node_id] = devices
        timings.call("device_sync", registry.sync_android_devices, node_id, devices)

    dispatcher = None
    if config.dispatch == "direct":
        dispatcher = DirectIdDispatch(list(node_devices))
    elif config.dispatch == "rabbitmq":
        dispatcher = timings.call("dispatch_setup", RabbitMqDispatch, broker_url, list(node_devices),
                                  prefix=prefix, prefetch=config.workers_per_node)

    state_lock = threading.Lock()
    active_devices: Counter[str] = Counter()
    active_nodes: Counter[str] = Counter()
    peak = 0
    handler_seconds = 0.0
    overlap_count = 0
    executions: Counter[str] = Counter()
    stop = threading.Event()
    interrupted = False
    started = time.perf_counter()
    deadline = started + config.timeout_seconds
    submitted = 0
    producer_done = threading.Event()
    result_data = "x" * config.result_bytes

    def execute(payload: dict, context: ExecutionContext) -> dict:
        nonlocal peak, overlap_count, handler_seconds
        handler_started = time.perf_counter()
        device_id, node_id = payload["device_id"], payload["node_id"]
        with state_lock:
            active_devices[device_id] += 1
            active_nodes[node_id] += 1
            executions[context.job_id] += 1
            overlap_count += int(active_devices[device_id] > 1)
            peak = max(peak, sum(active_nodes.values()))
        try:
            context.raise_if_cancelled()
            if stop.wait(config.job_seconds):
                raise ExecutionCancelled("Capacity stage stopped")
            context.raise_if_cancelled()
            return {"synthetic": True, "device_id": device_id, "data": result_data}
        finally:
            with state_lock:
                handler_seconds += time.perf_counter() - handler_started
                active_devices[device_id] -= 1
                active_nodes[node_id] -= 1

    def worker_loop(worker: ExecutionWorker) -> None:
        while not stop.is_set():
            delivery = None
            try:
                if dispatcher is not None:
                    delivery = dispatcher.get(worker.node_id)
                    if delivery is None:
                        continue
                    worker.run_once(job_id=delivery.job_id)
                elif not worker.run_once():
                    stop.wait(worker.poll_interval_seconds)
            except Exception:
                # Record DB/lease failures without silently losing worker capacity.
                with timings.lock:
                    timings.errors["worker_loop"] += 1
                stop.wait(0.05)
            finally:
                if delivery is not None:
                    try:
                        current = timings.call("dispatch_terminal_check", queue.get, delivery.job_id)
                        requeue = current is not None and current["status"] in {"queued", "running"}
                        if requeue:
                            stop.wait(0.02)
                        timings.call("dispatch_ack", dispatcher.finish, delivery, requeue=requeue)
                    except Exception:
                        with timings.lock:
                            timings.errors["dispatch_finish"] += 1

    def maintain_nodes() -> None:
        while not stop.wait(10):
            for node_id, devices in node_devices.items():
                try:
                    with state_lock:
                        count = active_nodes[node_id]
                    timings.call("node_heartbeat", registry.heartbeat, node_id, active_jobs=count)
                    timings.call("device_sync", registry.sync_android_devices, node_id, devices)
                except Exception:
                    continue  # The timing registry records failures.

    def produce() -> None:
        nonlocal submitted
        try:
            # Round robin avoids exhausting one device's jobs before discovering others.
            for iteration in range(config.jobs_per_device):
                for node_id, devices in node_devices.items():
                    for device in devices:
                        if stop.is_set() or time.perf_counter() >= deadline:
                            return
                        try:
                            job = timings.call("enqueue", queue.enqueue, kind,
                                         {"device_id": device.id, "node_id": node_id},
                                         job_key=f"{device.id}-{iteration}",
                                         target_platform="android", target_id=device.id)
                            submitted += 1
                            if dispatcher is not None:
                                timings.call("dispatch_publish", dispatcher.publish, node_id, job["id"])
                        except Exception:
                            continue
        finally:
            if dispatcher is not None:
                dispatcher.close_publisher()
            producer_done.set()

    worker_count = len(node_devices) * config.workers_per_node
    workers = []
    for node_id in node_devices:
        for index in range(config.workers_per_node):
            worker = ExecutionWorker(queue, worker_id=f"{node_id}-worker-{index}", node_id=node_id)
            worker.register(kind, execute)
            workers.append(worker)

    def counts() -> Counter:
        with database.connect() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS n FROM execution_jobs WHERE kind = ? GROUP BY status",
                                (kind,)).fetchall()
        return Counter({row["status"]: int(row["n"]) for row in rows})

    timed_out = False
    preload_seconds = 0.0
    if config.preload:
        produce()
        preload_seconds = time.perf_counter() - started
        started = time.perf_counter()
        deadline = started + config.timeout_seconds
    workload_started_at = datetime.now(timezone.utc)
    try:
        if dispatcher is not None:
            dispatcher.start()
        with ThreadPoolExecutor(max_workers=worker_count + 2, thread_name_prefix=prefix) as pool:
            futures = [pool.submit(worker_loop, worker) for worker in workers]
            futures.append(pool.submit(maintain_nodes))
            if not config.preload:
                futures.append(pool.submit(produce))
            try:
                while time.perf_counter() < deadline:
                    try:
                        current = timings.call("status_poll", counts)
                        if dispatcher is not None and dispatcher.stats()["errors"]:
                            break
                        if producer_done.is_set() and current["queued"] + current["running"] == 0:
                            stats = dispatcher.stats()["counters"] if dispatcher is not None else {}
                            if dispatcher is None or stats.get("acknowledged", 0) >= stats.get("published", 0):
                                break
                    except Exception:
                        pass
                    stop.wait(0.1)
                else:
                    timed_out = True
            except KeyboardInterrupt:
                interrupted = True
            finally:
                stop.set()
            for future in futures:
                future.result()
    finally:
        if dispatcher is not None:
            dispatcher.close()
        for node_id in node_devices:
            timings.call("node_offline", registry.heartbeat, node_id, status="offline")

    elapsed = time.perf_counter() - started
    with database.connect() as conn:
        rows = conn.execute("SELECT * FROM execution_jobs WHERE kind = ?", (kind,)).fetchall()
    final_counts = Counter(row["status"] for row in rows)

    def durations(begin: str, end: str) -> list[float]:
        return [(datetime.fromisoformat(row[end]) - datetime.fromisoformat(row[begin])).total_seconds() * 1000
                for row in rows if row[begin] and row[end]]

    dispatch_waits = [
        (datetime.fromisoformat(row["started_at"]) - max(datetime.fromisoformat(row["created_at"]), workload_started_at)).total_seconds() * 1000
        for row in rows if row["started_at"]
    ]

    expected = config.devices * config.jobs_per_device
    duplicate_executions = sum(max(0, n - 1) for n in executions.values())
    dispatch_stats = dispatcher.stats() if dispatcher is not None else {}
    dispatch_ok = not dispatch_stats or (
        not dispatch_stats["errors"]
        and dispatch_stats["counters"].get("published", 0) >= submitted
        and dispatch_stats["counters"].get("acknowledged", 0) == dispatch_stats["counters"].get("published", 0)
    )
    passed = (final_counts["passed"] == expected and not timings.errors and not overlap_count
              and not duplicate_executions and not timed_out and not interrupted and dispatch_ok)
    return {
        "run_id": prefix, "scope": "single_process_registry_queue_result_persistence",
        "backend": database.dialect, "config": asdict(config), "passed": passed,
        "timed_out": timed_out, "interrupted": interrupted,
        "expected_jobs": expected, "submitted_jobs": submitted,
        "statuses": dict(final_counts), "elapsed_seconds": round(elapsed, 3),
        "workload_mode": "preloaded_drain" if config.preload else "concurrent_submit_and_drain",
        "preload_seconds": round(preload_seconds, 3),
        "submission_and_execution_seconds": round(preload_seconds + elapsed, 3),
        "including_submission_jobs_per_second": round(final_counts["passed"] / max(preload_seconds + elapsed, 1e-9), 3),
        "completed_jobs_per_second": round(final_counts["passed"] / max(elapsed, 1e-9), 3),
        "worker_slots": worker_count,
        "theoretical_active_limit": sum(min(len(devices), config.workers_per_node) for devices in node_devices.values()),
        "peak_active_handlers": peak, "device_overlap_violations": overlap_count,
        "average_active_handlers": round(handler_seconds / max(elapsed, 1e-9), 3),
        "slot_utilization_rate": round(handler_seconds / max(elapsed * worker_count, 1e-9), 4),
        "duplicate_executions": duplicate_executions,
        "queue_wait_ms": distribution(durations("created_at", "started_at")),
        "dispatch_wait_ms": distribution(dispatch_waits),
        "end_to_end_ms": distribution(durations("created_at", "finished_at")),
        "operations_ms": {key: distribution(value) for key, value in timings.values.items()},
        "operation_errors": dict(timings.errors),
        "transaction_retries": queue.transaction_retry_counts,
        "registry_transaction_retries": registry.transaction_retry_counts,
        "dispatch_stats": dispatch_stats,
    }
