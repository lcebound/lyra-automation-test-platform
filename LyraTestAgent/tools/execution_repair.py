"""Ground execution repairs in actual diagnostics and reject trivial no-op edits."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.execution_plan import cqtest_automation_name
from LyraTestAgent.tools.implementation_spec import design_contracts_for_testspec, requirements_for_testspec
from LyraTestAgent.tools.patch_applier import parse_new_file_patch
from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.test_ir import matching_brace
from LyraTestAgent.tools.ue_log_parser import parse_unreal_log


def execution_feedback(patch: str, log: Path, testspec: TestSpec) -> dict[str, Any]:
    files = parse_new_file_patch(patch)
    parsed = parse_unreal_log(log, cqtest_automation_name(testspec.test_name, patch))
    contracts = design_contracts_for_testspec(testspec)
    goals = {rid: {"phase": phase, "goal": goal, "contract": contracts.get(rid, {})}
             for rid, phase, goal in requirements_for_testspec(testspec)}
    diagnostics = []
    for error in parsed["errors"]:
        diagnostic = dict(error)
        filename = str(error.get("file") or "").replace("\\", "/")
        source_line = error.get("source_line")
        source = next((item for item in files if filename.endswith("/" + item.path)
                       or filename == item.path), None)
        if source and isinstance(source_line, int):
            lines = source.content.splitlines()
            if 1 <= source_line <= len(lines):
                before = "\n".join(lines[:source_line])
                markers = re.findall(r"//\s*LYRA_TRACE\s+([A-Z]+-\d+)\b", before)
                rid = markers[-1] if markers else ""
                diagnostic.update(requirement_id=rid, requirement=goals.get(rid),
                                  source_excerpt="\n".join(f"{i + 1}: {lines[i]}"
                                      for i in range(max(0, source_line - 7), min(len(lines), source_line + 6))))
        diagnostics.append(diagnostic)
    raw = log.read_text(encoding="utf8", errors="replace")
    return {"previous_patch": patch, "diagnostics": diagnostics, "failure_log_path": str(log),
            "failure_log": raw[-6000:],
            "repair_constraints": [
                "Use source_line and source_excerpt to diagnose the failing expression before changing code.",
                "Preserve every approved action, causal milestone, until condition and oracle; do not weaken assertions or write the expected state directly.",
                "Asynchronous operations must wait for their entire approved completion condition using bounded frame polling before assertions.",
                "Changing only comments, formatting or unused state fields does not repair executable behavior."]}


def executable_fingerprint(cpp: str) -> str:
    """Conservative lexical check, not a claim of semantic equivalence.

    Keep headers, fixtures, used state types, scheduling and assertions. Ignore
    comments/formatting and zero-initialized state fields that are never used.
    """
    code = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\r\n]*|/\*.*?\*/',
                  lambda match: "" if match.group().startswith(("//", "/*")) else match.group(), cpp, flags=re.S)
    used = set(re.findall(r"\bState\s*->\s*(\w+)", code))

    state = re.search(r"struct\s+FGeneratedState\s*\{", code)
    if state:
        opening = state.end() - 1
        closing = matching_brace(code, opening)
        if closing > opening:
            body = re.sub(r"(?m)^\s*([\w* ]+)\s+(\w+)\s*\{\}\s*;\s*$",
                          lambda field: field.group(0) if field.group(2) in used else "", code[opening + 1:closing])
            code = code[:opening + 1] + body + code[closing:]
    tokens = re.findall(
        r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[A-Za-z_]\w*|'
        r'0[xX][\da-fA-F]+|\d+(?:\.\d+)?|'
        r'>>=|<<=|<=>|->\*|->|::|\.\*|\+\+|--|&&|\|\||==|!=|<=|>=|<<|>>|'
        r'\+=|-=|\*=|/=|%=|&=|\|=|\^=|\.\.\.|[^\s]', code)
    return hashlib.sha256("\x00".join(tokens).encode()).hexdigest()


def unchanged_executable(previous_patch: str, cpp: str) -> bool:
    files = parse_new_file_patch(previous_patch)
    return len(files) == 1 and executable_fingerprint(files[0].content) == executable_fingerprint(cpp)
