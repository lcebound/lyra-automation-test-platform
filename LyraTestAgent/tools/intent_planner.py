from __future__ import annotations

import json
from typing import Any

from LyraTestAgent.tools.context_builder import build_testspec_context
from LyraTestAgent.tools.intent_analyzer import analyze_intent
from LyraTestAgent.tools.llm_client import chat_json


SYSTEM_PROMPT = """你是 LyraTestAgent 的测试规格规划器，负责把自然语言需求转换成 Unreal Lyra CQTest TestSpec。

你不是模板匹配器。你必须理解用户真正要求的动作、数量、顺序、并发关系和断言目标，再结合相似测试与源码符号生成可审查测试规格。

硬性规则：
1. 只输出 JSON object，不要 Markdown，不要解释。
2. 不生成 C++ 代码。
3. 不要把某个相似测试当作最终答案；相似测试只是参考。
4. 不要把“武器开火”自动解释成“造成伤害”。只有用户明确写了伤害、扣血、生命值下降、damage、health 时，才允许写生命值下降断言。
5. 用户要求多个动作时，TestSpec 必须覆盖每个动作。例如“蹲着往前走一边开火”必须同时包含蹲伏、向前移动、开火。
6. 用户要求次数时，TestSpec 必须保留次数。例如“跳五下”必须包含连续 5 次跳跃动作和可审查断言。
7. 如果断言方式不确定，不要失败；在 risk/notes 中说明不确定性，并给出可审查的保守断言。
8. source_dependencies 必须从上下文 related_sources 的 symbol 中选择。
9. similar_tests 必须使用可读测试名称/说明，不要输出 platform:... -> implementation:...。
10. 用户明确否定的行为必须写入 forbidden_behaviors，例如“不验证伤害”写入 damage。
11. 测试环境由预定义夹具负责。environment 可设置 fixture_id（minimal_world、inventory_component、gameplay_map、network）；地图夹具必须明确 map_directory 和 map_name，来源缺失时保留空值并记录风险，禁止猜测资产路径。需要联机时填写 net_mode=client_server，不能降为单世界。environment.fixture_requirements 可将纯环境准备的 ARRANGE-ID 映射到 world、actor、inventory_component、experience、controlled_character；武器装备、弹药、生命值等业务状态必须保留独立准备步骤，不可混入纯环境绑定。

输出 JSON 字段：
{
  "test_name": "Lyra.Generated.DescriptiveName",
  "test_type": "CQTest",
  "target_module": "ShooterTestsRuntime",
  "target_behavior": "中文描述，必须准确对应用户请求",
  "arrange": ["..."],
  "act": ["..."],
  "assert": ["..."],
  "source_dependencies": ["..."],
  "execution_mode": "编辑器自动化",
  "environment": {"fixture_id": "", "map_directory": "", "map_name": "", "net_mode": "standalone", "fixture_requirements": {}},
  "risk": ["..."],
  "forbidden_behaviors": ["damage"],
  "similar_tests": ["测试名称：简短说明"],
  "related_source_files": ["Source/..."],
  "estimated_modified_files": [],
  "notes": "..."
}
"""


def plan_testspec_with_llm(
    *,
    user_request: str,
    similar_tests: list[dict[str, Any]],
    related_sources: list[dict[str, Any]],
    llm_config: dict[str, Any],
) -> dict[str, Any]:
    context = build_testspec_context(
        user_request=user_request,
        similar_tests=similar_tests,
        related_sources=related_sources,
    )
    response = chat_json(
        config=llm_config,
        system_prompt=SYSTEM_PROMPT,
        user_prompt=json.dumps(context, ensure_ascii=False, indent=2),
        temperature=0.1,
    )
    normalized = _normalize_llm_testspec(
        response,
        user_request=user_request,
        similar_tests=similar_tests,
        related_sources=related_sources,
    )
    missing_core = _missing_core_fields(normalized)
    if missing_core:
        repair = chat_json(
            config=llm_config,
            system_prompt=(
                "你是 TestSpec 字段修复器。只返回 JSON object，并且只补充 requested_fields 中的字段；"
                "不得改写已有字段，不得生成 C++。"
            ),
            user_prompt=json.dumps(
                {
                    "user_request": user_request,
                    "requested_fields": missing_core,
                    "existing_testspec": normalized,
                    "action_graph": context["intent_hints"].get("action_graph", {}),
                    "related_sources": context["related_sources"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            temperature=0.0,
        )
        for field in missing_core:
            if field in repair:
                normalized[field] = repair[field]
        normalized = _normalize_llm_testspec(
            normalized,
            user_request=user_request,
            similar_tests=similar_tests,
            related_sources=related_sources,
        )
    _validate_llm_testspec(normalized, related_sources)
    return normalized


def _normalize_llm_testspec(
    value: dict[str, Any],
    *,
    user_request: str,
    similar_tests: list[dict[str, Any]],
    related_sources: list[dict[str, Any]],
) -> dict[str, Any]:
    result = dict(value)
    intent = analyze_intent(user_request)
    result.setdefault("test_type", "CQTest")
    result.setdefault("target_module", "ShooterTestsRuntime")
    result.setdefault("execution_mode", "编辑器自动化")
    result.setdefault("estimated_modified_files", [])
    if not _string_list(result.get("risk")):
        result["risk"] = ["生成实现必须通过 ImplementationSpec、PatchGuard、编译和真实测试门禁。"]
    if not _string_list(result.get("similar_tests")):
        result["similar_tests"] = [
            str(test.get("name") or test.get("summary") or test.get("platform_case_id") or "").strip()
            for test in similar_tests[:5]
            if str(test.get("name") or test.get("summary") or test.get("platform_case_id") or "").strip()
        ]
    allowed_sources = {
        str(source.get("symbol") or "").strip(): source
        for source in related_sources
        if str(source.get("symbol") or "").strip()
    }
    requested_dependencies = [
        symbol for symbol in _string_list(result.get("source_dependencies")) if symbol in allowed_sources
    ]
    result["source_dependencies"] = requested_dependencies or _derive_source_dependencies(related_sources, intent.source_keywords)
    if not _string_list(result.get("related_source_files")):
        result["related_source_files"] = _derive_source_files(
            related_sources, set(_string_list(result.get("source_dependencies")))
        )
    if not _string_list(result.get("forbidden_behaviors")):
        result["forbidden_behaviors"] = list(intent.forbidden_keys)
    return result


def _derive_source_dependencies(related_sources: list[dict[str, Any]], keywords: list[str]) -> list[str]:
    keyword_set = {keyword.lower() for keyword in keywords if keyword}
    scored: list[tuple[int, int, str]] = []
    for index, source in enumerate(related_sources):
        symbol = str(source.get("symbol") or "").strip()
        if not symbol:
            continue
        text = " ".join(
            [
                symbol,
                str(source.get("header") or ""),
                str(source.get("source") or ""),
                " ".join(str(item) for item in source.get("functions", []) or []),
                " ".join(str(item) for item in source.get("keywords", []) or []),
            ]
        ).lower()
        score = sum(2 for keyword in keyword_set if keyword in text)
        if str(source.get("type") or "").upper() in {"UCLASS", "ACLASS", "CLASS"}:
            score += 1
        scored.append((score, -index, symbol))
    scored.sort(reverse=True)
    return [symbol for _, _, symbol in scored[:6]]


def _derive_source_files(related_sources: list[dict[str, Any]], selected_symbols: set[str]) -> list[str]:
    files: list[str] = []
    for source in related_sources:
        if selected_symbols and str(source.get("symbol") or "") not in selected_symbols:
            continue
        for key in ("header", "source"):
            path = str(source.get(key) or "").strip()
            if path and path not in files:
                files.append(path)
    return files[:12]


def _missing_core_fields(value: dict[str, Any]) -> list[str]:
    missing = [field for field in ("test_name", "target_behavior") if not str(value.get(field) or "").strip()]
    missing.extend(field for field in ("arrange", "act", "assert") if not _string_list(value.get(field)))
    return missing


def _validate_llm_testspec(value: dict[str, Any], related_sources: list[dict[str, Any]]) -> None:
    required_string_fields = ["test_name", "test_type", "target_module", "target_behavior", "execution_mode"]
    required_list_fields = ["arrange", "act", "assert", "source_dependencies", "risk"]
    missing = [field for field in required_string_fields if not str(value.get(field) or "").strip()]
    missing.extend(field for field in required_list_fields if not _string_list(value.get(field)))
    if missing:
        raise ValueError("LLM 生成的 TestSpec 缺少字段：" + "、".join(missing))

    allowed_symbols = {str(source.get("symbol") or "") for source in related_sources}
    unknown_symbols = [symbol for symbol in _string_list(value.get("source_dependencies")) if symbol not in allowed_symbols]
    if unknown_symbols and allowed_symbols:
        raise ValueError("LLM 选择了未检索到的源码依赖：" + "、".join(unknown_symbols))


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]
