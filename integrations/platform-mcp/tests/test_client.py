from __future__ import annotations

import json
import unittest

import httpx

from platform_mcp.client import PlatformApiError, PlatformClient


class PlatformClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_and_project_are_forwarded(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["authorization"], "Bearer service-token")
            self.assertEqual(request.url.params["project_id"], "game-a")
            return httpx.Response(200, json={"items": []})

        client = PlatformClient(
            "https://platform.test", "service-token", transport=httpx.MockTransport(handler)
        )
        try:
            result = await client.get("/api/integrations/v1/tests", params={"project_id": "game-a"})
        finally:
            await client.close()
        self.assertEqual(result, {"items": []})

    async def test_structured_platform_error_is_preserved(self) -> None:
        async def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                409,
                content=json.dumps(
                    {"error": {"code": "IDEMPOTENCY_CONFLICT", "message": "conflict"}}
                ).encode(),
                headers={"content-type": "application/json"},
            )

        client = PlatformClient(
            "https://platform.test", "service-token", transport=httpx.MockTransport(handler)
        )
        try:
            with self.assertRaises(PlatformApiError) as raised:
                await client.post("/api/integrations/v1/runs", json={})
        finally:
            await client.close()
        self.assertEqual(raised.exception.payload["code"], "IDEMPOTENCY_CONFLICT")


if __name__ == "__main__":
    unittest.main()
