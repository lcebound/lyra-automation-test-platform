from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class TestRef(BaseModel):
    test_id: str = Field(min_length=3, max_length=512)
    version: str | None = Field(default=None, max_length=128)

    @field_validator("test_id")
    @classmethod
    def validate_type_prefix(cls, value: str) -> str:
        if ":" not in value:
            raise ValueError("test_id must use an explicit type prefix such as case:<id>")
        kind, identifier = value.split(":", 1)
        if kind not in {"case", "suite", "pipeline"} or not identifier.strip():
            raise ValueError("unsupported or empty test reference")
        return f"{kind}:{identifier.strip()}"


class BuildRef(BaseModel):
    id: str = Field(min_length=1, max_length=255)
    sha256: str | None = Field(default=None, min_length=64, max_length=64)
    revision: str | None = Field(default=None, max_length=255)
    configuration: str | None = Field(default=None, max_length=128)


class TargetSelector(BaseModel):
    target_kind: Literal["android", "windows_client", "windows_server"] = "android"
    target_id: str | None = Field(default=None, max_length=255)
    resource_pool: str | None = Field(default=None, max_length=255)
    environment_fingerprint: str | None = Field(default=None, max_length=255)
    labels: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)


class ActionConstraints(BaseModel):
    timeout_seconds: int = Field(default=600, ge=1, le=21600)
    max_device_minutes: int | None = Field(default=None, ge=1, le=1440)


class RunSubmit(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    project_id: str = Field(min_length=1, max_length=128)
    investigation_id: str | None = Field(default=None, max_length=255)
    action_id: str = Field(min_length=1, max_length=255)
    idempotency_key: str = Field(min_length=1, max_length=512)
    capability_id: Literal["test.run"] = "test.run"
    capability_version: Literal["1.0.0"] = "1.0.0"
    test_ref: TestRef
    build_ref: BuildRef | None = None
    target_selector: TargetSelector = Field(default_factory=TargetSelector)
    parameters: dict[str, Any] = Field(default_factory=dict)
    constraints: ActionConstraints = Field(default_factory=ActionConstraints)
    origin: Literal["agent", "user", "platform"] = "agent"
    root_event_id: str | None = Field(default=None, max_length=255)
    causation_id: str | None = Field(default=None, max_length=255)
    investigation_depth: int = Field(default=0, ge=0, le=32)


class RunComparisonRequest(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    project_id: str = Field(min_length=1, max_length=128)
    baseline_run_id: str = Field(min_length=1, max_length=255)
    candidate_run_id: str = Field(min_length=1, max_length=255)
    metrics: list[str] = Field(default_factory=list, max_length=100)

