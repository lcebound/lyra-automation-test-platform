from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.testspec import TestSpec


def symbol_lookup(symbol_name: str, index_path: Path) -> dict[str, object] | None:
    for entry in _read_jsonl(index_path):
        if str(entry.get("symbol", "")).lower() == symbol_name.lower():
            return entry
    return None


def source_documents(index_path: Path):
    """Keep declarations with their owner and module; never treat private APIs as callable."""
    from LyraTestAgent.tools.api_capabilities import load_api_catalog
    from LyraTestAgent.tools.semantic_resolver import SEMANTIC_TERMS

    annotations = {(item.get("symbol"), item.get("header")): item for item in load_api_catalog()
                   if item.get("origin") == "indexed"}
    documents = []
    for entry in _read_jsonl(index_path):
        if not _is_noise_symbol(entry):
            annotation = annotations.get((entry.get("symbol"), entry.get("header")), {})
            if annotation and annotation.get("source_revision") == entry.get("source_revision"):
                entry = {**entry, "capabilities": annotation["capabilities"],
                         "usage_notes": annotation.get("usage_notes") or []}
            lines = [f"{entry.get('symbol', '')} : {entry.get('parent', '')}",
                     f"module {entry.get('module', '')} header {entry.get('header', '')}",
                     " ".join(entry.get("keywords") or [])]
            details = entry.get("function_details") or []
            for detail in details:
                lines.extend(f"{entry.get('symbol', '')} {detail.get('access', 'unknown')}: {declaration}"
                             for declaration in detail.get("declarations") or [detail.get("name", "")])
            if not details:
                lines.extend(str(function) for function in entry.get("functions") or [])
            for capability, roles in entry.get("capabilities", {}).items():
                labels = " ".join(SEMANTIC_TERMS.get(capability, (capability,)))
                for role, functions in roles.items():
                    lines.append(f"Capability {labels} role {role}: {', '.join(functions)}")
            lines.extend(entry.get("usage_notes") or [])
            text = "\n".join(lines)
            documents.append((entry, text))
    return documents


def search_lyra_source(
    query: str, index_path: Path, limit: int = 10, *, retrieval_mode: str | None = None
) -> list[dict[str, object]]:
    from LyraTestAgent.tools.hybrid_search import rank_documents

    documents = source_documents(index_path)
    ranked = rank_documents(query, [text for _, text in documents], kind="sources", mode=retrieval_mode)
    scored = []
    for position, evidence in ranked:
        entry, _ = documents[position]
        # Module preference is only a tie-breaker after a real query match.
        score = float(evidence["score"]) - (0.10 if entry.get("module") == "LyraEditor" else 0.0)
        if score >= 0.20:
            scored.append((score, {**entry, "retrieval": {**evidence, "score": round(score, 6)}}))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in scored[: max(0, limit)]]


def augment_sources_for_testspec(
    testspec: TestSpec,
    index_path: Path,
    existing_sources: list[dict[str, Any]],
    *,
    limit: int = 20,
    per_requirement_limit: int = 5,
) -> list[dict[str, Any]]:
    """Re-retrieve source evidence after planning has exposed concrete requirements."""
    indexed_sources = _read_jsonl(index_path)
    fresh_by_key = {
        (str(source.get("symbol") or ""), str(source.get("header") or "")): source
        for source in indexed_sources
        if not _is_noise_symbol(source)
    }
    selected: dict[tuple[str, str], dict[str, Any]] = {}
    pools: list[list[tuple[str, str]]] = []
    existing_keys: list[tuple[str, str]] = []
    for source in existing_sources:
        key = (str(source.get("symbol") or ""), str(source.get("header") or ""))
        if key in fresh_by_key:
            selected[key] = {**fresh_by_key[key], "retrieval": dict(source.get("retrieval") or {})}
            existing_keys.append(key)
    requirements = [
        *((f"ARRANGE-{index}", text) for index, text in enumerate(testspec.arrange, 1)),
        *((f"ACT-{index}", text) for index, text in enumerate(testspec.act, 1)),
        *((f"ASSERT-{index}", text) for index, text in enumerate(testspec.assert_, 1)),
    ]
    if testspec.source_dependencies:
        requirements.insert(0, ("DEPENDENCIES", " ".join(testspec.source_dependencies)))
    for requirement_id, query in requirements:
        focused = search_lyra_source(query, index_path, limit=per_requirement_limit)
        if requirement_id == "DEPENDENCIES":
            exact = [source for source in indexed_sources if source.get("symbol") in testspec.source_dependencies]
            focused = [*exact, *focused]
        pool = []
        for source in focused:
            key = (str(source.get("symbol") or ""), str(source.get("header") or ""))
            if not any(key):
                continue
            if key not in selected:
                selected[key] = dict(source)
            retrieval = selected[key].get("retrieval")
            retrieval = dict(retrieval) if isinstance(retrieval, dict) else {}
            matched = [str(item) for item in retrieval.get("matched_requirements", []) or []]
            if requirement_id not in matched:
                matched.append(requirement_id)
            retrieval["matched_requirements"] = matched
            selected[key]["retrieval"] = retrieval
            if key not in pool:
                pool.append(key)
        pools.append(pool)
    # One best source per requirement before second choices or generic hits.
    # This includes late assertions and explicit symbol dependencies.
    chosen: list[tuple[str, str]] = []
    for rank in range(max((len(pool) for pool in pools), default=0)):
        for pool in pools:
            if rank < len(pool) and pool[rank] not in chosen:
                chosen.append(pool[rank])
    chosen.extend(key for key in existing_keys if key not in chosen)
    return [selected[key] for key in chosen[:max(0, limit)]]


def get_module_dependency(module_name: str, index_path: Path) -> dict[str, object] | None:
    for entry in _read_jsonl(index_path):
        if str(entry.get("module", "")).lower() == module_name.lower():
            return entry
    return None


def _read_jsonl(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    entries: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        if isinstance(value, dict):
            entries.append(value)
    return entries


def _is_noise_symbol(entry: dict[str, object]) -> bool:
    symbol = str(entry.get("symbol") or "").strip().lower()
    return symbol in {"", "used"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("query")
    parser.add_argument("--symbols", default="LyraTestAgent/indexes/lyra_symbols.jsonl")
    parser.add_argument("--dependencies", default="LyraTestAgent/indexes/module_dependencies.jsonl")
    parser.add_argument("--mode", choices=["symbol", "search", "module"], default="search")
    args = parser.parse_args()
    if args.mode == "symbol":
        result = symbol_lookup(args.query, Path(args.symbols))
    elif args.mode == "module":
        result = get_module_dependency(args.query, Path(args.dependencies))
    else:
        result = search_lyra_source(args.query, Path(args.symbols))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
