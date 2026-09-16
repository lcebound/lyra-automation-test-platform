from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.capability_registry import CapabilityRegistry
from LyraTestAgent.tools.capability_registry import DEFAULT_CAPABILITY_REGISTRY


def audit_capabilities(
    method_index_path: Path,
    symbol_index_path: Path,
    registry: CapabilityRegistry = DEFAULT_CAPABILITY_REGISTRY,
) -> dict[str, Any]:
    methods = _read_jsonl(method_index_path)
    symbols = _read_jsonl(symbol_index_path)
    capabilities: list[dict[str, Any]] = []
    for capability in registry.all():
        method_matches = [
            method
            for method in methods
            if capability.key in {str(item) for item in method.get("semantic_terms", []) or []}
        ]
        reusable_method_matches = [
            method
            for method in method_matches
            if _is_reusable_method(method)
        ]
        clean_method_matches = [
            method
            for method in reusable_method_matches
            if {str(item) for item in method.get("semantic_terms", []) or []} <= {capability.key}
        ]
        source_terms = {
            term.lower()
            for term in (*capability.source_keywords, *capability.api_terms)
            if term
        }
        symbol_matches = [
            symbol for symbol in symbols if _source_score(symbol, source_terms) > 0
        ]
        symbol_matches.sort(key=lambda item: _source_score(item, source_terms), reverse=True)
        if clean_method_matches:
            evidence_status = "reusable_test"
        elif reusable_method_matches:
            evidence_status = "reference_with_extras"
        elif method_matches:
            evidence_status = "indexed_reference"
        elif symbol_matches and capability.implementation_status == "partial":
            evidence_status = "partial_source_only"
        elif symbol_matches:
            evidence_status = "source_only"
        else:
            evidence_status = "missing"
        capabilities.append(
            {
                "capability": capability.key,
                "label": capability.label,
                "declared_support": capability.implementation_status,
                "evidence_status": evidence_status,
                "reference_methods": [
                    {
                        "id": method.get("id") or "",
                        "run_filter": method.get("run_filter") or "",
                        "file": method.get("file") or "",
                        "line": method.get("line") or 0,
                        "semantic_terms": method.get("semantic_terms") or [],
                        "extra_semantics": sorted(
                            {str(item) for item in method.get("semantic_terms", []) or []} - {capability.key}
                        ),
                    }
                    for method in method_matches[:8]
                ],
                "source_symbols": [
                    {
                        "symbol": symbol.get("symbol") or "",
                        "module": symbol.get("module") or "",
                        "header": symbol.get("header") or "",
                        "functions": symbol.get("functions") or [],
                    }
                    for symbol in symbol_matches[:8]
                ],
                "notes": list(capability.implementation_notes),
            }
        )
    summary = {
        status: sum(1 for item in capabilities if item["evidence_status"] == status)
        for status in (
            "reusable_test", "reference_with_extras", "indexed_reference", "source_only", "partial_source_only", "missing"
        )
    }
    return {"summary": summary, "capabilities": capabilities}


def write_capability_audit(report: dict[str, Any], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _source_score(symbol: dict[str, Any], terms: set[str]) -> int:
    text = " ".join(
        [
            str(symbol.get("symbol") or ""),
            str(symbol.get("header") or ""),
            str(symbol.get("source") or ""),
            *(str(item) for item in symbol.get("functions", []) or []),
            *(str(item) for item in symbol.get("keywords", []) or []),
        ]
    ).lower()
    score = sum(2 for term in terms if term in text)
    if str(symbol.get("module") or "").lower() == "lyragame":
        score += 1
    return score if any(term in text for term in terms) else 0


def _is_reusable_method(method: dict[str, Any]) -> bool:
    quality = method.get("quality")
    if not isinstance(quality, dict):
        # Backward compatibility for pre-TestIR indexes. Rebuilding the index
        # replaces this optimistic legacy assumption with explicit evidence.
        return True
    return bool(quality.get("structurally_reusable")) and not bool(quality.get("placeholder"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    values: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        if isinstance(value, dict):
            values.append(value)
    return values


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--methods", default="LyraTestAgent/indexes/cqtest_methods.jsonl")
    parser.add_argument("--symbols", default="LyraTestAgent/indexes/lyra_symbols.jsonl")
    parser.add_argument("--output", default="LyraTestAgent/artifacts/capability_coverage.json")
    args = parser.parse_args()
    report = audit_capabilities(Path(args.methods), Path(args.symbols))
    write_capability_audit(report, Path(args.output))
    print(json.dumps(report["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
