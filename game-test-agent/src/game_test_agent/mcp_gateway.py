from __future__ import annotations

import json
import os
from typing import Any

from agents.mcp import MCPServerStreamableHttp


class PlatformMcpGateway:
    """Short-lived Activity-local MCP connection to the isolated platform adapter."""

    def __init__(self, url: str | None = None) -> None:
        self.url = url or os.environ["PLATFORM_MCP_URL"]
        self.server = MCPServerStreamableHttp(
            {"url": self.url, "timeout": 15.0, "sse_read_timeout": 30.0},
            cache_tools_list=True, name="platform-reference", max_retry_attempts=2,
        )

    async def __aenter__(self):
        await self.server.connect()
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        await self.server.cleanup()

    async def call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self.server.call_tool(tool_name, arguments)
        structured = getattr(result, "structuredContent", None)
        if isinstance(structured, dict):
            return structured
        for item in getattr(result, "content", []):
            text = getattr(item, "text", None)
            if text:
                value = json.loads(text)
                if isinstance(value, dict):
                    return value
        raise RuntimeError(f"MCP tool {tool_name} returned no structured JSON object")

