from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


VisualStatus = Literal["pass", "fail", "review", "unavailable", "not_applicable"]
AnalysisStatus = Literal["queued", "running", "completed", "failed", "canceled"]


class NormalizedRegion(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def within_image(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError("region must remain inside normalized image bounds")
        return self


class ScreenshotMetadata(BaseModel):
    build_hash: str = Field(default="", max_length=255)
    platform: Literal["android", "windows", "windows_client", "windows_editor", "server"]
    device: str = Field(default="", max_length=255)
    gpu: str = Field(default="", max_length=255)
    driver: str = Field(default="", max_length=255)
    map_name: str = Field(default="", max_length=512)
    camera: str = Field(default="", max_length=255)
    quality: str = Field(default="", max_length=128)
    rhi: str = Field(default="", max_length=128)
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    orientation: Literal["landscape", "portrait", "unknown"] = "unknown"
    language: str = Field(default="", max_length=64)
    ui_scale: float = Field(default=1.0, gt=0, le=10)
    scene_version: str = Field(default="", max_length=255)
    game_state: dict[str, Any] = Field(default_factory=dict)
    capture_source: str = Field(default="game", max_length=128)
    foreground_verified: bool = False
    scene_ready_verified: bool = False
    stability_verified: bool = False
    captured_at: str = ""


class VisualPolicy(BaseModel):
    version: str = Field(default="visual-policy-v1", min_length=1, max_length=255)
    black_luminance_threshold: float = Field(default=0.035, ge=0, le=1)
    black_pixel_ratio: float = Field(default=0.985, ge=0, le=1)
    baseline_review_threshold: float = Field(default=0.035, ge=0, le=1)
    baseline_fail_threshold: float = Field(default=0.12, ge=0, le=1)
    changed_pixel_threshold: float = Field(default=0.10, ge=0, le=1)

    @model_validator(mode="after")
    def ordered_thresholds(self):
        if self.baseline_review_threshold > self.baseline_fail_threshold:
            raise ValueError("baseline review threshold cannot exceed fail threshold")
        return self


class InspectionCreate(BaseModel):
    run_id: str = Field(min_length=1, max_length=255)
    attempt_id: str = Field(min_length=1, max_length=255)
    case_id: str = Field(min_length=1, max_length=255)
    checkpoint_id: str = Field(min_length=1, max_length=255)
    source_artifact_id: str = Field(min_length=1, max_length=1024)
    execution_source: Literal["real", "simulated"] = "real"
    required: bool = False
    applicable: bool = True
    detector: Literal["rules", "baseline", "rules_and_baseline"] = "rules_and_baseline"
    roi: NormalizedRegion | None = None
    metadata: ScreenshotMetadata
    policy: VisualPolicy = Field(default_factory=VisualPolicy)
    model_version: str = ""


class InspectionReview(BaseModel):
    decision: Literal["pass", "fail", "review"]
    actor: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=2000)


class BaselineCreate(BaseModel):
    case_id: str = Field(min_length=1, max_length=255)
    checkpoint_id: str = Field(min_length=1, max_length=255)
    source_artifact_id: str = Field(min_length=1, max_length=1024)
    version: str = Field(min_length=1, max_length=255)
    metadata: ScreenshotMetadata
    masks: list[NormalizedRegion] = Field(default_factory=list, max_length=32)
    actor: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=2000)


class BaselineReview(BaseModel):
    actor: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=2000)


class BaselineFromInspectionCreate(BaseModel):
    version: str = Field(min_length=1, max_length=255)
    masks: list[NormalizedRegion] = Field(default_factory=list, max_length=32)
    actor: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=2000)
