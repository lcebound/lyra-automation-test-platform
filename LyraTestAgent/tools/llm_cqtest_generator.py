from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.cqtest_generator import (
    CqTestGenerationError,
    GeneratedPatch,
    _new_file_patch,
    _safe_leaf,
    _target_module_dir,
)
from LyraTestAgent.tools.implementation_spec import (
    ImplementationSpec,
    RequirementBinding,
    count_for_text,
    execution_sequence_for_requirements,
    preferred_evidence_patterns,
    requirements_for_testspec,
    review_generated_trace,
    semantic_keys_for_requirement,
    semantic_keys_for_text,
)
from LyraTestAgent.tools.llm_client import chat_json
from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.execution_plan import strip_cpp_comments
from LyraTestAgent.tools.test_ir import called_functions, owning_test_class, parse_test_classes
from LyraTestAgent.tools.api_capabilities import requirement_api_hints, select_allowed_api_sources


SYSTEM_PROMPT = """你是 LyraTestAgent 的 CQTest 实现代理。输入包含已审批 TestSpec、允许的源码符号/API、参考 CQTest 片段和严格约束。

只输出 JSON object：
{
  "cpp": "完整且可编译的单文件 CQTest C++",
  "bindings": [
    {"requirement_id":"ACT-1","binding_kind":"api","symbols":["ALyraCharacter"],"functions":["Jump"]}
  ]
}

硬性规则：
1. cpp 必须恰好包含一个 TEST_CLASS_WITH_FLAGS 和一个 TEST_METHOD。
2. 每个输入 requirement_id 都必须在 cpp 中有一行 `// LYRA_TRACE <id> phase=<phase> semantics=<keys>`。
3. 每个 requirement_id 都必须在 bindings 中出现一次。
4. symbols/functions 只能使用输入 allowed_sources 中列出的值。
5. include 只能使用 CQTest.h、allowed_includes 或 reference_includes。
6. 不得包含 TODO、待实现、IsTrue(false)、虚假成功或删除/弱化断言。
7. 不得实现 forbidden_behaviors，也不得加入用户未要求的动作。
8. 优先复用参考测试的地图、夹具、输入和等待方式，但必须为当前 TestSpec 生成真实的新实现。
9. 断言必须观察真实状态；日志不是断言。
10. 每条需求的实现必须放在其 LYRA_TRACE 之后、下一条 LYRA_TRACE 之前，不能借用其他 Trace 段的代码冒充覆盖。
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
16. phase=act 必须至少绑定一个真实 command API；phase=assert 必须至少绑定一个真实 observer API。
    phase=arrange 若确实无需 API，必须显式返回 binding_kind=no_op 和非空 no_op_reason；其他 phase 禁止 no_op。
"""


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
    allowed_sources, api_hints = select_allowed_api_sources(related_sources, requirements)
    allowed_sources = _scope_sources_to_active_exploration(allowed_sources, implementation_plan or {})
    api_hints = requirement_api_hints(requirements, allowed_sources)
    reference_includes, references = _reference_context(project_root, similar_tests)
    allowed_includes = sorted({"CQTest.h", *reference_includes, *[value["include"] for value in allowed_sources]})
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
        "execution_sequence": execution_sequence_for_requirements(requirements),
        "forbidden_behaviors": testspec.forbidden_behaviors,
        "allowed_sources": allowed_sources,
        "requirement_api_hints": api_hints,
        "allowed_includes": allowed_includes,
        "reference_includes": reference_includes,
        "references": references,
        "implementation_plan": implementation_plan or {},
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


def _scope_sources_to_active_exploration(
    allowed_sources: list[dict[str, Any]],
    implementation_plan: dict[str, Any],
) -> list[dict[str, Any]]:
    exploration = implementation_plan.get("exploration") if isinstance(implementation_plan.get("exploration"), dict) else {}
    active_ids = {str(item) for item in exploration.get("active_candidate_ids", []) or []}
    if not active_ids:
        return allowed_sources
    allowed_pairs = {
        (str(item.get("symbol") or ""), str(item.get("function") or ""))
        for item in implementation_plan.get("capability_candidates", []) or []
        if isinstance(item, dict) and str(item.get("candidate_id") or "") in active_ids
    }
    for node in (implementation_plan.get("execution_graph") or {}).get("nodes", []) or []:
        if isinstance(node, dict) and node.get("status") == "resolved" and node.get("symbol") and node.get("function"):
            allowed_pairs.add((str(node["symbol"]), str(node["function"])))
    scoped: list[dict[str, Any]] = []
    for source in allowed_sources:
        symbol = str(source.get("symbol") or "")
        functions = [
            str(function)
            for function in source.get("functions", []) or []
            if (symbol, str(function)) in allowed_pairs
        ]
        if functions:
            scoped.append({**source, "functions": functions})
    return scoped or allowed_sources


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
        response = chat_json(
            config=attempt_config,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=__import__("json").dumps(attempt_request, ensure_ascii=False, indent=2),
            temperature=0.0,
        )
        try:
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
                "instruction": "只修复校验指出的问题；不得删除需求、断言、Trace 或扩大 API/include 范围。",
                "previous_candidate": {
                    "cpp": str(response.get("cpp") or "")[:16000],
                    "bindings": response.get("bindings") if isinstance(response.get("bindings"), list) else [],
                },
            }
    assert last_error is not None
    raise CqTestGenerationError(
        f"LLM candidate failed validation after {max_attempts} attempts: {last_error}",
        code="llm_validation_exhausted",
        diagnostics={
            "attempts": max_attempts,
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
                "candidate": {
                    "cpp": str(response.get("cpp") or ""),
                    "bindings": response.get("bindings") if isinstance(response.get("bindings"), list) else [],
                },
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
    raw_bindings = response.get("bindings") if isinstance(response.get("bindings"), list) else []
    if not cpp:
        raise CqTestGenerationError("LLM implementation response has no cpp field.")
    issues: list[dict[str, Any]] = []
    bindings: list[RequirementBinding] = []
    bindings_valid = True
    try:
        bindings = _validate_bindings(requirements, raw_bindings, allowed_sources)
    except CqTestGenerationError as exc:
        bindings_valid = False
        issues.extend(_issues_from_error(exc, "binding_validation"))
    try:
        _validate_cpp(cpp, allowed_includes, requirements)
    except CqTestGenerationError as exc:
        issues.extend(_issues_from_error(exc, "cpp_validation"))
    if bindings_valid:
        try:
            _validate_api_usage(cpp, bindings)
        except CqTestGenerationError as exc:
            issues.extend(_issues_from_error(exc, "binding_usage"))
        try:
            _validate_assertion_dataflow(cpp, bindings)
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


def _reference_context(
    project_root: Path,
    similar_tests: list[dict[str, Any]],
) -> tuple[list[str], list[dict[str, str]]]:
    includes: set[str] = set()
    references: list[dict[str, str]] = []
    for test in similar_tests[:5]:
        implementation = test.get("implementation")
        if not isinstance(implementation, dict):
            continue
        relative = str(implementation.get("file") or "")
        method = str(implementation.get("run_filter") or "")
        path = project_root / relative
        if not relative or not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        includes.update(re.findall(r'^\s*#include\s+"([^"]+)"', text, flags=re.M))
        excerpt = _extract_method(text, method)
        method_match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method) + r"\s*\)", text)
        class_info = owning_test_class(parse_test_classes(text), method_match.start() if method_match else 0)
        setup_text = str(class_info.get("setup_text") or "")
        references.append(
            {
                "file": relative,
                "method": method,
                "macro": str(class_info.get("macro") or ""),
                "fixture": str(class_info.get("base_fixture") or class_info.get("class_name") or ""),
                "excerpt": (setup_text + "\n" + excerpt).strip()[:10000],
            }
        )
    return sorted(includes), references


def _validate_bindings(
    requirements: list[tuple[str, str, str]],
    raw_bindings: list[Any],
    allowed_sources: list[dict[str, Any]],
) -> list[RequirementBinding]:
    expected = {item[0]: item for item in requirements}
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
        symbols = list(dict.fromkeys(str(item) for item in raw.get("symbols", []) or []))
        functions = [
            str(item)
            for item in raw.get("functions", []) or []
            if str(item) not in source_by_symbol
        ]
        for function in functions:
            if any(function in source_by_symbol.get(symbol, {}).get("functions", []) for symbol in symbols):
                continue
            owners = [symbol for symbol, source in source_by_symbol.items() if function in source.get("functions", [])]
            if len(owners) == 1:
                symbols.append(owners[0])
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
            )
        )
    return bindings


def _validate_cpp(
    cpp: str,
    allowed_includes: list[str],
    requirements: list[tuple[str, str, str]],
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
    expected_order = [item["requirement_id"] for item in execution_sequence_for_requirements(requirements)]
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
        count = count_for_text(text)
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


def _validate_api_usage(cpp: str, bindings: list[RequirementBinding]) -> None:
    code = strip_cpp_comments(cpp)
    requirements = [(binding.requirement_id, binding.phase, binding.requirement) for binding in bindings]
    segments = {key: strip_cpp_comments(value) for key, value in _trace_segments(cpp, requirements).items()}
    issues: list[dict[str, Any]] = []
    for binding in bindings:
        missing_symbols = [
            symbol
            for symbol in binding.symbols
            if symbol not in code and (len(symbol) < 2 or symbol[1:] not in code)
        ]
        segment = segments.get(binding.requirement_id, "")
        missing_functions = [
            function
            for function in binding.functions
            if not re.search(r"\b" + re.escape(function) + r"\s*\(", segment)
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


def _validate_assertion_dataflow(cpp: str, bindings: list[RequirementBinding]) -> None:
    """Require a grounded observation to participate in its assertion.

    This is behavior-neutral: it follows exact functions declared by the binding
    instead of looking for jump/fire/movement keywords.
    """
    requirements = [(binding.requirement_id, binding.phase, binding.requirement) for binding in bindings]
    segments = {key: strip_cpp_comments(value) for key, value in _trace_segments(cpp, requirements).items()}
    issues: list[dict[str, Any]] = []
    for binding in bindings:
        if binding.phase != "assert" or not binding.functions:
            continue
        segment = segments.get(binding.requirement_id, "")
        assertion_lines = [line for line in segment.splitlines() if _contains_assertion(line)]
        participating = False
        for function in binding.functions:
            call = r"\b" + re.escape(function) + r"\s*\("
            if any(re.search(call, line) for line in assertion_lines):
                participating = True
                break
            assignment = re.search(
                r"\b(?:auto|bool|float|double|int\w*|uint\w*|F\w+|T\w+(?:<[^;>]+>)?)\s+"
                r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*[^;]*" + call,
                segment,
                flags=re.I,
            )
            if assignment and any(re.search(r"\b" + re.escape(assignment.group(1)) + r"\b", line) for line in assertion_lines):
                participating = True
                break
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
        for match in re.finditer(r"->\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>\r\n]+>)?\s*\(", code)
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
    markers = [
        (match.start(), match.end(), match.group(1))
        for match in re.finditer(r"//\s*LYRA_TRACE\s+([A-Z]+-\d+)\b[^\r\n]*", cpp)
        if match.group(1) in expected
    ]
    segments: dict[str, str] = {}
    for index, (_, end, requirement_id) in enumerate(markers):
        next_start = markers[index + 1][0] if index + 1 < len(markers) else len(cpp)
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
