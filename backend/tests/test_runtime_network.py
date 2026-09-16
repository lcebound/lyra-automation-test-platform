from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from app.runtime_network import (
    configured_backend_port,
    replay_bridge_control_plane_url,
    replay_bridge_ws_url,
)


class RuntimeNetworkTests(unittest.TestCase):
    def test_default_backend_port_is_the_fixed_platform_port(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(configured_backend_port(), 18080)
            self.assertEqual(
                replay_bridge_ws_url(),
                "ws://127.0.0.1:18080/api/replay-bridge/ws",
            )

    def test_backend_port_configures_replay_bridge_url(self) -> None:
        with patch.dict(os.environ, {"LYRA_BACKEND_PORT": "8800"}, clear=True):
            self.assertEqual(configured_backend_port(), 8800)
            self.assertEqual(
                replay_bridge_ws_url(),
                "ws://127.0.0.1:8800/api/replay-bridge/ws",
            )

    def test_invalid_backend_port_is_rejected(self) -> None:
        with patch.dict(os.environ, {"LYRA_BACKEND_PORT": "invalid"}):
            with self.assertRaisesRegex(RuntimeError, "must be an integer"):
                configured_backend_port()

    def test_external_control_plane_url_configures_http_and_websocket_routes(self) -> None:
        with patch.dict(
            os.environ,
            {"LYRA_REPLAY_BRIDGE_CONTROL_URL": "https://lyra-control.internal/gateway/"},
            clear=True,
        ):
            self.assertEqual(
                replay_bridge_control_plane_url(),
                "https://lyra-control.internal/gateway",
            )
            self.assertEqual(
                replay_bridge_ws_url(),
                "wss://lyra-control.internal/gateway/api/replay-bridge/ws",
            )

    def test_control_plane_url_rejects_embedded_credentials(self) -> None:
        with patch.dict(
            os.environ,
            {"LYRA_REPLAY_BRIDGE_CONTROL_URL": "https://user:secret@example.test"},
            clear=True,
        ):
            with self.assertRaisesRegex(RuntimeError, "must not contain credentials"):
                replay_bridge_control_plane_url()

    def test_bridge_client_token_is_encoded_into_websocket_url(self) -> None:
        with patch.dict(
            os.environ,
            {
                "LYRA_REPLAY_BRIDGE_CONTROL_URL": "https://lyra-control.internal",
                "LYRA_REPLAY_BRIDGE_CLIENT_TOKEN": "bridge token/+",
            },
            clear=True,
        ):
            self.assertEqual(
                replay_bridge_ws_url(),
                "wss://lyra-control.internal/api/replay-bridge/ws?token=bridge+token%2F%2B",
            )


if __name__ == "__main__":
    unittest.main()
