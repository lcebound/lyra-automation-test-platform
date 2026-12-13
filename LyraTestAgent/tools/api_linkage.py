"""Conservative source-level native API availability for cross-module tests.

Public/BlueprintCallable does not imply a DLL export. Unknown headers remain
unverified; actual build and runtime are still authoritative.
"""
from __future__ import annotations

import copy
import hashlib
import re
from pathlib import Path

from LyraTestAgent.tools.test_ir import matching_brace
from LyraTestAgent.tools.build_lyra_symbols_index import _matching_delimiter


def filter_linkable_sources(sources: list[dict], project_root: Path, target_module: str) -> list[dict]:
    result = []
    root = project_root.resolve()
    for original in sources:
        source = copy.deepcopy(original)
        relative = str(source.get("header") or "").replace("\\", "/")
        header = (root / relative).resolve()
        if not header.is_relative_to(root) or not header.is_file():
            result.append(source)
            continue
        module = re.search(r"(?:^|/)Source/([^/]+)/", relative)
        if not module:
            result.append(source)
            continue
        raw = header.read_text(encoding="utf8", errors="replace")
        text = re.sub(r"//[^\r\n]*|/\*.*?\*/", "", raw, flags=re.S)
        symbol = str(source.get("symbol") or "")
        declaration = re.search(r"\b(?:class|struct)\s+((?:\w+\s+)*)" + re.escape(symbol)
                                + r"\s*(?:final\s*)?(?=[:{])", text)
        if not declaration:
            result.append(source)
            continue
        opening = text.find("{", declaration.end())
        closing = matching_brace(text, opening)
        if closing <= opening:
            result.append(source)
            continue
        body = text[opening + 1:closing]
        same_module = module.group(1) == target_module
        exported = bool(re.search(r"\b(?:[A-Z][A-Z0-9_]*_API|UE_API)\b", declaration.group(1)))
        available, blocked, evidence = [], [], {}
        for method in source.get("functions", []):
            status = "same_module" if same_module else "class_export_declared" if exported else ""
            if not status:
                status = _method_linkage(body, method, class_final=bool(re.search(r"\bfinal\b", declaration.group())))
            evidence[method] = status or "unverified"
            (blocked if status == "not_exported" else available).append(method)
        source["functions"] = available
        source["native_linkage"] = {"source_module": module.group(1), "target_module": target_module,
                                    "header_sha256": hashlib.sha256(header.read_bytes()).hexdigest(),
                                    "methods": evidence, "evidence_level": "source_declared"}
        if blocked:
            source["unavailable_functions"] = [{"method": name, "reason": "Public out-of-line method has no native export for the target module."} for name in blocked]
            source["function_details"] = [item for item in source.get("function_details", []) if item.get("name") not in blocked]
            source["capabilities"] = {key: {role: [method for method in methods if method not in blocked]
                                            for role, methods in roles.items()}
                                      for key, roles in (source.get("capabilities") or {}).items()}
            source["usage_notes"] = [*source.get("usage_notes", []),
                "Do not call unavailable_functions from this test module. Public/BlueprintCallable alone does not export a native C++ method; choose a verified exported or header-defined access path."]
        result.append(source)
    return result


def _method_linkage(body: str, method: str, *, class_final: bool = False) -> str:
    variants = []
    for match in re.finditer(r"\b" + re.escape(method) + r"\s*\(", body):
        # Ignore calls nested inside other method bodies.
        prefix = body[:match.start()]
        if prefix.count("{") != prefix.count("}"):
            continue
        opening = body.find("(", match.start())
        closing = _matching_delimiter(body, opening, "(", ")")
        if closing <= opening:
            continue
        end = re.search(r"[;{]", body[closing + 1:])
        if not end:
            continue
        start = max(prefix.rfind(";"), prefix.rfind("}")) + 1
        declaration_prefix = body[start:match.start()]
        suffix = body[closing + 1:closing + 1 + end.start()]
        declared_export = bool(re.search(r"\b(?:[A-Z][A-Z0-9_]*_API|UE_API)\b", declaration_prefix))
        virtual_dispatch = (bool(re.search(r"\bvirtual\b", declaration_prefix) or re.search(r"\boverride\b", suffix))
                            and not class_final and not re.search(r"\bfinal\b", suffix))
        variants.append("method_export_declared" if declared_export else "header_defined" if end.group() == "{"
                        else "virtual_dispatch_declared" if virtual_dispatch else "not_exported")
    if not variants:
        return ""
    # Mixed overloads need compiler/signature checking; don't claim all variants
    # are unavailable if one is exported or has a header definition.
    return next((value for value in variants if value != "not_exported"), "not_exported")
