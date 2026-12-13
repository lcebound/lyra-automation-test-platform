from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.implementation_plan import build_implementation_plan
from LyraTestAgent.tools.symbol_lookup import augment_sources_for_testspec, search_lyra_source
from LyraTestAgent.tools.test_retriever import retrieve_similar_tests
from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.capability_assets import retrieve_capability_assets


def evaluate_grounding_cases(
    *,
    cases: list[dict[str, Any]],
    project_root: Path,
    platform_index: Path,
    method_index: Path,
    symbol_index: Path,
) -> dict[str, Any]:
    method_quality = {
        str(item.get("run_filter") or ""): item.get("quality") or {} for item in _read_jsonl(method_index)
    }
    results = [
        _evaluate_case(
            case,
            project_root=project_root,
            platform_index=platform_index,
            method_index=method_index,
            symbol_index=symbol_index,
            method_quality=method_quality,
        )
        for case in cases
    ]
    passed = sum(bool(item["passed"]) for item in results)
    executable = sum(item["plan"]["strict_ready"] for item in results)
    return {
        "summary": {
            "case_count": len(results),
            "passed": passed,
            "failed": len(results) - passed,
            "pass_rate": round(passed / max(1, len(results)), 4),
            "strict_executable_count": executable,
            "strict_executable_rate": round(executable / max(1, len(results)), 4),
            "build_verified_count": 0,
            "runtime_verified_count": 0,
        },
        "cases": results,
    }


def _evaluate_case(
    case: dict[str, Any],
    *,
    project_root: Path,
    platform_index: Path,
    method_index: Path,
    symbol_index: Path,
    method_quality: dict[str, Any],
) -> dict[str, Any]:
    request = str(case.get("request") or "")
    testspec = TestSpec.from_dict(case.get("testspec") if isinstance(case.get("testspec"), dict) else {})
    references = retrieve_similar_tests(
        request,
        platform_index,
        limit=int(case.get("reference_limit") or 5),
        method_index_path=method_index,
        minimum_confidence=float(case.get("minimum_confidence") or 0.01),
    )
    sources = search_lyra_source(request, symbol_index, limit=8)
    sources = augment_sources_for_testspec(testspec, symbol_index, sources, limit=20)
    assets = retrieve_capability_assets(request, project_root, method_index, similar_tests=references, include_fixtures=False)
    plan = build_implementation_plan(testspec, project_root, references, sources, assets)

    retrieved_semantics = {
        str(value)
        for reference in references
        for value in (reference.get("retrieval") or {}).get("matched_semantics", [])
    }
    expected = {str(value) for value in case.get("expected_retrieval_semantics", []) or []}
    forbidden_hits = sorted(
        {
            str(value)
            for reference in references
            for value in (reference.get("retrieval") or {}).get("forbidden_hits", [])
        }
    )
    placeholder_methods = sorted(
        {
            str((reference.get("implementation") or {}).get("run_filter") or "")
            for reference in references
            if bool(
                method_quality.get(str((reference.get("implementation") or {}).get("run_filter") or ""), {}).get(
                    "placeholder"
                )
            )
        }
    )
    blocker_text = "\n".join(plan.blockers)
    forbidden_blockers = [
        str(fragment) for fragment in case.get("forbidden_blocker_fragments", []) or [] if str(fragment) in blocker_text
    ]
    allowed_statuses = {str(value) for value in case.get("allowed_plan_statuses", ["draft", "executable"]) or []}
    failures: list[str] = []
    missing = sorted(expected - retrieved_semantics)
    if missing:
        failures.append("missing retrieval semantics: " + ", ".join(missing))
    if forbidden_hits:
        failures.append("retrieved forbidden semantics: " + ", ".join(forbidden_hits))
    if placeholder_methods:
        failures.append("retrieved placeholder methods: " + ", ".join(placeholder_methods))
    if plan.status not in allowed_statuses:
        failures.append(f"unexpected plan status: {plan.status}")
    if forbidden_blockers:
        failures.append("forbidden blocker fragments: " + ", ".join(forbidden_blockers))
    return {
        "id": str(case.get("id") or "unnamed"),
        "passed": not failures,
        "failures": failures,
        "retrieval": {
            "expected_semantics": sorted(expected),
            "retrieved_semantics": sorted(retrieved_semantics),
            "reference_methods": [
                str((reference.get("implementation") or {}).get("run_filter") or "") for reference in references
            ],
            "forbidden_hits": forbidden_hits,
            "placeholder_methods": placeholder_methods,
        },
        "source_count": len(sources),
        "capability_asset_count": len(assets.get("candidates") or []),
        "fixture_selection": plan.fixture_selection,
        "plan": {
            "status": plan.status,
            "strict_ready": plan.ready and plan.implementation_spec.get("coverage", 0.0) >= 1.0 and not plan.blockers,
            "coverage": plan.implementation_spec.get("coverage", 0.0),
            "execution_graph_coverage": plan.plan_verification.get("coverage", 0.0),
            "verification_issues": plan.plan_verification.get("issues", []),
            "blockers": plan.blockers,
            "requirement_bindings": [
                {
                    key: binding.get(key)
                    for key in (
                        "requirement_id",
                        "phase",
                        "status",
                        "binding_kind",
                        "functions",
                        "reference_method",
                        "api_bindings",
                    )
                }
                for binding in plan.implementation_spec.get("bindings", [])
            ],
        },
    }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        value
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()
        if line.strip()
        for value in [json.loads(line)]
        if isinstance(value, dict)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate grounded retrieval and planning without calling an LLM.")
    parser.add_argument("--cases", default="LyraTestAgent/evals/grounding_cases.json")
    parser.add_argument("--config", default="LyraTestAgent/config/lyra_paths.json")
    parser.add_argument("--output", default="LyraTestAgent/artifacts/grounding_evaluation.json")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    report = evaluate_grounding_cases(
        cases=cases,
        project_root=Path(config["project_root"]),
        platform_index=Path("LyraTestAgent/indexes/platform_test_cases.jsonl"),
        method_index=Path("LyraTestAgent/indexes/cqtest_methods.jsonl"),
        symbol_index=Path("LyraTestAgent/indexes/lyra_symbols.jsonl"),
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
