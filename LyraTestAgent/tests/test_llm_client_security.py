from __future__ import annotations

import os
import io
import json
import unittest
from unittest.mock import patch

from LyraTestAgent.tools.llm_client import (
    LlmClientError,
    LlmConfigurationError,
    LlmHttpError,
    LlmResponseTruncated,
    LlmResponseTooLarge,
    LlmRequestTimeout,
    _ValidatedLlmEndpoint,
    _post_json,
    _validate_llm_endpoint,
    chat_json,
    _read_stream,
    LlmStreamError,
)


PUBLIC_DNS_RESULT = [
    (2, 1, 6, "", ("93.184.216.34", 443)),
]


class LlmClientSecurityTests(unittest.TestCase):
    def test_reasoning_sse_envelopes_have_separate_bounded_wire_budget(self) -> None:
        import time
        reasoning = {"choices": [{"delta": {"reasoning_content": "r" * 150}}]}
        complete = {"choices": [{"delta": {"content": "{}"}, "finish_reason": "stop"}]}
        data = (''.join('data: ' + json.dumps(event) + '\n\n' for event in [reasoning] * 10 + [complete])
                + 'data: [DONE]\n\n').encode()
        self.assertGreater(len(data), 512)
        started = time.monotonic()
        with patch('LyraTestAgent.tools.llm_client._MAX_RESPONSE_BYTES', 512), \
             patch('LyraTestAgent.tools.llm_client._MAX_STREAM_BYTES', 4096):
            result = _read_stream(io.BytesIO(data), object(), started + 2, started)
        self.assertEqual(result['choices'][0]['message']['content'], '{}')
        self.assertNotIn('reasoning_content', result['choices'][0]['message'])

    def test_stream_still_bounds_assembled_content_event_buffers_and_wire(self) -> None:
        import time
        events = [{"choices": [{"delta": {"content": "a" * 200}}]}] * 3
        streams = [
            (''.join('data: ' + json.dumps(event) + '\n\n' for event in events).encode(), 4096),
            (b'data: ' + b'x' * 600, 4096),
            (b' ' * 5000, 4096),
        ]
        for data, wire_limit in streams:
            started = time.monotonic()
            with self.subTest(size=len(data)), \
                 patch('LyraTestAgent.tools.llm_client._MAX_RESPONSE_BYTES', 512), \
                 patch('LyraTestAgent.tools.llm_client._MAX_STREAM_BYTES', wire_limit), \
                 self.assertRaises(LlmResponseTooLarge) as raised:
                _read_stream(io.BytesIO(data), object(), started + 2, started)
            self.assertFalse(raised.exception.retryable)

    def test_stream_provider_error_keeps_code_without_echoing_sensitive_message(self) -> None:
        import time
        started = time.monotonic()
        event = b'data: {"error":{"code":"InvalidParameter","message":"secret-key"}}\n\n'
        with self.assertRaises(LlmStreamError) as raised:
            _read_stream(io.BytesIO(event), object(), started + 2, started)
        self.assertEqual(raised.exception.provider_code, 'InvalidParameter')
        self.assertFalse(raised.exception.retryable)
        self.assertNotIn('secret-key', str(raised.exception))

    def test_stream_reassembles_split_unicode_and_preserves_usage(self) -> None:
        events = [
            {"id": "request-1", "choices": [{"index": 0, "delta": {"content": '{"状态":'}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {"content": 'true}'}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"total_tokens": 23}},
        ]
        data = (''.join('data: ' + json.dumps(item, ensure_ascii=False) + '\r\n\r\n' for item in events) + 'data: [DONE]\n\n').encode('utf8')
        class ByteStream(io.BytesIO):
            def read1(self, size):
                return self.read(1)
        import time
        started = time.monotonic()
        result = _read_stream(ByteStream(data), object(), started + 2, started)
        self.assertEqual(result['choices'][0]['message']['content'], '{"状态":true}')
        self.assertEqual(result['usage']['total_tokens'], 23)

    def test_stream_requires_complete_protocol_and_enforces_total_deadline_and_size(self) -> None:
        import time
        started = time.monotonic()
        for data in (b'data: {"choices":[{"delta":{"content":"{}"},"finish_reason":"stop"}]}\n\n',
                     b'data: [DONE]\n\n'):
            with self.subTest(data=data), self.assertRaises(LlmResponseTruncated):
                _read_stream(io.BytesIO(data), object(), started + 2, started)
        with self.assertRaises(LlmRequestTimeout) as raised:
            _read_stream(io.BytesIO(b''), object(), started - 1, started)
        self.assertEqual(raised.exception.phase, "stream_body")
        with patch('LyraTestAgent.tools.llm_client._MAX_RESPONSE_BYTES', 8), self.assertRaises(LlmClientError):
            _read_stream(io.BytesIO(b'123456789'), object(), started + 2, started)

    def test_response_header_timeout_has_phase_and_closes_connection(self) -> None:
        from unittest.mock import MagicMock
        connection = MagicMock()
        connection.getresponse.side_effect = TimeoutError('read timed out')
        endpoint = _ValidatedLlmEndpoint('api.openai.com', 443, '93.184.216.34', '/v1/chat/completions')
        with patch('LyraTestAgent.tools.llm_client.http.client.HTTPSConnection', return_value=connection):
            with self.assertRaises(LlmRequestTimeout) as raised:
                _post_json(endpoint, {}, 'secret', 2)
        self.assertEqual(raised.exception.phase, 'response_headers')
        connection.close.assert_called_once()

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
        with self.assertRaisesRegex(LlmConfigurationError, "自定义兼容接口"):
            _validate_llm_endpoint("qwen", "https://llm.example.test/v1")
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

    def test_thinking_and_token_limit_reach_payload_and_length_is_distinct(self) -> None:
        endpoint = _ValidatedLlmEndpoint("llm.example.test", 443, "93.184.216.34", "/v1/chat/completions")
        config = {
            "provider": "compatible", "model": "qwen-test", "base_url": "https://llm.example.test/v1",
            "api_key": "secret", "enable_thinking": False, "max_tokens": 512,
        }
        with (
            patch("LyraTestAgent.tools.llm_client._validate_llm_endpoint", return_value=endpoint),
            patch("LyraTestAgent.tools.llm_client._post_json", return_value={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
            }) as post,
        ):
            self.assertEqual(chat_json(config=config, system_prompt="s", user_prompt="u"), {"ok": True})
            self.assertIs(post.call_args.args[1]["enable_thinking"], False)
            self.assertEqual(post.call_args.args[1]["max_tokens"], 512)
        with (
            patch("LyraTestAgent.tools.llm_client._validate_llm_endpoint", return_value=endpoint),
            patch("LyraTestAgent.tools.llm_client._post_json", return_value={
                "choices": [{"finish_reason": "length", "message": {"content": '{"ok":true}'}}],
            }),
        ):
            with self.assertRaises(LlmResponseTruncated):
                chat_json(config=config, system_prompt="s", user_prompt="u")

    def test_rate_limit_remains_retryable_but_authentication_does_not(self) -> None:
        self.assertTrue(LlmHttpError(429, "busy", 2).retryable)
        self.assertFalse(LlmHttpError(401, "bad key").retryable)

    def test_deepseek_thinking_uses_native_payload_instead_of_qwen_parameter(self):
        endpoint = _ValidatedLlmEndpoint("api.deepseek.com", 443, "93.184.216.34", "/chat/completions")
        for enabled in (True, False):
            with self.subTest(enabled=enabled), \
                 patch("LyraTestAgent.tools.llm_client._validate_llm_endpoint", return_value=endpoint), \
                 patch("LyraTestAgent.tools.llm_client._post_json", return_value={
                     "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}]}) as post:
                result = chat_json(config={"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-flash",
                                           "api_key": "unit-test-only", "enable_thinking": enabled}, system_prompt="JSON", user_prompt="JSON")
                self.assertTrue(result["ok"])
                payload = post.call_args.args[1]
                self.assertEqual(payload["thinking"], {"type": "enabled" if enabled else "disabled"})
                self.assertNotIn("enable_thinking", payload)

    def test_provider_account_errors_keep_safe_machine_readable_code(self):
        error = LlmHttpError(400, '{"error":{"code":"Arrearage","message":"account unavailable"}}')
        self.assertEqual(error.provider_code, "Arrearage")
        self.assertFalse(error.retryable)
        self.assertIsNone(LlmHttpError(400, '{"error":{"code":"unsafe code with spaces"}}').provider_code)
        self.assertIsNone(LlmHttpError(400, 'unstructured response').provider_code)

    def test_response_observer_receives_usage_even_when_output_is_truncated(self) -> None:
        endpoint = _ValidatedLlmEndpoint("api.openai.com", 443, "93.184.216.34", "/v1/chat/completions")
        events = []
        with (
            patch("LyraTestAgent.tools.llm_client._validate_llm_endpoint", return_value=endpoint),
            patch("LyraTestAgent.tools.llm_client._post_json", return_value={
                "id": "req-1", "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                "choices": [{"finish_reason": "length", "message": {"content": "{"}}],
            }),
        ):
            with self.assertRaises(LlmResponseTruncated):
                chat_json(
                    config={"provider": "openai", "api_key": "secret", "model": "m", "base_url": "https://api.openai.com/v1"},
                    system_prompt="s", user_prompt="u", on_response=events.append,
                )
        self.assertEqual(events[0]["usage"]["total_tokens"], 30)
        self.assertEqual(events[0]["finish_reason"], "length")


if __name__ == "__main__":
    unittest.main()
