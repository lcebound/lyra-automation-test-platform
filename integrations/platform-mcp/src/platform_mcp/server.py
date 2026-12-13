from __future__ import annotations

import base64
import os
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from platform_mcp.client import PlatformClient


class TestRef(BaseModel):
    test_id: str = Field(description="Explicit case:<id>, suite:<id>, or pipeline:<id> reference")
    version: str | None = None


class BuildRef(BaseModel):
    id: str
    sha256: str | None = None
    revision: str | None = None
    configuration: str | None = None


class TargetSelector(BaseModel):
    target_kind: Literal["android", "windows_client", "windows_server"] = "android"
    target_id: str | None = None
    resource_pool: str | None = None
    environment_fingerprint: str | None = None
    labels: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)


class RunConstraints(BaseModel):
    timeout_seconds: int = Field(default=600, ge=1, le=21600)
    max_device_minutes: int | None = Field(default=None, ge=1, le=1440)


class RunSubmit(BaseModel):
    project_id: str | None = None
    investigation_id: str | None = None
    action_id: str
    idempotency_key: str
    capability_id: Literal["test.run"] = "test.run"
    capability_version: Literal["1.0.0"] = "1.0.0"
    test_ref: TestRef
    build_ref: BuildRef | None = None
    target_selector: TargetSelector = Field(default_factory=TargetSelector)
    parameters: dict[str, Any] = Field(default_factory=dict)
    constraints: RunConstraints = Field(default_factory=RunConstraints)
    origin: Literal["agent", "user", "platform"] = "agent"
    root_event_id: str | None = None
    causation_id: str | None = None
    investigation_depth: int = Field(default=0, ge=0, le=32)


mcp = MCPServer("Lyra Game Test Platform", log_level=os.getenv("MCP_LOG_LEVEL", "INFO"))
client = PlatformClient()


def _project(value: str | None) -> str:
    project_id = (value or os.getenv("PLATFORM_PROJECT_ID", "")).strip()
    if not project_id:
        raise ValueError("project_id or PLATFORM_PROJECT_ID is required")
    return project_id


@mcp.tool()
async def gt_capabilities_list(project_id: str | None = None) -> dict[str, Any]:
    """List validated game-test capabilities available to this project."""
    return await client.get(
        "/api/integrations/v1/capabilities", params={"project_id": _project(project_id)}
    )


@mcp.tool()
async def gt_tests_search(
    query: str = "",
    target_kind: str | None = None,
    page: int = 1,
    page_size: int = 50,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Search registered tests. Returned test_ref values are safe inputs to run submission."""
    return await client.get(
        "/api/integrations/v1/tests",
        params={
            "project_id": _project(project_id),
            "query": query,
            "target_kind": target_kind,
            "page": page,
            "page_size": page_size,
        },
    )


@mcp.tool()
async def gt_targets_list(project_id: str | None = None) -> dict[str, Any]:
    """List target health and schedulability without reserving a target."""
    return await client.get(
        "/api/integrations/v1/targets", params={"project_id": _project(project_id)}
    )


@mcp.tool()
async def gt_runs_submit(request: RunSubmit) -> dict[str, Any]:
    """Submit one bounded registered test action using the required idempotency key."""
    payload = request.model_dump(mode="json", exclude_none=True)
    payload["project_id"] = _project(request.project_id)
    payload["schema_version"] = "1.0"
    return await client.post("/api/integrations/v1/runs", json=payload)


@mcp.tool()
async def gt_runs_get(run_id: str, project_id: str | None = None) -> dict[str, Any]:
    """Read normalized execution status, test verdict, findings, and evidence reference."""
    return await client.get(
        f"/api/integrations/v1/runs/{run_id}", params={"project_id": _project(project_id)}
    )


@mcp.tool()
async def chaos_run_get(run_id: str) -> dict[str, Any]:
    """Read a native chaos run by its UUID: case, injected faults, measured assertions and cleanup.

    For an integration event, use observation.native_reference.id, not the external run-* ID.
    The returned object is the platform's original chaos report, without conversion.
    """
    return await client.get(f"/api/chaos/runs/{run_id}")


@mcp.tool()
async def chaos_run_observations(run_id: str, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    """Read original chronological chaos observations, including fault started/stopped receipts and assertions."""
    return await client.get(f"/api/chaos/runs/{run_id}/observations", params={"offset": offset, "limit": limit})


@mcp.tool()
async def gt_runs_find_by_action(
    action_id: str, project_id: str | None = None
) -> dict[str, Any]:
    """Reconcile an uncertain write by its stable action identity before retrying."""
    return await client.get(
        f"/api/integrations/v1/runs/by-action/{action_id}",
        params={"project_id": _project(project_id)},
    )


@mcp.tool()
async def gt_runs_cancel(run_id: str, project_id: str | None = None) -> dict[str, Any]:
    """Cooperatively cancel a run owned by this integration identity."""
    return await client.post(
        f"/api/integrations/v1/runs/{run_id}/cancel",
        params={"project_id": _project(project_id)},
    )


@mcp.tool()
async def gt_evidence_list(run_id: str, project_id: str | None = None) -> dict[str, Any]:
    """List stable evidence records and provenance for a run."""
    return await client.get(
        f"/api/integrations/v1/runs/{run_id}/evidence",
        params={"project_id": _project(project_id)},
    )


@mcp.tool()
async def gt_evidence_read(
    artifact_id: str,
    offset: int = 0,
    limit: int = 1024 * 1024,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Read a bounded evidence range; binary content is returned as base64."""
    content, headers = await client.read(
        f"/api/integrations/v1/artifacts/{artifact_id}/content",
        params={
            "project_id": _project(project_id),
            "offset": offset,
            "limit": limit,
        },
    )
    content_type = headers.get("content-type", "application/octet-stream")
    if content_type.startswith("text/") or "json" in content_type or "xml" in content_type:
        encoding, value = "utf-8", content.decode("utf-8", errors="replace")
    else:
        encoding, value = "base64", base64.b64encode(content).decode("ascii")
    return {
        "artifact_id": artifact_id,
        "content_type": content_type,
        "encoding": encoding,
        "content": value,
        "sha256": headers.get("etag", "").strip('"').removeprefix("sha256:"),
        "size_bytes": int(headers.get("x-artifact-size", len(content))),
        "offset": int(headers.get("x-content-offset", offset)),
        "returned_bytes": len(content),
    }


@mcp.tool()
async def gt_runs_compare(
    baseline_run_id: str,
    candidate_run_id: str,
    metrics: list[str] | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Compare matching-environment run metrics or return an explicit non-comparable result."""
    return await client.post(
        "/api/integrations/v1/comparisons",
        json={
            "schema_version": "1.0",
            "project_id": _project(project_id),
            "baseline_run_id": baseline_run_id,
            "candidate_run_id": candidate_run_id,
            "metrics": metrics or [],
        },
    )


def main() -> None:
    transport = os.getenv("MCP_TRANSPORT", "stdio").strip().lower()
    if transport == "stdio":
        mcp.run()
        return
    if transport != "streamable-http":
        raise RuntimeError("MCP_TRANSPORT must be stdio or streamable-http")
    mcp.run(
        transport="streamable-http",
        host=os.getenv("MCP_HOST", "127.0.0.1"),
        port=int(os.getenv("MCP_PORT", "8010")),
        streamable_http_path=os.getenv("MCP_PATH", "/mcp"),
        json_response=True,
    )


if __name__ == "__main__":
    main()
