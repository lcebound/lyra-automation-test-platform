import multiprocessing
import os
import socket
import time
import unittest
import urllib.request
from unittest.mock import patch

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.services.replay_bridge import ReplayBridgeHub
from app.services.replay_bridge_gateway import proxy_socket, BridgeTokenLogFilter
from app.services.replay_bridge_rpc import create_replay_bridge_rpc_router, replay_bridge_for_process
from app.runtime_network import configured_replay_bridge_port, replay_bridge_ws_url

WORKER = "gateway-test-worker-token"
CLIENT = "gateway-test-client-token"


def serve_gateway(port):
    import uvicorn
    from app.replay_gateway import create_app
    with patch.dict(os.environ, {"LYRA_MODE": "production", "LYRA_WORKER_TOKEN": WORKER,
                                "LYRA_REPLAY_BRIDGE_CLIENT_TOKEN": CLIENT}):
        uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="critical", access_log=False)


class ReplayGatewayTests(unittest.TestCase):
    def test_websocket_log_redacts_query_credentials(self):
        import logging
        record = logging.LogRecord("uvicorn.error", logging.INFO, "", 0, 'WebSocket %s accepted',
            ("/api/replay-bridge/ws?device_id=device-a&token=secret-value",), None)
        BridgeTokenLogFilter().filter(record)
        self.assertNotIn("secret-value", record.getMessage())
        self.assertIn("device_id=device-a", record.getMessage())

    def test_gateway_url_configures_api_rpc_and_android_reverse_port(self):
        with patch.dict(os.environ, {"LYRA_REPLAY_BRIDGE_GATEWAY_URL": "https://bridge.test:18443",
                                     "LYRA_REPLAY_BRIDGE_CLIENT_TOKEN": CLIENT}, clear=True):
            self.assertEqual(configured_replay_bridge_port(), 18443)
            self.assertIn("wss://bridge.test:18443/", replay_bridge_ws_url())
            hub = replay_bridge_for_process(ReplayBridgeHub(), process_role="api", worker_mode="external",
                worker_token=WORKER, control_plane_url="http://api.test", gateway_url="https://bridge.test:18443")
            self.assertEqual(hub.control_plane_url, "https://bridge.test:18443")

    def test_two_api_instances_share_one_live_websocket_and_command_events(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = multiprocessing.get_context("spawn").Process(target=serve_gateway, args=(port,))
        process.start()
        origin = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic()+15
            while time.monotonic() < deadline:
                try:
                    urllib.request.urlopen(origin+"/api/health", timeout=.5).close()
                    break
                except OSError:
                    time.sleep(.05)
            else:
                self.fail("Gateway did not start")

            def api_instance():
                app = FastAPI()
                remote = replay_bridge_for_process(ReplayBridgeHub(), process_role="api", worker_mode="external",
                    worker_token=WORKER, control_plane_url=origin, gateway_url=origin)
                app.include_router(create_replay_bridge_rpc_router(remote, worker_token=WORKER, require_token=True))
                @app.websocket("/api/replay-bridge/ws")
                async def ws(websocket: WebSocket, device_id: str):
                    await proxy_socket(websocket, device_id, origin)
                return TestClient(app)

            first, second = api_instance(), api_instance()
            headers = {"X-Lyra-Worker-Token": WORKER}
            route = "/api/internal/replay-bridge/rpc"
            with first, second:
                with first.websocket_connect(f"/api/replay-bridge/ws?device_id=device-a&token={CLIENT}") as ws:
                    response = second.post(route, headers=headers, json={"operation": "connected_devices"})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["result"][0]["device_id"], "device-a")
                    response = second.post(route, headers=headers, json={"operation": "send", "arguments": {
                        "device_id": "device-a", "payload": {"action": "test-command"}}})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(ws.receive_json()["action"], "test-command")
                    ws.send_json({"event": "test-ack", "request_id": "request-a"})
                    response = second.post(route, headers=headers, json={"operation": "wait_for_event", "arguments": {
                        "device_id": "device-a", "event_names": ["test-ack"], "request_id": "request-a", "timeout_seconds": 2}})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["result"]["request_id"], "request-a")
                    self.assertEqual(second.post(route, json={"operation": "connected_devices"}).status_code, 401)
                deadline = time.monotonic()+2
                while time.monotonic() < deadline:
                    devices = second.post(route, headers=headers, json={"operation": "connected_devices"}).json()["result"]
                    if not devices:
                        break
                    time.sleep(.02)
                self.assertEqual(devices, [])
                with self.assertRaises(WebSocketDisconnect):
                    with first.websocket_connect("/api/replay-bridge/ws?device_id=bad&token=wrong") as ws:
                        ws.receive_text()
        finally:
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
