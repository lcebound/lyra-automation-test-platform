from __future__ import annotations

import json
import unittest
from pathlib import Path

from LyraTestAgent.tools.intent_analyzer import analyze_intent


class GoldenRequirementTests(unittest.TestCase):
    def test_intent_parser_matches_golden_semantics(self) -> None:
        cases = json.loads(
            (Path(__file__).with_name("golden_requirements.json")).read_text(encoding="utf-8")
        )
        failures: list[str] = []
        for case in cases:
            intent = analyze_intent(case["request"])
            if not set(case.get("required", [])) <= intent.keys:
                failures.append(f"missing required: {case['request']} -> {sorted(intent.keys)}")
            if set(case.get("forbidden", [])) != set(intent.forbidden_keys):
                failures.append(f"forbidden mismatch: {case['request']} -> {intent.forbidden_keys}")
            for key, count in case.get("counts", {}).items():
                if intent.count_for(key) != count:
                    failures.append(f"count mismatch: {case['request']} {key}={intent.count_for(key)}")
            if case.get("order") and list(intent.ordered_keys) != case["order"]:
                failures.append(f"order mismatch: {case['request']} -> {intent.ordered_keys}")
            if case.get("concurrent"):
                expected = tuple(case["concurrent"])
                if not intent.concurrent_groups or intent.concurrent_groups[0] != expected:
                    failures.append(f"concurrency mismatch: {case['request']} -> {intent.concurrent_groups}")
            if case.get("network") is True and not intent.explicit_network:
                failures.append(f"network missing: {case['request']}")
            if case.get("enables"):
                graph = intent.action_graph()
                capability_by_node = {node["id"]: node["capability"] for node in graph["nodes"]}
                actual = {
                    (capability_by_node[edge["from"]], capability_by_node[edge["to"]])
                    for edge in graph["edges"]
                    if edge["type"] == "enables"
                }
                for pair in case["enables"]:
                    if tuple(pair) not in actual:
                        failures.append(f"causal edge missing: {case['request']} -> {actual}")
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
