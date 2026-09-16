from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit


class LlmClientError(RuntimeError):
    pass


class LlmConfigurationError(LlmClientError):
    pass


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
                "Accept": "application/json",
            },
        )
        response = connection.getresponse()
        raw_body = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw_body) > _MAX_RESPONSE_BYTES:
            raise LlmClientError("LLM 响应超过 4 MiB 限制。")
        decoded = raw_body.decode("utf-8", errors="replace")
        if not 200 <= response.status < 300:
            # http.client never follows redirects, so a provider cannot redirect
            # the authenticated request to an internal or otherwise unapproved host.
            raise LlmClientError(f"LLM 请求失败：HTTP {response.status} {decoded[:1000]}")
        value = json.loads(decoded)
        if not isinstance(value, dict):
            raise LlmClientError("LLM HTTP 响应必须是 JSON object。")
        return value
    except (LlmClientError, json.JSONDecodeError):
        raise
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        raise LlmClientError(f"LLM 请求失败：{exc}") from exc
    finally:
        connection.close()


def has_llm_config(config: dict[str, Any] | None) -> bool:
    normalized = _normalize_config(config or {})
    return bool(normalized.get("api_key") and normalized.get("model") and normalized.get("base_url"))


def chat_json(
    *,
    config: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.1,
    timeout_seconds: int = 90,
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
    started = time.perf_counter()
    outcome = "error"
    try:
        try:
            body = _post_json(endpoint, payload, api_key, timeout_seconds)
        except LlmClientError:
            raise
        except Exception as exc:
            raise LlmClientError(f"LLM 请求失败：{exc}") from exc

        content = _extract_content(body)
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
