"""Versioned workload controls shared by chaos and performance experiments."""
from __future__ import annotations

from typing import Literal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class FaultWorkload(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    execution_thread: Literal["game_thread", "worker"] = "worker"
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    growth_seconds: float | None = Field(default=None, ge=0.05, le=30)
    ramp_up_seconds: float | None = Field(default=None, ge=0, le=30)
    hold_seconds: float | None = Field(default=None, ge=0, le=30)
    ramp_down_seconds: float | None = Field(default=None, ge=0, le=30)
    target_allocations_per_sec: int | None = Field(default=None, ge=1, le=10000)
    max_mib_per_sec: float | None = Field(default=None, ge=0.001, le=512)
    allocation_rate_per_second: int = Field(default=1000, ge=1, le=10000)
    allocation_mib_per_second: float = Field(default=64, ge=0.001, le=512)
    min_block_bytes: int = Field(default=64, ge=64, le=1024 * 1024)
    max_block_bytes: int = Field(default=1024 * 1024, ge=64, le=1024 * 1024)
    min_lifetime_ms: float = Field(default=20, ge=1, le=30000)
    max_lifetime_ms: float = Field(default=1000, ge=1, le=30000)
    max_live_blocks: int = Field(default=1024, ge=1, le=4096)
    max_live_mib: float = Field(default=64, ge=0.001, le=128)
    touch_pages: bool = False
    buffer_mib: int = Field(default=16, ge=1, le=64)
    chunk_bytes: int = Field(default=256 * 1024, ge=64, le=1024 * 1024)

    @model_validator(mode="after")
    def validate_bounds(self) -> "FaultWorkload":
        phases = (self.ramp_up_seconds, self.hold_seconds, self.ramp_down_seconds)
        if any(value is not None for value in phases):
            if any(value is None for value in phases):
                raise ValueError("ramp_up_seconds, hold_seconds and ramp_down_seconds must be provided together")
            if not 0.25 <= sum(phases) <= 30:
                raise ValueError("memory phase duration must be in [0.25, 30] seconds")
            if self.growth_seconds is not None:
                raise ValueError("use explicit phases or legacy growth_seconds, not both")
        if self.min_block_bytes > self.max_block_bytes:
            raise ValueError("min_block_bytes must not exceed max_block_bytes")
        if self.min_lifetime_ms > self.max_lifetime_ms:
            raise ValueError("min_lifetime_ms must not exceed max_lifetime_ms")
        if self.max_block_bytes > self.max_live_mib * 1024 * 1024:
            raise ValueError("max_block_bytes must fit in max_live_mib")
        if self.chunk_bytes > self.buffer_mib * 1024 * 1024:
            raise ValueError("chunk_bytes must fit in buffer_mib")
        return self

    @property
    def phase_duration(self) -> float | None:
        if self.ramp_up_seconds is None:
            return None
        return self.ramp_up_seconds + self.hold_seconds + self.ramp_down_seconds

    @property
    def required_version(self) -> int:
        return 3 if self.phase_duration is not None or self.target_allocations_per_sec is not None or self.max_mib_per_sec is not None else 2


WORKLOAD_TYPES = frozenset({"memory_retention", "memory_churn", "memory_bandwidth", "disk_io"})


def validate_workload(kind: str, duration: float, pattern: str, intensity: float | None,
                      workload: FaultWorkload | None) -> None:
    if workload is None:
        return
    if kind not in WORKLOAD_TYPES:
        raise ValueError(f"{kind} does not support workload controls")
    if workload.phase_duration is not None:
        if kind != "memory_retention":
            raise ValueError("memory phases are only valid for memory_retention")
        if abs(workload.phase_duration - duration) > 1e-6:
            raise ValueError("duration_seconds must equal ramp_up + hold + ramp_down")
    if kind != "memory_churn" and (workload.target_allocations_per_sec is not None or workload.max_mib_per_sec is not None):
        raise ValueError("allocator target/budget fields are only valid for memory_churn")
    growth = workload.growth_seconds
    if growth is not None:
        if kind != "memory_retention":
            raise ValueError("growth_seconds is only valid for memory_retention")
        if growth > duration or (pattern == "recover" and growth * 2 > duration):
            raise ValueError("growth/recovery window must fit in duration_seconds")
    if kind == "memory_retention" and intensity is not None and intensity > workload.max_live_mib:
        raise ValueError("retained target must fit in max_live_mib")


def require_workload_capability(fault: dict[str, Any], capabilities: dict[str, Any]) -> None:
    if fault.get("workload_version", 1) >= 2 or fault.get("workload"):
        version = capabilities.get("workload_version")
        required = max(2, int(fault.get("workload_version", 2)))
        workload = FaultWorkload.model_validate(fault.get("workload") or {})
        required = max(required, workload.required_version)
        if not isinstance(version, (int, float)) or version < required:
            raise RuntimeError(f"runtime does not support workload version {required}; rebuild the UE plugin")


def validate_workload_payload(fault: dict[str, Any]) -> None:
    if fault.get("workload_version", 1) >= 2 or fault.get("workload"):
        workload = FaultWorkload.model_validate(fault.get("workload") or {})
        validate_workload(str(fault.get("type")), float(fault.get("duration_seconds", 0)),
                          str(fault.get("pattern", "sustained")), fault.get("intensity"), workload)


def validate_workload_receipt(fault: dict[str, Any], finished: dict[str, Any]) -> dict[str, Any]:
    """Fail closed for v2; old runtimes can still execute v1 experiments."""
    evidence = finished.get("workload_evidence") or {}
    if fault.get("workload_version", 1) >= 2 or fault.get("workload"):
        if (not isinstance(evidence, dict) or evidence.get("workload_version", 0) < max(2, fault.get("workload_version", 2))
                or evidence.get("stopped") is not True or evidence.get("released") is not True
                or evidence.get("failed") is not False
                or finished.get("restoration_verified") is not True):
            raise RuntimeError("v2 workload stop/release evidence is missing or failed")
        kind = fault.get("type")
        if kind in {"memory_bandwidth", "disk_io"}:
            if float(evidence.get("processed_bytes", 0)) <= 0 or float(evidence.get("operation_count", 0)) <= 0:
                raise RuntimeError("workload completed no read/write operations")
        elif kind == "memory_churn":
            if (float(evidence.get("allocation_count", 0)) <= 0
                    or evidence.get("allocated_bytes") != evidence.get("freed_bytes")):
                raise RuntimeError("allocator workload has no complete allocation/release evidence")
        elif kind == "memory_retention" and float(evidence.get("peak_live_bytes", 0)) <= 0:
            raise RuntimeError("retention workload has no actual memory allocation evidence")
    return evidence if isinstance(evidence, dict) else {}
