from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from LyraTestAgent.tools.capability_registry import BehaviorCapability
from LyraTestAgent.tools.capability_registry import CapabilityRegistry
from LyraTestAgent.tools.capability_registry import DEFAULT_CAPABILITY_REGISTRY


BehaviorAtom = BehaviorCapability


@dataclass(frozen=True)
class IntentAnalysis:
    atoms: tuple[BehaviorCapability, ...]
    explicit_damage: bool
    explicit_animation: bool
    explicit_network: bool
    forbidden_keys: tuple[str, ...] = ()
    counts: tuple[tuple[str, int], ...] = ()
    ordered_keys: tuple[str, ...] = ()
    concurrent_groups: tuple[tuple[str, ...], ...] = ()
    condition_keys: tuple[str, ...] = ()

    @property
    def keys(self) -> set[str]:
        return {atom.key for atom in self.atoms}

    @property
    def source_keywords(self) -> list[str]:
        return _dedupe([keyword for atom in self.atoms for keyword in atom.source_keywords])

    @property
    def retrieval_terms(self) -> list[str]:
        return _dedupe([term for atom in self.atoms for term in atom.retrieval_terms])

    def count_for(self, key: str) -> int | None:
        return dict(self.counts).get(key)

    def action_graph(self) -> dict[str, Any]:
        counts = dict(self.counts)
        nodes = [
            {
                "id": f"action_{index + 1}",
                "capability": atom.key,
                "label": atom.label,
                "count": counts.get(atom.key, 1),
                "preconditions": list(atom.preconditions),
                "effects": list(atom.effects),
                "resource_kinds": list(atom.resource_kinds),
                "implementation_status": atom.implementation_status,
                "implementation_notes": list(atom.implementation_notes),
            }
            for index, atom in enumerate(self.atoms)
        ]
        node_by_key = {node["capability"]: node["id"] for node in nodes}
        order_edges = [
            {"from": node_by_key[left], "to": node_by_key[right], "type": "before"}
            for left, right in zip(self.ordered_keys, self.ordered_keys[1:])
            if left in node_by_key and right in node_by_key
        ]
        causal_edges: list[dict[str, Any]] = []
        produced: set[str] = set()
        external_preconditions: dict[str, list[str]] = {}
        for node in nodes:
            missing = [item for item in node["preconditions"] if item not in produced]
            if missing:
                external_preconditions[node["id"]] = missing
            for earlier in nodes:
                if earlier["id"] == node["id"]:
                    break
                satisfied = sorted(set(earlier["effects"]) & set(node["preconditions"]))
                if satisfied:
                    causal_edges.append(
                        {
                            "from": earlier["id"],
                            "to": node["id"],
                            "type": "enables",
                            "conditions": satisfied,
                        }
                    )
                    external_preconditions[node["id"]] = [
                        item for item in external_preconditions.get(node["id"], []) if item not in satisfied
                    ]
            produced.update(node["effects"])
        return {
            "nodes": nodes,
            "edges": [*order_edges, *causal_edges],
            "concurrent_groups": [
                [node_by_key[key] for key in group if key in node_by_key] for group in self.concurrent_groups
            ],
            "forbidden_capabilities": list(self.forbidden_keys),
            "conditional_capabilities": list(self.condition_keys),
            "external_preconditions": {
                key: value for key, value in external_preconditions.items() if value
            },
        }


def analyze_intent(
    user_description: str,
    registry: CapabilityRegistry = DEFAULT_CAPABILITY_REGISTRY,
) -> IntentAnalysis:
    text = _normalize(user_description)
    matched: list[tuple[int, BehaviorCapability]] = []
    forbidden: list[str] = []
    conditional: list[str] = []
    counts: list[tuple[str, int]] = []
    for capability in registry.all():
        occurrences = [(position, term) for term in capability.match_terms for position in _term_positions(text, term.lower())]
        if not occurrences:
            continue
        positive_positions = [position for position, _ in occurrences if not _is_negated_at(text, position)]
        if any(_is_condition_at(text, position, term) for position, term in occurrences):
            conditional.append(capability.key)
        if positive_positions:
            matched.append((min(positive_positions), capability))
            count = _extract_count_near(text, capability.match_terms)
            if count is not None:
                counts.append((capability.key, count))
        elif capability.key not in conditional:
            forbidden.append(capability.key)

    matched.sort(key=lambda item: item[0])
    atoms = [atom for _, atom in matched]
    keys = {atom.key for atom in atoms}
    if "move_forward" in keys:
        atoms = [atom for atom in atoms if atom.key != "movement"]

    ordered_keys = tuple(atom.key for atom in atoms)
    explicit_damage = "damage" in {atom.key for atom in atoms} and "damage" not in forbidden
    explicit_animation = _matches(text, ("动画", "animation", "anim"))
    explicit_network = _matches(text, ("联机", "网络", "客户端", "服务端", "server", "client", "network", "replication"))
    concurrent_groups: tuple[tuple[str, ...], ...] = ()
    if len(ordered_keys) > 1 and any(marker in text for marker in ("一边", "同时", "while ", "at the same time")):
        concurrent_groups = (ordered_keys,)
    return IntentAnalysis(
        tuple(atoms), explicit_damage, explicit_animation, explicit_network,
        tuple(dict.fromkeys(forbidden)), tuple(counts), ordered_keys, concurrent_groups,
        tuple(dict.fromkeys(conditional)),
    )


def _matches(text: str, terms: tuple[str, ...]) -> bool:
    return any(term.lower() in text for term in terms)


def _is_negated_at(text: str, position: int) -> bool:
    prefix = text[max(0, position - 16) : position]
    return bool(
        re.search(
            r"(?:不能|无法|不可|未能|不允许|不要|无需|不需要|不验证|不检查|禁止|不)"
            r"(?:再|重新|自动|去|进行|造成|产生|验证|检查|包含|触发|涉及|发生|计算)*$",
            prefix,
        )
        or re.search(
            r"(?:not|without|do not|does not|must not)\s+"
            r"(?:(?:re-?|again|cause|verify|check|trigger|apply)\s+)*$",
            prefix,
        )
    )


def _is_condition_at(text: str, position: int, term: str) -> bool:
    if not _is_negated_at(text, position):
        return False
    suffix = text[position + len(term):]
    return bool(re.match(r"\s*(?:时|的时候|的情况下|时会|when\b)", suffix))


def _extract_count_near(text: str, terms: tuple[str, ...]) -> int | None:
    chinese = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    for term in sorted(terms, key=len, reverse=True):
        pattern = re.search(re.escape(term.lower()) + r"\s*(\d+|[一二两三四五六七八九十])\s*(?:次|下|遍|times?)", text)
        if pattern:
            raw = pattern.group(1)
            return int(raw) if raw.isdigit() else chinese.get(raw)
    return None


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower()).strip()


def _term_positions(text: str, term: str) -> list[int]:
    if re.fullmatch(r"[a-z0-9_ ]+", term):
        pattern = r"(?<![a-z0-9_])" + re.escape(term).replace(r"\ ", r"\s+") + r"(?![a-z0-9_])"
        return [match.start() for match in re.finditer(pattern, text, flags=re.I)]
    return [match.start() for match in re.finditer(re.escape(term), text, flags=re.I)]


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in values if item))
