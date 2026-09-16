from __future__ import annotations

import multiprocessing
import socket
import time
import unittest
import urllib.request
from types import SimpleNamespace

import uvicorn
from fastapi import FastAPI

from app.services.replay_bridge_rpc import (
    RemoteReplayBridgeHub,
    ReplayBridgeRpcRequest,
    create_replay_bridge_rpc_router,
    execute_replay_bridge_rpc,
    replay_bridge_for_process,
)
from app.services.replay_bridge import ReplayBridgeHub


WORKER_TOKEN = "worker-token-for-cross-process-tests-123456"


class _GatewayHub:
    def connected_devices(self):
        return [{"device_id": "device-remote", "connected_at": 123.5}]

    def wait_connected(self, device_id: str, timeout_seconds: float):
        if device_id != "device-remote":
            raise RuntimeError(f"ReplayBridge did not connect for device={device_id}")
        return SimpleNamespace(device_id=device_id, connected_at=123.5)

    def query_state(
        self,
        device_id: str,
        fields: list[str],
        timeout_seconds: float = 5,
        selectors=None,
        player_id=None,
    ):
        return {
            "device_id": device_id,
            "fields": fields,
            "selectors": selectors,
            "player_id": player_id,
            "transport": "control-plane-rpc",
        }

    def start_network_fault(self, device_id: str, fault: dict, timeout_seconds: float = 5):
        return "remote-request", {
            "event": "network_fault_started",
            "device_id": device_id,
            "fault": fault,
        }


def _serve_gateway(port: int) -> None:
    app = FastAPI()
    app.include_router(
        create_replay_bridge_rpc_router(
            _GatewayHub(),
            worker_token=WORKER_TOKEN,
            require_token=True,
        )
    )
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="critical", access_log=False)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class ReplayBridgeRpcTests(unittest.TestCase):
    def test_process_role_selects_remote_bridge_only_for_external_worker(self) -> None:
        gateway = ReplayBridgeHub()
        api_bridge = replay_bridge_for_process(
            gateway,
            process_role="api",
            worker_mode="external",
            control_plane_url="http://127.0.0.1:18080",
            worker_token=WORKER_TOKEN,
        )
        worker_bridge = replay_bridge_for_process(
            gateway,
            process_role="worker",
            worker_mode="external",
            control_plane_url="http://127.0.0.1:18080",
            worker_token=WORKER_TOKEN,
        )
        self.assertIs(api_bridge, gateway)
        self.assertIsInstance(worker_bridge, RemoteReplayBridgeHub)

    def test_dispatcher_rejects_invalid_event_name_shape(self) -> None:
        request = ReplayBridgeRpcRequest(
            operation="wait_for_event",
            arguments={
                "device_id": "device-remote",
                "event_names": "state_snapshot",
                "timeout_seconds": 1,
            },
        )
        with self.assertRaisesRegex(ValueError, "list of strings"):
            execute_replay_bridge_rpc(_GatewayHub(), request)

    def test_external_worker_calls_control_plane_hub_across_process_boundary(self) -> None:
        port = _free_port()
        process = multiprocessing.get_context("spawn").Process(target=_serve_gateway, args=(port,))
        process.start()
        control_plane = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(f"{control_plane}/openapi.json", timeout=0.5):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                self.fail("ReplayBridge RPC gateway did not start")

            worker_bridge = RemoteReplayBridgeHub(control_plane, WORKER_TOKEN)
            self.assertEqual(worker_bridge.connected_devices()[0]["device_id"], "device-remote")
            connection = worker_bridge.wait_connected("device-remote", 1)
            self.assertEqual(connection.device_id, "device-remote")
            state = worker_bridge.query_state(
                "device-remote",
                ["position"],
                selectors=[{"actor": "player"}],
                player_id=7,
            )
            self.assertEqual(state["transport"], "control-plane-rpc")
            self.assertEqual(state["player_id"], 7)
            request_id, event = worker_bridge.start_network_fault(
                "device-remote", {"type": "packet_loss"}
            )
            self.assertEqual(request_id, "remote-request")
            self.assertEqual(event["event"], "network_fault_started")

            unauthorized = RemoteReplayBridgeHub(control_plane, "wrong-token")
            with self.assertRaisesRegex(RuntimeError, "Unauthorized execution worker"):
                unauthorized.connected_devices()
        finally:
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
