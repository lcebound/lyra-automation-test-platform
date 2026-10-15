from __future__ import annotations

import json
import math
import os
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


SUPPORTED_METRICS = {
    "cpu_percent",
    "game_thread_ms",
    "tick_ms",
    "db_pool_utilization_percent",
    "packet_loss_percent",
    "memory_mb",
    "connections",
    "action_attempt_count",
    "action_success_count",
}


class HttpJsonServerMetricsProvider:
    """Read a small JSON snapshot from an operator-configured metrics adapter."""

    def __init__(
        self,
        url: str,
        *,
        token: str = "",
        timeout_seconds: float = 2.0,
        opener: Callable[..., Any] = urlopen,
        maximum_bytes: int = 64 * 1024,
    ) -> None:
        parsed = urlsplit(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Server metrics URL must be an absolute HTTP(S) URL")
        self.url = url.strip()
        self.token = token.strip()
        self.timeout_seconds = max(0.1, min(float(timeout_seconds), 10.0))
        self.opener = opener
        self.maximum_bytes = max(1024, min(int(maximum_bytes), 1024 * 1024))

    @classmethod
    def from_environment(cls) -> "HttpJsonServerMetricsProvider | None":
        url = os.getenv("LYRA_LOAD_SERVER_METRICS_URL", "").strip()
        if not url:
            return None
        return cls(
            url,
            token=os.getenv("LYRA_LOAD_SERVER_METRICS_TOKEN", ""),
            timeout_seconds=float(os.getenv("LYRA_LOAD_SERVER_METRICS_TIMEOUT_SECONDS", "2")),
        )

    def __call__(self, run_id: str, phase_name: str) -> dict[str, float]:
        return self.collect(run_id, phase_name)

    def collect(
        self,
        run_id: str,
        phase_name: str,
        *,
        room_id: str = "",
        server_address: str = "",
    ) -> dict[str, float]:
        parsed = urlsplit(self.url)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query.update({"run_id": run_id, "phase": phase_name})
        if room_id:
            query["room_id"] = room_id
        if server_address:
            query["server_address"] = server_address
        url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
        headers = {"Accept": "application/json", "User-Agent": "LyraLoadTesting/1.0"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = Request(url, headers=headers, method="GET")
        with self.opener(request, timeout=self.timeout_seconds) as response:
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > self.maximum_bytes:
                raise ValueError("Server metrics response exceeds the configured size limit")
            raw = response.read(self.maximum_bytes + 1)
        if len(raw) > self.maximum_bytes:
            raise ValueError("Server metrics response exceeds the configured size limit")
        payload = json.loads(raw.decode("utf-8"))
        values = payload.get("metrics", payload) if isinstance(payload, dict) else {}
        if not isinstance(values, dict):
            raise ValueError("Server metrics response must be a JSON object")
        metrics: dict[str, float] = {}
        for key in SUPPORTED_METRICS:
            value = values.get(key)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            ):
                metrics[key] = float(value)
        return metrics
