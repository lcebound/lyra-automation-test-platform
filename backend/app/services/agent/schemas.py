from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentTaskRequest(BaseModel):
    message: str = Field(min_length=1)
    task_type: Literal["test_case_generation"] | None = None
    target_platforms: list[str] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)
    auto_confirm: bool = False


class TestSpecReviewRequest(BaseModel):
    llm: dict[str, Any] = Field(default_factory=dict)
    testspec: dict[str, Any] = Field(default_factory=dict)
    review_comments: list[str] = Field(default_factory=list)


class AgentRegenerateRequest(BaseModel):
    user_feedback: str = ""
    testspec: dict[str, Any] = Field(default_factory=dict)
    llm: dict[str, Any] = Field(default_factory=dict)


class PatchApprovalRequest(BaseModel):
    llm: dict[str, Any] = Field(default_factory=dict)
    execute_build: bool = False
    execute_test: bool = False
    review_comments: list[str] = Field(default_factory=list)


class AgentTask(BaseModel):
    id: str
    task_type: str
    message: str
    status: str
    created_at: str
    updated_at: str
    summary: str = ""
    result: dict[str, Any] = Field(default_factory=dict)


class AgentResponse(BaseModel):
    task: AgentTask
    plan: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    message: str


class AgentToolSpec(BaseModel):
    name: str
    description: str
    permission: str = "read_only"
    input_schema: dict[str, Any] = Field(default_factory=dict)


class TestCaseDraft(BaseModel):
    id: str
    name: str
    framework: str
    suite: str
    description: str
    target_platforms: list[str]
    automation_path: str
    run_filter: str
    map_name: str
    tags: list[str]
    status: str = "draft"
    priority: int = 50
    risks: list[str] = Field(default_factory=list)
    validation: dict[str, Any] = Field(default_factory=dict)
    source_task_id: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
