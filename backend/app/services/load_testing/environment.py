from __future__ import annotations

import errno
import json
import os
import socket
import subprocess
from urllib.parse import urlsplit


def local_udp_ports() -> set[int] | None:
    if os.name != "nt":
        return None
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "Get-NetUDPEndpoint -ErrorAction Stop | Select-Object -ExpandProperty LocalPort | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=5, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        ports = json.loads(result.stdout.strip() or "[]")
        return {int(port) for port in (ports if isinstance(ports, list) else [ports])}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def local_udp_port_state(address: str, *, occupied_ports: set[int] | None = None) -> str:
    """Port occupancy is a hint only; an actual game join still needs a Bot."""
    try:
        parsed = urlsplit("//" + address)
        host, port = parsed.hostname, parsed.port or 7777
    except ValueError:
        return "unknown"
    if host not in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return "remote"
    if os.name == "nt":
        # Windows may allow a loopback bind alongside a wildcard game socket.
        # Inspect the OS endpoint table instead of creating a competing socket.
        ports = occupied_ports if occupied_ports is not None else local_udp_ports()
        return "unknown" if ports is None else "occupied" if port in ports else "free"
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1" if host == "localhost" else host, port))
        except OSError as exc:
            return "occupied" if exc.errno in {errno.EADDRINUSE, 10048} or getattr(exc, "winerror", None) == 10048 else "unknown"
    return "free"
