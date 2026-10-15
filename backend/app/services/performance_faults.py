from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from app.services.fault_workload import FaultWorkload, validate_workload


FaultType = Literal[
    "game_thread_cpu",
    "render_thread_cpu",
    "gpu",
    "memory_retention",
    "memory_churn",
    "memory_bandwidth",
    "synchronous_asset_load",
]
DetectionType = Literal[
    "game_thread_cpu",
    "render_thread_cpu",
    "gpu",
    "memory_retention",
    "memory_churn",
    "synchronous_asset_load",
    "unknown_frame_degradation",
]
DatasetSplit = Literal["development", "validation", "test"]
DETECTOR_VERSION = "robust-multichannel-v3"


class FaultRequest(BaseModel):
    type: FaultType
    duration_seconds: float = Field(default=5.0, ge=0.25, le=30.0)
    intensity: float | None = Field(default=None, gt=0)
    asset_path: str = Field(default="", max_length=1024)
    pattern: Literal["sustained", "burst", "ramp", "step", "growth", "recover"] = "sustained"
    workload: FaultWorkload | None = None
    workload_version: Literal[1, 2, 3] = 1
    stop_timeout_seconds: float = Field(default=5, ge=0.05, le=30)

    @model_validator(mode="after")
    def validate_type_specific_fields(self) -> "FaultRequest":
        limits = {
            "game_thread_cpu": 20.0,
            "render_thread_cpu": 10.0,
            "gpu": 200.0,
            "memory_retention": 128.0,
            "memory_churn": 32.0,
            "memory_bandwidth": 4096.0,
            "synchronous_asset_load": 1.0,
        }
        if self.intensity is not None and self.intensity > limits[self.type]:
            raise ValueError(f"{self.type} intensity exceeds safety limit {limits[self.type]}")
        if self.type == "synchronous_asset_load" and not self.asset_path.strip():
            raise ValueError("synchronous_asset_load requires an explicit asset_path")
        supported_patterns = {
            "game_thread_cpu": {"sustained", "burst", "ramp"},
            "render_thread_cpu": {"sustained", "burst", "ramp"},
            "gpu": {"sustained", "ramp"},
            "memory_retention": {"sustained", "step", "growth", "recover", "ramp"},
            "memory_churn": {"sustained", "burst"},
            "memory_bandwidth": {"sustained", "burst", "ramp"},
            "synchronous_asset_load": {"sustained"},
        }
        if self.pattern not in supported_patterns[self.type]:
            raise ValueError(f"{self.type} does not support pattern {self.pattern}")
        if self.workload is not None or self.type == "memory_bandwidth":
            self.workload_version = max(2, self.workload_version)
            if self.workload is None:
                self.workload = FaultWorkload()
        elif self.workload_version >= 2:
            self.workload = FaultWorkload()
        if self.workload is not None:
            self.workload_version = max(self.workload_version, self.workload.required_version)
            if self.workload.phase_duration is not None and "duration_seconds" not in self.model_fields_set:
                self.duration_seconds = self.workload.phase_duration
        validate_workload(self.type, self.duration_seconds, self.pattern, self.intensity, self.workload)
        return self


class FaultPlanConfig(BaseModel):
    seed: int = Field(ge=0, le=2**63 - 1)
    control: bool = False
    warmup_seconds: float = Field(default=8.0, ge=5.0, le=120.0)
    cooldown_seconds: float = Field(default=5.0, ge=1.0, le=120.0)
    gap_seconds: float = Field(default=2.0, ge=0.0, le=60.0)
    dataset_split: DatasetSplit = "development"
    build_commit: str = Field(default="unknown", max_length=128)
    reference_control_run_id: str | None = Field(default=None, min_length=1, max_length=64)
    scenario_id: str = Field(default="default", min_length=1, max_length=255)
    recording_id: str | None = Field(default=None, min_length=1, max_length=128)
    quality_profile: str = Field(default="default", min_length=1, max_length=128)
    expected_frame_budget_ms: float = Field(default=16.667, gt=1.0, le=1000.0)
    baseline_timeout_seconds: float = Field(default=25.0, ge=5.0, le=120.0)
    faults: list[FaultRequest] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_control(self) -> "FaultPlanConfig":
        if self.control and self.faults:
            raise ValueError("control plans cannot contain faults")
        if not self.control and not self.faults:
            raise ValueError("non-control plans require at least one fault")
        return self


class PlannedFault(BaseModel):
    id: str
    type: FaultType
    planned_start_seconds: float
    duration_seconds: float
    intensity: float
    asset_path: str = ""
    pattern: str = "sustained"
    workload: FaultWorkload | None = None
    workload_version: Literal[1, 2, 3] = 1
    stop_timeout_seconds: float = Field(default=5, ge=0.05, le=30)


class FaultPlan(BaseModel):
    schema_version: int = 3
    seed: int
    control: bool
    warmup_seconds: float
    cooldown_seconds: float
    total_duration_seconds: float
    dataset_split: DatasetSplit = "development"
    build_commit: str = "unknown"
    reference_control_run_id: str | None = None
    scenario_id: str = "default"
    recording_id: str | None = None
    quality_profile: str = "default"
    expected_frame_budget_ms: float = 16.667
    baseline_timeout_seconds: float = 25.0
    faults: list[PlannedFault]
    digest: str


DEFAULT_INTENSITIES: dict[str, tuple[float, float]] = {
    "game_thread_cpu": (4.0, 12.0),
    "render_thread_cpu": (2.0, 7.0),
    "gpu": (125.0, 175.0),
    "memory_retention": (24.0, 96.0),
    "memory_churn": (4.0, 16.0),
    "memory_bandwidth": (128.0, 512.0),
    "synchronous_asset_load": (1.0, 1.0),
}


def generate_fault_plan(config: FaultPlanConfig) -> FaultPlan:
    """Create a canonical plan. Only this function consumes the random seed."""
    rng = random.Random(config.seed)
    cursor = config.warmup_seconds
    planned: list[PlannedFault] = []
    for index, requested in enumerate(config.faults):
        low, high = DEFAULT_INTENSITIES[requested.type]
        intensity = requested.intensity if requested.intensity is not None else rng.uniform(low, high)
        if requested.type == "memory_retention" and requested.workload:
            intensity = min(intensity, requested.workload.max_live_mib)
        workload = requested.workload
        if workload and "seed" not in workload.model_fields_set:
            workload = workload.model_copy(update={"seed": (config.seed + index) % (2**31)})
        jitter = rng.uniform(0.0, config.gap_seconds) if config.gap_seconds else 0.0
        cursor += jitter
        planned.append(PlannedFault(
            id=f"fault-{index + 1:03d}",
            type=requested.type,
            planned_start_seconds=round(cursor, 6),
            duration_seconds=requested.duration_seconds,
            intensity=round(intensity, 6),
            asset_path=requested.asset_path,
            pattern=requested.pattern,
            workload=workload,
            workload_version=requested.workload_version,
            stop_timeout_seconds=requested.stop_timeout_seconds,
        ))
        cursor += requested.duration_seconds + config.gap_seconds
    total = cursor + config.cooldown_seconds
    canonical = {
        "schema_version": 3,
        "seed": config.seed,
        "control": config.control,
        "warmup_seconds": config.warmup_seconds,
        "cooldown_seconds": config.cooldown_seconds,
        "total_duration_seconds": round(total, 6),
        "dataset_split": config.dataset_split,
        "build_commit": config.build_commit,
        "reference_control_run_id": config.reference_control_run_id,
        "scenario_id": config.scenario_id,
        "recording_id": config.recording_id,
        "quality_profile": config.quality_profile,
        "expected_frame_budget_ms": config.expected_frame_budget_ms,
        "baseline_timeout_seconds": config.baseline_timeout_seconds,
        "faults": [item.model_dump() for item in planned],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return FaultPlan(**canonical, digest=digest)


class TelemetryPoint(BaseModel):
    timestamp_ns: int = Field(gt=0)
    frame_number: int | None = Field(default=None, ge=0)
    frame_time_ms: float | None = Field(default=None, ge=0)
    game_thread_ms: float | None = Field(default=None, ge=0)
    render_thread_ms: float | None = Field(default=None, ge=0)
    rhi_thread_ms: float | None = Field(default=None, ge=0)
    gpu_frame_ms: float | None = Field(default=None, ge=0)
    # Explicit meanings. physical_used_mb remains a legacy process-memory alias.
    process_rss_mb: float | None = Field(default=None, ge=0)
    process_pss_mb: float | None = Field(default=None, ge=0)
    ue_tracked_memory_mb: float | None = Field(default=None, ge=0)
    system_used_memory_mb: float | None = Field(default=None, ge=0)
    physical_used_mb: float | None = Field(default=None, ge=0)
    loaded_uobject_count: int | None = Field(default=None, ge=0)
    file_read_bytes: int | None = Field(default=None, ge=0)
    synchronous_load_count: int | None = Field(default=None, ge=0)
    asset_load_duration_ms: float | None = Field(default=None, ge=0)
    load_event_count: int | None = Field(default=None, ge=0)
    load_event_duration_ms: float | None = Field(default=None, ge=0)
    allocation_rate: float | None = Field(default=None, ge=0)
    free_rate: float | None = Field(default=None, ge=0)
    allocation_bytes_rate: float | None = Field(default=None, ge=0)
    map_name: str | None = None
    game_phase: str | None = None
    app_foreground: bool | None = None
    screen_width: int | None = Field(default=None, ge=0)
    screen_height: int | None = Field(default=None, ge=0)
    quality_profile: str | None = None
    fps_limit: float | None = Field(default=None, ge=0)


class ResourceTelemetryPoint(BaseModel):
    timestamp_ns: int = Field(gt=0)
    process_rss_mb: float | None = Field(default=None, ge=0)
    process_pss_mb: float | None = Field(default=None, ge=0)
    ue_tracked_memory_mb: float | None = Field(default=None, ge=0)
    system_used_memory_mb: float | None = Field(default=None, ge=0)
    loaded_uobject_count: int | None = Field(default=None, ge=0)
    allocation_rate: float | None = Field(default=None, ge=0)
    free_rate: float | None = Field(default=None, ge=0)
    allocation_bytes_rate: float | None = Field(default=None, ge=0)
    temperature_c: float | None = None
    battery_percent: float | None = Field(default=None, ge=0, le=100)
    app_foreground: bool | None = None


class DetectionInterval(BaseModel):
    start_ns: int
    end_ns: int
    type: DetectionType
    confidence: float = Field(ge=0, le=1)
    evidence: dict[str, object]
    category: Literal["frame_degradation", "component_regression", "resource_state"] = "frame_degradation"
    detection_kind: Literal["sustained", "spike", "trend", "rate"] = "sustained"
    secondary_signals: list[str] = Field(default_factory=list)
    severity: Literal["regression_only", "budget_violation", "severe_hitch", "resource_growth"] = "regression_only"
    score: float = Field(default=0.0, ge=0, le=1)
    confidence_calibrated: bool = False


class MetricRule(BaseModel):
    scale_floor: float = Field(gt=0)
    robust_z: float = Field(gt=0)
    absolute_delta: float = Field(gt=0)
    relative_delta: float = Field(default=0.0, ge=0)
    require_relative: bool = True


class DetectorConfig(BaseModel):
    warmup_skip_seconds: float = Field(default=2.0, ge=0)
    stability_window_seconds: float = Field(default=3.0, gt=0)
    baseline_collection_seconds: float = Field(default=2.0, gt=0)
    stable_frame_cv: float = Field(default=0.12, gt=0)
    stable_memory_slope_mb_s: float = Field(default=1.0, ge=0)
    merge_gap_ms: float = Field(default=350.0, gt=0)
    sustained_min_duration_ms: float = Field(default=250.0, gt=0)
    sustained_min_samples: int = Field(default=3, ge=2)
    hitch_absolute_ms: float = Field(default=50.0, gt=0)
    hitch_p99_multiplier: float = Field(default=3.0, gt=1)
    sync_event_tolerance_ms: float = Field(default=500.0, gt=0)
    memory_window_seconds: float = Field(default=5.0, gt=0)
    memory_slope_mb_s: float = Field(default=1.0, gt=0)
    memory_growth_mb: float = Field(default=16.0, gt=0)
    churn_rate_per_second: float = Field(default=1000.0, gt=0)
    expected_frame_budget_ms: float = Field(default=16.667, gt=1.0)
    attribution_margin: float = Field(default=0.20, ge=0, le=1)
    max_timestamp_gap_ms: float = Field(default=1000.0, gt=0)
    minimum_metric_availability: float = Field(default=0.80, gt=0, le=1)
    reference_alignment_window_ms: float = Field(default=350.0, gt=0, le=2000)
    metrics: dict[str, MetricRule] = Field(default_factory=lambda: {
        "frame_time_ms": MetricRule(scale_floor=0.5, robust_z=5.0, absolute_delta=2.0, relative_delta=0.15),
        "game_thread_ms": MetricRule(scale_floor=0.3, robust_z=5.0, absolute_delta=2.0, relative_delta=0.15),
        "render_thread_ms": MetricRule(scale_floor=0.3, robust_z=5.0, absolute_delta=2.0, relative_delta=0.15),
        "rhi_thread_ms": MetricRule(scale_floor=0.3, robust_z=5.0, absolute_delta=2.0, relative_delta=0.15),
        "gpu_frame_ms": MetricRule(scale_floor=0.5, robust_z=5.0, absolute_delta=2.0, relative_delta=0.15),
        "process_memory_mb": MetricRule(scale_floor=4.0, robust_z=4.0, absolute_delta=16.0, relative_delta=0.0, require_relative=False),
        "loaded_uobject_count": MetricRule(scale_floor=10.0, robust_z=4.0, absolute_delta=100.0, relative_delta=0.0, require_relative=False),
    })

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _BaselineMetric:
    median: float
    mad: float
    scale: float
    p99: float


class RobustPerformanceDetector:
    """Two-channel offline detector. Its input contains telemetry and baseline metadata only."""

    version = DETECTOR_VERSION

    def __init__(
        self,
        baseline_seconds: float | None = None,
        merge_gap_seconds: float | None = None,
        config: DetectorConfig | None = None,
        reference_telemetry: list[TelemetryPoint] | None = None,
        reference_resources: list[ResourceTelemetryPoint] | None = None,
        reference_anchor_ns: int | None = None,
        current_anchor_ns: int | None = None,
    ) -> None:
        self.config = config or DetectorConfig()
        self.reference_telemetry = sorted(reference_telemetry or [], key=lambda item: item.timestamp_ns)
        self.reference_resources = sorted(reference_resources or [], key=lambda item: item.timestamp_ns)
        self.reference_anchor_ns = reference_anchor_ns
        self.current_anchor_ns = current_anchor_ns
        # Preserve the old constructor while changing its meaning to a maximum stable baseline span.
        if baseline_seconds is not None:
            self.config.baseline_collection_seconds = baseline_seconds
        if merge_gap_seconds is not None:
            self.config.merge_gap_ms = merge_gap_seconds * 1000.0
        self.last_metadata: dict[str, object] = {}

    def detect(
        self,
        telemetry: list[TelemetryPoint],
        resource_telemetry: list[ResourceTelemetryPoint] | None = None,
    ) -> list[DetectionInterval]:
        points = sorted(telemetry, key=lambda item: item.timestamp_ns)
        resources = sorted(resource_telemetry or self._legacy_resources(points), key=lambda item: item.timestamp_ns)
        if len(points) < 4:
            self.last_metadata = {"status": "insufficient_telemetry", "sample_count": len(points)}
            return []
        quality = self._assess_data_quality(points)
        if quality["status"] != "valid":
            self.last_metadata = {
                "status": quality["status"],
                "quality": quality,
                "sample_count": len(points),
                "detector_version": self.version,
                "threshold_config_hash": self.config.digest(),
            }
            return []
        current_baseline = self._select_stable_baseline(points)
        if len(current_baseline) < 3:
            self.last_metadata = {
                "status": "stable_baseline_not_found",
                "sample_count": len(points),
                "detector_version": self.version,
                "threshold_config_hash": self.config.digest(),
            }
            return []
        reference = self._phase_aligned_reference(self.reference_telemetry, current_baseline)
        baseline_points = self._select_stable_baseline(reference) if len(reference) >= 4 else current_baseline
        baseline_source = "control_run" if len(reference) >= 4 else "current_stable_window"
        if baseline_source == "control_run" and self.reference_anchor_ns and self.current_anchor_ns:
            baseline_source = "control_run_time_aligned"
        baselines = self._build_baselines(baseline_points)
        if "frame_time_ms" not in baselines:
            self.last_metadata = {"status": "no_valid_baseline", "sample_count": len(points)}
            return []
        analysis_start = current_baseline[-1].timestamp_ns
        resource_source = self.reference_resources if baseline_source.startswith("control_run") and self.reference_resources else resources
        resource_baseline = [
            item for item in resource_source
            if baseline_points[0].timestamp_ns <= item.timestamp_ns <= baseline_points[-1].timestamp_ns
        ]
        resource_memory = [value for _, value in self._resource_memory_series(resource_baseline)]
        if len(resource_memory) >= 2:
            baselines["process_memory_mb"] = self._baseline(
                resource_memory, self.config.metrics["process_memory_mb"].scale_floor
            )
        analysis = [point for point in points if point.timestamp_ns > analysis_start]
        incidents = self._detect_frame_incidents(analysis, baselines)
        incidents.extend(self._detect_sync_load_spikes(analysis, baselines, current_baseline[-1]))
        analysis_resources = [item for item in resources if item.timestamp_ns > analysis_start]
        analysis_resources, resources_aligned = self._time_aligned_resources(analysis_resources)
        if resources_aligned:
            baselines["process_memory_mb"] = _BaselineMetric(median=0.0, mad=0.0, scale=4.0, p99=0.0)
        incidents.extend(self._detect_memory_trends(analysis_resources, baselines, differential=resources_aligned))
        incidents.extend(self._detect_memory_churn(analysis_resources))
        output = self._correlate_incidents(incidents)
        self.last_metadata = {
            "status": "ok",
            "detector_version": self.version,
            "threshold_config_hash": self.config.digest(),
            "baseline_start_ns": baseline_points[0].timestamp_ns,
            "baseline_end_ns": baseline_points[-1].timestamp_ns,
            "analysis_start_ns": analysis_start,
            "baseline_source": baseline_source,
            "baseline_sample_count": len(baseline_points),
            "analysis_sample_count": len(analysis),
            "resource_sample_count": len(resources),
            "resource_time_aligned": resources_aligned,
            "quality": quality,
            "baseline_metrics": {
                field: {"median": value.median, "mad": value.mad, "scale": value.scale, "p99": value.p99}
                for field, value in baselines.items()
            },
        }
        return output

    def baseline_ready(self, telemetry: list[TelemetryPoint]) -> tuple[bool, dict[str, object]]:
        """Online gate used by the runner; it does not inspect fault plans or ground truth."""
        points = sorted(telemetry, key=lambda item: item.timestamp_ns)
        if len(points) < 4:
            return False, {"status": "collecting", "sample_count": len(points)}
        quality = self._assess_data_quality(points, allow_short=True)
        baseline = self._select_stable_baseline(points)
        if len(baseline) < 3:
            return False, {"status": "waiting_for_stability", "quality": quality}
        return True, {
            "status": "ready",
            "baseline_start_ns": baseline[0].timestamp_ns,
            "baseline_end_ns": baseline[-1].timestamp_ns,
            "sample_count": len(baseline),
            "map_name": baseline[-1].map_name,
            "game_phase": baseline[-1].game_phase,
            "screen_width": baseline[-1].screen_width,
            "screen_height": baseline[-1].screen_height,
            "quality_profile": baseline[-1].quality_profile,
            "fps_limit": baseline[-1].fps_limit,
            "quality": quality,
        }

    def _assess_data_quality(self, points: list[TelemetryPoint], allow_short: bool = False) -> dict[str, object]:
        if len(points) < 4:
            return {"status": "collecting" if allow_short else "inconclusive", "reason": "insufficient_samples"}
        unexplained_gaps_ms = []
        all_gaps_ms = []
        for left, right in zip(points, points[1:]):
            gap_ms = (right.timestamp_ns - left.timestamp_ns) / 1e6
            all_gaps_ms.append(gap_ms)
            represented_frame_ms = max(float(left.frame_time_ms or 0), float(right.frame_time_ms or 0))
            if gap_ms > self.config.max_timestamp_gap_ms and represented_frame_ms < gap_ms * 0.5:
                unexplained_gaps_ms.append(gap_ms)
        max_gap_ms = max(all_gaps_ms, default=0.0)
        frame_available = sum(point.frame_time_ms is not None for point in points) / len(points)
        foreground_values = [point.app_foreground for point in points if point.app_foreground is not None]
        if foreground_values and not all(foreground_values):
            return {"status": "invalid_environment", "reason": "application_not_foreground", "max_gap_ms": max_gap_ms}
        if frame_available < self.config.minimum_metric_availability:
            return {"status": "inconclusive", "reason": "frame_metric_unavailable", "availability": frame_available}
        if unexplained_gaps_ms:
            return {"status": "inconclusive", "reason": "telemetry_gap", "max_gap_ms": max(unexplained_gaps_ms)}
        return {
            "status": "valid",
            "frame_metric_availability": round(frame_available, 6),
            "max_gap_ms": round(max_gap_ms, 3),
            "sample_count": len(points),
        }

    @staticmethod
    def _phase_aligned_reference(
        reference: list[TelemetryPoint], current_baseline: list[TelemetryPoint]
    ) -> list[TelemetryPoint]:
        if not reference or not current_baseline:
            return []
        maps = {point.map_name for point in current_baseline if point.map_name}
        phases = {point.game_phase for point in current_baseline if point.game_phase}
        aligned = [
            point for point in reference
            if (not maps or point.map_name in maps) and (not phases or point.game_phase in phases)
        ]
        return aligned

    def _select_stable_baseline(self, points: list[TelemetryPoint]) -> list[TelemetryPoint]:
        start_ns = points[0].timestamp_ns + int(self.config.warmup_skip_seconds * 1e9)
        candidates = [point for point in points if point.timestamp_ns >= start_ns]
        window_ns = int(self.config.stability_window_seconds * 1e9)
        for index, first in enumerate(candidates):
            window = [point for point in candidates[index:] if point.timestamp_ns - first.timestamp_ns <= window_ns]
            if window and window[-1].timestamp_ns - first.timestamp_ns >= window_ns * 0.9 and self._is_stable(window):
                baseline_start = window[-1].timestamp_ns
                baseline_window_ns = int(self.config.baseline_collection_seconds * 1e9)
                baseline = [
                    point for point in candidates
                    if baseline_start < point.timestamp_ns < baseline_start + baseline_window_ns
                ]
                if (
                    len(baseline) >= 3
                    and baseline[-1].timestamp_ns - baseline[0].timestamp_ns >= baseline_window_ns * 0.8
                    and self._is_stable(baseline)
                ):
                    return baseline
        # An unstable startup is not a trustworthy baseline. Mark the run invalid
        # instead of silently tuning thresholds against contaminated samples.
        return []

    def _is_stable(self, points: list[TelemetryPoint]) -> bool:
        frames = [float(point.frame_time_ms) for point in points if point.frame_time_ms is not None]
        if len(frames) < 3:
            return False
        median = statistics.median(frames)
        frame_cv = statistics.pstdev(frames) / max(median, 1e-6)
        memory = self._memory_series(points)
        memory_slope = abs(self._linear_slope(memory)) if len(memory) >= 2 else 0.0
        return frame_cv <= self.config.stable_frame_cv and memory_slope <= self.config.stable_memory_slope_mb_s

    def _build_baselines(self, points: list[TelemetryPoint]) -> dict[str, _BaselineMetric]:
        output: dict[str, _BaselineMetric] = {}
        fields = ("frame_time_ms", "game_thread_ms", "render_thread_ms", "rhi_thread_ms", "gpu_frame_ms", "loaded_uobject_count")
        for field in fields:
            values = [float(value) for point in points if (value := getattr(point, field)) is not None]
            if len(values) < 3 or field not in self.config.metrics:
                continue
            output[field] = self._baseline(values, self.config.metrics[field].scale_floor)
        memory = [value for _, value in self._memory_series(points)]
        if len(memory) >= 3:
            output["process_memory_mb"] = self._baseline(
                memory, self.config.metrics["process_memory_mb"].scale_floor
            )
        return output

    @staticmethod
    def _baseline(values: list[float], scale_floor: float) -> _BaselineMetric:
        median = statistics.median(values)
        mad = statistics.median(abs(value - median) for value in values)
        ordered = sorted(values)
        p99 = ordered[min(len(ordered) - 1, math.ceil(len(ordered) * 0.99) - 1)]
        return _BaselineMetric(median, mad, max(1.4826 * mad, scale_floor), p99)

    def _abnormal(self, field: str, value: float | None, baselines: dict[str, _BaselineMetric]) -> tuple[bool, dict[str, float]]:
        if value is None or field not in baselines:
            return False, {}
        baseline = baselines[field]
        rule = self.config.metrics[field]
        delta = float(value) - baseline.median
        relative = delta / max(abs(baseline.median), rule.scale_floor)
        score = delta / baseline.scale
        hit = score >= rule.robust_z and delta >= rule.absolute_delta
        if rule.require_relative:
            hit = hit and relative >= rule.relative_delta
        return hit, {"delta": delta, "relative_delta": relative, "robust_z": score}

    def _detect_frame_incidents(
        self, points: list[TelemetryPoint], baselines: dict[str, _BaselineMetric]
    ) -> list[DetectionInterval]:
        active: list[tuple[TelemetryPoint, dict[str, dict[str, float]]]] = []
        masked_components: list[tuple[TelemetryPoint, dict[str, dict[str, float]]]] = []
        for point in points:
            point_baselines = self._time_aligned_baselines(point, baselines)
            frame_hit, frame_stats = self._abnormal("frame_time_ms", point.frame_time_ms, point_baselines)
            thread_stats: dict[str, dict[str, float]] = {}
            for field in ("game_thread_ms", "render_thread_ms", "rhi_thread_ms", "gpu_frame_ms"):
                hit, stats = self._abnormal(field, getattr(point, field), point_baselines)
                if hit:
                    thread_stats[field] = stats
            if frame_hit:
                active.append((point, {"frame_time_ms": frame_stats, **thread_stats}))
            elif thread_stats:
                # A slower component can be hidden behind an already larger GPU or
                # render bottleneck. Keep it as a component regression without
                # claiming that it degraded end-to-end frame time.
                masked_components.append((point, thread_stats))
        groups = self._time_groups(active, lambda item: item[0].timestamp_ns)
        output: list[DetectionInterval] = []
        mapping: dict[str, DetectionType] = {
            "game_thread_ms": "game_thread_cpu",
            "render_thread_ms": "render_thread_cpu",
            "rhi_thread_ms": "render_thread_cpu",
            "gpu_frame_ms": "gpu",
        }
        for group in groups:
            duration_ns = group[-1][0].timestamp_ns - group[0][0].timestamp_ns
            if len(group) < self.config.sustained_min_samples or duration_ns < self.config.sustained_min_duration_ms * 1e6:
                continue
            strengths: dict[str, float] = {}
            for field in mapping:
                values = [item[1][field]["delta"] for item in group if field in item[1]]
                if values and field in baselines:
                    strengths[field] = statistics.median(values) / self.config.metrics[field].absolute_delta
            ranked = sorted(strengths.items(), key=lambda pair: -pair[1])
            ambiguous = (
                not ranked
                or (len(ranked) > 1 and ranked[1][1] >= ranked[0][1] * (1.0 - self.config.attribution_margin))
            )
            primary_field = ranked[0][0] if ranked else "frame_time_ms"
            detected_type: DetectionType = "unknown_frame_degradation" if ambiguous else mapping[primary_field]
            top_strength = ranked[0][1] if ranked else 0.0
            secondary = [
                f"{field}_regression" for field, strength in sorted(strengths.items(), key=lambda pair: -pair[1])
                if field != primary_field and strength >= top_strength * 0.25
            ]
            max_z = max(stats.get(primary_field, stats.get("frame_time_ms", {})).get("robust_z", 0.0) for _, stats in group)
            peak_frame = max(float(item[0].frame_time_ms or 0) for item in group)
            severity = "budget_violation" if peak_frame > self.config.expected_frame_budget_ms else "regression_only"
            score = min(0.99, 0.60 + 0.035 * max_z)
            output.append(DetectionInterval(
                start_ns=group[0][0].timestamp_ns,
                end_ns=max(group[-1][0].timestamp_ns, group[0][0].timestamp_ns + 1),
                type=detected_type,
                confidence=score,
                score=score,
                severity=severity,
                category="frame_degradation",
                detection_kind="sustained",
                secondary_signals=["frame_time_regression", *secondary],
                evidence={
                    "metric": primary_field,
                    "primary_metric": primary_field,
                    "baseline_median": round(baselines[primary_field].median, 6),
                    "baseline_scale": round(baselines[primary_field].scale, 6),
                    "peak": round(max(float(getattr(item[0], primary_field) or 0) for item in group), 6),
                    "robust_z": round(max_z, 6),
                    "sample_count": len(group),
                    "attribution_strengths": {key: round(value, 6) for key, value in strengths.items()},
                    "attribution_ambiguous": ambiguous,
                    "frame_budget_ms": self.config.expected_frame_budget_ms,
                    "peak_frame_time_ms": peak_frame,
                },
            ))
        component_groups = self._time_groups(masked_components, lambda item: item[0].timestamp_ns)
        for group in component_groups:
            duration_ns = group[-1][0].timestamp_ns - group[0][0].timestamp_ns
            if len(group) < self.config.sustained_min_samples or duration_ns < self.config.sustained_min_duration_ms * 1e6:
                continue
            strengths: dict[str, float] = {}
            for field in mapping:
                values = [item[1][field]["delta"] for item in group if field in item[1]]
                if values:
                    strengths[field] = statistics.median(values) / self.config.metrics[field].absolute_delta
            ranked = sorted(strengths.items(), key=lambda pair: -pair[1])
            if not ranked:
                continue
            ambiguous = len(ranked) > 1 and ranked[1][1] >= ranked[0][1] * (1.0 - self.config.attribution_margin)
            primary_field = ranked[0][0]
            detected_type: DetectionType = "unknown_frame_degradation" if ambiguous else mapping[primary_field]
            max_z = max(item[1].get(primary_field, {}).get("robust_z", 0.0) for item in group)
            score = min(0.90, 0.55 + 0.03 * max_z)
            output.append(DetectionInterval(
                start_ns=group[0][0].timestamp_ns,
                end_ns=max(group[-1][0].timestamp_ns, group[0][0].timestamp_ns + 1),
                type=detected_type,
                confidence=score,
                score=score,
                severity="regression_only",
                category="component_regression",
                detection_kind="sustained",
                secondary_signals=[f"{field}_regression" for field in strengths if field != primary_field],
                evidence={
                    "metric": primary_field,
                    "primary_metric": primary_field,
                    "baseline_median": round(baselines[primary_field].median, 6),
                    "baseline_scale": round(baselines[primary_field].scale, 6),
                    "peak": round(max(float(getattr(item[0], primary_field) or 0) for item in group), 6),
                    "robust_z": round(max_z, 6),
                    "sample_count": len(group),
                    "attribution_strengths": {key: round(value, 6) for key, value in strengths.items()},
                    "attribution_ambiguous": ambiguous,
                    "frame_impact": False,
                    "reason": "component_regression_masked_by_existing_bottleneck",
                    "frame_budget_ms": self.config.expected_frame_budget_ms,
                    "peak_frame_time_ms": max(float(item[0].frame_time_ms or 0) for item in group),
                },
            ))
        return output

    def _time_aligned_baselines(
        self, point: TelemetryPoint, fallback: dict[str, _BaselineMetric]
    ) -> dict[str, _BaselineMetric]:
        if not self.reference_anchor_ns or not self.current_anchor_ns or not self.reference_telemetry:
            return fallback
        target_ns = self.reference_anchor_ns + (point.timestamp_ns - self.current_anchor_ns)
        radius_ns = int(self.config.reference_alignment_window_ms * 1e6)
        nearby = [
            reference
            for reference in self.reference_telemetry
            if abs(reference.timestamp_ns - target_ns) <= radius_ns
        ]
        if len(nearby) < 3:
            return fallback
        local = self._build_baselines(nearby)
        return local if "frame_time_ms" in local else fallback

    def _time_aligned_resources(
        self, points: list[ResourceTelemetryPoint]
    ) -> tuple[list[ResourceTelemetryPoint], bool]:
        if not self.reference_anchor_ns or not self.current_anchor_ns or not self.reference_resources:
            return points, False
        radius_ns = int(max(self.config.reference_alignment_window_ms, 750.0) * 1e6)
        aligned: list[ResourceTelemetryPoint] = []
        for point in points:
            target_ns = self.reference_anchor_ns + (point.timestamp_ns - self.current_anchor_ns)
            reference = min(
                self.reference_resources,
                key=lambda item: abs(item.timestamp_ns - target_ns),
            )
            if abs(reference.timestamp_ns - target_ns) > radius_ns:
                continue
            updates: dict[str, float | None] = {}
            for field in ("process_rss_mb", "process_pss_mb", "ue_tracked_memory_mb"):
                current_value = getattr(point, field)
                reference_value = getattr(reference, field)
                updates[field] = (
                    float(current_value) - float(reference_value)
                    if current_value is not None and reference_value is not None else None
                )
            aligned.append(point.model_copy(update=updates))
        return (aligned, True) if len(aligned) >= 3 else (points, False)

    def _detect_sync_load_spikes(
        self,
        points: list[TelemetryPoint],
        baselines: dict[str, _BaselineMetric],
        previous_point: TelemetryPoint | None = None,
    ) -> list[DetectionInterval]:
        frame_baseline = baselines["frame_time_ms"]
        hitch_threshold = max(self.config.hitch_absolute_ms, frame_baseline.p99 * self.config.hitch_p99_multiplier)
        output: list[DetectionInterval] = []
        previous: TelemetryPoint | None = previous_point
        for point in points:
            frame = point.frame_time_ms or 0.0
            game_hit, _ = self._abnormal("game_thread_ms", point.game_thread_ms, baselines)
            load_event_delta = self._counter_delta(previous, point, "load_event_count")
            read_delta = self._counter_delta(previous, point, "file_read_bytes")
            object_delta = self._counter_delta(previous, point, "loaded_uobject_count")
            load_duration = point.load_event_duration_ms or 0.0
            direct_load_evidence = load_event_delta > 0 or read_delta >= 1_048_576 or load_duration > 0
            auxiliary_object_evidence = object_delta >= self.config.metrics["loaded_uobject_count"].absolute_delta
            if frame >= hitch_threshold and game_hit and (direct_load_evidence or auxiliary_object_evidence):
                secondary = ["game_thread_hitch"]
                if auxiliary_object_evidence:
                    secondary.append("uobject_count_increase")
                output.append(DetectionInterval(
                    start_ns=point.timestamp_ns,
                    end_ns=point.timestamp_ns + max(1, int(frame * 1e6)),
                    type="synchronous_asset_load",
                    confidence=0.92 if direct_load_evidence else 0.72,
                    score=0.92 if direct_load_evidence else 0.72,
                    severity="severe_hitch",
                    category="frame_degradation",
                    detection_kind="spike",
                    secondary_signals=secondary,
                    evidence={
                        "primary_metric": "frame_time_ms",
                        "frame_time_ms": frame,
                        "hitch_threshold_ms": hitch_threshold,
                        "load_event_count_delta": load_event_delta,
                        "file_read_bytes_delta": read_delta,
                        "load_event_duration_ms": load_duration,
                        "loaded_uobject_count_delta": object_delta,
                        "uobject_is_auxiliary_only": True,
                    },
                ))
            previous = point
        return output

    def _detect_memory_trends(
        self,
        points: list[ResourceTelemetryPoint],
        baselines: dict[str, _BaselineMetric],
        differential: bool = False,
    ) -> list[DetectionInterval]:
        series = self._resource_memory_series(points)
        if len(series) < 3:
            return []
        window_ns = int(self.config.memory_window_seconds * 1e9)
        active: list[tuple[int, float, float]] = []
        for index, (timestamp, value) in enumerate(series):
            window = [(ts, sample) for ts, sample in series[: index + 1] if timestamp - ts <= window_ns]
            if len(window) < 3 or window[-1][0] - window[0][0] < window_ns * 0.8:
                continue
            slope = self._linear_slope(window)
            growth = value - min(sample for _, sample in window)
            baseline = baselines.get("process_memory_mb")
            delta_ok = baseline is None or value - baseline.median >= self.config.metrics["process_memory_mb"].absolute_delta
            if slope >= self.config.memory_slope_mb_s and growth >= self.config.memory_growth_mb and delta_ok:
                active.append((timestamp, slope, growth))
        cadence_ns = int(statistics.median(
            right[0] - left[0] for left, right in zip(series, series[1:])
        )) if len(series) > 1 else int(self.config.merge_gap_ms * 1e6)
        groups = self._time_groups(active, lambda item: item[0], gap_ns=max(int(self.config.merge_gap_ms * 1e6), cadence_ns * 2))
        output = []
        if differential:
            edge_count = min(3, len(series))
            initial_level = statistics.median(value for _, value in series[:edge_count])
            final_level = statistics.median(value for _, value in series[-edge_count:])
            required_persistent_growth = self.config.memory_growth_mb * 1.5
            if final_level - initial_level < required_persistent_growth:
                return []
        for group in groups:
            start = max(series[0][0], group[0][0] - window_ns)
            output.append(DetectionInterval(
                start_ns=start,
                end_ns=max(group[-1][0], start + 1),
                type="memory_retention",
                confidence=min(0.99, 0.65 + 0.08 * max(item[1] for item in group)),
                score=min(0.99, 0.65 + 0.08 * max(item[1] for item in group)),
                severity="resource_growth",
                category="resource_state",
                detection_kind="trend",
                secondary_signals=["process_memory_growth"],
                evidence={
                    "primary_metric": self._resource_memory_metric_name(points),
                    "max_slope_mb_s": round(max(item[1] for item in group), 6),
                    "max_window_growth_mb": round(max(item[2] for item in group), 6),
                        "window_seconds": self.config.memory_window_seconds,
                        "reference_differential": differential,
                },
            ))
        return output

    def _detect_memory_churn(self, points: list[ResourceTelemetryPoint]) -> list[DetectionInterval]:
        active = []
        for point in points:
            allocation = point.allocation_rate or 0.0
            freeing = point.free_rate or 0.0
            if allocation >= self.config.churn_rate_per_second and freeing >= self.config.churn_rate_per_second:
                active.append((point, allocation, freeing))
        output = []
        cadence = [right.timestamp_ns - left.timestamp_ns for left, right in zip(points, points[1:])]
        resource_gap_ns = max(
            int(self.config.merge_gap_ms * 1e6),
            int(statistics.median(cadence) * 2) if cadence else 0,
        )
        for group in self._time_groups(active, lambda item: item[0].timestamp_ns, gap_ns=resource_gap_ns):
            if len(group) < self.config.sustained_min_samples:
                continue
            output.append(DetectionInterval(
                start_ns=group[0][0].timestamp_ns,
                end_ns=max(group[-1][0].timestamp_ns, group[0][0].timestamp_ns + 1),
                type="memory_churn",
                confidence=0.85,
                score=0.85,
                severity="resource_growth",
                category="resource_state",
                detection_kind="rate",
                secondary_signals=["high_allocation_rate", "high_free_rate"],
                evidence={
                    "primary_metric": "allocation_and_free_rate",
                    "peak_allocation_rate": max(item[1] for item in group),
                    "peak_free_rate": max(item[2] for item in group),
                    "sample_count": len(group),
                },
            ))
        return output

    def _correlate_incidents(self, intervals: list[DetectionInterval]) -> list[DetectionInterval]:
        selected: list[DetectionInterval] = []
        priority = {"synchronous_asset_load": 4, "memory_churn": 3, "memory_retention": 2}
        for item in sorted(intervals, key=lambda value: (-priority.get(value.type, 1), -value.confidence, value.start_ns)):
            overlap = next((other for other in selected if self._same_incident(item, other)), None)
            if overlap is None or item.category != overlap.category:
                selected.append(item)
                continue
            extras = [item.type, *item.secondary_signals]
            overlap.secondary_signals = list(dict.fromkeys([*overlap.secondary_signals, *extras]))
        return sorted(selected, key=lambda value: value.start_ns)

    def _time_groups(self, active: list, timestamp, gap_ns: int | None = None) -> list[list]:
        if not active:
            return []
        gap_ns = gap_ns if gap_ns is not None else int(self.config.merge_gap_ms * 1e6)
        groups = [[active[0]]]
        for item in active[1:]:
            if timestamp(item) - timestamp(groups[-1][-1]) <= gap_ns:
                groups[-1].append(item)
            else:
                groups.append([item])
        return groups

    @staticmethod
    def _counter_delta(previous: TelemetryPoint | None, current: TelemetryPoint, field: str) -> float:
        value = getattr(current, field)
        if value is None:
            return 0.0
        old = getattr(previous, field) if previous is not None else None
        return max(0.0, float(value) - float(old)) if old is not None else 0.0

    @staticmethod
    def _memory_value(point: TelemetryPoint) -> float | None:
        for field in ("process_pss_mb", "process_rss_mb", "ue_tracked_memory_mb", "physical_used_mb"):
            value = getattr(point, field)
            if value is not None:
                return float(value)
        return None

    @classmethod
    def _memory_series(cls, points: list[TelemetryPoint]) -> list[tuple[int, float]]:
        output: list[tuple[int, float]] = []
        for point in points:
            value = cls._memory_value(point)
            if value is not None and (not output or output[-1] != (point.timestamp_ns, value)):
                output.append((point.timestamp_ns, value))
        return output

    @staticmethod
    def _memory_metric_name(points: list[TelemetryPoint]) -> str:
        for field in ("process_pss_mb", "process_rss_mb", "ue_tracked_memory_mb", "physical_used_mb"):
            if any(getattr(point, field) is not None for point in points):
                return field
        return "unavailable"

    @staticmethod
    def _resource_memory_value(point: ResourceTelemetryPoint) -> float | None:
        for field in ("process_pss_mb", "process_rss_mb", "ue_tracked_memory_mb"):
            value = getattr(point, field)
            if value is not None:
                return float(value)
        return None

    @classmethod
    def _resource_memory_series(cls, points: list[ResourceTelemetryPoint]) -> list[tuple[int, float]]:
        return [
            (point.timestamp_ns, value)
            for point in points
            if (value := cls._resource_memory_value(point)) is not None
        ]

    @staticmethod
    def _resource_memory_metric_name(points: list[ResourceTelemetryPoint]) -> str:
        for field in ("process_pss_mb", "process_rss_mb", "ue_tracked_memory_mb"):
            if any(getattr(point, field) is not None for point in points):
                return field
        return "unavailable"

    @classmethod
    def _legacy_resources(cls, points: list[TelemetryPoint]) -> list[ResourceTelemetryPoint]:
        """Compatibility for stored v1 artifacts; new ingestion emits one resource sample per batch."""
        output: list[ResourceTelemetryPoint] = []
        previous: tuple[float | None, int | None] | None = None
        for point in points:
            memory = cls._memory_value(point)
            signature = (memory, point.loaded_uobject_count)
            has_rates = point.allocation_rate is not None or point.free_rate is not None
            if memory is None or (signature == previous and not has_rates):
                continue
            output.append(ResourceTelemetryPoint(
                timestamp_ns=point.timestamp_ns,
                process_rss_mb=memory,
                loaded_uobject_count=point.loaded_uobject_count,
                allocation_rate=point.allocation_rate,
                free_rate=point.free_rate,
                allocation_bytes_rate=point.allocation_bytes_rate,
                app_foreground=point.app_foreground,
            ))
            previous = signature
        return output

    @staticmethod
    def _linear_slope(series: list[tuple[int, float]]) -> float:
        if len(series) < 2:
            return 0.0
        origin = series[0][0]
        xs = [(timestamp - origin) / 1e9 for timestamp, _ in series]
        ys = [value for _, value in series]
        x_mean, y_mean = statistics.fmean(xs), statistics.fmean(ys)
        denominator = sum((value - x_mean) ** 2 for value in xs)
        return sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys)) / denominator if denominator else 0.0

    @staticmethod
    def _same_incident(first: DetectionInterval, second: DetectionInterval) -> bool:
        if interval_iou(first.start_ns, first.end_ns, second.start_ns, second.end_ns) >= 0.5:
            return True
        intersection = max(0, min(first.end_ns, second.end_ns) - max(first.start_ns, second.start_ns))
        shorter = min(first.end_ns - first.start_ns, second.end_ns - second.start_ns)
        return shorter > 0 and intersection / shorter >= 0.8


class GroundTruthInterval(BaseModel):
    fault_id: str
    workload_evidence: dict = Field(default_factory=dict)
    type: FaultType
    actual_start_ns: int
    actual_end_ns: int
    actual_intensity: float
    observable_effect_start_ns: int | None = None
    observable_effect_end_ns: int | None = None
    status: Literal["completed", "failed", "unavailable"] = "completed"
    detail: str = ""


class EvaluationReport(BaseModel):
    precision: float
    recall: float
    f1: float
    mean_iou: float
    type_accuracy: float
    macro_f1: float
    true_positives: int
    false_positives: int
    false_negatives: int
    false_positives_per_hour: float
    matches: list[dict]
    per_type: dict[str, dict[str, float | int]] = Field(default_factory=dict)


def interval_iou(a_start: int, a_end: int, b_start: int, b_end: int) -> float:
    intersection = max(0, min(a_end, b_end) - max(a_start, b_start))
    union = max(a_end, b_end) - min(a_start, b_start)
    return intersection / union if union > 0 else 0.0


def _match_score(expected: GroundTruthInterval, detected: DetectionInterval, iou_threshold: float) -> tuple[bool, float, str]:
    start = expected.observable_effect_start_ns or expected.actual_start_ns
    end = expected.observable_effect_end_ns or expected.actual_end_ns
    if expected.type == "synchronous_asset_load":
        tolerance_ns = 500_000_000
        detected_time = detected.start_ns
        distance = 0 if start <= detected_time <= end else min(abs(detected_time - start), abs(detected_time - end))
        return distance <= tolerance_ns, max(0.0, 1.0 - distance / tolerance_ns), "point_tolerance_500ms"
    iou = interval_iou(start, end, detected.start_ns, detected.end_ns)
    return iou >= iou_threshold, iou, "observable_effect_iou" if expected.observable_effect_start_ns else "injection_iou"


def evaluate_detections(
    ground_truth: list[GroundTruthInterval],
    detections: list[DetectionInterval],
    run_duration_seconds: float,
    iou_threshold: float = 0.3,
) -> EvaluationReport:
    truth = [item for item in ground_truth if item.status == "completed"]
    candidates: list[tuple[float, int, int, str]] = []
    for truth_index, expected in enumerate(truth):
        for detected_index, detected in enumerate(detections):
            matched, score, method = _match_score(expected, detected, iou_threshold)
            if matched:
                candidates.append((score, truth_index, detected_index, method))
    used_truth: set[int] = set()
    used_detected: set[int] = set()
    matches: list[dict] = []
    for score, truth_index, detected_index, method in sorted(candidates, reverse=True):
        if truth_index in used_truth or detected_index in used_detected:
            continue
        used_truth.add(truth_index)
        used_detected.add(detected_index)
        expected, detected = truth[truth_index], detections[detected_index]
        effect_start = expected.observable_effect_start_ns or expected.actual_start_ns
        effect_end = expected.observable_effect_end_ns or expected.actual_end_ns
        overlap = max(0, min(effect_end, detected.end_ns) - max(effect_start, detected.start_ns))
        expected_duration = max(1, effect_end - effect_start)
        matches.append({
            "fault_id": expected.fault_id,
            "expected_type": expected.type,
            "detected_type": detected.type,
            "iou": round(interval_iou(effect_start, effect_end, detected.start_ns, detected.end_ns), 6),
            "match_score": round(score, 6),
            "matching_method": method,
            "iou_applicable": expected.type != "synchronous_asset_load",
            "type_correct": expected.type == detected.type,
            "start_error_ms": round((detected.start_ns - effect_start) / 1e6, 3),
            "end_error_ms": round((detected.end_ns - effect_end) / 1e6, 3),
            "coverage": round(overlap / expected_duration, 6),
        })
    tp = len(matches)
    fp = len(detections) - tp
    fn = len(truth) - tp
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    interval_ious = [item["iou"] for item in matches if item["iou_applicable"]]
    mean_iou = (
        statistics.fmean(interval_ious)
        if interval_ious
        else (1.0 if matches or (not truth and not detections) else 0.0)
    )
    type_accuracy = sum(item["type_correct"] for item in matches) / tp if tp else (1.0 if not truth else 0.0)
    labels = sorted({item.type for item in truth} | {item.type for item in detections})
    per_type: dict[str, dict[str, float | int]] = {}
    per_type_f1 = []
    for label in labels:
        label_tp = sum(item["expected_type"] == label and item["type_correct"] for item in matches)
        label_fp = sum(item.type == label for item in detections) - label_tp
        label_fn = sum(item.type == label for item in truth) - label_tp
        denominator = 2 * label_tp + label_fp + label_fn
        label_f1 = 2 * label_tp / denominator if denominator else 1.0
        per_type[label] = {"true_positives": label_tp, "false_positives": label_fp, "false_negatives": label_fn, "f1": label_f1}
        per_type_f1.append(label_f1)
    macro_f1 = statistics.fmean(per_type_f1) if per_type_f1 else 1.0
    hours = max(run_duration_seconds, 1e-9) / 3600.0
    values = [precision, recall, f1, mean_iou, type_accuracy, macro_f1]
    if any(not math.isfinite(value) for value in values):
        raise ValueError("evaluation produced a non-finite metric")
    return EvaluationReport(
        precision=precision, recall=recall, f1=f1, mean_iou=mean_iou,
        type_accuracy=type_accuracy, macro_f1=macro_f1, true_positives=tp,
        false_positives=fp, false_negatives=fn, false_positives_per_hour=fp / hours,
        matches=matches, per_type=per_type,
    )
