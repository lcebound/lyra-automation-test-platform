from __future__ import annotations

from collections.abc import Iterable
import math
from typing import Any


DEFAULT_LATENCY_BOUNDS_MS = (
    10, 25, 50, 100, 200, 500, 1000, 2500, 5000, 10000,
    15000, 20000, 25000, 30000, 45000, 60000, 90000,
)


class LatencyHistogram:
    def __init__(self, bounds: Iterable[float] = DEFAULT_LATENCY_BOUNDS_MS) -> None:
        self.bounds = tuple(float(value) for value in bounds)
        self.counts = [0 for _ in range(len(self.bounds) + 1)]
        self.total = 0
        self.sum_ms = 0.0
        self.maximum_ms = 0.0

    def observe(self, latency_ms: float) -> None:
        value = max(0.0, float(latency_ms))
        index = len(self.bounds)
        for candidate, bound in enumerate(self.bounds):
            if value <= bound:
                index = candidate
                break
        self.counts[index] += 1
        self.total += 1
        self.sum_ms += value
        self.maximum_ms = max(self.maximum_ms, value)

    def merge(self, payload: dict[str, Any]) -> None:
        bounds = tuple(float(value) for value in payload.get("bounds_ms") or [])
        counts = [int(value) for value in payload.get("counts") or []]
        if bounds != self.bounds or len(counts) != len(self.counts):
            return
        self.counts = [current + addition for current, addition in zip(self.counts, counts, strict=True)]
        self.total += int(payload.get("total") or sum(counts))
        self.sum_ms += float(payload.get("sum_ms") or 0)
        self.maximum_ms = max(self.maximum_ms, float(payload.get("max_ms") or 0))

    def percentile(self, percentile: float) -> float | None:
        if self.total <= 0:
            return None
        threshold = max(1, int((percentile / 100.0) * self.total + 0.999999))
        seen = 0
        for index, count in enumerate(self.counts):
            seen += count
            if seen >= threshold:
                if index < len(self.bounds):
                    return self.bounds[index]
                return self.maximum_ms
        return self.maximum_ms

    def as_dict(self) -> dict[str, Any]:
        return {
            "bounds_ms": list(self.bounds),
            "counts": self.counts,
            "total": self.total,
            "sum_ms": round(self.sum_ms, 4),
            "max_ms": round(self.maximum_ms, 4),
        }


def aggregate_metric_windows(windows: list[dict[str, Any]]) -> dict[str, Any]:
    histogram = LatencyHistogram()
    success = failure = 0
    active_samples: list[int] = []
    target_samples: list[int] = []
    duration = 0.0
    stream_durations: dict[str, float] = {}
    stream_active: dict[str, list[int]] = {}
    stream_targets: dict[str, list[int]] = {}
    active_user_seconds = 0.0
    target_user_seconds = 0.0
    node_metric_samples: list[dict[str, Any]] = []
    server_metric_samples: list[dict[str, Any]] = []
    server_evidence_windows = 0
    complete_server_evidence_windows = 0
    measured_action_attempts = 0
    measured_action_successes = 0
    action_outcome_windows = 0
    for window in windows:
        success += int(window.get("success_count") or 0)
        failure += int(window.get("failure_count") or 0)
        active_samples.append(int(window.get("active_users") or 0))
        target_samples.append(int(window.get("target_users") or 0))
        window_seconds = float(window.get("window_seconds") or 0)
        duration += window_seconds
        stream = str(window.get("shard_id") or "local")
        stream_durations[stream] = stream_durations.get(stream, 0.0) + window_seconds
        stream_active.setdefault(stream, []).append(int(window.get("active_users") or 0))
        stream_targets.setdefault(stream, []).append(int(window.get("target_users") or 0))
        active_user_seconds += int(window.get("active_users") or 0) * window_seconds
        target_user_seconds += int(window.get("target_users") or 0) * window_seconds
        histogram.merge(window.get("latency_histogram") or {})
        node_metrics = window.get("node_metrics") or {}
        server_metrics = window.get("server_metrics") or {}
        node_metric_samples.append(node_metrics)
        server_metric_samples.append(server_metrics)
        if _has_server_evidence(server_metrics):
            server_evidence_windows += 1
            if _complete_server_evidence(server_metrics):
                complete_server_evidence_windows += 1
        attempts = node_metrics.get("action_attempt_count")
        confirmed = node_metrics.get("action_success_count")
        if (
            node_metrics.get("action_outcomes_source") == "server"
            and isinstance(attempts, int) and not isinstance(attempts, bool)
            and isinstance(confirmed, int) and not isinstance(confirmed, bool)
            and 0 <= confirmed <= attempts
        ):
            action_outcome_windows += 1
            measured_action_attempts += attempts
            measured_action_successes += confirmed
    distributed = len(stream_durations) > 1
    if distributed:
        active = sum(max(values, default=0) for values in stream_active.values())
        target = sum(max(values, default=0) for values in stream_targets.values())
        sampled_duration = max(stream_durations.values(), default=0.0)
    else:
        active = max(active_samples, default=0)
        target = max(target_samples, default=0)
        sampled_duration = duration
    action_outcomes_complete = action_outcome_windows == len(windows) and bool(windows)
    action_success_rate = (
        measured_action_successes / measured_action_attempts
        if action_outcomes_complete and measured_action_attempts > 0 else None
    )
    behavior_availability_rate = (
        min(1.0, active_user_seconds / target_user_seconds)
        if target_user_seconds > 0
        else 1.0
    )
    observed_action_rate = (success / sampled_duration) if sampled_duration > 0 else 0.0
    action_rate_per_active_user_second = (
        success / active_user_seconds if active_user_seconds > 0 else 0.0
    )
    startup_p50 = histogram.percentile(50)
    startup_p95 = histogram.percentile(95)
    startup_p99 = histogram.percentile(99)
    return {
        "target_users": target,
        "max_active_users": active,
        "average_active_users": (
            active_user_seconds / sampled_duration if sampled_duration > 0 else 0.0
        ),
        "target_achievement_rate": (active / target) if target > 0 else 1.0,
        "behavior_availability_rate": behavior_availability_rate,
        "successful_action_count": success,
        "failed_action_count": failure,
        "action_evidence_count": success,
        "action_success_rate": action_success_rate,
        "action_outcomes_complete": action_outcomes_complete,
        "action_attempt_count": measured_action_attempts if action_outcomes_complete else None,
        "action_confirmed_count": measured_action_successes if action_outcomes_complete else None,
        "bot_failure_count": failure,
        "observed_action_rate_per_second": observed_action_rate,
        "action_rate_per_active_user_second": action_rate_per_active_user_second,
        "success_count": success,
        "failure_count": failure,
        "success_rate": action_success_rate,
        "error_rate": (
            1.0 - action_success_rate if action_success_rate is not None else None
        ),
        "throughput_per_second": observed_action_rate,
        "p50_startup_latency_ms": startup_p50,
        "p95_startup_latency_ms": startup_p95,
        "p99_startup_latency_ms": startup_p99,
        "p50_latency_ms": startup_p50,
        "p95_latency_ms": startup_p95,
        "p99_latency_ms": startup_p99,
        "latency_histogram": histogram.as_dict(),
        "window_count": len(windows),
        "sampled_seconds": round(sampled_duration, 3),
        "load_node_count": len(stream_durations),
        "node_metrics": _numeric_metric_summary(node_metric_samples),
        "server_metrics": _server_metric_summary(server_metric_samples),
        "server_evidence_window_count": server_evidence_windows,
        "server_evidence_complete_window_count": complete_server_evidence_windows,
        "server_evidence_coverage_rate": (
            complete_server_evidence_windows / len(windows) if windows else 0.0
        ),
    }


def _has_server_evidence(metrics: dict[str, Any]) -> bool:
    return any(
        key in metrics and isinstance(metrics[key], (int, float))
        and not isinstance(metrics[key], bool) and math.isfinite(metrics[key])
        for key in (
            "cpu_percent", "game_thread_ms", "tick_ms", "db_pool_utilization_percent",
            "packet_loss_percent", "memory_mb", "connections",
        )
    )


def _complete_server_evidence(metrics: dict[str, Any]) -> bool:
    if not _has_server_evidence(metrics):
        return False
    expected = metrics.get("rooms_expected")
    if expected is None:
        return True
    sampled = metrics.get("rooms_sampled")
    if not isinstance(sampled, (int, float)) or sampled < expected:
        return False
    per_room = metrics.get("per_room")
    return isinstance(per_room, list) and len(per_room) >= expected and all(
        isinstance(room, dict)
        and isinstance(room.get("metrics"), dict)
        and _has_server_evidence(room["metrics"])
        for room in per_room
    )


def _numeric_metric_summary(samples: list[dict[str, Any]]) -> dict[str, Any]:
    keys = {key for sample in samples for key, value in sample.items() if isinstance(value, (int, float))}
    output: dict[str, Any] = {}
    for key in sorted(keys):
        values = [float(sample[key]) for sample in samples if isinstance(sample.get(key), (int, float))]
        if values:
            output[key] = {
                "average": round(sum(values) / len(values), 4),
                "minimum": round(min(values), 4),
                "maximum": round(max(values), 4),
                "samples": len(values),
            }
            if key.endswith("_count"):
                output[key]["total"] = round(sum(values), 4)
    return output


def _server_metric_summary(samples: list[dict[str, Any]]) -> dict[str, Any]:
    output = _numeric_metric_summary(samples)
    by_room: dict[str, dict[str, Any]] = {}
    for sample in samples:
        for room in sample.get("per_room") or []:
            if not isinstance(room, dict):
                continue
            room_id = str(room.get("room_id") or "")
            metrics = room.get("metrics") or {}
            if not room_id or not isinstance(metrics, dict):
                continue
            entry = by_room.setdefault(
                room_id,
                {
                    "room_id": room_id,
                    "server_address": str(room.get("server_address") or ""),
                    "samples": [],
                },
            )
            entry["samples"].append(metrics)
    if by_room:
        output["per_room"] = [
            {
                "room_id": entry["room_id"],
                "server_address": entry["server_address"],
                "metrics": _numeric_metric_summary(entry["samples"]),
            }
            for entry in by_room.values()
        ]
    return output
