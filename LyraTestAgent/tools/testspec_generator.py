from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.intent_analyzer import IntentAnalysis
from LyraTestAgent.tools.intent_analyzer import analyze_intent
from LyraTestAgent.tools.intent_planner import plan_testspec_with_llm
from LyraTestAgent.tools.llm_client import LlmClientError
from LyraTestAgent.tools.llm_client import has_llm_config
from LyraTestAgent.tools.testspec import TestSpec


class TestSpecGenerationError(RuntimeError):
    pass


def generate_testspec(
    user_description: str,
    similar_tests: list[dict[str, Any]],
    related_sources: list[dict[str, Any]],
    llm_config: dict[str, Any] | None = None,
) -> TestSpec:
    if not user_description.strip():
        raise TestSpecGenerationError("用户需求为空，无法生成测试规格。")
    if not related_sources:
        raise TestSpecGenerationError("没有检索到相关 Lyra 源码符号，拒绝生成缺少依据的测试规格。")

    if has_llm_config(llm_config):
        try:
            planned = plan_testspec_with_llm(
                user_request=user_description,
                similar_tests=similar_tests,
                related_sources=related_sources,
                llm_config=llm_config or {},
            )
            testspec = _testspec_from_dict(planned)
            if not testspec.forbidden_behaviors:
                testspec.forbidden_behaviors = list(analyze_intent(user_description).forbidden_keys)
            _validate_alignment(user_description, testspec)
            return testspec
        except (LlmClientError, ValueError, TestSpecGenerationError) as exc:
            try:
                fallback = _generate_testspec_locally(user_description, similar_tests, related_sources)
            except TestSpecGenerationError:
                raise TestSpecGenerationError(f"LLM 测试规格规划失败：{exc}") from exc
            fallback.notes = (
                f"LLM 规划未通过，已使用 Capability Registry 本地规划回退：{exc}"
            )
            fallback.risk = _dedupe(
                [*fallback.risk, "本规格由确定性能力图回退生成，人工审查时应重点确认组合动作断言。"]
            )
            return fallback

    return _generate_testspec_locally(user_description, similar_tests, related_sources)


def _generate_testspec_locally(
    user_description: str,
    similar_tests: list[dict[str, Any]],
    related_sources: list[dict[str, Any]],
) -> TestSpec:
    intent = analyze_intent(user_description)
    if not intent.atoms:
        raise TestSpecGenerationError(
            "当前需求需要 LLM 规划才能生成。请在测试用例生成页面配置模型和 API Key 后重试。"
        )

    source_dependencies = _source_dependencies(related_sources, intent.source_keywords)
    if not source_dependencies:
        raise TestSpecGenerationError("相关源码没有暴露可用于该行为的源码依赖。")

    similar_files = _files(similar_tests)
    related_files = _source_files(related_sources)
    return TestSpec(
        test_name=_test_name(intent),
        test_type="CQTest",
        target_module=_target_module(similar_tests),
        target_behavior=_target_behavior(intent),
        arrange=_arrange(intent, has_reference=bool(similar_tests)),
        act=_act(intent),
        assert_=_assertions(intent),
        source_dependencies=source_dependencies,
        execution_mode="编辑器自动化",
        risk=_risks(intent),
        similar_tests=similar_files,
        related_sources=related_files,
        notes=(
            "未检测到可用 LLM 配置，本次使用本地结构化规划器生成；复杂需求建议配置模型后重新生成。"
            if similar_tests
            else "未检索到可复用相似测试，本规格仅基于源码符号与能力目录生成；实现阶段必须走受约束新代码生成。"
        ),
        forbidden_behaviors=list(intent.forbidden_keys),
    )


def _test_name(intent: IntentAnalysis) -> str:
    parts = [atom.name_part for atom in intent.atoms]
    if intent.explicit_network:
        parts.insert(0, "Network")
    if intent.explicit_animation:
        parts.append("Animation")
    return "Lyra." + ".".join(_dedupe(parts)) if parts else "Lyra.Generated.CQTest"


def _target_behavior(intent: IntentAnalysis) -> str:
    fragments = []
    for atom in intent.atoms:
        count = intent.count_for(atom.key)
        fragments.append(f"{atom.target_fragment}（重复 {count} 次）" if count else atom.target_fragment)
    if not fragments:
        return "验证用户请求的 Lyra 行为。"
    if len(fragments) == 1:
        return f"验证{fragments[0]}。"
    return "验证" + "，同时".join(fragments) + "。"


def _arrange(intent: IntentAnalysis, *, has_reference: bool = True) -> list[str]:
    steps = (
        [
            "创建或加载与参考 CQTest 一致的 Lyra 测试地图。",
            "根据检索到的参考测试初始化玩家、控制器和必要的 Lyra 组件。",
        ]
        if has_reference
        else [
            "创建或加载可用于该需求的 Lyra 测试地图。",
            "根据已索引源码能力初始化玩家、控制器和必要的 Lyra 组件。",
        ]
    )
    for atom in intent.atoms:
        steps.extend(atom.arrange)
    if "weapon_fire" in intent.keys and "damage" not in intent.keys:
        steps.append("如果测试只要求开火流程，不创建远端受伤断言对象。")
    return _dedupe(steps)


def _act(intent: IntentAnalysis) -> list[str]:
    steps: list[str] = []
    atoms_by_key = {atom.key: atom for atom in intent.atoms}
    for key in intent.ordered_keys:
        atom = atoms_by_key.get(key)
        if atom:
            count = intent.count_for(key)
            if count:
                steps.extend(f"重复 {count} 次：{step}" for step in atom.act)
            else:
                steps.extend(atom.act)
    if intent.concurrent_groups:
        labels = [atoms_by_key[key].label for key in intent.concurrent_groups[0] if key in atoms_by_key]
        steps.append("并发保持以下动作：" + "、".join(labels))
    return _dedupe(steps)


def _assertions(intent: IntentAnalysis) -> list[str]:
    assertions: list[str] = []
    for atom in intent.atoms:
        count = intent.count_for(atom.key)
        if count:
            assertions.extend(f"共 {count} 次且每次满足：{item}" for item in atom.assert_)
        else:
            assertions.extend(atom.assert_)
    for forbidden_key in intent.forbidden_keys:
        if forbidden_key == "damage":
            assertions.append("禁止验证目标生命值下降或伤害结果。")
    assertions.append("测试执行过程中没有 Error、Ensure 或 Crash 日志。")
    return _dedupe(assertions)


def _risks(intent: IntentAnalysis) -> list[str]:
    risks = [
        "组合输入可能依赖 CQTest 中已有的玩家输入辅助函数，需要在代码生成时优先复用相似测试实现。",
    ]
    if "weapon_fire" in intent.keys:
        risks.append("武器或目标搭建可能依赖内容资产，需要显式记录并校验资产依赖。")
    if "crouch" in intent.keys or "move_forward" in intent.keys or "movement" in intent.keys:
        risks.append("移动/蹲伏行为可能需要推进多帧才能稳定观察状态变化。")
    if intent.explicit_network:
        risks.append("联机输入和复制状态可能需要 packaged client/server 执行器，而不是普通编辑器上下文。")
    if "damage" in intent.keys:
        risks.append("伤害流程可能依赖已初始化的 AbilitySystemComponent。")
    for atom in intent.atoms:
        if atom.implementation_status != "supported":
            risks.extend(atom.implementation_notes)
    return _dedupe(risks)


def _testspec_from_dict(value: dict[str, Any]) -> TestSpec:
    related_sources = _string_list(value.get("related_source_files") or value.get("related_sources"))
    return TestSpec(
        test_name=str(value.get("test_name") or "Lyra.Generated.CQTest"),
        test_type=str(value.get("test_type") or "CQTest"),  # type: ignore[arg-type]
        target_module=str(value.get("target_module") or "ShooterTestsRuntime"),
        target_behavior=str(value.get("target_behavior") or ""),
        arrange=_string_list(value.get("arrange")),
        act=_string_list(value.get("act")),
        assert_=_string_list(value.get("assert") or value.get("assert_")),
        source_dependencies=_string_list(value.get("source_dependencies")),
        execution_mode=str(value.get("execution_mode") or "编辑器自动化"),  # type: ignore[arg-type]
        risk=_string_list(value.get("risk")),
        similar_tests=_string_list(value.get("similar_tests")),
        related_sources=related_sources,
        estimated_modified_files=_string_list(value.get("estimated_modified_files")),
        notes=str(value.get("notes") or ""),
        forbidden_behaviors=_string_list(value.get("forbidden_behaviors")),
        environment=dict(value.get("environment") or {}) if isinstance(value.get("environment"), dict) else {},
    )


def _validate_alignment(user_description: str, testspec: TestSpec) -> None:
    review = review_testspec_alignment(user_description, testspec)
    if review["blocking_issues"]:
        raise TestSpecGenerationError("；".join(review["blocking_issues"]))


def review_testspec_alignment(user_description: str, testspec: TestSpec) -> dict[str, Any]:
    request = user_description.lower()
    intent = analyze_intent(user_description)
    generated_text = " ".join(
        [
            testspec.test_name,
            testspec.target_behavior,
            " ".join(testspec.arrange),
            " ".join(testspec.act),
            " ".join(testspec.assert_),
            testspec.notes,
        ]
    ).lower()
    blocking_issues: list[str] = []
    warnings: list[str] = []
    covered: list[str] = []
    for atom in intent.atoms:
        evidence_terms = (atom.label.lower(), atom.name_part.lower(), *(term.lower() for term in atom.match_terms))
        if not any(term and term in generated_text for term in evidence_terms):
            blocking_issues.append(f"TestSpec 没有覆盖能力：{atom.label}（{atom.key}）。")
        else:
            covered.append(atom.label)
    if any(term in request for term in ("跳", "jump")) and not any(term in generated_text for term in ("跳", "jump")):
        blocking_issues.append("LLM 输出没有覆盖用户请求中的跳跃动作。")
    elif any(term in request for term in ("跳", "jump")):
        covered.append("跳跃")
    jump_count = _extract_jump_count(user_description)
    if jump_count and str(jump_count) not in generated_text and _chinese_count(jump_count) not in generated_text:
        blocking_issues.append(f"LLM 输出没有保留用户请求中的跳跃次数：{jump_count}。")
    elif jump_count:
        covered.append(f"跳跃次数 {jump_count}")
    if any(term in request for term in ("蹲", "crouch")) and not any(term in generated_text for term in ("蹲", "crouch")):
        blocking_issues.append("LLM 输出没有覆盖用户请求中的蹲伏动作。")
    elif any(term in request for term in ("蹲", "crouch")):
        covered.append("蹲伏")
    if any(term in request for term in ("往前", "向前", "forward")) and not any(term in generated_text for term in ("往前", "向前", "前进", "forward")):
        blocking_issues.append("LLM 输出没有覆盖用户请求中的向前移动。")
    elif any(term in request for term in ("往前", "向前", "forward")):
        covered.append("向前移动")
    asks_fire = any(term in request for term in ("开火", "射击", "fire", "shoot"))
    asks_damage = intent.explicit_damage
    if asks_fire and not asks_damage and any(term in generated_text for term in ("生命值下降", "血量下降", "扣血", "掉血", "loses health")):
        blocking_issues.append("LLM 把开火误扩展成了伤害/生命值下降断言。")
    elif asks_fire:
        covered.append("武器开火")
    if asks_damage:
        covered.append("伤害/生命值")
    if "damage" in intent.forbidden_keys and any(
        term in generated_text for term in ("生命值下降", "血量下降", "扣血", "掉血", "loses health", "造成伤害")
    ):
        blocking_issues.append("用户明确禁止伤害验证，但 TestSpec 仍包含伤害结果。")
    generated_order = [generated_text.find(key) for key in _order_terms(intent.ordered_keys) if generated_text.find(key) >= 0]
    if len(intent.ordered_keys) > 1 and generated_order and generated_order != sorted(generated_order):
        warnings.append("TestSpec 中的动作顺序可能与用户请求不一致。")
    if len(testspec.assert_) <= 1:
        warnings.append("断言数量偏少，建议人工审查是否足以覆盖用户需求。")
    if not testspec.risk:
        warnings.append("没有记录风险点，复杂 CQTest 建议补充资产、输入、执行器或断言风险。")
    coverage_score = 1.0 if not blocking_issues else max(0.0, 1.0 - 0.25 * len(blocking_issues))
    return {
        "status": "pass" if not blocking_issues else "fail",
        "coverage_score": coverage_score,
        "covered_requirements": _dedupe(covered),
        "blocking_issues": blocking_issues,
        "warnings": warnings,
    }


def _extract_jump_count(value: str) -> int | None:
    match = re.search(r"跳\s*(\d+)\s*下", value)
    if match:
        return int(match.group(1))
    chinese_digits = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    match = re.search(r"跳\s*([一二两三四五六七八九十])\s*下", value)
    if match:
        return chinese_digits.get(match.group(1))
    return None


def _chinese_count(value: int) -> str:
    digits = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九", 10: "十"}
    return digits.get(value, str(value))


def _order_terms(keys: tuple[str, ...]) -> list[str]:
    terms = {
        "jump": "跳",
        "crouch": "蹲",
        "move_forward": "向前",
        "movement": "移动",
        "weapon_fire": "开火",
        "weapon_drop": "丢弃",
        "item_pickup": "拾取",
        "ammo": "弹药",
        "damage": "伤害",
        "inventory": "装备",
        "gameplay_tag": "标签",
    }
    return [terms[key] for key in keys if key in terms]


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _source_dependencies(related_sources: list[dict[str, Any]], keywords: list[str]) -> list[str]:
    selected: list[tuple[int, str]] = []
    keyword_set = {item.lower() for item in keywords}
    for source in related_sources:
        symbol = str(source.get("symbol") or "").strip()
        if not symbol:
            continue
        text = " ".join(
            [
                symbol,
                str(source.get("header", "")),
                str(source.get("source", "")),
                " ".join(str(item) for item in source.get("keywords", []) or []),
            ]
        ).lower()
        text_tokens = set(re.findall(r"[a-zA-Z0-9_]+", text))
        if keyword_set & text_tokens or any(keyword in text for keyword in keyword_set):
            selected.append((_source_relevance_score(source, keyword_set), symbol))
    if not selected:
        return [str(source.get("symbol")) for source in related_sources if source.get("symbol")][:6]
    selected.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return _dedupe([symbol for _, symbol in selected])[:6]


def _source_relevance_score(source: dict[str, Any], keyword_set: set[str]) -> int:
    symbol = str(source.get("symbol") or "")
    text = " ".join(
        [
            symbol,
            str(source.get("header", "")),
            str(source.get("source", "")),
            " ".join(str(item) for item in source.get("functions", []) or []),
            " ".join(str(item) for item in source.get("keywords", []) or []),
        ]
    ).lower()
    score = sum(2 for keyword in keyword_set if keyword in text)
    if str(source.get("type") or "").upper() == "UCLASS":
        score += 2
    preferred_fragments = (
        "herocomponent",
        "charactermovement",
        "character",
        "rangedweapon",
        "weaponinstance",
        "ability",
        "health",
        "inventory",
        "equipment",
    )
    if any(fragment in symbol.lower() for fragment in preferred_fragments):
        score += 4
    return score


def _files(entries: list[dict[str, Any]]) -> list[str]:
    refs: list[str] = []
    for entry in entries:
        if entry.get("source") == "platform_test_case" and entry.get("platform_case_id"):
            name = _display_text(str(entry.get("name") or entry.get("platform_case_id") or "未命名平台用例"))
            summary = _display_text(str(entry.get("summary") or "").strip())
            refs.append(f"{name}：{summary}" if summary else name)
        elif entry.get("file"):
            name = _display_text(str(entry.get("name") or Path(str(entry["file"])).stem))
            summary = _display_text(str(entry.get("summary") or "").strip())
            refs.append(f"{name}：{summary}" if summary else name)
    return refs


def _display_text(value: str) -> str:
    replacements = {
        "dedicated server": "专用服务器",
        "Dedicated Server": "专用服务器",
        "client": "客户端",
        "Client": "客户端",
        "server": "服务器",
        "Server": "服务器",
        "Rifle": "步枪",
        "rifle": "步枪",
        "Health": "生命值",
    }
    result = value
    for source, target in replacements.items():
        result = result.replace(source, target)
    result = result.replace("启动 专用服务器", "启动专用服务器")
    result = result.replace("专用服务器 和", "专用服务器和")
    return result


def _source_files(entries: list[dict[str, Any]]) -> list[str]:
    files: list[str] = []
    for entry in entries:
        for field in ("header", "source"):
            value = str(entry.get(field) or "")
            if value:
                files.append(value)
    return sorted(set(files))


def _target_module(similar_tests: list[dict[str, Any]]) -> str:
    modules: list[str] = []
    for test in similar_tests:
        implementation = test.get("implementation")
        if isinstance(implementation, dict) and implementation.get("file"):
            module = _module_from_implementation_file(str(implementation["file"]))
            if module:
                modules.append(module)
    return modules[0] if modules else "ShooterTestsRuntime"


def _module_from_implementation_file(path: str) -> str:
    parts = path.replace("\\", "/").split("/")
    if "Source" in parts:
        index = parts.index("Source")
        if index + 1 < len(parts):
            return parts[index + 1]
    return ""


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in values if item))
