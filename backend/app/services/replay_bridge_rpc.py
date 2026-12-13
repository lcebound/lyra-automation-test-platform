from __future__ import annotations

import hmac
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.services.replay_bridge import ReplayBridgeHub


ReplayBridgeOperation = Literal[
    "connected_devices",
    "wait_connected",
    "events_since",
    "clear_events",
    "prepare_test_environment",
    "send",
    "wait_for_event",
    "query_state",
    "begin_observation_window",
    "end_observation_window",
    "start_performance_fault",
    "wait_performance_fault_finished",
    "stop_performance_fault",
    "query_performance_fault",
    "start_network_fault",
    "stop_network_fault",
    "query_network_fault",
]


class ReplayBridgeRpcRequest(BaseModel):
    operation: ReplayBridgeOperation
    arguments: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class RemoteReplayBridgeConnection:
    device_id: str
    connected_at: float = 0.0


def execute_replay_bridge_rpc(hub: ReplayBridgeHub, request: ReplayBridgeRpcRequest) -> Any:
    """Execute the deliberately small worker-to-gateway RPC surface."""
    operation = request.operation
    arguments = dict(request.arguments)
    if operation == "connected_devices":
        return hub.connected_devices()
    if operation == "wait_connected":
        connection = hub.wait_connected(**arguments)
        return {"device_id": connection.device_id, "connected_at": connection.connected_at}
    if operation == "events_since":
        return hub.events_since(**arguments)
    if operation == "clear_events":
        hub.clear_events(**arguments)
        return None
    if operation == "prepare_test_environment":
        return hub.prepare_test_environment(**arguments)
    if operation == "send":
        hub.send(**arguments)
        return None
    if operation == "wait_for_event":
        event_names = arguments.get("event_names")
        if not isinstance(event_names, list) or not all(isinstance(item, str) for item in event_names):
            raise ValueError("event_names must be a list of strings")
        arguments["event_names"] = set(event_names)
        return hub.wait_for_event(**arguments)
    if operation == "query_state":
        return hub.query_state(**arguments)
    if operation == "begin_observation_window":
        return hub.begin_observation_window(**arguments)
    if operation == "end_observation_window":
        return hub.end_observation_window(**arguments)
    if operation == "start_performance_fault":
        request_id, event = hub.start_performance_fault(**arguments)
        return {"request_id": request_id, "event": event}
    if operation == "wait_performance_fault_finished":
        return hub.wait_performance_fault_finished(**arguments)
    if operation == "stop_performance_fault":
        return hub.stop_performance_fault(**arguments)
    if operation == "query_performance_fault":
        return hub.query_performance_fault(**arguments)
    if operation == "start_network_fault":
        request_id, event = hub.start_network_fault(**arguments)
        return {"request_id": request_id, "event": event}
    if operation == "stop_network_fault":
        return hub.stop_network_fault(**arguments)
    if operation == "query_network_fault":
        return hub.query_network_fault(**arguments)
    raise ValueError(f"Unsupported ReplayBridge RPC operation: {operation}")


def create_replay_bridge_rpc_router(
    hub: ReplayBridgeHub,
    *,
    worker_token: str,
    require_token: bool,
) -> APIRouter:
    router = APIRouter(prefix="/api/internal/replay-bridge", tags=["internal"])

    @router.post("/rpc", include_in_schema=False)
    def replay_bridge_rpc(
        request: ReplayBridgeRpcRequest,
        supplied_token: str = Header(default="", alias="X-Lyra-Worker-Token"),
    ) -> dict[str, Any]:
        if require_token and not worker_token:
            raise HTTPException(status_code=503, detail="LYRA_WORKER_TOKEN is not configured")
        if worker_token and not hmac.compare_digest(supplied_token, worker_token):
            raise HTTPException(status_code=401, detail="Unauthorized execution worker")
        try:
            return {"result": execute_replay_bridge_rpc(hub, request)}
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router


class RemoteReplayBridgeHub:
    """ReplayBridge facade used by an external execution worker.

    The Unreal WebSocket remains attached to the control-plane gateway. Calls made
    by worker handlers are forwarded to that process instead of consulting a
    process-local, always-empty connection dictionary.
    """

    def __init__(
        self,
        control_plane_url: str,
        worker_token: str,
        *,
        opener: Any = urllib.request.urlopen,
    ) -> None:
        self.control_plane_url = control_plane_url.rstrip("/")
        self.worker_token = worker_token
        self._opener = opener
        self.rpc_url = f"{self.control_plane_url}/api/internal/replay-bridge/rpc"

    def _rpc(self, operation: ReplayBridgeOperation, *, transport_timeout: float | None = None, **arguments: Any) -> Any:
        body = json.dumps(
            {"operation": operation, "arguments": arguments},
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.worker_token:
            headers["X-Lyra-Worker-Token"] = self.worker_token
        request = urllib.request.Request(self.rpc_url, data=body, headers=headers, method="POST")
        declared_timeout = float(arguments.get("timeout_seconds") or 0)
        timeout = transport_timeout or max(10.0, declared_timeout + 15.0)
        try:
            with self._opener(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                error_payload = json.loads(exc.read().decode("utf-8", errors="replace"))
                detail = str(error_payload.get("detail") or "")
            except (json.JSONDecodeError, AttributeError):
                detail = ""
            raise RuntimeError(detail or f"ReplayBridge gateway returned HTTP {exc.code}") from exc
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"ReplayBridge gateway is unavailable at {self.control_plane_url}: {exc}") from exc
        except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError) as exc:
            raise RuntimeError("ReplayBridge gateway returned an invalid response") from exc
        if not isinstance(payload, dict) or "result" not in payload:
            raise RuntimeError("ReplayBridge gateway response is missing result")
        return payload["result"]

    def connected_devices(self) -> list[dict]:
        result = self._rpc("connected_devices")
        return list(result or [])

    def wait_connected(self, device_id: str, timeout_seconds: float) -> RemoteReplayBridgeConnection:
        result = self._rpc("wait_connected", device_id=device_id, timeout_seconds=timeout_seconds)
        if not isinstance(result, dict) or not result.get("device_id"):
            raise RuntimeError("ReplayBridge gateway returned an invalid connection")
        return RemoteReplayBridgeConnection(
            device_id=str(result["device_id"]),
            connected_at=float(result.get("connected_at") or 0),
        )

    def events_since(self, device_id: str, received_at: float) -> list[dict]:
        return list(self._rpc("events_since", device_id=device_id, received_at=received_at) or [])

    def clear_events(self, device_id: str) -> None:
        self._rpc("clear_events", device_id=device_id)

    def prepare_test_environment(
        self, device_id: str, options: dict, timeout_seconds: float = 90
    ) -> dict:
        return dict(
            self._rpc(
                "prepare_test_environment",
                device_id=device_id,
                options=options,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )

    def send(self, device_id: str, payload: dict, timeout_seconds: float = 10) -> None:
        self._rpc("send", device_id=device_id, payload=payload, timeout_seconds=timeout_seconds)

    def wait_for_event(
        self,
        device_id: str,
        event_names: set[str],
        timeout_seconds: float,
        request_id: str | None = None,
    ) -> dict:
        return dict(
            self._rpc(
                "wait_for_event",
                device_id=device_id,
                event_names=sorted(event_names),
                timeout_seconds=timeout_seconds,
                request_id=request_id,
            )
            or {}
        )

    def query_state(
        self,
        device_id: str,
        fields: list[str],
        timeout_seconds: float = 5,
        selectors: list[dict] | None = None,
        player_id: int | None = None,
    ) -> dict:
        return dict(
            self._rpc(
                "query_state",
                device_id=device_id,
                fields=fields,
                timeout_seconds=timeout_seconds,
                selectors=selectors,
                player_id=player_id,
            )
            or {}
        )

    def begin_observation_window(
        self, device_id: str, run_id: str, timeout_seconds: float = 10
    ) -> dict:
        return dict(
            self._rpc(
                "begin_observation_window",
                device_id=device_id,
                run_id=run_id,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )

    def end_observation_window(
        self, device_id: str, run_id: str, timeout_seconds: float = 15
    ) -> dict:
        return dict(
            self._rpc(
                "end_observation_window",
                device_id=device_id,
                run_id=run_id,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )

    def start_performance_fault(
        self, device_id: str, fault: dict, timeout_seconds: float = 10
    ) -> tuple[str, dict]:
        result = self._rpc(
            "start_performance_fault",
            device_id=device_id,
            fault=fault,
            timeout_seconds=timeout_seconds,
        )
        return str(result["request_id"]), dict(result["event"])

    def wait_performance_fault_finished(
        self, device_id: str, request_id: str, timeout_seconds: float
    ) -> dict:
        return dict(
            self._rpc(
                "wait_performance_fault_finished",
                device_id=device_id,
                request_id=request_id,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )

    def stop_performance_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        return dict(
            self._rpc(
                "stop_performance_fault",
                device_id=device_id,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )

    def query_performance_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        return dict(
            self._rpc(
                "query_performance_fault",
                device_id=device_id,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )

    def start_network_fault(
        self, device_id: str, fault: dict, timeout_seconds: float = 5
    ) -> tuple[str, dict]:
        result = self._rpc(
            "start_network_fault",
            device_id=device_id,
            fault=fault,
            timeout_seconds=timeout_seconds,
        )
        return str(result["request_id"]), dict(result["event"])

    def stop_network_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        return dict(
            self._rpc(
                "stop_network_fault",
                device_id=device_id,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )

    def query_network_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        return dict(
            self._rpc(
                "query_network_fault",
                device_id=device_id,
                timeout_seconds=timeout_seconds,
            )
            or {}
        )


def replay_bridge_for_process(
    gateway: ReplayBridgeHub,
    *,
    process_role: str,
    worker_mode: str,
    control_plane_url: str,
    worker_token: str,
    gateway_url: str = "",
) -> ReplayBridgeHub | RemoteReplayBridgeHub:
    if gateway_url:
        return RemoteReplayBridgeHub(gateway_url, worker_token)
    if process_role.strip().lower() == "worker" and worker_mode.strip().lower() == "external":
        return RemoteReplayBridgeHub(control_plane_url, worker_token)
    return gateway
