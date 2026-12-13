from __future__ import annotations

import re
from typing import Any

from LyraTestAgent.tools.semantic_resolver import is_placeholder_test, semantic_keys


STANDARD_TEST_CLASS_RE = re.compile(
    r"\b(TEST_CLASS(?:_WITH_BASE)?(?:_AND_FLAGS|_WITH_FLAGS)?)\s*\(\s*"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*,\s*\"([^\"]+)\"(?:\s*,\s*([^)]+))?\)",
    re.M,
)
CUSTOM_TEST_CLASS_RE = re.compile(
    r"\b(ACTOR_ANIMATION(?:_NETWORK)?_TEST(?:_WITH_FLAGS)?)\s*\(\s*"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*,\s*\"([^\"]+)\"(?:\s*,\s*([^)]+))?\)",
    re.M,
)


def parse_test_classes(text: str) -> list[dict[str, Any]]:
    classes: list[dict[str, Any]] = []
    for regex, custom in ((STANDARD_TEST_CLASS_RE, False), (CUSTOM_TEST_CLASS_RE, True)):
        for match in regex.finditer(text):
            open_brace = text.find("{", match.end())
            close_brace = matching_brace(text, open_brace)
            class_name = match.group(2)
            class_text = text[match.start() : close_brace + 1] if close_brace >= 0 else ""
            classes.append(
                {
                    "macro": match.group(1),
                    "class_name": class_name,
                    "test_dir": match.group(3),
                    "flags": (match.group(4) or "").strip(),
                    "line": line_number(text, match.start()),
                    "start": match.start(),
                    "end": close_brace + 1 if close_brace >= 0 else len(text),
                    "custom_macro": custom,
                    "cloneable": not custom,
                    "base_fixture": infer_base_fixture(class_name, class_text, match.group(1)),
                    "setup_text": extract_setup_text(class_text),
                    "teardown_text": extract_setup_text(class_text, phase="AFTER_EACH"),
                    "class_text": class_text,
                }
            )
    classes.sort(key=lambda value: int(value.get("start") or 0))
    return classes


def owning_test_class(classes: list[dict[str, Any]], offset: int) -> dict[str, Any]:
    containing = [item for item in classes if int(item.get("start") or 0) <= offset < int(item.get("end") or 0)]
    if containing:
        return max(containing, key=lambda value: int(value.get("start") or 0))
    earlier = [item for item in classes if int(item.get("start") or 0) <= offset]
    return max(earlier, key=lambda value: int(value.get("start") or 0), default={})


def method_quality(body: str, class_info: dict[str, Any]) -> dict[str, Any]:
    setup = str(class_info.get("setup_text") or "")
    placeholder = is_placeholder_test(body) or is_placeholder_test(setup) or is_placeholder_test(str(class_info.get("teardown_text") or ""))
    assertion_patterns = r"\b(?:ASSERT_THAT|TestTrue|TestFalse|TestEqual|EXPECT_[A-Z_]+)\s*\("
    direct_assertion = bool(re.search(assertion_patterns, body))
    helper_oracle = bool(re.search(r"\b(?:Is|Has|Verify|Validate|Check|Test)[A-Za-z0-9_]*\s*\(", body))
    return {
        "placeholder": placeholder,
        "direct_assertion": direct_assertion,
        "helper_oracle": helper_oracle,
        "class_metadata": bool(class_info.get("class_name")),
        "custom_macro": bool(class_info.get("custom_macro")),
        "cloneable": bool(class_info.get("cloneable")) and not placeholder,
        "structurally_reusable": bool(class_info.get("class_name")) and not placeholder and (direct_assertion or helper_oracle),
    }


def method_ir(body: str, class_info: dict[str, Any]) -> dict[str, Any]:
    from LyraTestAgent.tools.cpp_value_flow import local_helper_bodies, reachable_helper_code, api_call_pattern

    setup = str(class_info.get("setup_text") or "")
    teardown = str(class_info.get("teardown_text") or "")
    class_text = str(class_info.get("class_text") or "")
    helpers = local_helper_bodies(str(class_info.get("support_text") or "") + "\n" + class_text)
    reachable = reachable_helper_code(body + "\n" + setup + "\n" + teardown, helpers)
    dependencies = {name: code for name, code in helpers.items()
                    if re.search(api_call_pattern(name), reachable)}
    return {
        "fixture": {
            "macro": class_info.get("macro") or "",
            "class_name": class_info.get("class_name") or "",
            "test_dir": class_info.get("test_dir") or "",
            "flags": class_info.get("flags") or "",
            "base_fixture": class_info.get("base_fixture") or "",
            "custom_macro": bool(class_info.get("custom_macro")),
        },
        "setup": {
            "text": setup,
            "semantic_terms": semantic_keys(setup),
            "calls": called_functions(setup),
        },
        "method": {
            "semantic_terms": semantic_keys(body),
            "calls": called_functions(body),
        },
        "teardown": {"text": teardown, "calls": called_functions(teardown)},
        "quality": method_quality(body, class_info),
        "dependencies": {"fixture": class_info.get("class_name") or "",
                         "base_fixture": class_info.get("base_fixture") or "",
                         "helper_bodies": dependencies,
                         "teardown_text": teardown,
                         "verification_level": "source_indexed",
                         "complete": False},
    }


def extract_setup_text(class_text: str, *, phase: str = "BEFORE_EACH") -> str:
    blocks: list[str] = []
    if phase not in {"BEFORE_EACH", "AFTER_EACH"}:
        raise ValueError(f"Unknown CQTest lifecycle phase: {phase}")
    for match in re.finditer(r"\b" + phase + r"\s*\([^)]*\)\s*\{", class_text):
        open_brace = class_text.find("{", match.start())
        close_brace = matching_brace(class_text, open_brace)
        if close_brace >= 0:
            blocks.append(class_text[match.start() : close_brace + 1])
    return "\n".join(blocks)


def infer_base_fixture(class_name: str, class_text: str, macro: str) -> str:
    constructor = re.search(
        r"\b" + re.escape(class_name) + r"\s*\([^)]*\)\s*:\s*([A-Za-z_][A-Za-z0-9_:<>]*)",
        class_text,
    )
    if constructor:
        return constructor.group(1)
    if "NETWORK" in macro:
        return "ShooterTestsActorAnimationNetworkTest"
    if macro.startswith("ACTOR_ANIMATION"):
        return "ShooterTestsActorAnimationTest"
    return ""


def called_functions(text: str) -> list[str]:
    blocked = {"if", "for", "while", "switch", "return", "sizeof"}
    return list(
        dict.fromkeys(
            match.group(1)
            for match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", text)
            if match.group(1) not in blocked
        )
    )


def matching_brace(text: str, open_index: int) -> int:
    from LyraTestAgent.tools.build_lyra_symbols_index import _matching_delimiter

    return _matching_delimiter(text, open_index, "{", "}")


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1
