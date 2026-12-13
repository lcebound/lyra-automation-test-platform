"""Compile model-owned statements into locally owned CQTest scheduling.

No gameplay commands or expected values are supplied by this compiler.
"""
from __future__ import annotations

import re
from typing import Any

from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError


def compile_queued_program(response: dict[str, Any]) -> tuple[str, dict[str, str]]:
    def invalid(message: str) -> None:
        raise CqTestGenerationError(message, code="invalid_queued_program")

    fields = response.get("state_fields")
    if not isinstance(fields, list) or len(fields) > 100:
        invalid("state_fields must be a list of at most 100 typed fields.")
    names = set()
    declarations = []
    for field in fields:
        if not isinstance(field, dict) or set(field) != {"type", "name"}:
            invalid("State fields contain exactly type and name; initialization belongs to operations.")
        name, kind = field["name"], field["type"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w*", name) or name in names:
            invalid("State field names must be unique C++ identifiers.")
        if not isinstance(kind, str) or not re.fullmatch(
            r"(?:bool|int32|int64|uint32|float|double|F\w+|[AU]\w*\s*\*)", kind,
        ):
            invalid(f"Unsupported state field type: {kind!r}")
        names.add(name)
        declarations.append(f"    {kind} {name}{{}};")
    prelude = "\n".join(["struct FGeneratedState", "{", *declarations, "};",
                          "const auto State = MakeShared<FGeneratedState>();"])
    segments = {}
    for segment in response.get("segments", []):
        if not isinstance(segment, dict) or set(segment) != {"requirement_id", "operations"}:
            invalid("Queued segments contain exactly requirement_id and operations; no raw cpp segment.")
        rid = segment["requirement_id"]
        if not isinstance(rid, str) or rid in segments:
            invalid("Duplicate or invalid queued requirement ID.")
        operations = segment["operations"]
        if not isinstance(operations, list) or len(operations) > 30:
            invalid("operations must be a list of at most 30 operations.")
        rendered = []
        for operation in operations:
            if not isinstance(operation, dict):
                invalid("Each operation must be an object.")
            kind = operation.get("kind")
            expected = {"kind", "cpp"} | ({"timeout_seconds"} if kind == "until" else set())
            if kind not in {"then", "until"} or set(operation) != expected:
                invalid("Operations are then{cpp} or until{cpp,timeout_seconds}.")
            body = operation["cpp"]
            if not isinstance(body, str) or not body.strip():
                invalid("An operation needs nonempty C++ statements.")
            if re.search(r"\b(?:TestCommandBuilder|Sleep|while|TEST_METHOD|LYRA_TRACE|BEFORE_EACH|AFTER_EACH)\b|(?m:^\s*#)", body):
                invalid("Scheduling, blocking loops and file structure belong to the local assembler.")
            if unknown := set(re.findall(r"\bState\s*->\s*(\w+)", body)) - names:
                invalid("Undeclared state fields: " + ", ".join(sorted(unknown)))
            if kind == "until":
                timeout = operation["timeout_seconds"]
                if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
                    invalid("until timeout_seconds must be a number in (0, 300].")
                if "ASSERT_THAT" in body or not re.search(r"\breturn\b", body):
                    invalid("until returns readiness; assertions must be separate then operations.")
                opening = "TestCommandBuilder.Until([this, State]() -> bool\n{"
                closing = f"}}, FTimespan::FromSeconds({timeout}));"
            else:
                opening = "TestCommandBuilder.Then([this, State]()\n{"
                closing = "});"
            rendered.extend([opening, *("    " + line for line in body.splitlines()), closing])
        segments[rid] = "\n".join(rendered)
    return prelude, segments
