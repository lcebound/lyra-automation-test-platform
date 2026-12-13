from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable
from urllib.parse import urlsplit


class LlmClientError(RuntimeError):
    pass


class LlmConfigurationError(LlmClientError):
    pass


class LlmHttpError(LlmClientError):
    def __init__(self, status: int, detail: str, retry_after: float | None = None) -> None:
        super().__init__(f"LLM 请求失败：HTTP {status} {detail[:1000]}")
        self.status = status
        self.retry_after = retry_after
        self.retryable = status == 429 or 500 <= status < 600
        self.provider_code = None
        try:
            payload = json.loads(detail)
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = (error.get("code") or error.get("type")) if isinstance(error, dict) else None
            if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code):
                self.provider_code = code
        except (ValueError, TypeError):
            pass


class LlmResponseTruncated(LlmClientError):
    pass


class LlmResponseTooLarge(LlmClientError):
    retryable = False


class LlmRequestTimeout(LlmClientError):
    def __init__(self, phase: str, seconds: float) -> None:
        super().__init__(f"LLM 请求超时：阶段={phase}，已等待 {seconds:.1f} 秒。")
        self.phase = phase
        self.retryable = True


class LlmStreamError(LlmClientError):
    def __init__(self, code: str) -> None:
        safe_code = code if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code) else "unknown"
        super().__init__(f"LLM 流式响应返回错误事件：code={safe_code}。")
        self.provider_code = safe_code
        self.retryable = not any(word in safe_code.lower() for word in ("invalid", "denied", "quota", "auth", "inspection"))


_PROVIDER_HOSTS = {
    "qwen": {"dashscope.aliyuncs.com"},
    "deepseek": {"api.deepseek.com"},
    "zhipu": {"open.bigmodel.cn"},
    "moonshot": {"api.moonshot.cn"},
    "doubao": {"ark.cn-beijing.volces.com"},
    "baichuan": {"api.baichuan-ai.com"},
    "hunyuan": {"api.hunyuan.cloud.tencent.com"},
    "openai": {"api.openai.com"},
}
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
# SSE repeats envelope metadata for each token, including reasoning deltas.
# Bound wire traffic separately from actual retained content/event buffers.
_MAX_STREAM_BYTES = 32 * 1024 * 1024
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ValidatedLlmEndpoint:
    hostname: str
    port: int
    address: str
    request_path: str


def _configured_custom_hosts() -> set[str]:
    return {
        item.strip().lower().rstrip(".")
        for item in os.getenv("LYRA_LLM_ALLOWED_HOSTS", "").split(",")
        if item.strip()
    }


def _validate_llm_endpoint(provider: str, base_url: str) -> _ValidatedLlmEndpoint:
    if len(base_url) > 2048 or any(character in base_url for character in ("\r", "\n", "\\")):
        raise LlmConfigurationError("LLM Base URL 格式不合法。")
    parsed = urlsplit(base_url)
    if parsed.scheme.lower() != "https":
        raise LlmConfigurationError("LLM Base URL 必须使用 HTTPS。")
    if not parsed.hostname or parsed.username or parsed.password:
        raise LlmConfigurationError("LLM Base URL 不得包含凭据，且必须包含有效主机名。")
    if parsed.query or parsed.fragment:
        raise LlmConfigurationError("LLM Base URL 不得包含 query 或 fragment。")
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise LlmConfigurationError("LLM Base URL 端口不合法。") from exc

    hostname = parsed.hostname.lower().rstrip(".")
    allowed_hosts = _PROVIDER_HOSTS.get(provider, set())
    if provider == "compatible":
        allowed_hosts = _configured_custom_hosts()
        if not allowed_hosts:
            raise LlmConfigurationError(
                "自定义 LLM 地址未获准；请由运维在 LYRA_LLM_ALLOWED_HOSTS 中配置精确主机名。"
            )
    if hostname not in allowed_hosts:
        if provider == "qwen":
            raise LlmConfigurationError(
                f"通义千问预设只允许 dashscope.aliyuncs.com；专属域名 {hostname!r} 请选自定义兼容接口，并由运维加入 LYRA_LLM_ALLOWED_HOSTS。"
            )
        raise LlmConfigurationError(f"LLM 主机 {hostname!r} 不在供应商允许名单中。")

    try:
        address_rows = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise LlmConfigurationError(f"无法解析 LLM 主机 {hostname!r}。") from exc
    addresses = list(dict.fromkeys(str(row[4][0]) for row in address_rows))
    if not addresses:
        raise LlmConfigurationError(f"LLM 主机 {hostname!r} 没有可用地址。")
    for address in addresses:
        try:
            parsed_address = ipaddress.ip_address(address)
        except ValueError as exc:
            raise LlmConfigurationError("LLM 主机解析结果不是有效 IP 地址。") from exc
        if not parsed_address.is_global:
            raise LlmConfigurationError(
                f"LLM 主机解析到了非公网地址 {address!r}，请求已拒绝。"
            )

    base_path = parsed.path.rstrip("/")
    return _ValidatedLlmEndpoint(
        hostname=hostname,
        port=port,
        address=addresses[0],
        request_path=f"{base_path}/chat/completions" or "/chat/completions",
    )


def _post_json(endpoint: _ValidatedLlmEndpoint, payload: dict[str, Any], api_key: str, timeout: int) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + timeout
    phase = "connect"
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(
        endpoint.hostname,
        endpoint.port,
        timeout=timeout,
        context=context,
    )

    def create_pinned_connection(_address, timeout=None, source_address=None):
        return socket.create_connection(
            (endpoint.address, endpoint.port),
            timeout=timeout,
            source_address=source_address,
        )

    # Pin the validated public IP while retaining the original hostname for TLS
    # certificate verification and SNI. This closes the DNS-rebinding gap.
    connection._create_connection = create_pinned_connection
    try:
        connection.request(
            "POST",
            endpoint.request_path,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream" if payload.get("stream") else "application/json",
            },
        )
        phase = "response_headers"
        _set_remaining_timeout(connection, deadline, started, phase)
        response = connection.getresponse()
        phase = "response_body"
        if 200 <= response.status < 300 and payload.get("stream"):
            return _read_stream(response, connection, deadline, started)
        raw_body = b"".join(_read_response_chunks(response, connection, deadline, started, phase))
        if len(raw_body) > _MAX_RESPONSE_BYTES:
            raise LlmClientError("LLM 响应超过 4 MiB 限制。")
        decoded = raw_body.decode("utf-8", errors="replace")
        if not 200 <= response.status < 300:
            # http.client never follows redirects, so a provider cannot redirect
            # the authenticated request to an internal or otherwise unapproved host.
            retry_after = response.getheader("Retry-After") if hasattr(response, "getheader") else None
            try:
                delay = max(0.0, min(30.0, float(retry_after))) if retry_after else None
            except ValueError:
                try:
                    until = parsedate_to_datetime(retry_after)
                    delay = max(0.0, min(30.0, (until - datetime.now(timezone.utc)).total_seconds()))
                except (TypeError, ValueError, OverflowError):
                    delay = None
            raise LlmHttpError(response.status, decoded, delay)
        value = json.loads(decoded)
        if not isinstance(value, dict):
            raise LlmClientError("LLM HTTP 响应必须是 JSON object。")
        return value
    except (LlmClientError, json.JSONDecodeError):
        raise
    except TimeoutError as exc:
        raise LlmRequestTimeout(phase, time.monotonic() - started) from exc
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        raise LlmClientError(f"LLM 请求失败：{exc}") from exc
    finally:
        connection.close()


def _set_remaining_timeout(connection: Any, deadline: float, started: float, phase: str) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise LlmRequestTimeout(phase, time.monotonic() - started)
    if getattr(connection, "sock", None) is not None:
        connection.sock.settimeout(remaining)


def _read_response_chunks(response: Any, connection: Any, deadline: float, started: float, phase: str,
                          max_bytes: int | None = None):
    limit = _MAX_RESPONSE_BYTES if max_bytes is None else max_bytes
    size = 0
    while True:
        _set_remaining_timeout(connection, deadline, started, phase)
        try:
            chunk = response.read1(65536) if hasattr(response, "read1") else response.read(limit + 1)
        except TimeoutError as exc:
            raise LlmRequestTimeout(phase, time.monotonic() - started) from exc
        size += len(chunk)
        if size > limit:
            raise LlmResponseTooLarge("LLM response exceeded the wire byte limit.")
        if not chunk:
            return
        yield chunk
        if not hasattr(response, "read1"):
            return


def _read_stream(response: Any, connection: Any, deadline: float, started: float) -> dict[str, Any]:
    """Assemble SSE deltas; no partial JSON is promoted to a completed response."""
    pending = b""
    content: list[str] = []
    content_bytes = 0
    body: dict[str, Any] = {"choices": []}
    finish_reason = None
    for chunk in _read_response_chunks(response, connection, deadline, started, "stream_body", _MAX_STREAM_BYTES):
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            if len(line) > _MAX_RESPONSE_BYTES:
                raise LlmResponseTooLarge("LLM SSE event exceeded the byte limit.")
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                if not finish_reason:
                    raise LlmResponseTruncated("LLM 流式响应缺少 finish_reason。")
                body["choices"] = [{"finish_reason": finish_reason, "message": {"content": "".join(content)}}]
                return body
            event = json.loads(data.decode("utf-8"))
            if not isinstance(event, dict):
                raise LlmClientError("LLM 流式响应必须为 JSON object。")
            if event.get("error"):
                error = event["error"]
                raise LlmStreamError(str(error.get("code") or error.get("type") or "unknown") if isinstance(error, dict) else "unknown")
            if event.get("id"):
                body["id"] = event["id"]
            if isinstance(event.get("usage"), dict):
                body["usage"] = event["usage"]
            for choice in event.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                if isinstance(delta.get("content"), str) and delta["content"]:
                    content_bytes += len(delta["content"].encode("utf-8"))
                    if content_bytes > _MAX_RESPONSE_BYTES:
                        raise LlmResponseTooLarge("LLM assembled content exceeded the byte limit.")
                    content.append(delta["content"])
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
        if len(pending) > _MAX_RESPONSE_BYTES:
            raise LlmResponseTooLarge("LLM SSE event exceeded the byte limit.")
    raise LlmResponseTruncated("LLM 流式响应在 [DONE] 之前中断。")


def has_llm_config(config: dict[str, Any] | None) -> bool:
    normalized = _normalize_config(config or {})
    return bool(normalized.get("api_key") and normalized.get("model") and normalized.get("base_url"))


def validate_llm_config(config: dict[str, Any]) -> None:
    normalized = _normalize_config(config)
    if not str(normalized.get("api_key") or "").strip():
        raise LlmConfigurationError("未配置 LLM API Key。")
    if not str(normalized.get("model") or "").strip():
        raise LlmConfigurationError("未配置 LLM 模型。")
    base_url = str(normalized.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise LlmConfigurationError("未配置 LLM Base URL。")
    _validate_llm_endpoint(str(normalized.get("provider") or "").strip().lower(), base_url)


def probe_llm_config(config: dict[str, Any]) -> dict[str, Any]:
    """Exercise authentication, model selection and JSON response before creating a job."""
    validate_llm_config(config)
    chat_json(config=config, system_prompt="只返回 JSON。", user_prompt='返回 {"ok":true}', timeout_seconds=15)
    return {"ok": True, "model": str(config.get("model") or "")}


def chat_json(
    *,
    config: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.1,
    timeout_seconds: int = 90,
    on_response: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    controller = config.get("_call_controller")
    arguments = dict(config=config, system_prompt=system_prompt, user_prompt=user_prompt,
                     temperature=temperature, timeout_seconds=timeout_seconds, on_response=on_response)
    if callable(controller):
        return controller(_chat_json, **arguments)
    return _chat_json(**arguments)


def _chat_json(
    *,
    config: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.1,
    timeout_seconds: int = 90,
    on_response: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    if config.get("mock_response"):
        value = config["mock_response"]
        if not isinstance(value, dict):
            raise LlmClientError("mock_response 必须是 JSON object。")
        return value

    normalized = _normalize_config(config)
    api_key = str(normalized.get("api_key") or "").strip()
    model = str(normalized.get("model") or "").strip()
    base_url = str(normalized.get("base_url") or "").strip().rstrip("/")
    if not api_key:
        raise LlmConfigurationError("未配置 LLM API Key。")
    if not model:
        raise LlmConfigurationError("未配置 LLM 模型。")
    if not base_url:
        raise LlmConfigurationError("未配置 LLM Base URL。")
    endpoint = _validate_llm_endpoint(
        str(normalized.get("provider") or "").strip().lower(),
        base_url,
    )

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }
    stream = normalized.get("stream", str(normalized.get("provider") or "").lower() in {"qwen", "compatible"})
    if not isinstance(stream, bool):
        raise LlmConfigurationError("stream 必须是布尔值。")
    if stream:
        payload.update(stream=True, stream_options={"include_usage": True})
    if "enable_thinking" in normalized:
        if not isinstance(normalized["enable_thinking"], bool):
            raise LlmConfigurationError("enable_thinking 必须是布尔值。")
        provider = str(normalized.get("provider") or "").strip().lower()
        if provider == "deepseek":
            payload["thinking"] = {"type": "enabled" if normalized["enable_thinking"] else "disabled"}
        elif provider in {"qwen", "compatible", ""}:
            payload["enable_thinking"] = normalized["enable_thinking"]
        else:
            raise LlmConfigurationError(f"{provider} 未声明支持 enable_thinking 参数。")
    if "max_tokens" in normalized:
        try:
            max_tokens = int(normalized["max_tokens"])
        except (ValueError, TypeError) as exc:
            raise LlmConfigurationError("max_tokens 必须是正整数。") from exc
        if not 1 <= max_tokens <= 65536:
            raise LlmConfigurationError("max_tokens 必须在 1 到 65536 之间。")
        payload["max_tokens"] = max_tokens
    started = time.perf_counter()
    outcome = "error"
    try:
        try:
            body = _post_json(endpoint, payload, api_key, timeout_seconds)
        except LlmClientError:
            raise
        except Exception as exc:
            raise LlmClientError(f"LLM 请求失败：{exc}") from exc

        choices = body.get("choices") or []
        finish_reason = choices[0].get("finish_reason") if choices and isinstance(choices[0], dict) else ""
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        _LOG.info(
            "lyra_llm_response provider=%s model=%s request_id=%s finish_reason=%s prompt_tokens=%s completion_tokens=%s",
            str(normalized.get("provider") or "unknown"), model, str(body.get("id") or ""),
            str(finish_reason or ""), usage.get("prompt_tokens"), usage.get("completion_tokens"),
        )
        if on_response is not None:
            on_response({
                "request_id": str(body.get("id") or "")[:128],
                "finish_reason": str(finish_reason or "")[:64],
                "usage": {
                    key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                    if isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool)
                },
            })
        content = _extract_content(body)
        if finish_reason == "length":
            raise LlmResponseTruncated("LLM 输出达到 token 上限，JSON 可能被截断。")
        result = _parse_json_object(content)
        outcome = "ok"
        return result
    finally:
        _record_llm_metrics(
            provider=str(normalized.get("provider") or "unknown")[:32],
            outcome=outcome,
            duration_seconds=time.perf_counter() - started,
        )


def _record_llm_metrics(*, provider: str, outcome: str, duration_seconds: float) -> None:
    try:
        from app.services.telemetry import runtime_metrics
    except ImportError:
        return
    runtime_metrics.increment("lyra_llm_requests_total", provider=provider, outcome=outcome)
    runtime_metrics.observe(
        "lyra_llm_request_duration_seconds",
        duration_seconds,
        provider=provider,
        outcome=outcome,
    )


def _normalize_config(config: dict[str, Any]) -> dict[str, Any]:
    provider = str(config.get("provider") or "").strip().lower()
    result = dict(config)
    if not result.get("api_key"):
        env_names = {
            "qwen": "DASHSCOPE_API_KEY",
            "deepseek": "DEEPSEEK_API_KEY",
            "zhipu": "ZHIPU_API_KEY",
            "moonshot": "MOONSHOT_API_KEY",
            "doubao": "ARK_API_KEY",
            "baichuan": "BAICHUAN_API_KEY",
            "hunyuan": "HUNYUAN_API_KEY",
            "openai": "OPENAI_API_KEY",
        }
        env_name = env_names.get(provider, "OPENAI_API_KEY")
        result["api_key"] = os.getenv(env_name, "")
    return result


def _extract_content(body: dict[str, Any]) -> str:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LlmClientError("LLM 响应缺少 choices。")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "".join(str(item.get("text", "")) if isinstance(item, dict) else str(item) for item in content)
    if not isinstance(content, str) or not content.strip():
        raise LlmClientError("LLM 响应缺少 JSON 内容。")
    return content.strip()


def _parse_json_object(content: str) -> dict[str, Any]:
    cleaned = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, flags=re.S | re.I)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            value = json.loads(cleaned[start : end + 1])
        else:
            raise LlmClientError(f"LLM 没有返回合法 JSON：{exc}") from exc
    if not isinstance(value, dict):
        raise LlmClientError("LLM JSON 响应必须是 object。")
    return value
