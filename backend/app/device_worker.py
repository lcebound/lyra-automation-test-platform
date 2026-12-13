"""One short-lived, supervised execution process bound to one Android (or a host role)."""
from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from pathlib import Path

from app.services.device_access import DeviceGateway, configure_gateway, device_scope
from app.services.central_scheduler import CentralScheduler
from app.services.execution_queue import ExecutionCancelled, ExecutionContext, RetryableExecutionError
from app.services.telemetry import job_id_var, request_id_var, trace_id_var, runtime_metrics
from app.services.performance_delivery import worker_sample_delivery


def execute_one(worker, message, gateway, *, device_id=None):
    address, ticket = message.get("node_lease_address"), message.get("node_lease_ticket")
    if address or ticket:
        from app.services.node_leases import NodeLeaseClient
        if not address or not ticket:
            raise ValueError("Incomplete local lease bootstrap")
        worker.lease_renewal = NodeLeaseClient(address, ticket, message["assignment_version"]).renew
    scheduler = CentralScheduler(worker.queue)
    job = scheduler.accept(message, node_id=worker.node_id, worker_id=worker.worker_id, device_id=device_id)
    if job is None:
        return False
    lost, stop = threading.Event(), threading.Event()
    heartbeat = threading.Thread(target=worker._heartbeat_loop,
        args=(job["id"], job["fencing_token"], stop, lost), daemon=True)
    heartbeat.start()
    context = ExecutionContext(worker.queue, job["id"], worker.worker_id, job["fencing_token"], lost)
    tokens = [job_id_var.set(job["id"]), request_id_var.set(job["request_id"]), trace_id_var.set(job["trace_id"])]
    receipt = {"result": {}, "error": "", "retryable": False}
    try:
        with device_scope(gateway, job):
            try:
                with worker_sample_delivery(job, worker.node_id, device_id):
                    context.raise_if_cancelled()
                    receipt["result"] = worker._handlers[job["kind"]](job["payload"], context) or {}
            except RetryableExecutionError as exc:
                receipt.update(error=str(exc), retryable=True)
            except ExecutionCancelled as exc:
                receipt["error"] = str(exc)
            except Exception as exc:
                receipt["error"] = f"{type(exc).__name__}: {exc}"
        # The supervisor stops this process group, verifies device cleanup, then
        # atomically commits terminal state and releases resources. No ACK waits
        # for a potentially hours-long performance test.
        receipt["pipeline_stages"] = runtime_metrics.stage_summary()
        with worker.queue.database.connect() as conn:
            conn.execute("""UPDATE execution_jobs SET execution_receipt = ? WHERE id = ? AND status = 'running'
                AND lease_owner = ? AND fencing_token = ?""",
                (json.dumps(receipt, ensure_ascii=False), job["id"], worker.worker_id, job["fencing_token"]))
        return True
    finally:
        stop.set()
        heartbeat.join(timeout=5)
        job_id_var.reset(tokens[0])
        request_id_var.reset(tokens[1])
        trace_id_var.reset(tokens[2])


def create_device_execution_worker(message):
    """Build one handler without importing the API or restoring global history."""
    from app.database import Database
    from app.services.adb import AdbService
    from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue
    node_id = os.environ["LYRA_NODE_ID"]
    device = os.getenv("LYRA_BOUND_ANDROID") or None
    worker_id = f"{node_id}:android:{device or 'host'}:{uuid.uuid4().hex[:12]}"
    database = Database(Path(__file__).resolve().parents[2] / "data" / "platform.db", os.environ["DATABASE_URL"])
    # NodeRuntime has already migrated the shared database before spawning us.
    # Verify every required version; do not serialize hundreds of children on
    # MySQL's global schema migration lock or silently accept an old schema.
    database.require_current_schema()
    queue = PersistentExecutionQueue(database, enqueue_mode="scheduler")
    from app.services.worker_services import WorkerServices
    try:
        job = queue.get(message["job_id"])
        if not job:
            raise ValueError("Execution assignment no longer exists")
        adb = AdbService()
        worker = ExecutionWorker(queue, worker_id=worker_id, node_id=node_id)
        services = WorkerServices(database, queue, adb)
        worker.register(job["kind"], services.handler(job["kind"]))
        return worker, DeviceGateway(queue, node_id, adb.adb_path)
    except BaseException:
        database.engine.dispose()
        raise


def main():
    # The supervisor sends the assignment only after attaching this process to
    # its Windows kill-on-close Job Object.
    line = sys.stdin.readline()
    if not line:
        return 0
    message = json.loads(line)
    device = os.getenv("LYRA_BOUND_ANDROID") or None
    worker, gateway = create_device_execution_worker(message)
    configure_gateway(gateway)
    execute_one(worker, message, gateway, device_id=device)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
