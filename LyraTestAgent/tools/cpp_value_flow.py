"""Shared conservative evidence for API values consumed by CQTest assertions.

This is a supported C++ subset, not a substitute for compiling the candidate.
Ambiguous branch writes invalidate values rather than guessing execution paths.
"""
from __future__ import annotations

import re
from typing import Any

from LyraTestAgent.tools.test_ir import matching_brace


def api_call_pattern(function: str) -> str:
    return r"\b" + re.escape(function) + r"\s*(?:<[^;\r\n(){}]+>)?\s*\("


def observation_code(code: str) -> str:
    return re.sub(r'/\*[\s\S]*?\*/|//[^\r\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                  lambda m: re.sub(r"[^\r\n]", " ", m.group(0)), code)


def local_helper_bodies(cpp: str) -> dict[str, str]:
    code = observation_code(cpp)
    helpers: dict[str, str] = {}
    ambiguous = set()
    for match in re.finditer(r"(?:^|[;{}])\s*(?:static\s+|inline\s+|virtual\s+)*"
                            r"[A-Za-z_][\w:<>,*&\s]*?\s+([A-Za-z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?\{", code, re.M):
        name = match.group(1)
        opening = match.end() - 1
        closing = matching_brace(code, opening)
        if name in helpers:
            ambiguous.add(name)
        elif closing >= opening:
            helpers[name] = code[opening + 1:closing]
    return {name: body for name, body in helpers.items() if name not in ambiguous}


def reachable_helper_code(segment: str, helpers: dict[str, str]) -> str:
    code = observation_code(segment)
    seen: set[str] = set()
    while True:
        names = {name for name in helpers if name not in seen and re.search(api_call_pattern(name), code)}
        if not names:
            return code
        seen.update(names)
        code += "\n" + "\n".join(helpers[name] for name in sorted(names))


def assertion_expressions(code: str) -> list[tuple[int, str]]:
    result = []
    for match in re.finditer(r"\b(?:ASSERT_THAT|TestTrue|TestFalse|TestEqual)\s*\(", code):
        depth, index = 1, match.end()
        while index < len(code) and depth:
            depth += (code[index] == "(") - (code[index] == ")")
            index += 1
        if not depth:
            result.append((match.start(), code[match.end():index - 1]))
    return result


def observed_expression(expression: str, functions: list[str], variables: set[str], helpers: dict[str, str], seen: set[str]) -> bool:
    if any(re.search(api_call_pattern(function), expression) for function in functions):
        return True
    if any(re.search(r"\b" + re.escape(variable) + r"\b", expression) for variable in variables):
        return True
    for name, body in helpers.items():
        if name in seen or not re.search(api_call_pattern(name), expression):
            continue
        for returned in re.finditer(r"\breturn\s+([^;]+);", body):
            before = observed_variables(body[:returned.start()], functions, helpers, seen | {name})
            if observed_expression(returned.group(1), functions, before, helpers, seen | {name}):
                return True
    return False


_ASSIGNMENT = re.compile(r"\b([A-Za-z_]\w*)\s*(=(?!=)|\+=|-=|\*=|/=)\s*([^;]+);")
_DECLARATION = re.compile(r"(?:^|[;])\s*(?:(?:const|constexpr|static)\s+)*(?:auto|bool|float|double|int\w*|uint\w*|[A-Z]\w*(?:<[^;]+>)?)\s*[*&]?\s+([A-Za-z_]\w*)\s*$")


def value_origins(code: str, function: str, helpers: dict[str, str], seen: set[str] | None = None) -> dict[str, int]:
    """Visible definitely assigned values at the end of this method prefix."""
    seen = seen or set()
    frames: list[dict[str, int | None]] = [{}]
    declarations: list[set[str]] = [set()]
    writes: list[set[str]] = [set()]
    statement_start = 0

    def visible() -> dict[str, int]:
        values: dict[str, int | None] = {}
        for frame in frames:
            values.update(frame)
        return {name: position for name, position in values.items() if position is not None}

    def statement(text: str, start: int) -> None:
        if not assertion_expressions(text):
            for name in visible():
                if re.search(r"\b[A-Za-z_]\w*\s*\([^;]*\b" + re.escape(name) + r"\b[^;]*\)", text):
                    frames[-1][name] = None
                    writes[-1].add(name)
        assignment = _ASSIGNMENT.search(text)
        if assignment:
            name, operator, expression = assignment.groups()
            prefix = text[:assignment.start(1)]
            declaration = _DECLARATION.search(prefix + name)
            conditional = bool(re.search(r"\b(?:if|for|while|switch)\s*\(", prefix))
            values = visible()
            origin = None
            if operator == "=" and not conditional:
                if expression_origin(expression, function, {}, helpers, seen) is not None:
                    origin = start + assignment.start(3)
                else:
                    origin = expression_origin(expression, function, values, helpers, seen)
            if declaration:
                declarations[-1].add(name)
            elif len(frames) > 1:
                writes[-1].add(name)
            frames[-1][name] = origin
            return
        # A declaration without an initializer shadows any outer observation.
        declaration = _DECLARATION.search(text.rstrip().rstrip(";"))
        if declaration:
            frames[-1][declaration.group(1)] = None
            declarations[-1].add(declaration.group(1))
        values = visible()
        if not assertion_expressions(text):
            for name in values:
                if re.search(r"(?:\+\+|--)\s*\b" + re.escape(name) + r"\b|\b" + re.escape(name) + r"\s*(?:\+\+|--)", text):
                    frames[-1][name] = None
                    writes[-1].add(name)
                for helper, body in helpers.items():
                    if re.search(api_call_pattern(helper), text) and re.search(r"\b" + re.escape(name) + r"\s*(?:=(?!=)|\+=|-=|\+\+|--)", body):
                        frames[-1][name] = None
                        writes[-1].add(name)

    for index, char in enumerate(code):
        if char == "{":
            # Braces in conditional/lambda blocks are scope boundaries even
            # while the enclosing builder call still has open parentheses.
            frames.append({}); declarations.append(set()); writes.append(set())
            statement_start = index + 1
        elif char == "}":
            if len(frames) > 1:
                changed = writes.pop() - declarations.pop()
                frames.pop()
                for name in changed:
                    frames[-1][name] = None
                    writes[-1].add(name)
            statement_start = index + 1
        elif char == ";":
            statement(code[statement_start:index + 1], statement_start)
            statement_start = index + 1
    return visible()


def expression_origin(expression: str, function: str, variables: dict[str, int], helpers: dict[str, str], seen: set[str]) -> int | None:
    # Do not borrow an observed argument from a helper that returns a constant
    # or whose parameter-to-return relationship has not been proved.
    for name in helpers:
        calls = list(re.finditer(api_call_pattern(name), expression))
        if not calls:
            continue
        if name not in seen and observed_expression(name + "()", [function], set(), helpers, seen):
            continue
        for call in reversed(calls):
            depth, end = 1, call.end()
            while end < len(expression) and depth:
                depth += (expression[end] == "(") - (expression[end] == ")")
                end += 1
            expression = expression[:call.start()] + " " * (end - call.start()) + expression[end:]
    # A direct API or a returning helper creates a fresh observation here.
    if re.search(api_call_pattern(function), expression):
        return 0
    for name in helpers:
        if name not in seen and re.search(api_call_pattern(name), expression) and observed_expression(expression, [function], set(), helpers, seen):
            return 0
    origins = [position for name, position in variables.items() if re.search(r"\b" + re.escape(name) + r"\b", expression)]
    return max(origins) if origins else None


def observed_variables(code: str, functions: list[str], helpers: dict[str, str], seen: set[str]) -> set[str]:
    return {name for function in functions for name in value_origins(code, function, helpers, seen)}


def api_evidence(cpp: str, requirement_id: str, function: str, phase: str,
                 checkpoint_after: str = "") -> list[dict[str, Any]]:
    code = observation_code(cpp)
    markers = list(re.finditer(r"//\s*LYRA_TRACE\s+([A-Z]+-\d+)\b[^\r\n]*", cpp))
    marker = next((item for item in markers if item.group(1) == requirement_id), None)
    if marker is None:
        return []
    opening, closing = 0, len(code)
    methods = list(re.finditer(r"\bTEST_METHOD\s*\([^)]*\)\s*\{", code))
    if methods:
        for method in methods:
            end = matching_brace(code, method.end() - 1)
            if method.end() - 1 < marker.start() < end:
                opening, closing = method.end(), end
                break
        else:
            if phase != "arrange":
                return []
            next_marker = min([item.start() for item in markers if item.start() > marker.start()] + [len(code)])
            setup = next((item for item in re.finditer(r"\bBEFORE_EACH\s*\([^)]*\)\s*\{", code)
                          if (item.end() <= marker.start() < matching_brace(code, item.end() - 1))
                          or marker.end() <= item.start() < next_marker), None)
            if setup is None:
                return []
            closing = matching_brace(code, setup.end() - 1)
    start = marker.end()
    end = min([item.start() for item in markers if item.start() > marker.start()] + [closing])
    segment = code[start:end]
    helpers = local_helper_bodies(cpp)
    if phase != "assert":
        match = re.search(api_call_pattern(function), segment)
        if match:
            position = start + match.start()
            return [{"api_function": function, "line": cpp.count("\n", 0, position) + 1}]
        for name, body in helpers.items():
            call = re.search(api_call_pattern(name), segment)
            if call and re.search(api_call_pattern(function), reachable_helper_code(body, helpers)):
                return [{"api_function": function, "line": cpp.count("\n", 0, start + call.start()) + 1,
                         "via_helper": name}]
        return []
    checkpoint = next((item for item in markers if item.group(1) == checkpoint_after), None)
    if checkpoint_after and (checkpoint is None or not opening <= checkpoint.start() < start):
        return []
    for position, expression in assertion_expressions(segment):
        assertion_position = start + position
        prefix = code[opening:assertion_position]
        origins = {name: opening + origin for name, origin in value_origins(prefix, function, helpers).items()}
        if checkpoint is not None:
            origins = {name: origin for name, origin in origins.items() if origin >= checkpoint.end()}
        origin = expression_origin(expression, function, origins, helpers, set())
        if origin is not None:
            source_position = assertion_position if origin == 0 else origin
            producer = next((item.group(1) for item in reversed(markers) if opening <= item.start() <= source_position), "")
            return [{"api_function": function, "line": cpp.count("\n", 0, assertion_position) + 1,
                     "source_line": cpp.count("\n", 0, source_position) + 1, "producer_trace": producer}]
    return []
