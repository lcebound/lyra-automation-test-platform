from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.implementation_spec import (
    ImplementationSpec,
    binding_evidence_lines,
    review_generated_trace,
)


class CqTestGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "cqtest_generation_error",
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), **self.diagnostics}


DEFAULT_GENERATED_TEST_DIR = "Project.CQTest.ShooterTests.Generated"


@dataclass(frozen=True)
class GeneratedPatch:
    test_file: str
    patch: str
    trace_review: dict[str, Any]


def generate_cqtest_patch(
    testspec: TestSpec,
    project_root: Path,
    related_sources: list[dict[str, Any]],
    similar_tests: list[dict[str, Any]] | None = None,
    implementation_spec: ImplementationSpec | None = None,
) -> GeneratedPatch:
    _validate_testspec(testspec)
    if implementation_spec is None or implementation_spec.status != "executable":
        blockers = implementation_spec.blockers if implementation_spec else ["缺少 ImplementationSpec。"]
        raise CqTestGenerationError("ImplementationSpec 未证明需求可执行：" + "；".join(blockers))
    module_dir = _target_module_dir(project_root, testspec.target_module)
    if not module_dir.exists():
        raise CqTestGenerationError(f"Target module directory does not exist: {module_dir}")

    leaf = _safe_leaf(testspec.test_name)
    test_file = (module_dir / "Private" / "Generated" / f"{leaf}.cpp").relative_to(project_root).as_posix()
    ordered_references = sorted(
        similar_tests or [],
        key=lambda item: 0
        if isinstance(item.get("implementation"), dict)
        and str(item["implementation"].get("file") or "") == implementation_spec.reference_file
        and str(item["implementation"].get("run_filter") or "") == implementation_spec.reference_method
        else 1,
    )
    reference = _load_reference_context(project_root, ordered_references)
    include_headers = _include_headers(testspec, related_sources, reference)
    if reference.files[0] != implementation_spec.reference_file or reference.reference_method_name != implementation_spec.reference_method:
        raise CqTestGenerationError("生成器选择的参考实现与 ImplementationSpec 不一致。")
    content = _render_cpp(testspec, include_headers, reference, implementation_spec)
    patch = _new_file_patch(test_file, content)
    trace_review = review_generated_trace(patch, implementation_spec)
    if trace_review["status"] != "pass":
        raise CqTestGenerationError("生成代码没有通过需求—代码追踪检查。")
    return GeneratedPatch(test_file=test_file, patch=patch, trace_review=trace_review)


def _validate_testspec(testspec: TestSpec) -> None:
    if testspec.test_type not in {"CQTest", "AutomationTest"}:
        raise CqTestGenerationError(f"不支持的测试类型：{testspec.test_type}")
    if not testspec.target_module:
        raise CqTestGenerationError("测试规格缺少目标模块。")
    if not testspec.arrange or not testspec.act or not testspec.assert_:
        raise CqTestGenerationError("测试规格必须包含准备步骤、执行动作和断言检查。")
    if not testspec.source_dependencies:
        raise CqTestGenerationError("测试规格缺少源码依赖。")
    if any("log" in item.lower() and "no error" not in item.lower() for item in testspec.assert_):
        raise CqTestGenerationError("断言不能只检查日志。")


def _target_module_dir(project_root: Path, target_module: str) -> Path:
    source_module = project_root / "Source" / target_module
    if source_module.exists():
        return source_module
    matches = list(project_root.glob(f"Plugins/**/Source/{target_module}"))
    if len(matches) == 1:
        return matches[0]
    if not matches:
        return source_module
    raise CqTestGenerationError(f"Multiple target module directories matched {target_module}: {matches}")


@dataclass(frozen=True)
class ReferenceContext:
    files: list[str]
    includes: list[str]
    test_dir: str
    flags: str
    assert_style: str
    source_text: str = ""
    reference_class_name: str = ""
    reference_method_name: str = ""


def _render_cpp(
    testspec: TestSpec,
    include_headers: list[str],
    reference: ReferenceContext,
    implementation_spec: ImplementationSpec,
) -> str:
    cloned = _render_cloned_reference(testspec, reference, implementation_spec)
    if cloned:
        return cloned
    includes = "\n".join(f'#include "{header}"' for header in include_headers)
    test_dir = reference.test_dir or _test_dir_from_name(testspec.test_name)
    class_name = "FLyraGenerated_" + _safe_identifier(testspec.test_name)
    arrange = _comment_block("准备步骤", testspec.arrange)
    act = _comment_block("执行动作", testspec.act)
    method_name = _method_name(testspec.test_name)
    assertions = "\n".join(f'\t\t\tASSERT_THAT(IsTrue(false)); // 待实现：{_escape(assertion)}' for assertion in testspec.assert_)
    return f"""// LyraTestAgent MVP 生成。
// 这是基于参考测试生成的草稿，必须编译并通过测试后才能视为可用。
// 参考实现：
{_reference_comments(reference)}

#include "CQTest.h"

#if WITH_AUTOMATION_TESTS

{includes}

TEST_CLASS_WITH_FLAGS({class_name}, "{test_dir}", {reference.flags})
{{
{arrange}

{act}

\tTEST_METHOD({method_name})
\t{{
\t\t// 断言检查
{assertions}
\t}}
}}

#endif // WITH_AUTOMATION_TESTS
"""


def _render_cloned_reference(
    testspec: TestSpec,
    reference: ReferenceContext,
    implementation_spec: ImplementationSpec,
) -> str:
    if not reference.source_text or not reference.reference_class_name or not reference.reference_method_name:
        return ""
    class_match = re.search(
        r"TEST_CLASS(?:_WITH_BASE)?(?:_AND_FLAGS|_WITH_FLAGS)?\s*\(\s*"
        + re.escape(reference.reference_class_name)
        + r"\s*,\s*\"[^\"]+\"\s*,\s*[^)]+\)\s*\{",
        reference.source_text,
        re.M,
    )
    if not class_match:
        return ""
    class_open = reference.source_text.find("{", class_match.start())
    class_close = _find_matching_brace(reference.source_text, class_open)
    if class_close < 0:
        return ""

    preamble = reference.source_text[: class_match.start()].rstrip()
    class_body = reference.source_text[class_open + 1 : class_close]
    suffix = reference.source_text[class_close + 1 :].strip()
    if suffix.startswith(";"):
        suffix = suffix[1:].lstrip()
    filtered_body = _keep_only_reference_method(class_body, reference.reference_method_name, _method_name(testspec.test_name))
    if not filtered_body:
        return ""
    filtered_body = _inject_trace_markers(filtered_body, _method_name(testspec.test_name), implementation_spec)

    class_name = "FLyraGenerated_" + _safe_identifier(testspec.test_name)
    class_macro = f'TEST_CLASS_WITH_FLAGS({class_name}, "{reference.test_dir}", {reference.flags})'
    return "\n".join(
        [
            "// LyraTestAgent MVP 生成。",
            "// 此 CQTest 草稿复制最接近的映射实现，并重命名选中的 TEST_METHOD。",
            "// 参考实现：",
            _reference_comments(reference),
            "",
            preamble,
            "",
            class_macro,
            "{",
            filtered_body.rstrip(),
            "};",
            "",
            suffix if suffix else "#endif // WITH_AUTOMATION_TESTS",
            "",
        ]
    )


def _inject_trace_markers(class_body: str, method_name: str, implementation_spec: ImplementationSpec) -> str:
    match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method_name) + r"\s*\)\s*\{", class_body)
    if not match:
        return class_body
    open_brace = class_body.find("{", match.start())
    close_brace = _find_matching_brace(class_body, open_brace)
    if close_brace < 0:
        return class_body
    method_text = class_body[match.start() : close_brace + 1]
    method_lines = [line for line in method_text.splitlines() if "LYRA_TRACE" not in line]
    clean_method = "\n".join(method_lines)
    clean_open_brace = clean_method.find("{")
    first_body_line = clean_method[: clean_open_brace + 1].count("\n") + 1
    insertions: dict[int, list[str]] = {}
    for binding in implementation_spec.bindings:
        evidence = binding_evidence_lines(binding, clean_method)
        anchor = min((int(item["line"]) - 1 for item in evidence), default=first_body_line)
        anchor = max(first_body_line, min(anchor, max(first_body_line, len(method_lines) - 1)))
        indentation = re.match(r"\s*", method_lines[anchor]).group(0) if method_lines else "\t\t"
        semantics = ",".join(binding.semantic_keys) or "harness"
        marker = (
            f"{indentation}// LYRA_TRACE {binding.requirement_id} "
            f"phase={binding.phase} semantics={semantics}"
        )
        insertions.setdefault(anchor, []).append(marker)

    rendered: list[str] = []
    for index, line in enumerate(method_lines):
        rendered.extend(insertions.get(index, []))
        rendered.append(line)
    traced_method = "\n".join(rendered)
    return class_body[: match.start()] + traced_method + class_body[close_brace + 1 :]


def _comment_block(title: str, items: list[str]) -> str:
    lines = [f"\t// {title}"]
    lines.extend(f"\t// - {item}" for item in items)
    return "\n".join(lines)


def _new_file_patch(path: str, content: str) -> str:
    content_lines = content.splitlines()
    lines = [
        "diff --git a/" + path + " b/" + path,
        "new file mode 100644",
        "index 0000000..1111111",
        "--- /dev/null",
        "+++ b/" + path,
        f"@@ -0,0 +1,{len(content_lines)} @@",
    ]
    lines.extend("+" + line for line in content_lines)
    lines.append("")
    return "\n".join(lines)


def _safe_leaf(value: str) -> str:
    return _safe_identifier(value) or "GeneratedLyraTest"


def _safe_identifier(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_")
    if cleaned and cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned


def _include_headers(
    testspec: TestSpec,
    related_sources: list[dict[str, Any]],
    reference: ReferenceContext,
) -> list[str]:
    headers_by_symbol = {
        str(source.get("symbol") or ""): str(source.get("header") or "")
        for source in related_sources
        if source.get("symbol") and source.get("header")
    }
    headers: list[str] = []
    missing: list[str] = []
    for symbol in testspec.source_dependencies[:4]:
        header = headers_by_symbol.get(symbol)
        if not header:
            missing.append(symbol)
            continue
        headers.append(_ue_include_path(header))
    if missing:
        raise CqTestGenerationError("符号索引没有提供以下依赖的头文件：" + ", ".join(missing))
    if not headers:
        raise CqTestGenerationError("无法从相关源码索引中解析 include 头文件。")
    required = ["CQTest.h"]
    headers = [header for header in headers if header not in required]
    return sorted(set([*reference.includes, *headers]))


def _ue_include_path(index_header: str) -> str:
    parts = index_header.replace("\\", "/").split("/")
    if "Source" in parts:
        source_index = parts.index("Source")
        if source_index + 2 < len(parts):
            return "/".join(parts[source_index + 2 :])
    return index_header.replace("\\", "/")


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _load_reference_context(project_root: Path, similar_tests: list[dict[str, Any]]) -> ReferenceContext:
    files: list[str] = []
    includes: list[str] = []
    test_dir = ""
    flags = "EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter"
    assert_style = "ASSERT_THAT"
    source_text = ""
    reference_class_name = ""
    reference_method_name = ""
    for test in similar_tests:
        implementation = test.get("implementation")
        if not isinstance(implementation, dict) or not implementation.get("file"):
            continue
        rel = str(implementation["file"])
        path = project_root / rel
        if not path.exists():
            continue
        files.append(rel)
        text = path.read_text(encoding="utf-8", errors="ignore")
        includes.extend(_extract_includes(text))
        class_match = re.search(
            r"TEST_CLASS(?:_WITH_BASE)?(?:_AND_FLAGS|_WITH_FLAGS)?\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*,\s*\"([^\"]+)\"\s*,\s*([^)]+)\)",
            text,
            re.M,
        )
        if class_match and not test_dir:
            reference_class_name = class_match.group(1)
            test_dir = class_match.group(2)
            flags = class_match.group(3).strip()
        if implementation.get("run_filter"):
            reference_method_name = str(implementation["run_filter"])
        if "ASSERT_THAT" in text:
            assert_style = "ASSERT_THAT"
        if files:
            source_text = text
            break
    if not files:
        raise CqTestGenerationError("No readable mapped CQTest implementation source was available for generation.")
    return ReferenceContext(
        files=files,
        includes=sorted(set(_filter_reference_includes(includes))),
        test_dir=test_dir,
        flags=flags,
        assert_style=assert_style,
        source_text=source_text,
        reference_class_name=reference_class_name,
        reference_method_name=reference_method_name,
    )


def _extract_includes(text: str) -> list[str]:
    return re.findall(r'^\s*#include\s+"([^"]+)"', text, flags=re.M)


def _filter_reference_includes(includes: list[str]) -> list[str]:
    keep_prefixes = (
        "AbilitySystem/",
        "Character/",
        "Components/",
        "Equipment/",
        "Gameplay",
        "Helpers/",
        "Inventory/",
        "Kismet/",
        "Lyra",
        "Teams/",
        "Utilities/",
        "Weapons/",
    )
    blocked = {"CQTest.h"}
    result: list[str] = []
    for include in includes:
        if include in blocked:
            continue
        if include.startswith(keep_prefixes):
            result.append(include)
    return result[:16]


def _test_dir_from_name(test_name: str) -> str:
    return DEFAULT_GENERATED_TEST_DIR


def _method_name(test_name: str) -> str:
    leaf = test_name.split(".")[-1] if test_name else "Generated"
    if re.fullmatch(r"V\d+", leaf) and "." in test_name:
        leaf = "_".join(test_name.split(".")[-2:])
    method = "B_Test_" + _safe_identifier(leaf)
    return method if method != "B_Test_" else "B_Test_Generated"


def _reference_comments(reference: ReferenceContext) -> str:
    return "\n".join(f"// - {path}" for path in reference.files) or "// - none"


def _keep_only_reference_method(class_body: str, reference_method: str, new_method: str) -> str:
    method_spans: list[tuple[int, int, str]] = []
    for match in re.finditer(r"\bTEST_METHOD\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*\{", class_body):
        open_brace = class_body.find("{", match.start())
        close_brace = _find_matching_brace(class_body, open_brace)
        if close_brace < 0:
            return ""
        method_spans.append((match.start(), close_brace + 1, match.group(1)))
    if not method_spans:
        return ""
    if reference_method not in {name for _, _, name in method_spans}:
        return ""

    pieces: list[str] = []
    cursor = 0
    for start, end, name in method_spans:
        pieces.append(class_body[cursor:start])
        if name == reference_method:
            method_text = class_body[start:end]
            method_text = re.sub(
                r"\bTEST_METHOD\s*\(\s*" + re.escape(reference_method) + r"\s*\)",
                f"TEST_METHOD({new_method})",
                method_text,
                count=1,
            )
            pieces.append(method_text)
        else:
            pieces.append(f"\n\t// 已从生成草稿中移除无关的参考 TEST_METHOD({name})。\n")
        cursor = end
    pieces.append(class_body[cursor:])
    return "".join(pieces)


def _find_matching_brace(text: str, open_index: int) -> int:
    if open_index < 0 or open_index >= len(text) or text[open_index] != "{":
        return -1
    depth = 0
    index = open_index
    in_string = False
    in_char = False
    in_line_comment = False
    in_block_comment = False
    escape = False
    while index < len(text):
        char = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if in_line_comment:
            if char == "\n":
                in_line_comment = False
            index += 1
            continue
        if in_block_comment:
            if char == "*" and nxt == "/":
                in_block_comment = False
                index += 2
                continue
            index += 1
            continue
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if in_char:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == "'":
                in_char = False
            index += 1
            continue
        if char == "/" and nxt == "/":
            in_line_comment = True
            index += 2
            continue
        if char == "/" and nxt == "*":
            in_block_comment = True
            index += 2
            continue
        if char == '"':
            in_string = True
        elif char == "'":
            in_char = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1
