from __future__ import annotations

import unittest
from unittest.mock import patch

import httpx

from app.services.integrations.agent_client import AgentServiceClient, AgentServiceUnavailable


class AgentConnectionTests(unittest.TestCase):
    def test_operator_requests_handle_invalid_upstream_bodies_without_leaking_them(self):
        for response in [httpx.Response(502, text="private-host-secret"), httpx.Response(503),
                         httpx.Response(400, json=[]), httpx.Response(200, text="private-host-secret"),
                         httpx.Response(200, json=[])]:
            with self.subTest(status=response.status_code), patch(
                "app.services.integrations.agent_client.httpx.request", return_value=response,
            ):
                with self.assertRaises(AgentServiceUnavailable) as error:
                    AgentServiceClient().cancel("investigation", project_id="default")
                self.assertNotIn("private-host-secret", str(error.exception))

    def test_agent_url_defaults_to_workbench_port_and_can_be_overridden(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(AgentServiceClient().base_url, "http://127.0.0.1:8080")
        with patch.dict("os.environ", {"GAME_TEST_AGENT_URL": "http://agent.test:9000/"}):
            self.assertEqual(AgentServiceClient().base_url, "http://agent.test:9000")
            self.assertEqual(AgentServiceClient("http://explicit.test:7000/").base_url, "http://explicit.test:7000")

    def test_ready_probe_uses_configured_agent_and_never_starts_work(self):
        client = AgentServiceClient("http://agent.test:8090", timeout_seconds=10)
        with patch.dict("os.environ", {"GAME_TEST_AGENT_TOKEN": "test-private-token"}), patch(
            "app.services.integrations.agent_client.httpx.request",
            return_value=httpx.Response(200, json={"status": "ready", "database": "ok"}),
        ) as request:
            result = client.connection_status()
        self.assertEqual(result["status"], "connected")
        self.assertTrue(result["connected"])
        request.assert_called_once_with(
            "GET", "http://agent.test:8090/readyz",
            headers={"Authorization": "Bearer test-private-token"}, timeout=2.0, trust_env=False,
        )
        self.assertNotIn("test-private-token", str(result))
        self.assertNotIn("agent.test", str(result))

    def test_not_ready_and_auth_failures_do_not_claim_connected(self):
        for code, expected in [(503, "not_ready"), (401, "unauthorized"), (403, "unauthorized"), (404, "invalid_response")]:
            with self.subTest(code=code), patch(
                "app.services.integrations.agent_client.httpx.request", return_value=httpx.Response(code),
            ):
                result = AgentServiceClient().connection_status()
                self.assertEqual(result["status"], expected)
                self.assertFalse(result["connected"])

    def test_invalid_success_response_does_not_turn_indicator_green(self):
        for response in [httpx.Response(200, text="<html>Other service</html>"),
                         httpx.Response(200, json={"status": "ok"}), httpx.Response(200, json=[])]:
            with self.subTest(response=response), patch(
                "app.services.integrations.agent_client.httpx.request", return_value=response,
            ):
                self.assertEqual(AgentServiceClient().connection_status()["status"], "invalid_response")

    def test_disconnect_is_reported_without_leaking_network_error_details(self):
        with patch("app.services.integrations.agent_client.httpx.request", side_effect=httpx.ConnectError("private host details")):
            result = AgentServiceClient().connection_status()
        self.assertEqual(result["status"], "disconnected")
        self.assertNotIn("private host details", str(result))

    def test_short_cache_expires_and_connected_state_can_become_disconnected(self):
        client = AgentServiceClient()
        with patch("app.services.integrations.agent_client.time.monotonic", return_value=100) as clock, patch(
            "app.services.integrations.agent_client.httpx.request",
            side_effect=[httpx.Response(200, json={"status": "ready"}), httpx.ReadTimeout("timed out")],
        ) as request:
            first = client.connection_status()
            first["status"] = "modified by caller"
            self.assertEqual(client.connection_status()["status"], "connected")
            self.assertEqual(request.call_count, 1)
            clock.return_value = 106
            self.assertEqual(client.connection_status()["status"], "disconnected")
            self.assertEqual(request.call_count, 2)


if __name__ == "__main__":
    unittest.main()
