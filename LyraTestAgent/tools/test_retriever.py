from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path

from LyraTestAgent.tools.domain_terms import expand_query
from LyraTestAgent.tools.intent_analyzer import analyze_intent
from LyraTestAgent.tools.semantic_resolver import semantic_keys


def retrieve_similar_tests(
    user_description: str,
    index_path: Path,
    limit: int = 5,
    method_index_path: Path | None = None,
    minimum_confidence: float = 0.16,
) -> list[dict[str, object]]:
    query_tokens = _token_list(expand_query(user_description))
    query_text = expand_query(user_description).lower()
    entries = _read_jsonl(index_path)
    method_entries = _read_jsonl(method_index_path) if method_index_path else []
    method_by_filter = {
        str(entry.get("run_filter") or ""): entry
        for entry in method_entries if entry.get("run_filter")
    }
    documents: list[tuple[dict[str, object], str, list[str], dict[str, object]]] = []
    for original in entries:
        entry = dict(original)
        implementation = entry.get("implementation") if isinstance(entry.get("implementation"), dict) else {}
        method = method_by_filter.get(str(implementation.get("run_filter") or entry.get("run_filter") or ""), {})
        if bool((method.get("quality") or {}).get("placeholder")):
            continue
        if method and implementation:
            entry["implementation"] = {**implementation, "method_index_id": method.get("id"), "semantic_terms": method.get("semantic_terms", [])}
        haystack = _entry_text(entry, method)
        documents.append((entry, haystack, _token_list(haystack), method))
    mapped_methods = {
        str((entry.get("implementation") or {}).get("run_filter") or "")
        for entry in entries
        if isinstance(entry.get("implementation"), dict)
    }
    for method in method_entries:
        if bool((method.get("quality") or {}).get("placeholder")):
            continue
        run_filter = str(method.get("run_filter") or "")
        if not run_filter or run_filter in mapped_methods:
            continue
        entry = {
            **method,
            "implementation": {
                "file": method.get("file") or "",
                "run_filter": run_filter,
                "line": method.get("line") or 0,
                "method_index_id": method.get("id") or "",
                "semantic_terms": method.get("semantic_terms", []),
            },
            "priority": 0,
        }
        haystack = _entry_text(entry, method)
        documents.append((entry, haystack, _token_list(haystack), method))
    if not documents or not query_tokens:
        return []

    intent = analyze_intent(user_description)
    average_length = sum(len(tokens) for _, _, tokens, _ in documents) / len(documents)
    document_frequency = Counter(token for token in set(query_tokens) for _, _, tokens, _ in documents if token in tokens)
    scored: list[tuple[float, int, int, dict[str, object]]] = []
    for entry, haystack, tokens, method in documents:
        bm25 = _bm25(query_tokens, tokens, document_frequency, len(documents), average_length)
        char_score = _char_ngram_similarity(user_description, haystack)
        entry_semantics = _entry_semantics(entry, method)
        semantic_score = len(intent.keys & entry_semantics) / max(1, len(intent.keys))
        if intent.keys and semantic_score == 0.0:
            continue
        forbidden_hits = len(set(intent.forbidden_keys) & entry_semantics)
        supporting_semantics = {"inventory" if "item_pickup" in intent.keys else ""}
        if intent.keys & {"jump", "crouch", "move_forward"}:
            supporting_semantics.add("movement")
        unrequested_semantics = entry_semantics - intent.keys - supporting_semantics
        high_impact_semantics = {
            "jump", "crouch", "move_forward", "movement", "weapon_fire", "weapon_drop",
            "item_pickup", "damage",
        }
        if unrequested_semantics & high_impact_semantics:
            continue
        confidence = 0.55 * (bm25 / (bm25 + 5.0)) + 0.20 * char_score + 0.25 * semantic_score
        confidence -= 0.30 * forbidden_hits
        confidence -= min(0.18, 0.06 * len(unrequested_semantics))
        fit_adjustment, fit_reasons = _reference_fit_adjustment(intent, haystack, method)
        confidence += fit_adjustment
        confidence = max(0.0, min(1.0, confidence))
        if confidence < minimum_confidence:
            continue
        enriched = dict(entry)
        enriched["retrieval"] = {
            "confidence": round(confidence, 4),
            "bm25": round(bm25, 4),
            "char_ngram": round(char_score, 4),
            "semantic_coverage": round(semantic_score, 4),
            "matched_semantics": sorted(intent.keys & entry_semantics),
            "forbidden_hits": sorted(set(intent.forbidden_keys) & entry_semantics),
            "unrequested_semantics": sorted(unrequested_semantics),
            "method_index_id": method.get("id") or "",
            "reference_fit_adjustment": round(fit_adjustment, 4),
            "reference_fit_reasons": fit_reasons,
        }
        scored.append((confidence, _behavior_boost(query_text, enriched), int(enriched.get("priority") or 0), enriched))
    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    implemented = [item for item in scored if item[3].get("implementation")]
    return _select_semantic_coverage(implemented, intent.keys, limit)


def _reference_fit_adjustment(intent, haystack: str, method: dict[str, object]) -> tuple[float, list[str]]:
    """Prefer references whose runtime shape matches the requested test.

    A network animation test can share the word "jump" with a local behavior
    test while teaching the generator the wrong fixture and lifecycle. Keep it
    available as fallback, but rank direct, cloneable state-oracle examples first
    unless network or animation was explicitly requested.
    """
    lowered = haystack.lower()
    adjustment = 0.0
    reasons: list[str] = []
    if not intent.explicit_network and any(
        marker in lowered for marker in ("network", "replication", "clientplayer", "serverplayer", "联机")
    ):
        adjustment -= 0.12
        reasons.append("unrequested_network")
    if not intent.explicit_animation and any(marker in lowered for marker in ("animation", "anim", "动画")):
        adjustment -= 0.08
        reasons.append("unrequested_animation")
    quality = method.get("quality") if isinstance(method.get("quality"), dict) else {}
    if quality.get("direct_assertion"):
        adjustment += 0.05
        reasons.append("direct_assertion")
    if quality.get("cloneable"):
        adjustment += 0.03
        reasons.append("cloneable")
    elif quality.get("structurally_reusable"):
        adjustment += 0.01
        reasons.append("structurally_reusable")
    return adjustment, reasons


def _select_semantic_coverage(
    scored: list[tuple[float, int, int, dict[str, object]]],
    requested_semantics: set[str],
    limit: int,
) -> list[dict[str, object]]:
    """Select strong references while reserving slots for every requested behavior."""
    if limit <= 0:
        return []
    remaining = list(scored)
    selected: list[dict[str, object]] = []
    uncovered = set(requested_semantics)
    while remaining and uncovered and len(selected) < limit:
        best = max(
            remaining,
            key=lambda item: (
                len(set((item[3].get("retrieval") or {}).get("matched_semantics", [])) & uncovered),
                float((item[3].get("retrieval") or {}).get("reference_fit_adjustment") or 0.0),
                item[0],
                item[1],
                item[2],
            ),
        )
        matched = set((best[3].get("retrieval") or {}).get("matched_semantics", []))
        if not (matched & uncovered):
            break
        selected.append(best[3])
        uncovered -= matched
        remaining.remove(best)
    for item in scored:
        if len(selected) >= limit:
            break
        if item[3] not in selected:
            selected.append(item[3])
    return selected


def _entry_text(entry: dict[str, object], method: dict[str, object]) -> str:
    values = [
        str(entry.get(field, ""))
        for field in (
            "name", "file", "type", "module", "summary", "suite", "automation_path",
            "run_filter", "map_name", "status",
        )
    ]
    values.extend(str(item) for field in ("used_classes", "tags", "target_platforms") for item in entry.get(field, []) or [])
    values.extend([str(method.get("name") or ""), str(method.get("summary") or ""), " ".join(str(item) for item in method.get("semantic_terms", []) or [])])
    return " ".join(values)


def _bm25(
    query_tokens: list[str],
    document_tokens: list[str],
    document_frequency: Counter[str],
    document_count: int,
    average_length: float,
) -> float:
    frequencies = Counter(document_tokens)
    score = 0.0
    k1, b = 1.5, 0.75
    for token in set(query_tokens):
        frequency = frequencies[token]
        if not frequency:
            continue
        df = document_frequency[token]
        inverse_frequency = math.log(1.0 + (document_count - df + 0.5) / (df + 0.5))
        denominator = frequency + k1 * (1.0 - b + b * len(document_tokens) / max(1.0, average_length))
        score += inverse_frequency * frequency * (k1 + 1.0) / denominator
    return score


def _char_ngram_similarity(left: str, right: str) -> float:
    left_grams = _char_ngrams(left)
    right_grams = _char_ngrams(right)
    return len(left_grams & right_grams) / max(1, len(left_grams | right_grams))


def _char_ngrams(value: str) -> set[str]:
    compact = re.sub(r"\s+", "", value.lower())
    return {compact[index : index + 2] for index in range(max(0, len(compact) - 1))}


def _entry_semantics(entry: dict[str, object], method: dict[str, object]) -> set[str]:
    result = {str(item) for item in method.get("semantic_terms", []) or []}
    if result:
        # Method-body semantics are stronger evidence than platform prose. A map name or
        # setup sentence such as "load fire map" must not invent an extra fire action.
        return result
    result.update(semantic_keys(_entry_text(entry, method)))
    return result


def _behavior_boost(query_text: str, entry: dict[str, object]) -> int:
    intent = analyze_intent(query_text)
    text = " ".join(
        [
            str(entry.get("name", "")),
            str(entry.get("summary", "")),
            str(entry.get("automation_path", "")),
            str(entry.get("run_filter", "")),
            " ".join(str(item) for item in entry.get("tags", []) or []),
        ]
    ).lower()
    boost = 0
    keys = intent.keys
    asks_fire = "weapon_fire" in keys
    asks_damage = "damage" in keys
    asks_crouch = "crouch" in keys
    asks_forward = "move_forward" in keys
    asks_movement = asks_forward or "movement" in keys
    if asks_crouch and any(term in text for term in ("crouch", "蹲", "蹲伏")):
        boost += 4
    if asks_forward and any(term in text for term in ("forward", "前移", "向前", "往前")):
        boost += 3
    if asks_movement and any(term in text for term in ("movement", "move", "移动", "autorun")):
        boost += 2
    if asks_fire and any(term in text for term in ("fire", "shoot", "射击", "开火")):
        boost += 2
    if asks_damage and any(term in text for term in ("damage", "health", "生命值", "扣血", "伤害")):
        boost += 3
    if asks_fire and not asks_damage and any(term in text for term in ("damage", "health", "生命值", "扣血", "伤害")):
        boost -= 4
    if asks_fire and not (asks_crouch or asks_movement) and any(term in text for term in ("pickup", "melee", "拾取", "近战")):
        boost -= 2
    if "weapon_drop" in keys and any(term in text for term in ("drop", "discard", "unequip", "丢弃", "扔掉")):
        boost += 4
    if "item_pickup" in keys and any(term in text for term in ("pickup", "pick up", "拾取", "捡起")):
        boost += 4
    return boost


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


def _default_reference_tests(index_path: Path, limit: int) -> list[dict[str, object]]:
    entries = [
        entry
        for entry in _read_jsonl(index_path)
        if entry.get("source") == "platform_test_case" and entry.get("implementation")
    ]
    entries.sort(key=lambda entry: int(entry.get("priority") or 0), reverse=True)
    return entries[:limit]


def _tokens(value: str) -> set[str]:
    return set(_token_list(value))


def _token_list(value: str) -> list[str]:
    stopwords = {"lyra", "cqtest", "生成", "一个", "测试", "用例"}
    tokens: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", value):
        lowered_raw = raw.lower()
        if lowered_raw in stopwords:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", raw):
            tokens.extend(raw[index : index + 2] for index in range(max(1, len(raw) - 1)))
        else:
            pieces = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw).replace("_", " ").split()
            tokens.extend(piece.lower() for piece in pieces if len(piece) > 1 and piece.lower() not in stopwords)
    return tokens


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("query")
    parser.add_argument("--index", default="LyraTestAgent/indexes/existing_tests.jsonl")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    print(json.dumps(retrieve_similar_tests(args.query, Path(args.index), args.limit), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
