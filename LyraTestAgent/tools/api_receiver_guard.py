"""Reject provably unrelated receiver/owner pairs before compiling.

This deliberately handles explicit pointer declarations and complete indexed
inheritance paths. Ambiguous variables and incomplete paths remain compiler work.
"""
from __future__ import annotations

import re
from collections import defaultdict

from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError


def validate_known_receivers(cpp: str, sources: list[dict], fixture_objects: dict | None = None) -> None:
    code = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\r\n]*|/\*.*?\*/', '', cpp, flags=re.S)
    classes = {item["symbol"]: item for item in sources}
    owners = defaultdict(set)
    for name, source in classes.items():
        for method in source.get("functions", []):
            owners[method].add(name)
    variables = defaultdict(set)
    for kind, name in re.findall(r"\b([A-Za-z_]\w*)\s*\*\s*(?:const\s+)?([A-Za-z_]\w*)\b", code):
        variables[name].add(kind)
    for name, kind in (fixture_objects or {}).items():
        if isinstance(kind, str) and (match := re.fullmatch(r"(\w+)\s*\*", kind)):
            variables[name].add(match.group(1))
    issues = []
    for variable, method in re.findall(r"(?<![\w>.])\b(\w+)\s*->\s*(\w+)\s*(?:<[^;\n()]+>)?\s*\(", code):
        kinds = variables.get(variable, set())
        if len(kinds) != 1 or not owners.get(method):
            continue
        receiver = next(iter(kinds))
        if any(not owner.startswith(("U", "A")) for owner in owners[method]):
            # Native interfaces/mixins may use additional C++ bases that the
            # single UObject parent index does not describe.
            continue
        current, seen = receiver, set()
        while current in classes and current not in seen:
            seen.add(current)
            if current in owners[method]:
                break
            current = str(classes[current].get("parent") or "")
        else:
            # UObject is the root of reflected UE classes. Other missing bases
            # may hide legitimate inheritance and cannot be rejected here.
            if receiver in classes and current == "UObject":
                issues.append({"receiver": variable, "receiver_type": receiver, "method": method,
                               "allowed_declaring_owners": sorted(owners[method])})
    if issues:
        raise CqTestGenerationError("API receiver mismatch: " + "; ".join(
            f"{item['receiver']} ({item['receiver_type']}) cannot call {item['method']}; indexed declaring owners: "
            + ", ".join(item['allowed_declaring_owners']) for item in issues),
            code="invalid_api_receiver", diagnostics={"issues": issues})
