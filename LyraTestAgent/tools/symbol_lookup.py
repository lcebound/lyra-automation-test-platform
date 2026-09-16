from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.domain_terms import expand_query
from LyraTestAgent.tools.intent_analyzer import analyze_intent
from LyraTestAgent.tools.testspec import TestSpec


def symbol_lookup(symbol_name: str, index_path: Path) -> dict[str, object] | None:
    for entry in _read_jsonl(index_path):
        if str(entry.get("symbol", "")).lower() == symbol_name.lower():
            return entry
    return None


def search_lyra_source(query: str, index_path: Path, limit: int = 10) -> list[dict[str, object]]:
    intent = analyze_intent(query)
    expanded_query = " ".join([expand_query(query), *intent.source_keywords])
    tokens = _tokens(expanded_query)
    scored: list[tuple[int, dict[str, object]]] = []
    for entry in _read_jsonl(index_path):
        if _is_noise_symbol(entry):
            continue
        haystack = " ".join(str(value) for value in entry.values())
        score = len(tokens & _tokens(haystack))
        score += _symbol_relevance_boost(query.lower(), tokens, entry, intent.source_keywords)
        if score >= 3:
            enriched = dict(entry)
            enriched["retrieval"] = {
                "score": score,
                "matched_terms": sorted(token for token in tokens if token in haystack.lower())[:20],
            }
            scored.append((score, enriched))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in scored[:limit]]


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
    for source in existing_sources:
        key = (str(source.get("symbol") or ""), str(source.get("header") or ""))
        if key in fresh_by_key:
            selected[key] = dict(fresh_by_key[key])
    requirements = [
        *((f"ARRANGE-{index}", text) for index, text in enumerate(testspec.arrange, 1)),
        *((f"ACT-{index}", text) for index, text in enumerate(testspec.act, 1)),
        *((f"ASSERT-{index}", text) for index, text in enumerate(testspec.assert_, 1)),
    ]
    if testspec.source_dependencies:
        requirements.insert(0, ("DEPENDENCIES", " ".join(testspec.source_dependencies)))
    for requirement_id, query in requirements:
        for source in search_lyra_source(query, index_path, limit=per_requirement_limit):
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
    return list(selected.values())[: max(1, limit)]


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


def _default_source_references(index_path: Path, limit: int) -> list[dict[str, object]]:
    preferred = (
        "ULyraHeroComponent",
        "ULyraCharacterMovementComponent",
        "ALyraCharacter",
        "ULyraGameplayAbility_RangedWeapon",
        "ULyraWeaponInstance",
        "ULyraAbilitySystemComponent",
        "ULyraHealthComponent",
        "ULyraEquipmentManagerComponent",
    )
    entries = _read_jsonl(index_path)
    by_symbol = {str(entry.get("symbol") or ""): entry for entry in entries if not _is_noise_symbol(entry)}
    selected = [by_symbol[symbol] for symbol in preferred if symbol in by_symbol]
    if len(selected) >= limit:
        return selected[:limit]
    selected_ids = {id(entry) for entry in selected}
    for entry in entries:
        if _is_noise_symbol(entry):
            continue
        if id(entry) not in selected_ids and entry.get("symbol"):
            selected.append(entry)
        if len(selected) >= limit:
            break
    return selected


def _is_noise_symbol(entry: dict[str, object]) -> bool:
    symbol = str(entry.get("symbol") or "").strip().lower()
    return symbol in {"", "used"}


def _symbol_relevance_boost(
    query_text: str,
    tokens: set[str],
    entry: dict[str, object],
    capability_keywords: list[str],
) -> int:
    symbol = str(entry.get("symbol") or "").lower()
    header = str(entry.get("header") or "").lower()
    functions = " ".join(str(item) for item in entry.get("functions", []) or []).lower()
    keywords = " ".join(str(item) for item in entry.get("keywords", []) or []).lower()
    focused_text = " ".join([symbol, header, functions, keywords])
    score = sum(2 for token in tokens if token in focused_text)
    if str(entry.get("type") or "").upper() == "UCLASS":
        score += 1
    module = str(entry.get("module") or "").lower()
    if module == "lyragame" or "/lyragame/" in header:
        score += 3
    if module == "lyraeditor" or "/lyraeditor/" in header:
        score -= 4
    score += min(12, sum(2 for keyword in capability_keywords if keyword.lower() in focused_text))
    behavior_boosts = [
        (("jump", "跳"), ("jump", "canjump", "character", "movement", "hero"), 5),
        (("crouch", "蹲"), ("crouch", "input_crouch", "character", "movement", "hero"), 5),
        (("move", "movement", "移动", "往前", "向前"), ("move", "movement", "input_move", "character", "pawn", "hero"), 4),
        (("fire", "shoot", "开火", "射击"), ("weapon", "rangedweapon", "fire", "ability", "equipment"), 4),
        (("damage", "health", "伤害", "生命值"), ("damage", "health", "ability", "gameplay"), 4),
        (("drop", "discard", "丢弃", "扔掉"), ("unequip", "remove", "equipment", "inventory", "weapon"), 6),
        (("pickup", "pick up", "捡起", "拾取"), ("pickup", "inventory", "equipment", "item", "weapon"), 6),
    ]
    for query_terms, source_terms, boost in behavior_boosts:
        if any(term in query_text for term in query_terms) and any(term in focused_text for term in source_terms):
            score += boost
    return score


def _tokens(value: str) -> set[str]:
    stopwords = {"lyra", "cqtest", "生成", "一个", "测试", "用例"}
    return {
        token.lower()
        for token in re.findall(r"[A-Za-z0-9_\u4e00-\u9fff]+", value)
        if len(token) > 1 and token.lower() not in stopwords
    }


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
