from __future__ import annotations

import socket
import threading
import time
from typing import Any


class UdpFaultGateway:
    """Single-client UDP relay with bounded, directional token-bucket shaping."""

    def __init__(self, server_host: str, server_port: int, bind_host: str = "0.0.0.0") -> None:
        self.server_address = (server_host, server_port)
        self.bind_host = bind_host
        self.client_socket: socket.socket | None = None
        self.server_socket: socket.socket | None = None
        self.client_address: tuple[str, int] | None = None
        self.listen_port = 0
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._limit: dict[str, Any] | None = None

    def start(self) -> None:
        if self.client_socket is not None:
            return
        client_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client_socket.bind((self.bind_host, 0))
        server_socket.bind((self.bind_host, 0))
        client_socket.settimeout(0.1)
        server_socket.settimeout(0.1)
        self.client_socket = client_socket
        self.server_socket = server_socket
        self.listen_port = int(client_socket.getsockname()[1])
        self._stop_event.clear()
        self._threads = [
            threading.Thread(
                target=self._forward_client_to_server,
                name=f"udp-fault-up-{self.listen_port}",
                daemon=True,
            ),
            threading.Thread(
                target=self._forward_server_to_client,
                name=f"udp-fault-down-{self.listen_port}",
                daemon=True,
            ),
        ]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self.stop_bandwidth_limit()
        self._stop_event.set()
        for sock in (self.client_socket, self.server_socket):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        for thread in self._threads:
            thread.join(timeout=1)
        self._threads.clear()
        self.client_socket = None
        self.server_socket = None

    def start_bandwidth_limit(
        self,
        fault_id: str,
        bandwidth_kbps: int,
        direction: str,
    ) -> dict[str, Any]:
        if bandwidth_kbps < 8:
            raise ValueError("bandwidth limit must be at least 8 Kbps")
        with self._lock:
            if self._limit is not None:
                raise RuntimeError("UDP gateway already has an active bandwidth limit")
            now = time.monotonic()
            rate_bytes_per_second = bandwidth_kbps * 1000.0 / 8.0
            capacity = max(1500.0, rate_bytes_per_second * 0.1)
            self._limit = {
                "fault_id": fault_id,
                "bandwidth_kbps": bandwidth_kbps,
                "direction": direction,
                "rate": rate_bytes_per_second,
                "capacity": capacity,
                "up_tokens": capacity,
                "down_tokens": capacity,
                "up_refill": now,
                "down_refill": now,
                "up_bytes": 0,
                "down_bytes": 0,
                "up_observed_bytes": 0,
                "down_observed_bytes": 0,
                "up_observed_packets": 0,
                "down_observed_packets": 0,
                "up_delayed_packets": 0,
                "down_delayed_packets": 0,
                "up_wait_seconds": 0.0,
                "down_wait_seconds": 0.0,
                "started_monotonic": now,
                "actual_start_ns": time.time_ns(),
            }
            actual_start_ns = self._limit["actual_start_ns"]
        return {
            "event": "bandwidth_limit_started",
            "fault_id": fault_id,
            "actual_start_ns": str(actual_start_ns),
            "applied_settings": {
                "bandwidth_kbps": bandwidth_kbps,
                "direction": direction,
                "gateway_port": self.listen_port,
            },
        }

    def stop_bandwidth_limit(self) -> dict[str, Any] | None:
        with self._lock:
            limit = self._limit
            self._limit = None
        if limit is None:
            return None
        elapsed = max(0.000001, time.monotonic() - limit["started_monotonic"])
        up_kbps = limit["up_bytes"] * 8.0 / elapsed / 1000.0
        down_kbps = limit["down_bytes"] * 8.0 / elapsed / 1000.0
        return {
            "event": "bandwidth_limit_stopped",
            "fault_id": limit["fault_id"],
            "actual_start_ns": str(limit["actual_start_ns"]),
            "actual_end_ns": str(time.time_ns()),
            "applied_settings": {
                "bandwidth_kbps": limit["bandwidth_kbps"],
                "direction": limit["direction"],
                "gateway_port": self.listen_port,
            },
            "traffic": {
                "upstream_bytes": limit["up_bytes"],
                "downstream_bytes": limit["down_bytes"],
                "upstream_observed_bytes": limit["up_observed_bytes"],
                "downstream_observed_bytes": limit["down_observed_bytes"],
                "upstream_pending_bytes": max(
                    0, limit["up_observed_bytes"] - limit["up_bytes"]
                ),
                "downstream_pending_bytes": max(
                    0, limit["down_observed_bytes"] - limit["down_bytes"]
                ),
                "upstream_observed_packets": limit["up_observed_packets"],
                "downstream_observed_packets": limit["down_observed_packets"],
                "upstream_delayed_packets": limit["up_delayed_packets"],
                "downstream_delayed_packets": limit["down_delayed_packets"],
                "upstream_wait_seconds": limit["up_wait_seconds"],
                "downstream_wait_seconds": limit["down_wait_seconds"],
                "upstream_kbps": up_kbps,
                "downstream_kbps": down_kbps,
                "elapsed_seconds": elapsed,
            },
        }

    def _forward_client_to_server(self) -> None:
        assert self.client_socket is not None
        assert self.server_socket is not None
        while not self._stop_event.is_set():
            try:
                payload, address = self.client_socket.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            self.client_address = address
            self._throttle("up", len(payload))
            try:
                self.server_socket.sendto(payload, self.server_address)
            except OSError:
                if not self._stop_event.is_set():
                    continue

    def _forward_server_to_client(self) -> None:
        assert self.client_socket is not None
        assert self.server_socket is not None
        while not self._stop_event.is_set():
            try:
                payload, _address = self.server_socket.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            client_address = self.client_address
            if client_address is None:
                continue
            self._throttle("down", len(payload))
            try:
                self.client_socket.sendto(payload, client_address)
            except OSError:
                if not self._stop_event.is_set():
                    continue

    def _throttle(self, direction: str, byte_count: int) -> None:
        with self._lock:
            registered_limit = self._limit
            if registered_limit is None or not self._direction_limited(
                registered_limit["direction"], direction
            ):
                return
            registered_limit[f"{direction}_observed_bytes"] += byte_count
            registered_limit[f"{direction}_observed_packets"] += 1
        wait_started: float | None = None
        while not self._stop_event.is_set():
            with self._lock:
                limit = self._limit
                if limit is not registered_limit:
                    return
                now = time.monotonic()
                token_key = f"{direction}_tokens"
                refill_key = f"{direction}_refill"
                elapsed = max(0.0, now - limit[refill_key])
                # Normal game packets receive a one-MTU burst allowance. A larger
                # UDP datagram can still accumulate enough credit instead of
                # waiting forever behind a bucket smaller than the datagram.
                effective_capacity = max(limit["capacity"], float(byte_count))
                limit[token_key] = min(
                    effective_capacity,
                    limit[token_key] + elapsed * limit["rate"],
                )
                limit[refill_key] = now
                if limit[token_key] >= byte_count:
                    limit[token_key] -= byte_count
                    limit[f"{direction}_bytes"] += byte_count
                    if wait_started is not None:
                        limit[f"{direction}_delayed_packets"] += 1
                        limit[f"{direction}_wait_seconds"] += max(
                            0.0, now - wait_started
                        )
                    return
                delay = (byte_count - limit[token_key]) / limit["rate"]
                if wait_started is None:
                    wait_started = now
            self._stop_event.wait(min(0.1, max(0.001, delay)))

    @staticmethod
    def _direction_limited(configured: str, direction: str) -> bool:
        return configured == "bidirectional" or (
            configured == "source_to_target" and direction == "up"
        ) or (configured == "target_to_source" and direction == "down")
