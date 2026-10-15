"""Report assessment, separate from the blind detector and business assertions.

Execution reads injector receipts. Effect assessment reads only independent
telemetry in comparable windows; a coincident change is not proof of causation.
"""
from __future__ import annotations

import math
import statistics
from typing import Any


def _dict(item: Any) -> dict:
    return item.model_dump() if hasattr(item, "model_dump") else dict(item)


def _number(value: Any, default: float = 0) -> float:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (ValueError, TypeError):
        return default


def _timestamp(value: Any) -> int:
    try:
        return max(0, int(value))
    except (ValueError, TypeError, OverflowError):
        return 0


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = (len(ordered) - 1) * fraction
    low = int(index)
    return ordered[low] + (ordered[min(low + 1, len(ordered) - 1)] - ordered[low]) * (index - low)


def assess_effect(frames: list[Any], resources: list[Any], kind: str, start_ns: int, end_ns: int,
                  baseline_frames: list[Any] | None = None, baseline_resources: list[Any] | None = None,
                  *, comparable: bool = True, comparison_basis: str = "pre_fault_window") -> dict:
    frame_rows, resource_rows = [_dict(item) for item in frames], [_dict(item) for item in resources]
    duration_ns = max(1, end_ns - start_ns)
    before_start = start_ns - min(duration_ns, 3_000_000_000)
    frame_base = ([_dict(item) for item in baseline_frames] if baseline_frames is not None else
                  [item for item in frame_rows if before_start <= item["timestamp_ns"] < start_ns])
    resource_base = ([_dict(item) for item in baseline_resources] if baseline_resources is not None else
                     [item for item in resource_rows if before_start <= item["timestamp_ns"] < start_ns])
    observed_frames = [item for item in frame_rows if start_ns <= item["timestamp_ns"] <= end_ns]
    observed_resources = [item for item in resource_rows if start_ns <= item["timestamp_ns"] <= end_ns]
    metrics = []

    def compare(field: str, source: str, baseline: list[dict], observed: list[dict], absolute: float,
                *, p99: bool = False, relative: float = 0.15) -> dict:
        base = [_number(item[field], float("nan")) for item in baseline if item.get(field) is not None]
        sample = [(_timestamp(item["timestamp_ns"]), _number(item[field], float("nan")))
                  for item in observed if item.get(field) is not None]
        base = [value for value in base if math.isfinite(value)]
        sample = sorted((stamp, value) for stamp, value in sample if math.isfinite(value))
        minimum = 100 if p99 else 3
        result = {"metric": field, "statistic": "p99" if p99 else "median", "source": source,
                  "baseline_samples": len(base), "observed_samples": len(sample), "status": "inconclusive"}
        if not comparable:
            result["reason"] = "comparison_environment_or_telemetry_invalid"
        elif len(base) < minimum or len(sample) < minimum:
            result["reason"] = "insufficient_independent_samples"
        elif sample[-1][0] - sample[0][0] < duration_ns * 0.6:
            result["reason"] = "insufficient_window_coverage"
        elif any(b[0] - a[0] > max(1_000_000_000, duration_ns * 0.25) for a, b in zip(sample, sample[1:])):
            result["reason"] = "telemetry_gap"
        else:
            median = statistics.median(base)
            mad = statistics.median(abs(value - median) for value in base)
            if mad * 1.4826 > max(abs(median), absolute) * 0.15:
                result["reason"] = "unstable_comparison_baseline"
                return result
            b_value = _percentile(base, 0.99) if p99 else median
            value = _percentile([value for _, value in sample], 0.99) if p99 else statistics.median(value for _, value in sample)
            threshold = max(absolute, abs(b_value) * relative, mad * 1.4826 * 5)
            result.update(status="confirmed" if value - b_value >= threshold else "not_observed",
                          baseline_value=b_value, observed_value=value, delta=value - b_value,
                          threshold_delta=threshold)
        return result

    metrics.append(compare("frame_time_ms", "frame_telemetry", frame_base, observed_frames, 2, p99=True))
    primary = {"game_thread_cpu": "game_thread_ms", "render_thread_cpu": "render_thread_ms",
               "gpu": "gpu_frame_ms", "game_thread_hitch": "game_thread_ms",
               "forced_gc": "game_thread_ms", "synchronous_asset_load": "game_thread_ms"}.get(kind)
    if primary:
        metrics.append(compare(primary, "frame_telemetry", frame_base, observed_frames, 2))
    resource_metric = None
    if kind == "memory_retention":
        resource_metric = next((field for field in ("process_pss_mb", "process_rss_mb")
                                if any(item.get(field) is not None for item in resource_base)
                                and any(item.get(field) is not None for item in observed_resources)), "process_rss_mb")
        metrics.append(compare(resource_metric, "resource_telemetry", resource_base, observed_resources, 4, relative=0))
    if kind == "memory_churn":
        metrics.append(compare("allocation_rate", "resource_telemetry", resource_base, observed_resources, 100))
        metrics.append(compare("free_rate", "resource_telemetry", resource_base, observed_resources, 100))
    statuses = [metric["status"] for metric in metrics]
    status = "confirmed" if "confirmed" in statuses else (
        "not_observed" if all(value == "not_observed" for value in statuses) else "inconclusive")
    return {"status": status, "metrics": metrics, "comparison_basis": comparison_basis,
            "window": {"start_ns": start_ns, "end_ns": end_ns},
            "interpretation": "independent change in the fault window; causation requires matched controls/repetition",
            "resource_effect": next((metric["status"] for metric in metrics if metric["metric"] == resource_metric), "inconclusive"),
            "frame_effect": metrics[0]["status"],
            "bandwidth_semantics": "logical throughput is execution evidence, not an independent DRAM measurement" if kind == "memory_bandwidth" else None}


def build_fault_execution_report(fault: dict, started: dict, finished: dict, *, frames: list[Any] | None = None,
                                 resources: list[Any] | None = None, baseline_frames: list[Any] | None = None,
                                 baseline_resources: list[Any] | None = None, comparable: bool = True,
                                 comparison_basis: str = "pre_fault_window", cleanup: dict | None = None) -> dict:
    recovery_receipt = cleanup or finished
    evidence = recovery_receipt.get("workload_evidence") or finished.get("workload_evidence") or {}
    kind = fault.get("type", "unknown")
    start = _timestamp(started.get("actual_start_ns"))
    end = _timestamp(recovery_receipt.get("actual_end_ns")) or _timestamp(finished.get("actual_end_ns"))
    load_end = _timestamp(finished.get("stop_requested_ns")) or end
    actual_duration = (_number(evidence["elapsed_seconds"]) if evidence.get("elapsed_seconds") is not None else
                       max(0, (load_end - start) / 1e9) if load_end >= start > 0 else None)
    reasons = {name: value for name, value in (evidence.get("limited_reasons") or {}).items() if _number(value) > 0}
    task_status = recovery_receipt.get("task_status", "")
    timed_out = any(receipt.get("task_status") in {"timed_out", "completed_after_timeout"}
                    for receipt in (finished, recovery_receipt))
    completed = recovery_receipt.get("restoration_verified") is True and evidence.get("released", True) is True
    recovery = {"status": "timed_out" if timed_out else "completed" if completed else "unconfirmed",
                "completed": completed, "remaining_live_bytes": evidence.get("live_bytes"),
                "stop_confirmation_seconds": max(0, (end - load_end) / 1e9) if end and load_end else None,
                "confirmed_after_deadline": task_status == "completed_after_timeout",
                "scope": "injector-owned resources/settings; OS RSS and GPU idle are separate observations"}
    failed = finished.get("event") == "performance_fault_failed" or evidence.get("failed") is True
    executed = (_number(evidence.get("allocation_count")) > 0 if kind == "memory_churn" else
                _number(evidence.get("peak_live_bytes")) > 0 if kind == "memory_retention" else
                _number(evidence.get("operation_count")) > 0 and _number(evidence.get("processed_bytes")) > 0
                if kind in {"memory_bandwidth", "disk_io"} else _number(evidence.get("operation_count")) > 0)
    execution_status = "failed" if failed else "completed" if executed and completed and actual_duration is not None else "inconclusive"
    if actual_duration is not None and actual_duration < _number(fault.get("duration_seconds")) * 0.95 and executed:
        reasons["shortened_window"] = True
    options = fault.get("workload") or {}
    if kind == "memory_churn" and executed:
        target = _number(options.get("target_allocations_per_sec") or options.get("allocation_rate_per_second"), 1000)
        duty = 0.25 if fault.get("pattern") == "burst" else 1
        if _number(evidence.get("achieved_allocation_per_second")) < target * duty * 0.9:
            reasons["allocation_target_not_reached"] = True
    if kind == "memory_retention" and executed and _number(evidence.get("peak_live_bytes")) < _number(fault.get("intensity")) * 1048576 * 0.95:
        reasons["retention_target_not_reached"] = True
    if execution_status == "completed" and any(name in reasons for name in (
        "shortened_window", "allocation_target_not_reached", "retention_target_not_reached")):
        execution_status = "limited"
    # Use actual load end where available; confirmation/cleanup latency is a separate period.
    duration_end = start + int(actual_duration * 1e9) if start and actual_duration is not None and evidence.get("elapsed_seconds") is not None else load_end
    effect = assess_effect(frames or [], resources or [], kind, start, duration_end,
                           baseline_frames, baseline_resources, comparable=comparable,
                           comparison_basis=comparison_basis)
    return {"schema_version": 1, "fault_id": fault.get("id", fault.get("fault_id")), "type": kind,
            "status": execution_status, "requested": fault,
            "execution": {"status": execution_status, "limited_reasons": reasons},
            "actual": {**evidence, "duration_seconds": actual_duration,
                       "confirmation_duration_seconds": max(0, (end - start) / 1e9) if end and start else None,
                       "allocations": evidence.get("allocation_count"),
                       "allocated_mib": _number(evidence["allocated_bytes"]) / 1048576 if evidence.get("allocated_bytes") is not None else None,
                       "peak_live_mib": _number(evidence["peak_live_bytes"]) / 1048576 if evidence.get("peak_live_bytes") is not None else None,
                       "total_allocation_time_ms": evidence.get("allocation_time_ms")},
            "performance_observation": effect, "recovery": recovery}
