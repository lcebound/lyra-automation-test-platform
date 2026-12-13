from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FailureRoute:
    category: str
    route: str
    retryable: bool
    summary: str
    evidence: list[str]

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def classify_execution_failure(execution: dict[str, Any]) -> FailureRoute:
    build = execution.get("build") if isinstance(execution.get("build"), dict) else {}
    discovery = execution.get("discovery") if isinstance(execution.get("discovery"), dict) else {}
    test = execution.get("test") if isinstance(execution.get("test"), dict) else {}
    text = json.dumps(execution, ensure_ascii=False, default=str)
    evidence = _messages(text)
    if _contains(text, "EnvironmentPortConflict", "HttpListener unable to bind", "address already in use", "WSAEADDRINUSE"):
        return FailureRoute("environment_port_conflict", "execution_environment", True,
                            "运行进程的监听端口冲突；调整执行环境后重试，不能通过修改测试业务逻辑修复。", evidence)
    if build.get("passed") is False:
        if _contains(text, "include", "undeclared", "identifier", "signature", "cannot convert", "no member named"):
            return FailureRoute("api_or_compile_error", "code_generation", True, "API、类型、签名或 include 导致编译失败。", evidence)
        return FailureRoute("compile_error", "code_generation", True, "生成补丁未通过隔离编译。", evidence)
    if discovery.get("status") not in {"found", None}:
        return FailureRoute("discovery_error", "code_generation", True, "Automation List 未发现生成的测试入口。", evidence)
    if test.get("passed") is False:
        if _contains(text, "timeout", "timed out", "超时"):
            return FailureRoute("timing_error", "evidence_planning", True, "等待或采样时序不足，需重新规划同步条件。", evidence)
        if _contains(text, "null", "nullptr", "world", "map", "spawn", "controller", "pawn"):
            return FailureRoute("runtime_setup_error", "evidence_planning", True, "运行环境或测试对象准备失败。", evidence)
        if _contains(text, "assert", "expected", "actual", "断言"):
            return FailureRoute("oracle_or_behavior_error", "exploration", True, "代码可运行，但行为或观测断言不成立。", evidence)
        return FailureRoute("runtime_behavior_error", "exploration", True, "行为未按计划发生，需要重新探索调用或观测路径。", evidence)
    return FailureRoute("environment_or_unknown", "human_review", False, "没有足够证据自动归类执行失败。", evidence)


def _contains(text: str, *terms: str) -> bool:
    lowered = text.lower()
    return any(term.lower() in lowered for term in terms)


def _messages(text: str) -> list[str]:
    values = []
    for pattern in (r"(?:error|fatal|assert|warning)[^\r\n\"}]{0,240}", r"(?:错误|失败|断言|超时)[^\r\n\"}]{0,240}"):
        values.extend(match.group(0).strip() for match in re.finditer(pattern, text, re.I))
    return list(dict.fromkeys(values))[:12]
