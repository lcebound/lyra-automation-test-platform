from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class InvestigationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=128)
    project_id: str = Field(min_length=1, max_length=128)
    goal: str = Field(min_length=1, max_length=4000)
    scope: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, int] = Field(default_factory=dict)


class InvestigationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    kind: Literal["context", "decision", "evidence"] = "context"
    content: str = Field(min_length=1, max_length=16000)


class ReopenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str | None = Field(default=None, max_length=4000)
    budget: dict[str, int] = Field(default_factory=dict)


class NextStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["query", "experiment", "report", "request_input"]
    objective_id: str
    hypothesis_ids: list[str] = Field(default_factory=list)
    capability_id: str | None = None
    provider_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    expected_observation: str = ""
    reason_summary: str


class ReportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str
    resolution: Literal[
        "diagnosed", "not_reproduced", "inconclusive", "capability_missing", "budget_exhausted", "system_error"
    ]
    facts: list[dict[str, Any]] = Field(default_factory=list)
    hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    reproduced: bool = False
    fix_applied: bool = False
    fix_verified: bool = False

