from __future__ import annotations

import os
from typing import Any

import httpx


class PlatformProvider:
    """HTTP provider used by Activities; credentials never enter model context."""

    def __init__(self, base_url: str | None = None, token: str | None = None) -> None:
        self.base_url = (base_url or os.getenv("PLATFORM_API_URL", "http://127.0.0.1:18080")).rstrip("/")
        self.token = token if token is not None else os.getenv("PLATFORM_API_TOKEN", "")

    def capabilities(self, project_id: str) -> dict[str, Any]:
        return self._request("GET", "/api/integrations/v1/capabilities", params={"project_id": project_id})

    def get_run(self, run_ref: dict[str, str]) -> dict[str, Any]:
        return self._request(
            "GET", f"/api/integrations/v1/runs/{run_ref['run_id']}", params={"project_id": run_ref["project_id"]},
        )

    def evidence(self, run_ref: dict[str, str]) -> dict[str, Any]:
        return self._request(
            "GET", f"/api/integrations/v1/runs/{run_ref['run_id']}/evidence",
            params={"project_id": run_ref["project_id"]},
        )

    def submit_run(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/api/integrations/v1/runs", json=request)

    def find_by_action(self, project_id: str, action_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/api/integrations/v1/runs/by-action/{action_id}", params={"project_id": project_id},
        )

    def cancel(self, run_ref: dict[str, str]) -> dict[str, Any]:
        return self._request(
            "POST", f"/api/integrations/v1/runs/{run_ref['run_id']}/cancel",
            params={"project_id": run_ref["project_id"]},
        )

    def _request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        headers = kwargs.setdefault("headers", {})
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        response = httpx.request(method, self.base_url + path, timeout=15.0, **kwargs)
        response.raise_for_status()
        return response.json()

