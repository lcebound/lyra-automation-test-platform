from __future__ import annotations

import os

os.environ.setdefault("LYRA_PROCESS_ROLE", "worker")

from app.main import (
    adb_service,
    artifact_root,
    ci_pipeline_service,
    create_execution_worker,
    create_node_runtime,
    execution_dispatch_mode,
    execution_node_id,
    execution_node_registry,
    execution_queue,
    load_testing_service,
)
from app.services.execution_nodes import ExecutionMaintenanceMonitor, ExecutionNodeMonitor


def main() -> None:
    if execution_dispatch_mode == "central":
        runtime = create_node_runtime(max(1, min(int(os.getenv("LYRA_EXTERNAL_WORKERS", "2")), 1024)))
        runtime.start()
        try:
            runtime.stop_event.wait()
        except KeyboardInterrupt:
            pass
        finally:
            runtime.stop()
        return
    execution_queue.recover_expired()
    ci_pipeline_service.reconcile_execution_jobs()
    load_testing_service.reconcile_execution_jobs()
    worker_count = max(2, min(int(os.getenv("LYRA_EXTERNAL_WORKERS", "2")), 64))
    monitor = ExecutionNodeMonitor(
        execution_node_registry,
        adb_service,
        node_id=execution_node_id,
        max_concurrency=worker_count,
        artifact_root=artifact_root,
    )
    monitor.start()
    maintenance = ExecutionMaintenanceMonitor(
        execution_queue.recover_expired,
        [
            execution_queue.reconcile_assignments,
            ci_pipeline_service.reconcile_execution_jobs,
            load_testing_service.reconcile_execution_jobs,
        ],
    )
    maintenance.start()
    coordinator_count = max(
        1,
        min(int(os.getenv("LYRA_COORDINATOR_WORKERS", "1")), worker_count - 1),
    )
    workers = [
        create_execution_worker(
            node_id=execution_node_id, worker_role="coordinator"
        )
        for _ in range(coordinator_count)
    ] + [
        create_execution_worker(node_id=execution_node_id, worker_role="executor")
        for _ in range(worker_count - coordinator_count)
    ]
    for worker in workers[1:]:
        worker.start_background()
    try:
        workers[0].run_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for worker in workers:
            worker.stop()
        maintenance.stop()
        monitor.stop()


if __name__ == "__main__":
    main()
