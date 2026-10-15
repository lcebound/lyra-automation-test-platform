from __future__ import annotations

import os
from typing import Any

import httpx


class PlatformApiError(RuntimeError):
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        error = payload.get("error") or payload.get("detail") or {}
        if not isinstance(error, dict):
            error = {"message": str(error)}
        self.status_code = status_code
        self.payload = error
        super().__init__(str(error.get("message") or f"Platform API returned HTTP {status_code}"))


class PlatformClient:
    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout_seconds: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("PLATFORM_API_URL", "")).strip().rstrip("/")
        if not self.base_url:
            raise RuntimeError("PLATFORM_API_URL is required")
        self.token = token if token is not None else os.getenv("PLATFORM_SERVICE_TOKEN", "").strip()
        timeout = timeout_seconds or float(os.getenv("PLATFORM_API_TIMEOUT_SECONDS", "30"))
        self.http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            trust_env=False,
            headers={
                "Accept": "application/json",
                **({"Authorization": f"Bearer {self.token}"} if self.token else {}),
            },
        )

    async def close(self) -> None:
        await self.http.aclose()

    async def get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._request("GET", path, params=params)

    async def post(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._request("POST", path, params=params, json=json)

    async def read(
        self, path: str, *, params: dict[str, Any]
    ) -> tuple[bytes, dict[str, str]]:
        response = await self.http.get(path, params=self._clean(params))
        if response.is_error:
            self._raise(response)
        return response.content, dict(response.headers)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = await self.http.request(
            method, path, params=self._clean(params or {}), json=json
        )
        if response.is_error:
            self._raise(response)
        value = response.json()
        if not isinstance(value, dict):
            raise PlatformApiError(
                502, {"error": {"code": "SCHEMA_MISMATCH", "message": "Expected JSON object"}}
            )
        return value

    @staticmethod
    def _clean(value: dict[str, Any]) -> dict[str, Any]:
        return {key: item for key, item in value.items() if item is not None and item != ""}

    @staticmethod
    def _raise(response: httpx.Response) -> None:
        try:
            payload = response.json()
        except ValueError:
            payload = {
                "error": {
                    "code": "PLATFORM_HTTP_ERROR",
                    "message": response.text[:1000],
                }
            }
        raise PlatformApiError(response.status_code, payload)
