from __future__ import annotations

from collections import Counter
from typing import Any

from app.database import Database, database_health
from app.services.artifact_storage import ArtifactStorage
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import PersistentExecutionQueue
from app.services.telemetry import runtime_metrics


def platform_readiness(
    database: Database,
    registry: ExecutionNodeRegistry,
    artifacts: ArtifactStorage,
    *,
    require_execution_node: bool,
) -> tuple[dict[str, Any], int]:
    checks: dict[str, Any] = {}
    try:
        checks["database"] = database_health(database.engine)
    except Exception as exc:
        checks["database"] = {"status": "error", "detail": str(exc)[:500]}
    try:
        checks["artifacts"] = artifacts.health()
    except Exception as exc:
        checks["artifacts"] = {"status": "error", "detail": str(exc)[:500]}
    try:
        nodes = registry.list_nodes()
        ready_nodes = [node for node in nodes if node.get("status") == "ready"]
        mismatched_artifact_nodes = [
            str(node.get("id"))
            for node in ready_nodes
            if (node.get("capabilities") or {}).get("artifact_root")
            and str((node.get("capabilities") or {}).get("artifact_root")) != str(artifacts.root)
        ]
        checks["execution_nodes"] = {
            "status": (
                "ok"
                if (ready_nodes or not require_execution_node) and not mismatched_artifact_nodes
                else "error"
            ),
            "ready": len(ready_nodes),
            "total": len(nodes),
            "required": require_execution_node,
            "artifact_root_mismatch": mismatched_artifact_nodes,
        }
    except Exception as exc:
        checks["execution_nodes"] = {"status": "error", "detail": str(exc)[:500]}
    ready = all(check.get("status") == "ok" for check in checks.values())
    return {"status": "ready" if ready else "not_ready", "checks": checks}, 200 if ready else 503


def prometheus_metrics(
    queue: PersistentExecutionQueue,
    registry: ExecutionNodeRegistry,
    artifacts: ArtifactStorage,
) -> str:
    queue_stats = queue.stats()
    nodes = registry.list_nodes()
    devices = registry.list_devices()
    artifact_health = artifacts.health()
    lines = [
        "# HELP lyra_execution_jobs Current execution jobs by status.",
        "# TYPE lyra_execution_jobs gauge",
    ]
    for status in ("queued", "running", "passed", "failed", "canceled"):
        value = int((queue_stats.get("counts") or {}).get(status, 0))
        lines.append(f'lyra_execution_jobs{{status="{status}"}} {value}')
    lines.extend(
        [
            "# HELP lyra_execution_recent_retry_attempts Retries in the latest terminal-job sample.",
            "# TYPE lyra_execution_recent_retry_attempts gauge",
            f"lyra_execution_recent_retry_attempts {int(queue_stats['recent_retry_attempts'])}",
            "# HELP lyra_execution_recent_terminal_sample_size Terminal jobs represented by duration metrics.",
            "# TYPE lyra_execution_recent_terminal_sample_size gauge",
            f"lyra_execution_recent_terminal_sample_size {int(queue_stats['recent_terminal_sample_size'])}",
            "# HELP lyra_execution_job_duration_seconds Job runtime totals and counts by terminal status.",
            "# TYPE lyra_execution_job_duration_seconds summary",
        ]
    )
    for status, aggregate in sorted((queue_stats.get("duration_by_status") or {}).items()):
        label = _label(str(status))
        lines.append(
            f'lyra_execution_job_duration_seconds_sum{{status="{label}"}} '
            f"{float(aggregate['sum_seconds'])}"
        )
        lines.append(
            f'lyra_execution_job_duration_seconds_count{{status="{label}"}} '
            f"{int(aggregate['count'])}"
        )
    lines.extend(
        [
            "# HELP lyra_execution_jobs_completed_5m Queue throughput over the latest five minutes.",
            "# TYPE lyra_execution_jobs_completed_5m gauge",
        ]
    )
    for status in ("passed", "failed", "canceled"):
        value = int((queue_stats.get("completed_last_5m") or {}).get(status, 0))
        lines.append(f'lyra_execution_jobs_completed_5m{{status="{status}"}} {value}')
    lines.extend(
        [
            "# HELP lyra_execution_queue_oldest_age_seconds Age of the oldest queued job.",
            "# TYPE lyra_execution_queue_oldest_age_seconds gauge",
            f"lyra_execution_queue_oldest_age_seconds {float(queue_stats['oldest_queued_age_seconds'])}",
            "# HELP lyra_execution_waiting_node_assignment Jobs waiting for node assignment.",
            "# TYPE lyra_execution_waiting_node_assignment gauge",
            f"lyra_execution_waiting_node_assignment {int(queue_stats['waiting_for_node_assignment'])}",
            "# HELP lyra_execution_expired_leases Running jobs with an expired lease.",
            "# TYPE lyra_execution_expired_leases gauge",
            f"lyra_execution_expired_leases {int(queue_stats['expired_running_leases'])}",
        ]
    )
    node_counts = Counter(str(node.get("status") or "unknown") for node in nodes)
    lines.extend(["# HELP lyra_execution_nodes Execution nodes by status.", "# TYPE lyra_execution_nodes gauge"])
    for status in ("ready", "draining", "offline"):
        lines.append(f'lyra_execution_nodes{{status="{status}"}} {node_counts[status]}')
    device_counts = Counter(
        (str(device.get("health_status") or "unknown"), "true" if device.get("schedulable") else "false")
        for device in devices
    )
    lines.extend(
        [
            "# HELP lyra_execution_devices Execution devices by health and scheduling state.",
            "# TYPE lyra_execution_devices gauge",
        ]
    )
    for (health, schedulable), count in sorted(device_counts.items()):
        lines.append(
            f'lyra_execution_devices{{health_status="{_label(health)}",schedulable="{schedulable}"}} {count}'
        )
    healthy_devices = sum(
        count for (health, _schedulable), count in device_counts.items() if health == "healthy"
    )
    stability = healthy_devices / len(devices) if devices else 1.0
    lines.extend(
        [
            "# HELP lyra_execution_device_stability_ratio Fraction of registered devices marked healthy.",
            "# TYPE lyra_execution_device_stability_ratio gauge",
            f"lyra_execution_device_stability_ratio {stability:.6f}",
        ]
    )
    lines.extend(
        [
            "# HELP lyra_execution_resource_claims Active resource claims.",
            "# TYPE lyra_execution_resource_claims gauge",
            f"lyra_execution_resource_claims {len(queue.list_resource_leases())}",
            "# HELP lyra_artifact_free_bytes Free bytes on the artifact filesystem.",
            "# TYPE lyra_artifact_free_bytes gauge",
            f"lyra_artifact_free_bytes {int(artifact_health['free_bytes'])}",
            "# HELP lyra_artifact_used_bytes Used bytes on the artifact filesystem.",
            "# TYPE lyra_artifact_used_bytes gauge",
            f"lyra_artifact_used_bytes {int(artifact_health['used_bytes'])}",
        ]
    )
    return "\n".join(lines) + "\n" + runtime_metrics.render()


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
