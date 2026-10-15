from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.semantic_resolver import SEMANTIC_TERMS, semantic_keys


def load_api_catalog(path: Path | None = None) -> list[dict[str, Any]]:
    catalog_path = path or Path(__file__).resolve().parents[1] / "config" / "test_api_catalog.json"
    if not catalog_path.exists():
        return []
    value = json.loads(catalog_path.read_text(encoding="utf-8"))
    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def requirement_api_hints(
    requirements: list[tuple[str, str, str]],
    sources: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    hints: list[dict[str, Any]] = []
    for requirement_id, phase, text in requirements:
        keys = set(semantic_keys(text))
        candidates: list[dict[str, Any]] = []
        for source in sources:
            capabilities = source.get("capabilities")
            if not isinstance(capabilities, dict):
                continue
            matched = sorted(keys & set(str(key) for key in capabilities))
            functions: list[str] = []
            for key in matched:
                role_map = capabilities.get(key)
                if not isinstance(role_map, dict):
                    continue
                functions.extend(str(item) for item in role_map.get(phase, []) or [])
                functions.extend(str(item) for item in role_map.get("access", []) or [])
            functions = list(dict.fromkeys(functions))
            if matched and functions:
                candidates.append(
                    {
                        "symbol": str(source.get("symbol") or ""),
                        "include": str(source.get("include") or source.get("header") or ""),
                        "semantic_keys": matched,
                        "functions": functions,
                    }
                )
        hints.append(
            {
                "requirement_id": requirement_id,
                "phase": phase,
                "semantic_keys": sorted(keys),
                "candidates": candidates,
            }
        )
    return hints


def select_allowed_api_sources(
    related_sources: list[dict[str, Any]],
    requirements: list[tuple[str, str, str]],
    *,
    indexed_limit: int = 12,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    catalog = load_api_catalog()
    requested_keys = {
        key for _, _, text in requirements for key in semantic_keys(text)
    }
    relevant_catalog = [
        source
        for source in catalog
        if requested_keys & set(str(key) for key in (source.get("capabilities") or {}))
    ]
    indexed = sorted(
        (dict(source) for source in related_sources),
        key=lambda source: _source_priority(source, requested_keys),
        reverse=True,
    )[:indexed_limit]
    normalized: list[dict[str, Any]] = []
    for source in [*indexed, *relevant_catalog]:
        symbol = str(source.get("symbol") or "")
        header = str(source.get("header") or source.get("include") or "")
        include = str(source.get("include") or _ue_include_path(header))
        if not symbol or not header or not include:
            continue
        callable_values = (
            source.get("callable_functions")
            if "callable_functions" in source
            else source.get("functions", [])
        )
        functions = [str(item) for item in callable_values or []]
        normalized.append(
            {
                "symbol": symbol,
                "parent": str(source.get("parent") or ""),
                "header": header,
                "source": str(source.get("source") or ""),
                "include": include,
                "functions": _rank_functions(functions, requested_keys)[:40],
                "capabilities": source.get("capabilities") if isinstance(source.get("capabilities"), dict) else {},
                "retrieval": dict(source.get("retrieval") or {}) if isinstance(source.get("retrieval"), dict) else {},
                "function_details": [
                    dict(item) for item in source.get("function_details", []) or [] if isinstance(item, dict)
                    and item.get("name") in functions
                ],
            }
        )
    deduped: dict[str, dict[str, Any]] = {}
    for source in normalized:
        existing = deduped.get(source["symbol"])
        if existing:
            # Keep the selected declaration's header and methods together. A
            # second index entry with the same symbol but another header cannot
            # safely contribute callable methods to this include contract.
            if existing["header"] != source["header"]:
                continue
            existing["functions"] = list(dict.fromkeys([*existing["functions"], *source["functions"]]))
            details = {str(item.get("name") or ""): item for item in existing["function_details"]}
            for item in source["function_details"]:
                name = str(item.get("name") or "")
                if name not in details or item.get("declarations"):
                    details[name] = item
            existing["function_details"] = list(details.values())
            if source["parent"] and not existing["parent"]:
                existing["parent"] = source["parent"]
            if source["capabilities"]:
                existing["capabilities"] = source["capabilities"]
            existing_requirements = list((existing.get("retrieval") or {}).get("matched_requirements", []) or [])
            source_requirements = list((source.get("retrieval") or {}).get("matched_requirements", []) or [])
            if existing_requirements or source_requirements:
                existing.setdefault("retrieval", {})["matched_requirements"] = list(
                    dict.fromkeys([*existing_requirements, *source_requirements])
                )
        else:
            deduped[source["symbol"]] = source
    values = list(deduped.values())
    return values, requirement_api_hints(requirements, values)


def _rank_functions(functions: list[str], requested_keys: set[str]) -> list[str]:
    terms = {
        term.lower().replace(" ", "")
        for key in requested_keys
        for term in SEMANTIC_TERMS.get(key, ())
        if term.isascii()
    }
    return sorted(
        dict.fromkeys(functions),
        key=lambda function: (
            -sum(term in function.lower().replace("_", "") for term in terms),
            function.lower(),
        ),
    )


def _source_priority(source: dict[str, Any], requested_keys: set[str]) -> tuple[int, int, int, int]:
    retrieval = source.get("retrieval") if isinstance(source.get("retrieval"), dict) else {}
    matched_requirements = retrieval.get("matched_requirements", []) if isinstance(retrieval, dict) else []
    focused = " ".join(
        [
            str(source.get("symbol") or ""),
            str(source.get("header") or ""),
            *[str(item) for item in source.get("functions", []) or []],
        ]
    ).lower().replace("_", "")
    terms = {
        term.lower().replace(" ", "")
        for key in requested_keys
        for term in SEMANTIC_TERMS.get(key, ())
        if term.isascii()
    }
    semantic_matches = sum(term in focused for term in terms)
    retrieval_score = int(retrieval.get("score") or 0) if isinstance(retrieval, dict) else 0
    is_class = int(str(source.get("type") or "").upper() in {"UCLASS", "CLASS"})
    return len(set(str(item) for item in matched_requirements)), semantic_matches, is_class, retrieval_score


def _ue_include_path(header: str) -> str:
    parts = header.replace("\\", "/").split("/")
    if "Source" in parts:
        index = parts.index("Source")
        if index + 2 < len(parts):
            return "/".join(parts[index + 2 :])
    return header.replace("\\", "/")
