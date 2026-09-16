from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from LyraTestAgent.tools.llm_client import (
    LlmClientError,
    LlmConfigurationError,
    _ValidatedLlmEndpoint,
    _post_json,
    _validate_llm_endpoint,
)


PUBLIC_DNS_RESULT = [
    (2, 1, 6, "", ("93.184.216.34", 443)),
]


class LlmClientSecurityTests(unittest.TestCase):
    def test_requires_https_and_rejects_hostname_confusion(self) -> None:
        with self.assertRaises(LlmConfigurationError):
            _validate_llm_endpoint("openai", "http://api.openai.com/v1")
        with self.assertRaises(LlmConfigurationError):
            _validate_llm_endpoint("openai", "https://api.openai.com.evil.test/v1")
        with self.assertRaises(LlmConfigurationError):
            _validate_llm_endpoint("openai", "https://user:secret@api.openai.com/v1")

    def test_rejects_private_and_mixed_dns_answers(self) -> None:
        with patch(
            "LyraTestAgent.tools.llm_client.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("127.0.0.1", 443))],
        ):
            with self.assertRaisesRegex(LlmConfigurationError, "非公网地址"):
                _validate_llm_endpoint("openai", "https://api.openai.com/v1")

        with patch(
            "LyraTestAgent.tools.llm_client.socket.getaddrinfo",
            return_value=PUBLIC_DNS_RESULT + [(2, 1, 6, "", ("10.0.0.8", 443))],
        ):
            with self.assertRaisesRegex(LlmConfigurationError, "非公网地址"):
                _validate_llm_endpoint("openai", "https://api.openai.com/v1")

    def test_custom_endpoint_requires_an_operator_allowlist(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(LlmConfigurationError, "LYRA_LLM_ALLOWED_HOSTS"):
                _validate_llm_endpoint("compatible", "https://llm.example.test/v1")

        with (
            patch.dict(os.environ, {"LYRA_LLM_ALLOWED_HOSTS": "llm.example.test"}, clear=True),
            patch(
                "LyraTestAgent.tools.llm_client.socket.getaddrinfo",
                return_value=PUBLIC_DNS_RESULT,
            ),
        ):
            endpoint = _validate_llm_endpoint("compatible", "https://llm.example.test/v1")
        self.assertEqual(endpoint.hostname, "llm.example.test")
        self.assertEqual(endpoint.address, "93.184.216.34")
        self.assertEqual(endpoint.request_path, "/v1/chat/completions")

    def test_http_client_does_not_follow_redirects(self) -> None:
        class FakeResponse:
            status = 302

            @staticmethod
            def read(_limit: int) -> bytes:
                return b'{"redirect":"https://127.0.0.1/metadata"}'

        class FakeConnection:
            def __init__(self, *args, **kwargs) -> None:
                self.request_args = None

            def request(self, *args, **kwargs) -> None:
                self.request_args = (args, kwargs)

            @staticmethod
            def getresponse() -> FakeResponse:
                return FakeResponse()

            @staticmethod
            def close() -> None:
                pass

        endpoint = _ValidatedLlmEndpoint(
            hostname="api.openai.com",
            port=443,
            address="93.184.216.34",
            request_path="/v1/chat/completions",
        )
        with patch("LyraTestAgent.tools.llm_client.http.client.HTTPSConnection", FakeConnection):
            with self.assertRaisesRegex(LlmClientError, "HTTP 302"):
                _post_json(endpoint, {"model": "gpt"}, "secret", 10)


if __name__ == "__main__":
    unittest.main()
