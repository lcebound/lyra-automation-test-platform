from __future__ import annotations

import os
import uuid
from typing import Any

import httpx


class AgentServiceUnavailable(RuntimeError):
    pass


class AgentServiceClient:
    """Narrow operator-facing client; platform projections remain MQ-driven."""

    def __init__(self, base_url: str | None = None, timeout_seconds: float = 10.0) -> None:
        self.base_url = (base_url or os.getenv("GAME_TEST_AGENT_URL", "http://127.0.0.1:8090")).rstrip("/")
        self.timeout_seconds = timeout_seconds

    def create(self, *, project_id: str, goal: str, scope: dict[str, Any], budget: dict[str, int]) -> dict:
        return self._request(
            "POST", "/v1/investigations",
            headers={"Idempotency-Key": str(uuid.uuid4())},
            json={
                "tenant_id": os.getenv("AGENT_TENANT_ID", "default"), "project_id": project_id,
                "goal": goal, "scope": scope, "budget": budget,
            },
        )

    def input(self, investigation_id: str, *, project_id: str, expected_revision: int, kind: str, content: str) -> dict:
        return self._request(
            "POST", f"/v1/investigations/{investigation_id}/inputs",
            headers=self._scope_headers(project_id),
            json={"expected_revision": expected_revision, "kind": kind, "content": content},
        )

    def cancel(self, investigation_id: str, *, project_id: str) -> dict:
        return self._request(
            "POST", f"/v1/investigations/{investigation_id}/cancel",
            headers=self._scope_headers(project_id), json={},
        )

    def reopen(self, investigation_id: str, *, project_id: str, goal: str | None, budget: dict[str, int]) -> dict:
        return self._request(
            "POST", f"/v1/investigations/{investigation_id}/reopen",
            headers={**self._scope_headers(project_id), "Idempotency-Key": str(uuid.uuid4())},
            json={"goal": goal, "budget": budget},
        )

    def _request(self, method: str, path: str, **kwargs) -> dict:
        token = os.getenv("GAME_TEST_AGENT_TOKEN", "").strip()
        headers = kwargs.setdefault("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = httpx.request(method, self.base_url + path, timeout=self.timeout_seconds, **kwargs)
        except httpx.HTTPError as exc:
            raise AgentServiceUnavailable(f"Agent service is unavailable: {exc}") from exc
        if response.status_code >= 400:
            detail = response.json().get("detail", response.text) if response.content else response.reason_phrase
            raise AgentServiceUnavailable(f"Agent service rejected the request ({response.status_code}): {detail}")
        return response.json()

    @staticmethod
    def _scope_headers(project_id: str) -> dict[str, str]:
        return {"X-Tenant-ID": os.getenv("AGENT_TENANT_ID", "default"), "X-Project-ID": project_id}

