from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx


class AgentServiceUnavailable(RuntimeError):
    pass


class AgentServiceClient:
    """Narrow operator-facing client; platform projections remain MQ-driven."""

    def __init__(self, base_url: str | None = None, timeout_seconds: float = 10.0) -> None:
        self.base_url = (base_url or os.getenv("GAME_TEST_AGENT_URL", "http://127.0.0.1:8080")).rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._connection_lock = threading.Lock()
        self._connection_cache: dict[str, Any] | None = None
        self._connection_checked = 0.0

    def connection_status(self) -> dict[str, Any]:
        """Check the general Agent's readiness without creating an investigation."""
        with self._connection_lock:
            if self._connection_cache is not None and time.monotonic() - self._connection_checked < 5:
                return dict(self._connection_cache)
            headers = {}
            token = os.getenv("GAME_TEST_AGENT_TOKEN", "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                response = httpx.request(
                    "GET", self.base_url + "/readyz", headers=headers,
                    timeout=min(self.timeout_seconds, 2.0),
                    trust_env=False,
                )
                if response.status_code in {401, 403}:
                    status = "unauthorized"
                elif response.status_code == 503:
                    status = "not_ready"
                elif response.status_code != 200:
                    status = "invalid_response"
                else:
                    payload = response.json()
                    status = "connected" if isinstance(payload, dict) and payload.get("status") == "ready" else "invalid_response"
            except httpx.HTTPError:
                status = "disconnected"
            except ValueError:
                status = "invalid_response"
            result = {
                "status": status,
                "connected": status == "connected",
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }
            self._connection_cache = result
            self._connection_checked = time.monotonic()
            return dict(result)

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
            response = httpx.request(method, self.base_url + path, timeout=self.timeout_seconds, trust_env=False, **kwargs)
        except httpx.HTTPError as exc:
            raise AgentServiceUnavailable(f"Agent service is unavailable: {exc}") from exc
        if response.status_code >= 400:
            # Proxies can return HTML, plain text or a JSON array. Never echo an
            # untrusted upstream body (which may contain credentials) to the UI.
            raise AgentServiceUnavailable(f"Agent service rejected the request ({response.status_code})")
        try:
            payload = response.json()
        except ValueError as exc:
            raise AgentServiceUnavailable("Agent service returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise AgentServiceUnavailable("Agent service returned an invalid response object")
        return payload

    @staticmethod
    def _scope_headers(project_id: str) -> dict[str, str]:
        return {"X-Tenant-ID": os.getenv("AGENT_TENANT_ID", "default"), "X-Project-ID": project_id}

