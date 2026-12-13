from __future__ import annotations

import json
import hashlib
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.semantic_resolver import SEMANTIC_TERMS, semantic_keys


def load_api_catalog(
    path: Path | None = None, *, symbol_index_path: Path | None = None, project_root: Path | None = None,
) -> list[dict[str, Any]]:
    catalog_path = path or Path(__file__).resolve().parents[1] / "config" / "test_api_catalog.json"
    if not catalog_path.exists():
        return []
    value = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(value, list):
        return []
    root = Path(__file__).resolve().parents[1]
    index = symbol_index_path or root / "indexes/lyra_symbols.jsonl"
    indexed = [json.loads(line) for line in index.read_text(encoding="utf-8").splitlines() if line.strip()] if index.exists() else []
    project_config = root / "config/lyra_paths.json"
    if project_root is None and project_config.exists():
        project_root = Path(json.loads(project_config.read_text(encoding="utf-8"))["project_root"])
    result = []
    for item in value:
        if not isinstance(item, dict):
            continue
        if item.get("origin") != "indexed":
            result.append(dict(item))
            continue
        matches = [source for source in indexed if source.get("symbol") == item.get("symbol")]
        if len(matches) != 1 or project_root is None:
            continue
        source = matches[0]
        header = (project_root / str(source.get("header") or "")).resolve()
        if (not header.is_relative_to(project_root.resolve()) or not header.is_file()
                or source.get("source_revision") != hashlib.sha256(header.read_bytes()).hexdigest()):
            continue
        public = set(source.get("callable_functions") or [])
        for detail in source.get("function_details") or []:
            contract = detail.get("macro_contract") or {}
            if not contract:
                continue
            provider = (project_root / str(contract.get("file") or "")).resolve()
            if (not provider.is_relative_to(project_root.resolve()) or not provider.is_file()
                    or hashlib.sha256(provider.read_bytes()).hexdigest() != contract.get("sha256")):
                public.discard(detail.get("name"))
        capabilities = {key: {role: [name for name in functions if name in public]
                              for role, functions in roles.items()}
                        for key, roles in item.get("capabilities", {}).items()}
        functions = list(dict.fromkeys(name for roles in capabilities.values()
                                       for names in roles.values() for name in names))
        result.append({**source, "functions": functions, "callable_functions": functions,
                       "capabilities": capabilities, "origin": "indexed",
                       "method_dependencies": dict(item.get("method_dependencies") or {}),
                       "access_dependencies": list(item.get("access_dependencies") or []),
                       "usage_notes": list(item.get("usage_notes") or [])})
    return result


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
            primary_functions: list[str] = []
            for key in matched:
                role_map = capabilities.get(key)
                if not isinstance(role_map, dict):
                    continue
                primary_functions.extend(str(item) for item in role_map.get(phase, []) or [])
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
                        "primary_functions": list(dict.fromkeys(primary_functions)),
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
    ranked = sorted(
        (dict(source) for source in related_sources),
        key=lambda source: _source_priority(source, requested_keys),
        reverse=True,
    )
    indexed: list[dict[str, Any]] = []
    for requirement_id, _, _ in requirements:
        source = next((source for source in ranked
                       if requirement_id in (source.get("retrieval") or {}).get("matched_requirements", [])), None)
        if source is not None and source not in indexed:
            indexed.append(source)
    indexed.extend(source for source in ranked if source not in indexed)
    indexed = indexed[:max(0, indexed_limit)]
    selected_symbols = {str(source.get("symbol") or "") for source in indexed}
    relevant_catalog = [source for source in catalog if source.get("symbol") in selected_symbols
                        or requested_keys & set(str(key) for key in (source.get("capabilities") or {}))]
    selected_sources = [*indexed, *relevant_catalog]
    catalog_owners: dict[str, list[dict[str, Any]]] = {}
    for source in catalog:
        catalog_owners.setdefault(str(source.get("symbol") or ""), []).append(source)
    seen_dependencies: set[tuple[str, str]] = set()
    for source in selected_sources:
        for dependency in source.get("access_dependencies", []) or []:
            if not isinstance(dependency, dict):
                continue
            owner = str(dependency.get("owner") or "")
            candidates = catalog_owners.get(owner, [])
            if len(candidates) != 1:
                continue
            candidate = candidates[0]
            public = set(candidate.get("callable_functions", candidate.get("functions", [])) or [])
            methods = [str(method) for method in dependency.get("methods", []) if method in public
                       and (owner, str(method)) not in seen_dependencies]
            if methods:
                seen_dependencies.update((owner, method) for method in methods)
                selected_sources.append({**candidate, "functions": methods, "callable_functions": methods,
                                         "capabilities": {}, "access_dependency_functions": methods})
    normalized: list[dict[str, Any]] = []
    for source in selected_sources:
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
                "source_revision": str(source.get("source_revision") or ""),
                "usage_notes": list(source.get("usage_notes") or []),
                "method_dependencies": dict(source.get("method_dependencies") or {}),
                "access_dependency_functions": list(source.get("access_dependency_functions") or []),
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
            existing["method_dependencies"].update(source["method_dependencies"])
            existing["access_dependency_functions"] = list(dict.fromkeys([
                *existing["access_dependency_functions"], *source["access_dependency_functions"]]))
            existing["usage_notes"] = list(dict.fromkeys([*existing["usage_notes"], *source["usage_notes"]]))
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
