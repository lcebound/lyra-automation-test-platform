from __future__ import annotations

import json
import hashlib
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.cqtest_generator import (
    CqTestGenerationError,
    GeneratedPatch,
    DEFAULT_GENERATED_TEST_DIR,
    _new_file_patch,
    _safe_leaf,
    _method_name,
    _target_module_dir,
)
from LyraTestAgent.tools.implementation_spec import (
    ApiBinding,
    ImplementationSpec,
    RequirementBinding,
    count_for_text,
    design_contracts_for_testspec,
    execution_sequence_for_testspec,
    execution_sequence_for_requirements,
    preferred_evidence_patterns,
    requirements_for_testspec,
    review_generated_trace,
    semantic_keys_for_requirement,
    semantic_keys_for_text,
)
from LyraTestAgent.tools.llm_client import LlmClientError, LlmConfigurationError, LlmHttpError, LlmResponseTruncated, chat_json
from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.execution_plan import strip_cpp_comments
from LyraTestAgent.tools.test_ir import called_functions, owning_test_class, parse_test_classes, matching_brace
from LyraTestAgent.tools.api_capabilities import requirement_api_hints, select_allowed_api_sources
from LyraTestAgent.tools.build_lyra_symbols_index import _extract_type_function_details
from LyraTestAgent.tools.cpp_value_flow import (
    api_call_pattern as _api_call_pattern, observation_code as _observation_code,
    local_helper_bodies as _local_helper_bodies, reachable_helper_code as _reachable_helper_code,
    assertion_expressions as _assertion_expressions, observed_expression as _observed_expression,
    observed_variables as _observed_variables, api_evidence,
)


SYSTEM_PROMPT = """你是 LyraTestAgent 的 CQTest 实现代理。输入包含已审批 TestSpec、允许的源码符号/API、参考 CQTest 片段和严格约束。

只输出一个 JSON object，遵循 response_contract 指定的单一输出协议。

通用语义与证据规则（应用于本地组装后的最终 C++）：
bindings 项格式：{"requirement_id":"输入节点ID","binding_kind":"api","api_bindings":[{"owner":"allowed_sources 中的类","method":"该类中的精确方法"}]}。
owner 填实际声明 API 的类；调用继承方法时也必须使用声明它的基类，不能把接收对象的派生类型冒充声明类。
binding_catalog 给出精确 owner/method 对；可选 receiver_type 只能填索引证明的派生类。没有目录中的 API 不得猜测。
无需 API 的 Arrange 使用 {"requirement_id":"输入节点ID","binding_kind":"no_op","no_op_reason":"具体原因","api_bindings":[]}。
3. 每个 requirement_id 都必须在 bindings 中出现一次。
4. api_bindings 的每个 owner/method 必须在同一条 allowed_sources 记录中出现；禁止把不同来源的类和方法配对。
5. include 只能使用 CQTest.h、allowed_includes 或 reference_includes。
6. 不得包含 TODO、待实现、IsTrue(false)、虚假成功或删除/弱化断言。
7. 不得实现 forbidden_behaviors，也不得加入用户未要求的动作。
8. 优先复用参考测试的地图、夹具、输入和等待方式，但必须为当前 TestSpec 生成真实的新实现。
9. 断言必须观察真实状态；日志不是断言。
10. 动作调用必须放在对应 LYRA_TRACE 内；断言允许复用同一 TEST_METHOD 中此前由真实 API 产生且未被覆盖的值。返回值只能在动作中取得一次，不得为满足断言再次执行有副作用的操作。
11. cpp 中 LYRA_TRACE 的先后顺序必须遵循 execution_sequence，使中间状态断言紧跟对应动作。
12. 每个 phase=assert 的 Trace 段必须包含真实 CQTest 断言，优先使用
    `ASSERT_THAT(IsTrue(condition))`、`ASSERT_THAT(IsFalse(condition))` 或
    `ASSERT_THAT(IsNotNull(pointer))`；等待谓词、日志和普通 if 语句不能代替断言。
13. cpp 中通过 `->` 调用的成员函数必须来自 allowed_sources、参考片段或当前文件自己声明的辅助函数；
    不得把未绑定 API 藏在 bindings 之外。
14. implementation_plan 中的 requirement goal、时序、约束和禁止项不可重解释；可以组合多个候选 API，
    也可以编写当前测试文件内的辅助函数，但所有项目成员 API 都必须来自 allowed_sources/reference。
15. semantic_keys 只用于检索提示，不是验收标准。验收以 bindings 中的真实 API 调用、Trace 归属、
    观测值进入断言的数据流以及后续编译/运行结果为准。
16. phase=act 必须绑定真实 API，游戏操作绑定 command，读取/记录基线等测试观测步骤绑定 observer；不得为观测节点新增游戏操作。phase=assert 必须绑定产生观测值的真实 API；如果验证动作返回值，应绑定产生该值的动作 API 并使用已保存的返回值。
    phase=arrange 若确实无需 API，必须显式返回 binding_kind=no_op 和非空 no_op_reason；其他 phase 禁止 no_op。
17. TestSpec 若包含 design_contracts，其中的 source_id、repeat、operator、expected 与 checkpoint_after 为已批准设计契约；不得从扁平化字符串重新猜测或改写。
18. assert 绑定应为产生被比较状态值的读取 API，不能只绑定对象查找 API 来证明对象的数值变化。辅助函数可以封装读取，但必须返回真实观测值并将其传入断言；调用读取后丢弃结果、返回常量或改写成固定值均无效。
19. file_local_support 是参考文件内辅助类的完整定义，使用这些 API 时须在当前文件保留所需定义与真实接收类型。目录提供公共读取方法时优先直接调用，不要通过反射字符串伪造绑定证据。
20. api_implementations 给出选定 API 的真实实现，仅用于判断调用语义，不能改变产品预期。准备完成后必须读回并断言需求中的可观测初始状态，再执行动作；不能从写入参数直接推断实际状态。优先沿用参考夹具经过验证的准备方式。
"""


OUTPUT_PROTOCOLS = {
    "segments": """输出协议 segments，版本1：
输出 {"format":"segments","includes":["允许的头文件"],"segments":[{"requirement_id":"输入节点ID","cpp":"节点语句"}],"bindings":[...]}。
不得同时输出顶层 cpp。segments 必须恰好覆盖每个 requirement_id 一次。
每个片段只包含对应节点的语句，不写 include、类、TEST_METHOD、BEFORE_EACH 或 LYRA_TRACE。
类、方法、include 和 Trace 由本地生成器组装，片段中不得重复这些结构。
片段按 execution_sequence 组装在同一个 TEST_METHOD 中；跨片段局部变量必须在使用前声明。
绑定与断言规则仍然适用，phase=assert 的片段必须有真实断言。""",
    "full_file": """输出协议 full_file，版本1：
输出 {"format":"full_file","cpp":"完整可编译的单文件 CQTest C++","bindings":[...]}。
不得输出 segments。文件必须恰好包含一个 TEST_CLASS_WITH_FLAGS 和一个 TEST_METHOD。
允许类级字段、辅助方法与 BEFORE_EACH 夹具；参考类的字段和辅助方法需要完整声明或定义，不能只复制测试方法。fixture_support 提供所需类上下文；若 fixture_context_complete=false，不得猜测被省略的定义。
每个输入 requirement_id 必须恰好有一行 // LYRA_TRACE <id> phase=<phase> semantics=<keys>。
Trace 顺序遵循 execution_sequence，节点实现位于其 Trace 之后、下一条 Trace 之前。
类级夹具的 Arrange Trace 可以放在对应 setup 之前，所有 act/assert Trace 必须位于目标 TEST_METHOD 内。""",
}


def _output_contract(references: list[dict[str, str]]) -> dict[str, Any]:
    # Reference implementations need fields/helpers that method-only segments
    # cannot represent. Choose one protocol before generation and repairs.
    return {"version": 1, "format": "full_file" if references else "segments",
            "exclusive": True, "requirement_ids_must_match": True}


def generate_cqtest_with_llm(
    *,
    testspec: TestSpec,
    project_root: Path,
    related_sources: list[dict[str, Any]],
    similar_tests: list[dict[str, Any]],
    llm_config: dict[str, Any],
    attempt_artifact_dir: Path | None = None,
    implementation_plan: dict[str, Any] | None = None,
) -> tuple[GeneratedPatch, ImplementationSpec]:
    requirements = requirements_for_testspec(testspec)
    reference_includes, references = _reference_context(project_root, similar_tests)
    related_sources = [*related_sources, *_reference_index_dependencies(references)]
    # Retain retrieved declarations until the dependency scope is computed. An
    # early top-N cut can remove the owner of a fixture API used by references.
    allowed_sources, api_hints = select_allowed_api_sources(
        related_sources, requirements, indexed_limit=max(12, len(related_sources)),
    )
    allowed_sources = _scope_sources_to_active_exploration(allowed_sources, implementation_plan or {}, references)
    for reference in references:
        for source in reference.get("local_api_sources", []):
            if not any(item["symbol"] == source["symbol"] for item in allowed_sources):
                allowed_sources.append(source)
    exploration = (implementation_plan or {}).get("exploration") or {}
    if isinstance(exploration, dict) and exploration.get("active_candidate_ids") and not allowed_sources:
        raise CqTestGenerationError("当前探索批次没有可用的索引 API 绑定。", code="active_binding_gap")
    api_hints = requirement_api_hints(requirements, allowed_sources)
    allowed_includes = sorted({"CQTest.h", *reference_includes, *[value["include"] for value in allowed_sources if value.get("include")]})
    request = {
        "testspec": testspec.to_dict(),
        "requirements": [
            {
                "requirement_id": requirement_id,
                "phase": phase,
                "text": text,
                "semantic_keys": semantic_keys_for_requirement(text, phase),
            }
            for requirement_id, phase, text in requirements
        ],
        "execution_sequence": execution_sequence_for_testspec(testspec),
        "forbidden_behaviors": testspec.forbidden_behaviors,
        "allowed_sources": allowed_sources,
        "binding_catalog": [
            {"owner": source["symbol"], "method": method}
            for source in allowed_sources for method in source["functions"]
        ],
        "api_implementations": _api_implementation_context(project_root, allowed_sources),
        "requirement_api_hints": api_hints,
        "allowed_includes": allowed_includes,
        "reference_includes": reference_includes,
        "references": references,
        "response_contract": _output_contract(references),
        "implementation_plan": _model_plan_view(implementation_plan or {}),
        "assertion_contract": {
            "required_per_assert_trace": True,
            "preferred_api": "ASSERT_THAT",
            "examples": [
                "ASSERT_THAT(IsTrue(condition));",
                "ASSERT_THAT(IsFalse(condition));",
                "ASSERT_THAT(IsNotNull(pointer));",
            ],
            "not_assertions": ["Until(predicate)", "UE_LOG", "if (condition)"],
        },
    }
    context_chars = len(json.dumps(request, ensure_ascii=False, separators=(",", ":")))
    max_context_chars = max(10000, int(llm_config.get("max_context_chars") or 80000))
    if context_chars > max_context_chars:
        sections = {key: len(json.dumps(value, ensure_ascii=False, separators=(",", ":"))) for key, value in request.items()}
        artifact = _write_attempt_artifact(attempt_artifact_dir, 0, request, {}, status="context_blocked",
                                           error={"sections": sections, "context_chars": context_chars})
        raise CqTestGenerationError(
            f"CQTest 模型上下文 {context_chars} 字符超过预算 {max_context_chars}；需要缩小当前探索批次或参考范围。",
            code="model_context_budget_exceeded",
            diagnostics={"sections": sections, "context_chars": context_chars, "request_artifact": artifact},
        )
    cpp, implementation_spec = _generate_validated_candidate(
        request=request,
        requirements=requirements,
        allowed_sources=allowed_sources,
        allowed_includes=allowed_includes,
        references=references,
        testspec=testspec,
        llm_config=llm_config,
        attempt_artifact_dir=attempt_artifact_dir,
    )

    module_dir = _target_module_dir(project_root, testspec.target_module)
    if not module_dir.exists():
        raise CqTestGenerationError(f"Target module directory does not exist: {module_dir}")
    test_file = (module_dir / "Private" / "Generated" / f"{_safe_leaf(testspec.test_name)}.cpp").relative_to(project_root).as_posix()
    patch = _new_file_patch(test_file, cpp + "\n")
    trace_review = review_generated_trace(patch, implementation_spec)
    if trace_review["status"] != "pass":
        raise CqTestGenerationError("LLM generated code failed requirement-to-code trace review.")
    return GeneratedPatch(test_file=test_file, patch=patch, trace_review=trace_review), implementation_spec


def _api_implementation_context(project_root: Path, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    remaining = 14000
    cache: dict[Path, str] = {}
    for source in sources:
        relative = str(source.get("source") or "")
        if not relative:
            continue
        path = (project_root / relative).resolve()
        if not path.is_relative_to(project_root.resolve()) or not path.is_file():
            continue
        if path not in cache:
            cache[path] = path.read_text(encoding="utf-8", errors="replace")
        text = strip_cpp_comments(cache[path])
        owner = str(source.get("symbol") or "")
        for method in source.get("functions", []):
            pattern = r"\b" + re.escape(owner) + r"::" + re.escape(method) + r"\s*\([^;{}]*\)\s*(?:const\s*)?\{"
            for match in re.finditer(pattern, text):
                closing = matching_brace(text, match.end() - 1)
                snippet = text[match.start():closing + 1] if closing >= 0 else ""
                if not snippet or len(snippet) > 5000 or len(snippet) > remaining:
                    continue
                result.append({"owner": owner, "method": method, "source": relative,
                               "source_sha256": hashlib.sha256(cache[path].encode("utf-8")).hexdigest(),
                               "implementation": snippet})
                remaining -= len(snippet)
    return result


def _model_plan_view(plan: dict[str, Any]) -> dict[str, Any]:
    """Send the active execution subgraph; the full plan stays in audit storage."""
    if not plan:
        return {}
    graph = plan.get("execution_graph") or {}
    exploration = plan.get("exploration") or {}
    active_candidates = {str(value) for value in exploration.get("active_candidate_ids", []) or []}
    candidates = [item for item in plan.get("capability_candidates", []) or [] if isinstance(item, dict)]
    if active_candidates:
        candidates = [item for item in candidates if str(item.get("candidate_id") or "") in active_candidates]
    else:
        candidates = [item for item in candidates if item.get("status") in {"source_verified", "reference_verified"}][:16]
    candidate_ids = {str(item.get("candidate_id") or "") for item in candidates}
    selected_candidate_requirements = {str(item.get("requirement_id") or "") for item in candidates}
    all_nodes = [item for item in graph.get("nodes", []) or [] if isinstance(item, dict)]
    nodes = [item for item in all_nodes if (
        candidate_ids.intersection(str(value) for value in item.get("candidate_ids", []) or [])
        or (item.get("status") == "resolved" and str(item.get("requirement_id") or "") in selected_candidate_requirements)
    )]
    if not nodes and not active_candidates:
        nodes = [item for item in all_nodes if item.get("status") == "resolved"][:16]
    node_ids = {str(item.get("node_id") or "") for item in nodes}
    graph_edges = [item for item in graph.get("edges", []) or [] if isinstance(item, dict)]
    while True:
        dependencies = {str(item.get("source") or "") for item in graph_edges if item.get("target") in node_ids}
        expanded = node_ids | dependencies
        if expanded == node_ids:
            break
        node_ids = expanded
    nodes = [item for item in all_nodes if str(item.get("node_id") or "") in node_ids]
    selected_requirements = {str(item.get("requirement_id") or "") for item in nodes}
    edges = [
        item for item in graph_edges if item.get("source") in node_ids and item.get("target") in node_ids
    ]
    # Drop identifiers for rejected alternatives, retaining the active graph and
    # all dependency goals/oracles. Full search history remains in audit storage.
    nodes = [{**item, "candidate_ids": [value for value in item.get("candidate_ids", []) or []
                                       if str(value) in candidate_ids]} for item in nodes]
    asset_ids = {str(value) for item in nodes for value in item.get("asset_ids", []) or []}
    evidence_ids = {
        str(value) for item in [*nodes, *candidates]
        for value in item.get("evidence_ids", []) or []
    }
    evidence = [
        {key: value for key, value in item.items() if key in {"evidence_id", "source", "symbol", "function", "role", "level"}}
        for item in plan.get("evidence", []) or []
        if isinstance(item, dict) and str(item.get("evidence_id") or "") in evidence_ids
    ]
    return {
        "requirements": [
            item for item in plan.get("requirements", []) or []
            if not selected_requirements or str(item.get("requirement_id") or "") in selected_requirements
        ],
        "execution_graph": {"nodes": nodes, "edges": edges},
        "capability_candidates": candidates,
        "evidence": evidence,
        "constraints": plan.get("constraints", {}),
        "unresolved_gaps": [
            item for item in plan.get("unresolved_gaps", []) or []
            if isinstance(item, dict) and str(item.get("requirement_id") or "") in selected_requirements
        ],
        "capability_assets": {
            "candidates": [
                item for item in (plan.get("capability_assets") or {}).get("candidates", []) or []
                if str(item.get("asset_id") or "") in asset_ids or not active_candidates
            ][:12],
            "missing_requirements": (plan.get("capability_assets") or {}).get("missing_requirements", []),
        },
    }


def _scope_sources_to_active_exploration(
    allowed_sources: list[dict[str, Any]],
    implementation_plan: dict[str, Any],
    references: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    exploration = implementation_plan.get("exploration") if isinstance(implementation_plan.get("exploration"), dict) else {}
    active_ids = {str(item) for item in exploration.get("active_candidate_ids", []) or []}
    if not active_ids:
        if exploration.get("status") == "exhausted":
            raise CqTestGenerationError("当前探索预算已耗尽，不能回退到无范围约束的模型请求。", code="exploration_exhausted")
        return allowed_sources
    allowed_pairs = {
        (str(item.get("symbol") or ""), str(item.get("function") or ""))
        for item in implementation_plan.get("capability_candidates", []) or []
        if isinstance(item, dict) and str(item.get("candidate_id") or "") in active_ids
    }
    for node in (implementation_plan.get("execution_graph") or {}).get("nodes", []) or []:
        if isinstance(node, dict) and node.get("status") == "resolved" and node.get("symbol") and node.get("function"):
            allowed_pairs.add((str(node["symbol"]), str(node["function"])))
    reference_code = "\n".join(
        str(item.get("excerpt") or "") + "\n" + str(item.get("fixture_support") or "") + "\n" + str(item.get("file_local_support") or "")
        for item in references or []
    )
    reference_code = re.sub(r'"(?:\\.|[^"\\])*"', '""', strip_cpp_comments(reference_code))
    reference_calls = set(called_functions(reference_code))
    reference_calls.update(re.findall(
        r"(?:->|\.)\s*([A-Za-z_][A-Za-z0-9_]*)\s*<[^;\r\n(){}]+>\s*\(",
        reference_code,
    ))
    # Reflection is only a retrieval hint; authorize a method only when its
    # referenced declaring type also exists in the real public source index.
    reflection_calls = set(re.findall(r'\bFindFunction\s*\(\s*TEXT\s*\(\s*"([A-Za-z_]\w*)"', strip_cpp_comments("\n".join(
        str(item.get("fixture_support") or "") + "\n" + str(item.get("excerpt") or "") for item in references or []))))
    reference_calls.update(reflection_calls)
    reference_pairs: set[tuple[str, str]] = set()
    for method in reference_calls:
        owners = {(str(source["symbol"]), str(source.get("header") or ""))
                  for source in allowed_sources if method in source.get("functions", [])
                  and (method not in reflection_calls or re.search(r"\b" + re.escape(str(source["symbol"])) + r"\b", reference_code))}
        # Reference text alone cannot authorize an API. Its exact public owner
        # must also be unambiguous in the retrieved/indexed source declarations.
        if len(owners) == 1:
            owner, _ = next(iter(owners))
            reference_pairs.add((owner, method))
    allowed_pairs.update(reference_pairs)
    scoped: list[dict[str, Any]] = []
    for source in allowed_sources:
        symbol = str(source.get("symbol") or "")
        functions = [
            str(function)
            for function in source.get("functions", []) or []
            if (symbol, str(function)) in allowed_pairs
        ]
        if functions:
            scoped.append({**source, "functions": functions,
                "function_details": [detail for detail in source.get("function_details", []) if detail.get("name") in functions],
                "reference_dependency_functions": [method for method in functions if (symbol, method) in reference_pairs]})
    return scoped


def _generate_validated_candidate(
    *,
    request: dict[str, Any],
    requirements: list[tuple[str, str, str]],
    allowed_sources: list[dict[str, Any]],
    allowed_includes: list[str],
    references: list[dict[str, str]],
    testspec: TestSpec,
    llm_config: dict[str, Any],
    attempt_artifact_dir: Path | None,
) -> tuple[str, ImplementationSpec]:
    max_attempts = max(1, min(3, int(llm_config.get("max_generation_attempts") or 2)))
    mock_responses = llm_config.get("mock_responses")
    if llm_config.get("mock_response") and not isinstance(mock_responses, list):
        max_attempts = 1
    repair: dict[str, Any] | None = None
    last_error: CqTestGenerationError | None = None
    feedback: list[str] = []
    attempt_diagnostics: list[dict[str, Any]] = []
    attempt_artifacts: list[str] = []
    for attempt in range(1, max_attempts + 1):
        attempt_request = dict(request)
        if repair:
            attempt_request["repair"] = repair
        attempt_config = dict(llm_config)
        if isinstance(mock_responses, list) and mock_responses:
            attempt_config["mock_response"] = mock_responses[min(attempt - 1, len(mock_responses) - 1)]
        try:
            response = chat_json(
                config=attempt_config,
                system_prompt=SYSTEM_PROMPT + "\n" + OUTPUT_PROTOCOLS[
                    request.get("response_contract", _output_contract(references))["format"]
                ],
                user_prompt=json.dumps(attempt_request, ensure_ascii=False, separators=(",", ":")),
                temperature=0.0,
                timeout_seconds=int(llm_config.get("timeout_seconds") or 90),
            )
        except LlmClientError as exc:
            retryable = not isinstance(exc, (LlmConfigurationError, LlmResponseTruncated)) and getattr(exc, "retryable", True)
            diagnostic = {
                "attempt": attempt,
                "code": "llm_transport_error",
                "error_type": type(exc).__name__,
                "timeout_phase": getattr(exc, "phase", None),
                "provider_code": getattr(exc, "provider_code", None),
                "http_status": exc.status if isinstance(exc, LlmHttpError) else None,
                "retryable": retryable,
            }
            attempt_diagnostics.append(diagnostic)
            artifact = _write_attempt_artifact(
                attempt_artifact_dir, attempt, attempt_request, {},
                status="transport_error", error=diagnostic,
            )
            if artifact:
                attempt_artifacts.append(artifact)
            last_error = CqTestGenerationError(
                "LLM 调用失败，当前候选未返回。",
                code="llm_transport_exhausted",
                diagnostics={"error_type": type(exc).__name__, "http_status": diagnostic["http_status"]},
            )
            if not retryable or attempt == max_attempts:
                break
            delay = min(2.0, exc.retry_after if isinstance(exc, LlmHttpError) and exc.retry_after is not None else 0.25)
            time.sleep(delay)
            continue
        try:
            expected_format = request.get("response_contract", {}).get("format")
            if response.get("format") is not None and expected_format and response.get("format") != expected_format:
                raise CqTestGenerationError(
                    f"Expected output protocol {expected_format}; received {response.get('format')}.",
                    code="invalid_output_protocol",
                )
            cpp, spec = _validate_candidate_response(
                response=response,
                requirements=requirements,
                allowed_sources=allowed_sources,
                allowed_includes=allowed_includes,
                references=references,
                testspec=testspec,
            )
            artifact = _write_attempt_artifact(
                attempt_artifact_dir,
                attempt,
                attempt_request,
                response,
                status="accepted",
            )
            if artifact:
                attempt_artifacts.append(artifact)
            return cpp, replace(spec, generation_attempts=attempt, validation_feedback=feedback)
        except CqTestGenerationError as exc:
            last_error = exc
            feedback.append(str(exc))
            attempt_diagnostics.append({"attempt": attempt, **exc.to_dict()})
            artifact = _write_attempt_artifact(
                attempt_artifact_dir,
                attempt,
                attempt_request,
                response,
                status="rejected",
                error=exc.to_dict(),
            )
            if artifact:
                attempt_artifacts.append(artifact)
            repair = {
                "attempt": attempt + 1,
                "validation_error": str(exc),
                "issues": exc.diagnostics.get("issues", []),
                "accepted_evidence": _accepted_evidence_hints(requirements),
                "instruction": "只修复校验指出的问题，遵循 response_contract；不得删除需求或弱化断言，不得扩大 API/include 范围。片段模式的 Trace 由本地生成器负责，删除片段中的 Trace 不等于删除需求。",
                "previous_candidate": _candidate_snapshot(response),
            }
    assert last_error is not None
    raise CqTestGenerationError(
        f"LLM candidate failed after {len(attempt_diagnostics)} attempts: {last_error}",
        code="llm_transport_exhausted" if last_error.code == "llm_transport_exhausted" else "llm_validation_exhausted",
        diagnostics={
            "attempts": len(attempt_diagnostics),
            "retryable": bool(attempt_diagnostics[-1].get("retryable")) if last_error.code == "llm_transport_exhausted" else False,
            "validation_feedback": feedback,
            "attempt_diagnostics": attempt_diagnostics,
            "attempt_artifacts": attempt_artifacts,
            "last_error": last_error.to_dict(),
        },
    )


def _accepted_evidence_hints(requirements: list[tuple[str, str, str]]) -> list[dict[str, Any]]:
    hints: list[dict[str, Any]] = []
    for requirement_id, phase, text in requirements:
        semantic_hints = []
        for key in semantic_keys_for_requirement(text, phase):
            patterns = preferred_evidence_patterns(key, phase)
            semantic_hints.append(
                {
                    "semantic_key": key,
                    "accepted_patterns": list(patterns),
                }
            )
        hints.append(
            {
                "requirement_id": requirement_id,
                "phase": phase,
                "semantic_evidence": semantic_hints,
            }
        )
    return hints


def _candidate_snapshot(response: dict[str, Any]) -> dict[str, Any]:
    # Preserve the actual protocol, including malformed fields for diagnosis.
    # Inventing empty segments next to full-file cpp would teach a mixed format
    # to the next repair attempt and obscure the original model output.
    return {key: response[key] for key in ("format", "cpp", "segments", "includes", "bindings") if key in response}


def _write_attempt_artifact(
    directory: Path | None,
    attempt: int,
    request: dict[str, Any],
    response: dict[str, Any],
    *,
    status: str,
    error: dict[str, Any] | None = None,
) -> str:
    if directory is None:
        return ""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"attempt-{attempt:02d}.json"
    path.write_text(
        json.dumps(
            {
                "attempt": attempt,
                "status": status,
                "request": request,
                "candidate": _candidate_snapshot(response),
                "validation_error": error or {},
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return str(path)


def _validate_candidate_response(
    *,
    response: dict[str, Any],
    requirements: list[tuple[str, str, str]],
    allowed_sources: list[dict[str, Any]],
    allowed_includes: list[str],
    references: list[dict[str, str]],
    testspec: TestSpec,
) -> tuple[str, ImplementationSpec]:
    cpp = str(response.get("cpp") or "").strip()
    has_segments = "segments" in response
    declared_format = response.get("format")
    if declared_format not in {None, "segments", "full_file"}:
        raise CqTestGenerationError("Unknown candidate output format.", code="invalid_output_protocol")
    if (has_segments and (not isinstance(response["segments"], list) or "cpp" in response)) or (
        declared_format == "full_file" and has_segments
    ) or (declared_format == "segments" and not has_segments):
        raise CqTestGenerationError(
            "Candidate must use exactly one output protocol: segments or full_file.",
            code="invalid_output_protocol",
        )
    if isinstance(response.get("segments"), list):
        cpp = _render_structured_cpp(response, requirements, allowed_includes, references, testspec)
    raw_bindings = response.get("bindings") if isinstance(response.get("bindings"), list) else []
    if not cpp:
        raise CqTestGenerationError("LLM implementation response has no cpp field.")
    issues: list[dict[str, Any]] = []
    bindings: list[RequirementBinding] = []
    bindings_valid = True
    try:
        bindings = _validate_bindings(requirements, raw_bindings, allowed_sources)
        contracts = design_contracts_for_testspec(testspec)
        bindings = [replace(binding, checkpoint_after=str(contracts.get(binding.requirement_id, {}).get("checkpoint_after") or ""))
                    for binding in bindings]
    except CqTestGenerationError as exc:
        bindings_valid = False
        issues.extend(_issues_from_error(exc, "binding_validation"))
    try:
        _validate_cpp(
            cpp, allowed_includes, requirements, execution_sequence_for_testspec(testspec),
            design_contracts_for_testspec(testspec),
        )
    except CqTestGenerationError as exc:
        issues.extend(_issues_from_error(exc, "cpp_validation"))
    if bindings_valid:
        try:
            _validate_api_usage(cpp, bindings, design_contracts_for_testspec(testspec))
        except CqTestGenerationError as exc:
            issues.extend(_issues_from_error(exc, "binding_usage"))
        try:
            _validate_assertion_dataflow(cpp, bindings, design_contracts_for_testspec(testspec))
        except CqTestGenerationError as exc:
            issues.extend(_issues_from_error(exc, "assertion_dataflow"))
    try:
        _validate_unbound_member_calls(cpp, allowed_sources, references)
    except CqTestGenerationError as exc:
        issues.extend(_issues_from_error(exc, "api_allowlist"))

    generated_semantics = set(semantic_keys_for_text(strip_cpp_comments(_first_method(cpp))))
    # A fixed behavior vocabulary is useful for retrieval and explicit forbidden
    # checks, but must not reject a valid implementation merely because a new or
    # equivalent behavior spelling is absent from that vocabulary.
    extras: list[str] = []
    forbidden = sorted(set(testspec.forbidden_behaviors) & generated_semantics)
    blockers = [f"LLM generated forbidden behavior: {value}" for value in forbidden]
    blockers.extend(f"LLM generated unrequested behavior: {value}" for value in extras)
    issues.extend({"stage": "semantic_validation", "message": blocker} for blocker in blockers)
    if issues:
        raise CqTestGenerationError(
            "LLM candidate validation failed:\n" + "\n".join(f"- {item['message']}" for item in issues),
            code="llm_candidate_invalid",
            diagnostics={"issues": issues},
        )
    implementation_spec = ImplementationSpec(
        status="executable" if not blockers else "draft",
        strategy="llm_new_implementation",
        reference_file=str(references[0].get("file") or "") if references else "",
        reference_method=str(references[0].get("method") or "") if references else "",
        bindings=bindings,
        forbidden_semantics=list(testspec.forbidden_behaviors),
        coverage=1.0,
        blockers=blockers,
        unrequested_semantics=extras,
    )
    return cpp, implementation_spec


def _render_structured_cpp(
    response: dict[str, Any],
    requirements: list[tuple[str, str, str]],
    allowed_includes: list[str],
    references: list[dict[str, str]],
    testspec: TestSpec,
) -> str:
    segments = response.get("segments") or []
    required_ids = {requirement_id for requirement_id, _, _ in requirements}
    by_id: dict[str, str] = {}
    for item in segments:
        if not isinstance(item, dict):
            raise CqTestGenerationError("Structured segment must be a JSON object.", code="invalid_segment")
        requirement_id = str(item.get("requirement_id") or "")
        snippet = str(item.get("cpp") or "").strip()
        if requirement_id not in required_ids or requirement_id in by_id:
            raise CqTestGenerationError(f"Unknown or duplicate structured segment: {requirement_id}", code="invalid_segment")
        if re.search(r"^\s*#|\b(?:TEST_CLASS(?:_WITH_FLAGS)?|TEST_METHOD|BEFORE_EACH|AFTER_EACH|LYRA_TRACE)\b", snippet, flags=re.M):
            raise CqTestGenerationError(f"Segment {requirement_id} contains file or trace structure.", code="invalid_segment")
        by_id[requirement_id] = snippet
    if set(by_id) != required_ids:
        raise CqTestGenerationError(
            "Structured response is missing requirements: " + ", ".join(sorted(required_ids - set(by_id))),
            code="invalid_segment",
        )
    requested_includes = response.get("includes") or []
    if not isinstance(requested_includes, list) or any(not isinstance(item, str) for item in requested_includes):
        raise CqTestGenerationError("Structured includes must be a list of headers.", code="invalid_segment")
    if invalid := set(requested_includes) - set(allowed_includes):
        raise CqTestGenerationError("Structured response uses non-indexed includes: " + ", ".join(sorted(invalid)), code="invalid_segment")
    includes = ["CQTest.h", *sorted(set(requested_includes) - {"CQTest.h"})]
    flags = "EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter"
    if references:
        reference_flags = str(references[0].get("flags") or "")
        if "EAutomationTestFlags::" in reference_flags:
            flags = reference_flags
    elif "客户端" in testspec.execution_mode or "client" in testspec.execution_mode.lower():
        flags = "EAutomationTestFlags::ClientContext | EAutomationTestFlags::ProductFilter"
    lines = [
        "// Generated from validated requirement segments.",
        *(f'#include "{header}"' for header in includes),
        "", "#if WITH_AUTOMATION_TESTS",
        f'TEST_CLASS_WITH_FLAGS(FLyraGenerated_{_safe_leaf(testspec.test_name)}, "{DEFAULT_GENERATED_TEST_DIR}", {flags})',
        "{", f"    TEST_METHOD({_method_name(testspec.test_name)})", "    {",
    ]
    by_requirement = {requirement_id: (phase, text) for requirement_id, phase, text in requirements}
    for item in execution_sequence_for_testspec(testspec):
        requirement_id = str(item["requirement_id"])
        phase, text = by_requirement[requirement_id]
        keys = ",".join(semantic_keys_for_requirement(text, phase)) or "none"
        lines.append(f"        // LYRA_TRACE {requirement_id} phase={phase} semantics={keys}")
        lines.extend("        " + line for line in by_id[requirement_id].splitlines())
    lines.extend(["    }", "};", "#endif // WITH_AUTOMATION_TESTS"])
    return "\n".join(lines)


def _issues_from_error(error: CqTestGenerationError, default_stage: str) -> list[dict[str, Any]]:
    values = error.diagnostics.get("issues") if isinstance(error.diagnostics, dict) else None
    if isinstance(values, list) and values:
        return [
            {
                "stage": str(item.get("stage") or default_stage),
                "message": str(item.get("message") or error),
            }
            for item in values
            if isinstance(item, dict)
        ]
    return [{"stage": default_stage, "message": str(error)}]


def _reference_index_dependencies(references: list[dict[str, Any]]) -> list[dict[str, Any]]:
    text = "\n".join(str(item.get(key) or "") for item in references
                     for key in ("fixture_support", "excerpt", "file_local_support"))
    identifiers = set(re.findall(r"\b[A-Za-z_]\w*\b", _observation_code(text)))
    index = Path(__file__).resolve().parents[1] / "indexes" / "lyra_symbols.jsonl"
    if not index.exists():
        return []
    selected = []
    for line in index.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        source = json.loads(line)
        if str(source.get("symbol") or "") in identifiers:
            selected.append(source)
    return selected


def _file_local_reference_support(text: str, used_code: str, relative: str) -> tuple[str, list[dict[str, Any]]]:
    code = strip_cpp_comments(text)
    # Definitions before the first CQTest class are shared file-local helpers.
    # Nested structs in test bodies must not become independent allowed APIs.
    first_test = re.search(r"\bTEST_CLASS(?:_WITH_FLAGS)?\s*\(", code)
    prefix = code[:first_test.start()] if first_test else ""
    definitions = {}
    for match in re.finditer(r"\b(class|struct)\s+([A-Za-z_]\w*)\s*(?::\s*public\s+([A-Za-z_]\w*)\s*)?\{", prefix):
        opening = match.end() - 1
        closing = matching_brace(prefix, opening)
        if closing >= opening:
            definitions[match.group(2)] = (prefix[match.start():closing + 1] + ";", match.group(1), match.group(3) or "", prefix[opening + 1:closing])
    selected = set()
    while True:
        expanded = selected | {name for name in definitions if re.search(r"\b" + re.escape(name) + r"\b", used_code)}
        if expanded == selected:
            break
        selected = expanded
        used_code += "\n" + "\n".join(definitions[name][0] for name in sorted(selected))
    support = "\n\n".join(value[0] for name, value in definitions.items() if name in selected)
    sources = []
    for name in selected:
        _, kind, parent, body = definitions[name]
        details = _extract_type_function_details(body, name, kind)
        sources.append({"symbol": name, "parent": parent, "header": relative, "include": "",
                        "functions": [item["name"] for item in details if item["access"] == "public"],
                        "function_details": details, "capabilities": {}, "origin": "reference_file_local"})
    return support, sources


def _reference_context(
    project_root: Path,
    similar_tests: list[dict[str, Any]],
) -> tuple[list[str], list[dict[str, str]]]:
    includes: set[str] = set()
    references: list[dict[str, str]] = []
    seen_methods: set[tuple[str, str]] = set()
    seen_fixtures: set[tuple[str, str]] = set()
    for test in similar_tests[:3]:
        implementation = test.get("implementation")
        if not isinstance(implementation, dict):
            continue
        relative = str(implementation.get("file") or "")
        method = str(implementation.get("run_filter") or "")
        if (relative, method) in seen_methods:
            continue
        seen_methods.add((relative, method))
        path = project_root / relative
        if not relative or not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        includes.update(re.findall(r'^\s*#include\s+"([^"]+)"', text, flags=re.M))
        excerpt = _extract_method(text, method)
        method_match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method) + r"\s*\)", text)
        class_info = owning_test_class(parse_test_classes(text), method_match.start() if method_match else 0)
        setup_text = str(class_info.get("setup_text") or "")
        fixture = str(class_info.get("base_fixture") or class_info.get("class_name") or "")
        fixture_key = (relative, fixture)
        support = strip_cpp_comments(_fixture_support(str(class_info.get("class_text") or ""), setup_text + "\n" + excerpt)) if fixture_key not in seen_fixtures else ""
        excerpt = strip_cpp_comments(excerpt).strip()
        if not support and fixture_key not in seen_fixtures:
            excerpt = (strip_cpp_comments(setup_text) + "\n" + excerpt).strip()
        support_complete = len(support) <= 12000 and len(excerpt) <= 6000
        # Do not truncate definitions in the middle of a C++ construct. The model
        # gets an explicit gap instead of a plausible but incomplete helper body.
        if not support_complete:
            support = ""
            excerpt = ""
        if support_complete:
            seen_fixtures.add(fixture_key)
        local_support, local_sources = _file_local_reference_support(text, support + "\n" + excerpt, relative)
        if len(support) + len(local_support) > 16000:
            support_complete = False
            local_support, local_sources = "", []
        references.append(
            {
                "file": relative,
                "method": method,
                "macro": str(class_info.get("macro") or ""),
                "fixture": fixture,
                "fixture_support": support,
                "file_local_support": local_support,
                "local_api_sources": local_sources,
                "fixture_context_complete": support_complete,
                "flags": str(class_info.get("flags") or ""),
                "excerpt": excerpt,
            }
        )
    return sorted(includes), references


def _fixture_support(class_text: str, active_code: str | None = None) -> str:
    """Preserve fields/setup/helpers while omitting unrelated test method bodies."""
    spans = []
    for match in re.finditer(r"\bTEST_METHOD\s*\([^)]*\)\s*\{", class_text):
        opening = class_text.find("{", match.start())
        closing = matching_brace(class_text, opening)
        if closing >= 0:
            spans.append((match.start(), closing + 1))
    for start, end in reversed(spans):
        class_text = class_text[:start] + class_text[end:]
    if active_code is not None:
        helpers = _local_helper_bodies(class_text)
        reachable = _reachable_helper_code(active_code, helpers)
        retained = {name for name in helpers if re.search(_api_call_pattern(name), reachable)}
        spans = []
        for match in re.finditer(
            r"(?:^|[;{}])\s*(?:static\s+|inline\s+|virtual\s+)*"
            r"[A-Za-z_][\w:<>,*&\s]*?\s+([A-Za-z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?\{", class_text, re.M,
        ):
            if match.group(1) in helpers and match.group(1) not in retained:
                closing = matching_brace(class_text, match.end() - 1)
                start = match.start() + (class_text[match.start()] in ";{}")
                if closing >= 0:
                    spans.append((start, closing + 1))
        for start, end in reversed(spans):
            class_text = class_text[:start] + class_text[end:]
    return class_text.strip()


def _validate_bindings(
    requirements: list[tuple[str, str, str]],
    raw_bindings: list[Any],
    allowed_sources: list[dict[str, Any]],
) -> list[RequirementBinding]:
    expected = {item[0]: item for item in requirements}
    ids = [str(item.get("requirement_id") or "") for item in raw_bindings if isinstance(item, dict)]
    if len(ids) != len(raw_bindings) or len(set(ids)) != len(ids):
        raise CqTestGenerationError("LLM bindings must be objects with unique requirement IDs.")
    by_id = {
        str(item.get("requirement_id") or ""): item
        for item in raw_bindings
        if isinstance(item, dict) and item.get("requirement_id")
    }
    missing = sorted(set(expected) - set(by_id))
    unknown = sorted(set(by_id) - set(expected))
    if missing or unknown:
        raise CqTestGenerationError(f"LLM binding IDs mismatch. missing={missing}, unknown={unknown}")
    source_by_symbol = {value["symbol"]: value for value in allowed_sources}
    bindings: list[RequirementBinding] = []
    for requirement_id, phase, text in requirements:
        raw = by_id[requirement_id]
        binding_kind = str(raw.get("binding_kind") or "api").strip().lower()
        no_op_reason = str(raw.get("no_op_reason") or "").strip()
        requested = raw.get("api_bindings") or []
        if not requested and raw.get("functions"):
            # Legacy model responses are usable only when the index proves a unique owner.
            for function in raw.get("functions") or []:
                owners = [symbol for symbol, source in source_by_symbol.items() if function in source.get("functions", [])]
                if len(owners) != 1:
                    raise CqTestGenerationError(f"LLM binding {requirement_id} cannot prove owner for {function!r}: {owners}")
                claimed = {str(value) for value in raw.get("symbols", []) or []}
                if claimed and owners[0] not in claimed:
                    raise CqTestGenerationError(f"LLM binding {requirement_id} claims wrong owner for {function!r}: {sorted(claimed)}")
                requested.append({"owner": owners[0], "method": function})
        api_bindings = []
        for item in requested:
            if not isinstance(item, dict):
                raise CqTestGenerationError(f"LLM binding {requirement_id} api_bindings must contain objects.")
            owner = str(item.get("owner") or "")
            method = str(item.get("method") or "")
            source = source_by_symbol.get(owner, {})
            if method not in source.get("functions", []):
                declared_owners = [symbol for symbol, item in source_by_symbol.items() if method in item.get("functions", [])]
                raise CqTestGenerationError(
                    f"LLM binding {requirement_id} has no indexed owner/method pair: {owner}.{method}; "
                    f"indexed declaring owners={declared_owners}. For inherited APIs bind the declaring base class."
                )
            access = next((
                str(detail.get("access") or "unknown")
                for detail in source.get("function_details", []) or []
                if isinstance(detail, dict) and str(detail.get("name") or "") == method
            ), "unknown")
            if access in {"private", "protected"}:
                raise CqTestGenerationError(f"LLM binding {requirement_id} uses non-public API: {owner}.{method}")
            api_bindings.append(ApiBinding(
                owner=owner, method=method.split("(", 1)[0].strip().split()[-1],
                signature=method, header=str(source.get("header") or ""), access=access,
                receiver_type=_validated_receiver(str(item.get("receiver_type") or owner), owner, source_by_symbol),
            ))
        symbols = list(dict.fromkeys(item.owner for item in api_bindings))
        functions = list(dict.fromkeys(item.signature for item in api_bindings))
        invalid_symbols = [symbol for symbol in symbols if symbol not in source_by_symbol]
        allowed_functions = {
            function
            for symbol in symbols
            if symbol in source_by_symbol
            for function in source_by_symbol[symbol]["functions"]
        }
        invalid_functions = [function for function in functions if function not in allowed_functions]
        if invalid_symbols or invalid_functions:
            owner_hints = {
                function: [
                    symbol for symbol, source in source_by_symbol.items() if function in source.get("functions", [])
                ]
                for function in invalid_functions
            }
            raise CqTestGenerationError(
                f"LLM binding {requirement_id} uses ungrounded APIs: "
                f"symbols={invalid_symbols}, functions={invalid_functions}, function_owners={owner_hints}. "
                "Use only exact allowed_sources symbols; a type name is not a function."
            )
        if binding_kind == "no_op":
            if phase != "arrange":
                raise CqTestGenerationError(
                    f"LLM binding {requirement_id} cannot use no_op for phase={phase}."
                )
            if symbols or functions or not no_op_reason:
                raise CqTestGenerationError(
                    f"LLM binding {requirement_id} no_op must have no APIs and a non-empty no_op_reason."
                )
        elif binding_kind != "api":
            raise CqTestGenerationError(
                f"LLM binding {requirement_id} has unsupported binding_kind={binding_kind}."
            )
        elif not functions:
            raise CqTestGenerationError(
                f"LLM binding {requirement_id} has no grounded API functions for phase={phase}."
            )
        elif not symbols:
            raise CqTestGenerationError(
                f"LLM binding {requirement_id} has functions but no owning symbols."
            )
        bindings.append(
            RequirementBinding(
                requirement_id=requirement_id,
                phase=phase,
                requirement=text,
                semantic_keys=semantic_keys_for_requirement(text, phase),
                symbols=symbols,
                headers=[source_by_symbol[symbol]["header"] for symbol in symbols],
                functions=functions,
                reference_file="",
                reference_method="",
                evidence=[f"llm_code:{requirement_id}"],
                status="bound",
                binding_kind=binding_kind,
                no_op_reason=no_op_reason,
                api_bindings=api_bindings,
            )
        )
    return bindings


def _validate_cpp(
    cpp: str,
    allowed_includes: list[str],
    requirements: list[tuple[str, str, str]],
    execution_sequence: list[dict[str, Any]] | None = None,
    design_contracts: dict[str, dict[str, Any]] | None = None,
) -> None:
    issues: list[str] = []
    if len(re.findall(r"\bTEST_CLASS(?:_WITH_FLAGS)?\s*\(", cpp)) != 1:
        issues.append("LLM C++ must contain exactly one TEST_CLASS macro.")
    if len(re.findall(r"\bTEST_METHOD\s*\(", cpp)) != 1:
        issues.append("LLM C++ must contain exactly one TEST_METHOD.")
    includes = re.findall(r'^\s*#include\s+["<]([^">]+)[">]', cpp, flags=re.M)
    invalid_includes = sorted(set(includes) - set(allowed_includes))
    if invalid_includes:
        issues.append("LLM C++ uses non-indexed includes: " + ", ".join(invalid_includes))
    forbidden_patterns = (r"\bTODO\b", r"待实现", r"ASSERT_THAT\s*\(\s*IsTrue\s*\(\s*false", r"\bcheck\s*\(\s*false")
    if any(re.search(pattern, cpp, flags=re.I) for pattern in forbidden_patterns):
        issues.append("LLM C++ contains a placeholder or intentionally failing assertion.")
    missing_traces = [requirement_id for requirement_id, _, _ in requirements if f"LYRA_TRACE {requirement_id} " not in cpp]
    if missing_traces:
        issues.append("LLM C++ is missing trace markers: " + ", ".join(missing_traces))
    expected_order = [item["requirement_id"] for item in (execution_sequence or execution_sequence_for_requirements(requirements))]
    actual_order = [
        match.group(1)
        for match in re.finditer(r"//\s*LYRA_TRACE\s+([A-Z]+-\d+)\b", cpp)
        if match.group(1) in set(expected_order)
    ]
    if actual_order != expected_order:
        issues.append(f"LLM C++ trace order does not follow execution_sequence: expected={expected_order}, actual={actual_order}")
    segments = _trace_segments(cpp, requirements)
    if not _contains_assertion(cpp):
        issues.append(
            "LLM C++ contains no meaningful assertion API. Expected ASSERT_THAT(...), "
            "TestTrue(...), TestFalse(...), or TestEqual(...); whitespace before '(' is allowed."
        )
    for requirement_id, phase, text in requirements:
        if phase not in {"act", "assert"}:
            continue
        if requirement_id in missing_traces:
            continue
        segment = strip_cpp_comments(segments.get(requirement_id, ""))
        if phase == "assert" and not _contains_assertion(segment):
            issues.append(
                f"LLM C++ assertion trace {requirement_id} contains no meaningful assertion API. "
                "A wait predicate or log is not an assertion."
            )
        count = (
            (design_contracts.get(requirement_id) or {}).get("repeat") if phase == "act" else None
        ) if design_contracts else count_for_text(text)
        if count is not None and count > 1 and not any(
            re.search(pattern, segment, flags=re.I)
            for pattern in (
                rf"(?:<|<=|==)\s*{count}\b",
                rf"\b{count}\s*(?:times|次|下)",
                rf"Repeat\w*\s*\(\s*{count}\b",
            )
        ):
            issues.append(f"LLM C++ does not preserve count {count} for {requirement_id}.")
    if issues:
        raise CqTestGenerationError(
            "C++ validation found multiple issues:\n" + "\n".join(f"- {message}" for message in issues),
            code="cpp_validation_failed",
            diagnostics={"issues": [{"stage": "cpp_validation", "message": message} for message in issues]},
        )


def _contains_assertion(code: str) -> bool:
    return bool(
        re.search(
            r"\b(?:ASSERT_THAT|TestTrue|TestFalse|TestEqual)\s*\(",
            strip_cpp_comments(code),
        )
    )


def _segment_implements_semantic(segment: str, key: str, phase: str) -> bool:
    patterns = preferred_evidence_patterns(key, phase)
    if patterns:
        return any(re.search(pattern, segment, flags=re.I) for pattern in patterns)
    return key in set(semantic_keys_for_text(segment))


def _validated_receiver(receiver: str, owner: str, sources: dict[str, Any]) -> str:
    current = receiver
    seen: set[str] = set()
    while current and current not in seen:
        if current == owner:
            return receiver
        seen.add(current)
        current = str((sources.get(current) or {}).get("parent") or "")
    raise CqTestGenerationError(f"Indexed inheritance cannot prove receiver {receiver} for declaring owner {owner}.")


def _validate_api_usage(cpp: str, bindings: list[RequirementBinding], contracts: dict[str, Any] | None = None) -> None:
    code = strip_cpp_comments(cpp)
    helpers = _local_helper_bodies(cpp)
    requirements = [(binding.requirement_id, binding.phase, binding.requirement) for binding in bindings]
    segments = {key: strip_cpp_comments(value) for key, value in _trace_segments(cpp, requirements).items()}
    issues: list[dict[str, Any]] = []
    for binding in bindings:
        missing_symbols = [
            symbol
            for symbol in binding.symbols
            if symbol not in code and (len(symbol) < 2 or symbol[1:] not in code)
            and not any(api.owner == symbol and api.receiver_type in code for api in binding.api_bindings)
        ]
        segment = _reachable_helper_code(segments.get(binding.requirement_id, ""), helpers)
        missing_functions = [
            function
            for function in binding.functions
            if not (api_evidence(cpp, binding.requirement_id, function, binding.phase,
                                 str((contracts or {}).get(binding.requirement_id, {}).get("checkpoint_after") or ""))
                    if binding.phase == "assert" else re.search(_api_call_pattern(function), segment))
        ]
        if missing_symbols or missing_functions:
            issues.append(
                {
                    "stage": "binding_usage",
                    "requirement_id": binding.requirement_id,
                    "message": (
                        f"LLM binding {binding.requirement_id} is not present in C++: "
                        f"symbols={missing_symbols}, functions={missing_functions}"
                    ),
                }
            )
    if issues:
        raise CqTestGenerationError(
            "Binding usage validation failed:\n" + "\n".join(f"- {item['message']}" for item in issues),
            code="binding_usage_failed",
            diagnostics={"issues": issues},
        )


def _validate_assertion_dataflow(cpp: str, bindings: list[RequirementBinding], contracts: dict[str, Any] | None = None) -> None:
    """Require a grounded observation to participate in its assertion.

    This is behavior-neutral: it follows exact functions declared by the binding
    instead of looking for jump/fire/movement keywords.
    """
    issues: list[dict[str, Any]] = []
    for binding in bindings:
        if binding.phase != "assert" or not binding.functions:
            continue
        participating = all(api_evidence(cpp, binding.requirement_id, function, "assert",
                str((contracts or {}).get(binding.requirement_id, {}).get("checkpoint_after") or ""))
            for function in binding.functions)
        if not participating:
            issues.append(
                {
                    "stage": "assertion_dataflow",
                    "requirement_id": binding.requirement_id,
                    "message": (
                        f"Assertion {binding.requirement_id} does not use a value produced by its grounded APIs: "
                        f"{binding.functions}"
                    ),
                }
            )
    if issues:
        raise CqTestGenerationError(
            "Assertion data-flow validation failed:\n" + "\n".join(f"- {item['message']}" for item in issues),
            code="assertion_dataflow_failed",
            diagnostics={"issues": issues},
        )


_SAFE_INHERITED_MEMBER_CALLS = {
    "FindComponentByClass",
    "GetClass",
    "GetController",
    "GetGameState",
    "GetInstigator",
    "GetName",
    "GetPawn",
    "GetTransform",
    "GetWorld",
    "IsValidLowLevel",
}


def _validate_unbound_member_calls(
    cpp: str,
    allowed_sources: list[dict[str, Any]],
    references: list[dict[str, str]],
) -> None:
    allowed = {
        str(function)
        for source in allowed_sources
        for function in source.get("functions", []) or []
    }
    allowed.update(_SAFE_INHERITED_MEMBER_CALLS)
    for reference in references:
        allowed.update(called_functions(str(reference.get("excerpt") or "")))
        allowed.update(called_functions(str(reference.get("fixture_support") or "")))
    local_declarations = {
        match.group(1)
        for match in re.finditer(
            r"(?:^|[;{}])\s*(?:static\s+|virtual\s+|UE_API\s+|inline\s+)*"
            r"[A-Za-z_][A-Za-z0-9_:<>*&\s]*\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(",
            strip_cpp_comments(cpp),
            flags=re.M,
        )
    }
    allowed.update(local_declarations)
    code = re.sub(r'"(?:\\.|[^"\\])*"', '""', strip_cpp_comments(cpp))
    calls = {
        match.group(1)
        for match in re.finditer(r"->\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^;\r\n(){}]+>)?\s*\(", code)
    }
    unknown = sorted(calls - allowed)
    if unknown:
        raise CqTestGenerationError(
            "LLM C++ calls member APIs that are neither allowed, referenced, nor locally declared: "
            + ", ".join(unknown),
            code="unbound_member_calls",
            diagnostics={
                "issues": [
                    {
                        "stage": "api_allowlist",
                        "message": "Unbound member calls: " + ", ".join(unknown),
                        "functions": unknown,
                    }
                ]
            },
        )


def _trace_segments(
    cpp: str,
    requirements: list[tuple[str, str, str]],
) -> dict[str, str]:
    expected = {requirement_id for requirement_id, _, _ in requirements}
    method_bounds = []
    for method in re.finditer(r"\bTEST_METHOD\s*\([^)]*\)\s*\{", cpp):
        opening = method.end() - 1
        closing = matching_brace(cpp, opening)
        if closing >= opening:
            method_bounds.append((opening, closing))
    markers = [
        (match.start(), match.end(), match.group(1))
        for match in re.finditer(r"//\s*LYRA_TRACE\s+([A-Z]+-\d+)\b[^\r\n]*", cpp)
        if match.group(1) in expected
    ]
    segments: dict[str, str] = {}
    for index, (start, end, requirement_id) in enumerate(markers):
        next_start = markers[index + 1][0] if index + 1 < len(markers) else len(cpp)
        for opening, closing in method_bounds:
            if opening < start < closing:
                next_start = min(next_start, closing)
                break
        segments[requirement_id] = cpp[end:next_start]
    return segments


def _extract_method(text: str, method: str) -> str:
    if not method:
        return ""
    match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method) + r"\s*\)\s*\{", text)
    if not match:
        return ""
    return _balanced_block(text, match.start())


def _first_method(text: str) -> str:
    match = re.search(r"\bTEST_METHOD\s*\([^)]*\)\s*\{", text)
    return _balanced_block(text, match.start()) if match else ""


def _balanced_block(text: str, start: int) -> str:
    open_index = text.find("{", start)
    depth = 0
    for index in range(open_index, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return ""
