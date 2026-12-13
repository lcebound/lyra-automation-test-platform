"""Subprocess fixture: real durable takeover/heartbeat with a bounded demo workload."""
import json
import os
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.database import Database
from app.device_worker import execute_one
from app.services.device_access import DeviceGateway
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue

message = json.loads(sys.stdin.readline())
database = Database(Path(os.environ["CENTRAL_TEST_DB_PATH"]), os.environ["DATABASE_URL"])
queue = PersistentExecutionQueue(database)
worker = ExecutionWorker(queue, node_id=os.environ["LYRA_NODE_ID"], worker_id=f"fixture-{uuid.uuid4()}")


def work(payload, context):
    deadline = time.monotonic() + payload.get("seconds", 0.2)
    while time.monotonic() < deadline:
        context.raise_if_cancelled()
        time.sleep(0.02)
    return {"fixture": True, "worker_pid": os.getpid()}


worker.register("probe", work)
execute_one(worker, message, DeviceGateway(queue, worker.node_id, None), device_id=os.getenv("LYRA_BOUND_ANDROID"))
database.engine.dispose()
