from __future__ import annotations

import os
from urllib.parse import urlencode, urlparse


DEFAULT_BACKEND_PORT = 18080


def configured_backend_port() -> int:
    raw_port = os.getenv("LYRA_BACKEND_PORT", str(DEFAULT_BACKEND_PORT)).strip()
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise RuntimeError(f"LYRA_BACKEND_PORT must be an integer, got {raw_port!r}") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError(f"LYRA_BACKEND_PORT must be between 1 and 65535, got {port}")
    return port


def replay_bridge_ws_url() -> str:
    control_plane = replay_bridge_control_plane_url()
    parsed = urlparse(control_plane)
    websocket_scheme = "wss" if parsed.scheme == "https" else "ws"
    url = f"{websocket_scheme}://{parsed.netloc}{parsed.path.rstrip('/')}/api/replay-bridge/ws"
    client_token = (
        os.getenv("LYRA_REPLAY_BRIDGE_CLIENT_TOKEN", "").strip()
        or os.getenv("LYRA_API_TOKEN", "").strip()
    )
    return f"{url}?{urlencode({'token': client_token})}" if client_token else url


def replay_bridge_control_plane_url() -> str:
    configured = (
        replay_bridge_gateway_url()
        or os.getenv("LYRA_REPLAY_BRIDGE_CONTROL_URL", "").strip()
        or os.getenv("LYRA_PLATFORM_URL", "").strip()
        or f"http://127.0.0.1:{configured_backend_port()}"
    ).rstrip("/")
    parsed = urlparse(configured)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError(
            "LYRA_REPLAY_BRIDGE_CONTROL_URL must be an absolute http(s) URL"
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError(
            "LYRA_REPLAY_BRIDGE_CONTROL_URL must not contain credentials, a query, or a fragment"
        )
    return configured


def replay_bridge_gateway_url() -> str:
    configured = os.getenv("LYRA_REPLAY_BRIDGE_GATEWAY_URL", "").strip().rstrip("/")
    if not configured:
        return ""
    parsed = urlparse(configured)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError("LYRA_REPLAY_BRIDGE_GATEWAY_URL must be an absolute http(s) URL without credentials, query or fragment")
    return configured


def configured_replay_bridge_port() -> int:
    parsed = urlparse(replay_bridge_control_plane_url())
    return parsed.port or (443 if parsed.scheme == "https" else 80)
