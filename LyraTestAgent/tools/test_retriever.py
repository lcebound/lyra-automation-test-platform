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
    *,
    retrieval_mode: str | None = None,
) -> list[dict[str, object]]:
    documents = build_test_documents(index_path, method_index_path)
    from LyraTestAgent.tools.hybrid_search import rank_documents

    ranked = rank_documents(user_description, [text for _, text, _, _ in documents], kind="tests", mode=retrieval_mode)
    intent = analyze_intent(user_description)
    scored = []
    for position, evidence in ranked:
        entry, haystack, _, method = documents[position]
        semantics = _entry_semantics(entry, method)
        matched = intent.keys & semantics
        forbidden = set(intent.forbidden_keys) & semantics
        # Retrieval may expose partial references; execution still requires ImplementationSpec.
        # Explicit prohibitions remain a gate, unlike merely unrequested behavior.
        if forbidden:
            continue
        extra = semantics - intent.keys - ({"movement"} if intent.keys & {"jump", "crouch", "move_forward"} else set())
        if "item_pickup" in intent.keys:
            extra.discard("inventory")
        if not intent.keys:
            # Failure to recognize a paraphrase is not evidence of extra behavior.
            extra = set()
        fit, reasons = _reference_fit_adjustment(intent, haystack, method)
        confidence = min(
            1.0,
            max(
                0.0,
                float(evidence["score"])
                + fit
                + 0.10 * len(matched) / max(1, len(intent.keys))
                - min(0.12, 0.03 * len(extra)),
            ),
        )
        if confidence < minimum_confidence:
            continue
        enriched = dict(entry)
        enriched["retrieval"] = {
            **evidence,
            "confidence": round(confidence, 4),
            "semantic_coverage": len(matched) / max(1, len(intent.keys)),
            "matched_semantics": sorted(matched),
            "forbidden_hits": sorted(forbidden),
            "unrequested_semantics": sorted(extra),
            "reference_semantics": sorted(semantics),
            "method_index_id": method.get("id", ""),
            "reference_fit_adjustment": fit,
            "reference_fit_reasons": reasons,
            "reuse_policy": "partial_reference_requires_implementation_spec",
        }
        if enriched.get("implementation"):
            scored.append(
                (
                    confidence,
                    _behavior_boost(expand_query(user_description).lower(), enriched),
                    int(enriched.get("priority") or 0),
                    enriched,
                )
            )
    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    # Reserve missing behavior coverage without replacing the highest-ranked reference.
    if not scored or limit <= 0:
        return []
    first = scored[0][3]
    covered = set(first["retrieval"]["matched_semantics"])
    return [first, *_select_semantic_coverage(scored[1:], intent.keys - covered, limit - 1)]


def build_test_documents(index_path: Path, method_index_path: Path | None = None):
    """Build identical method-level documents for indexing and serving."""
    entries = _read_jsonl(index_path)
    method_entries = _read_jsonl(method_index_path) if method_index_path else []
    method_by_filter = {
        str(entry.get("run_filter") or ""): entry for entry in method_entries if entry.get("run_filter")
    }
    documents: list[tuple[dict[str, object], str, list[str], dict[str, object]]] = []
    for original in entries:
        entry = dict(original)
        implementation = entry.get("implementation") if isinstance(entry.get("implementation"), dict) else {}
        method = method_by_filter.get(str(implementation.get("run_filter") or entry.get("run_filter") or ""), {})
        if bool((method.get("quality") or {}).get("placeholder")):
            continue
        if not implementation and not method:
            continue
        if not implementation:
            implementation = {
                "file": method.get("file", ""),
                "run_filter": method.get("run_filter", ""),
                "line": method.get("line", 0),
            }
            entry["implementation"] = implementation
        if method and implementation:
            entry["implementation"] = {
                **implementation,
                "method_index_id": method.get("id"),
                "semantic_terms": method.get("semantic_terms", []),
            }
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
    # A method may be attached to several platform cases; do not spend multiple top-k slots on it.
    unique = {}
    for entry, haystack, tokens, method in documents:
        key = str(
            (entry.get("implementation") or {}).get("run_filter")
            or entry.get("run_filter")
            or entry.get("id")
            or haystack
        )
        if key not in unique:
            unique[key] = (entry, haystack, tokens, method)
        else:
            previous = unique[key]
            text = previous[1] + " " + haystack
            unique[key] = (previous[0], text, _token_list(text), previous[3])
    return list(unique.values())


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
    def readable(value: object) -> str:
        return re.sub(r"[_:.]+", " ", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value)))

    ir = method.get("test_ir") or {}
    body = str(method.get("body") or "")
    method_calls = (ir.get("method") or {}).get("calls") or re.findall(r"\b([A-Za-z_]\w*)\s*\(", body)
    setup = ir.get("setup") or {}
    # Put a readable, code-grounded description before metadata and long C++ bodies.
    # These fields are derived from the corpus only, never from evaluation query labels.
    values = [
        "Test: " + readable(method.get("name") or entry.get("name") or entry.get("run_filter") or ""),
        "Summary: " + readable(method.get("summary") or entry.get("summary") or ""),
        "Assertions and messages: " + " ".join(re.findall(r'"([^"\n]{3,300})"', body)[:20]),
        "Calls: " + ", ".join(readable(call) for call in dict.fromkeys(method_calls)),
        "Fixture: " + readable(method.get("base_fixture") or ""),
        "Setup calls: " + ", ".join(readable(call) for call in setup.get("calls", [])),
        "Semantics: " + " ".join(str(item) for item in method.get("semantic_terms", [])),
        str(entry.get("summary") or ""),
        body,
        str(setup.get("text") or ""),
    ]
    values.extend(
        str(entry.get(field, ""))
        for field in (
            "name",
            "file",
            "type",
            "module",
            "summary",
            "suite",
            "automation_path",
            "run_filter",
            "map_name",
            "status",
        )
    )
    values.extend(
        str(item) for field in ("used_classes", "tags", "target_platforms") for item in entry.get(field, []) or []
    )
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


def _entry_semantics(entry: dict[str, object], method: dict[str, object]) -> set[str]:
    result = {str(item) for item in method.get("semantic_terms", []) or []}
    if "semantic_terms" in method:
        # Method-body semantics are stronger evidence than platform prose. A map name or
        # setup sentence such as "load fire map" must not invent an extra fire action.
        # An explicitly empty annotation means unknown; prose like "不跳过死亡状态"
        # must not turn a death-state test into a jump reference.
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
    if (
        asks_fire
        and not (asks_crouch or asks_movement)
        and any(term in text for term in ("pickup", "melee", "拾取", "近战"))
    ):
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


def _token_list(value: str) -> list[str]:
    stopwords = {
        "lyra",
        "cqtest",
        "生成",
        "一个",
        "测试",
        "用例",
        "验证",
        "检查",
        "确认",
        "确保",
        "系统",
        "复制",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "at",
        "is",
        "are",
        "be",
        "by",
        "for",
        "with",
        "from",
        "then",
        "test",
        "tests",
        "check",
        "verify",
        "should",
        "must",
        "that",
        "this",
        "it",
        "its",
        "an",
        "as",
        "after",
        "before",
    }
    tokens: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", value):
        lowered_raw = raw.lower()
        if lowered_raw in stopwords:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", raw):
            tokens.extend(
                raw[index : index + 2]
                for index in range(max(1, len(raw) - 1))
                if raw[index : index + 2] not in stopwords
            )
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
