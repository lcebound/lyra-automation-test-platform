from __future__ import annotations

import json
from pathlib import Path

from game_test_agent.reasoning import deterministic_report
from game_test_agent.reports import validate_report


def run(path: Path) -> dict[str, int]:
    fixtures = json.loads(path.read_text(encoding="utf-8"))
    passed = 0
    for fixture in fixtures:
        report = deterministic_report([{"payload": fixture["event"]}])
        validate_report(report)
        assert report["resolution"] == fixture["expected_resolution"], fixture["id"]
        assert report["conclusion_level"] == fixture["expected_conclusion_level"], fixture["id"]
        artifact_ids = {item.get("artifact_id") for item in report["evidence"]}
        assert all(set(claim["evidence_ids"]) <= artifact_ids for claim in report["claims"]), fixture["id"]
        passed += 1
    return {"passed": passed, "total": len(fixtures)}


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    print(json.dumps(run(root / "fixtures" / "known_failures.json"), sort_keys=True))
