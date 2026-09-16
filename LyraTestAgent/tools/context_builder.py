from __future__ import annotations

from typing import Any

from LyraTestAgent.tools.intent_analyzer import analyze_intent


def build_testspec_context(
    *,
    user_request: str,
    similar_tests: list[dict[str, Any]],
    related_sources: list[dict[str, Any]],
) -> dict[str, Any]:
    intent = analyze_intent(user_request)
    retrieved_semantics = {
        str(key)
        for test in similar_tests
        for key in (
            test.get("retrieval", {}).get("matched_semantics", [])
            if isinstance(test.get("retrieval"), dict)
            else []
        )
    }
    requested_semantics = set(intent.keys)
    evidence_mode = (
        "reference_and_source"
        if similar_tests
        else "source_only"
    )
    return {
        "user_request": user_request,
        "evidence_mode": evidence_mode,
        "intent_hints": {
            "detected_behaviors": [atom.label for atom in intent.atoms],
            "retrieval_terms": intent.retrieval_terms,
            "explicit_damage": intent.explicit_damage,
            "explicit_animation": intent.explicit_animation,
            "explicit_network": intent.explicit_network,
            "forbidden_behaviors": list(intent.forbidden_keys),
            "counts": dict(intent.counts),
            "ordered_behaviors": list(intent.ordered_keys),
            "concurrent_groups": [list(group) for group in intent.concurrent_groups],
            "action_graph": intent.action_graph(),
            "retrieval_coverage": {
                "requested_capabilities": sorted(requested_semantics),
                "matched_capabilities": sorted(requested_semantics & retrieved_semantics),
                "missing_capabilities": sorted(requested_semantics - retrieved_semantics),
                "complete": requested_semantics <= retrieved_semantics,
            },
        },
        "similar_tests": [_compact_test(test) for test in similar_tests[:8]],
        "related_sources": [_compact_source(source) for source in related_sources[:12]],
        "generation_rules": [
            "必须覆盖用户请求里的每个动作、数量、并发关系和期望行为。",
            "不要把开火自动解释成造成伤害；只有用户明确要求伤害、扣血、生命值下降时才写伤害断言。",
            "复杂动作可以先生成可审查 TestSpec，并在 risk/notes 里说明断言不确定性，不要直接失败。",
            "TestSpec 只描述测试规格，不生成 C++ 代码。",
            "优先 CQTest，目标模块优先使用相似测试实现所在的 ShooterTestsRuntime。",
            "source_dependencies 必须从 related_sources 的 symbol 中选择。",
            "按 action_graph 的顺序边、并发组、前置状态和状态变化规划，不要依赖用户原句的固定写法。",
            "retrieval_coverage 缺失的能力只能作为待实现项，不得声称已有相似测试提供了实现证据。",
            "source_only 模式允许生成 TestSpec，但不得虚构参考测试；后续实现必须只使用索引或能力目录中的可调用 API。",
            "similar_tests 使用测试名称和简短说明，不暴露 platform->implementation 调试串。",
        ],
    }


def _compact_test(test: dict[str, Any]) -> dict[str, Any]:
    implementation = test.get("implementation") if isinstance(test.get("implementation"), dict) else {}
    return {
        "name": test.get("name") or test.get("platform_case_id") or "",
        "summary": test.get("summary") or "",
        "suite": test.get("suite") or "",
        "framework": test.get("framework") or test.get("type") or "",
        "run_filter": test.get("run_filter") or "",
        "automation_path": test.get("automation_path") or "",
        "map_name": test.get("map_name") or "",
        "tags": test.get("tags") or [],
        "target_platforms": test.get("target_platforms") or [],
        "implementation_file": implementation.get("file") if isinstance(implementation, dict) else "",
        "implementation_line": implementation.get("line") if isinstance(implementation, dict) else "",
        "retrieval": test.get("retrieval") if isinstance(test.get("retrieval"), dict) else {},
    }


def _compact_source(source: dict[str, Any]) -> dict[str, Any]:
    functions = source.get("functions") or []
    if not isinstance(functions, list):
        functions = []
    return {
        "symbol": source.get("symbol") or "",
        "type": source.get("type") or "",
        "module": source.get("module") or "",
        "parent": source.get("parent") or "",
        "header": source.get("header") or "",
        "source": source.get("source") or "",
        "functions": functions[:18],
        "keywords": source.get("keywords") or [],
        "retrieval": source.get("retrieval") if isinstance(source.get("retrieval"), dict) else {},
    }
