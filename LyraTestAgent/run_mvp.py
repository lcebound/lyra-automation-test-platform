from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from typing import Callable

ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parent
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from LyraTestAgent.tools.build_existing_tests_index import build_cqtest_implementation_index
from LyraTestAgent.tools.build_existing_tests_index import build_cqtest_method_index
from LyraTestAgent.tools.build_existing_tests_index import build_execution_controller_index
from LyraTestAgent.tools.build_existing_tests_index import build_platform_case_index
from LyraTestAgent.tools.build_existing_tests_index import attach_implementations
from LyraTestAgent.tools.build_existing_tests_index import write_jsonl as write_tests_jsonl
from LyraTestAgent.tools.build_lyra_symbols_index import build_symbol_index
from LyraTestAgent.tools.build_lyra_symbols_index import ensure_symbol_indexes_fresh
from LyraTestAgent.tools.build_lyra_symbols_index import write_jsonl as write_symbols_jsonl
from LyraTestAgent.tools.capability_audit import audit_capabilities
from LyraTestAgent.tools.capability_audit import write_capability_audit
from LyraTestAgent.tools.cqtest_generator import generate_cqtest_patch
from LyraTestAgent.tools.exploration import begin_exploration
from LyraTestAgent.tools.implementation_plan import (
    EXPLORATORY_MODE,
    PLAN_READY,
    build_implementation_plan,
    promote_plan_with_bindings,
)
from LyraTestAgent.tools.implementation_spec import ImplementationSpec
from LyraTestAgent.tools.implementation_spec import first_test_method
from LyraTestAgent.tools.execution_plan import added_text_from_patch
from LyraTestAgent.tools.llm_cqtest_generator import generate_cqtest_with_llm
from LyraTestAgent.tools.execution_workspace import cleanup_finished_workspaces, mark_execution_workspace, prepare_execution_workspace
from LyraTestAgent.tools.llm_client import has_llm_config
from LyraTestAgent.tools.patch_guard import patch_guard
from LyraTestAgent.tools.repair_from_log import repair_patch_from_log
from LyraTestAgent.tools.report_generator import generate_report
from LyraTestAgent.tools.report_generator import render_report
from LyraTestAgent.tools.symbol_lookup import search_lyra_source
from LyraTestAgent.tools.symbol_lookup import augment_sources_for_testspec
from LyraTestAgent.tools.test_retriever import retrieve_similar_tests
from LyraTestAgent.tools.testspec_generator import generate_testspec
from LyraTestAgent.tools.ue_build import run_unreal_build
from LyraTestAgent.tools.ue_build import assess_build_scope
from LyraTestAgent.tools.ue_log_parser import parse_unreal_log
from LyraTestAgent.tools.ue_test_runner import run_automation_test
from LyraTestAgent.tools.ue_test_runner import run_automation_discovery
from LyraTestAgent.tools.verification import assess_execution_verification, build_mutation_plan


class MvpError(RuntimeError):
    pass


def run_mvp(args: argparse.Namespace) -> dict[str, Any]:
    config_path = ROOT / "config" / "lyra_paths.json"
    config = _read_json(config_path)
    project_root = Path(config["project_root"])
    platform_db_path = Path(args.platform_db)
    if not platform_db_path.is_absolute():
        platform_db_path = WORKSPACE / platform_db_path
    if not project_root.exists():
        raise MvpError(f"Lyra project root does not exist: {project_root}")
    if not os.getenv("DATABASE_URL", "").strip() and not platform_db_path.exists():
        raise MvpError(
            f"Neither DATABASE_URL nor the fallback platform database exists: {platform_db_path}"
        )

    if args.build_indexes:
        _build_indexes(project_root, platform_db_path)

    platform_index = ROOT / "indexes" / "platform_test_cases.jsonl"
    cqtest_index = ROOT / "indexes" / "cqtest_implementations.jsonl"
    controllers_index = ROOT / "indexes" / "execution_controllers.jsonl"
    methods_index = ROOT / "indexes" / "cqtest_methods.jsonl"
    symbols_index = ROOT / "indexes" / "lyra_symbols.jsonl"
    dependencies_index = ROOT / "indexes" / "module_dependencies.jsonl"
    ensure_symbol_indexes_fresh(project_root, symbols_index, dependencies_index)
    _require_non_empty(platform_index, "platform test cases index")
    _require_non_empty(cqtest_index, "CQTest implementations index")
    _require_non_empty(controllers_index, "execution controllers index")
    _require_platform_cases(platform_index)
    _require_non_empty(symbols_index, "Lyra symbols index")
    _require_non_empty(dependencies_index, "module dependencies index")

    similar_tests = retrieve_similar_tests(
        args.request,
        platform_index,
        limit=args.similar_limit,
        method_index_path=methods_index if methods_index.exists() else None,
    )
    related_sources = search_lyra_source(args.request, symbols_index, limit=args.source_limit)
    if not related_sources:
        raise MvpError("No related Lyra symbols found. Refusing to generate an ungrounded test.")

    llm_config = _llm_config_from_args(args)
    testspec = generate_testspec(args.request, similar_tests, related_sources, llm_config=llm_config)
    related_sources = augment_sources_for_testspec(
        testspec,
        symbols_index,
        related_sources,
        limit=max(args.source_limit, 20),
    )
    from LyraTestAgent.tools.capability_assets import retrieve_capability_assets

    asset_search = retrieve_capability_assets(args.request, project_root, methods_index, similar_tests=similar_tests, include_fixtures=False)
    implementation_plan = build_implementation_plan(testspec, project_root, similar_tests, related_sources, asset_search)
    if implementation_plan.fixture_selection.get("status") == "capability_gap":
        raise MvpError(implementation_plan.summary)
    if implementation_plan.ready and not implementation_plan.requires_synthesis:
        generated = generate_cqtest_patch(
            testspec,
            project_root,
            related_sources,
            similar_tests,
            ImplementationSpec.from_dict(implementation_plan.implementation_spec),
        )
    elif has_llm_config(llm_config):
        if implementation_plan.mode == EXPLORATORY_MODE:
            implementation_plan = begin_exploration(implementation_plan, session_id=_safe_name(testspec.test_name))
        generated, llm_implementation_spec = generate_cqtest_with_llm(
            testspec=testspec,
            project_root=project_root,
            related_sources=related_sources,
            similar_tests=similar_tests,
            llm_config=llm_config,
            implementation_plan=implementation_plan.to_dict(),
        )
        implementation_plan = promote_plan_with_bindings(implementation_plan, llm_implementation_spec)
        if implementation_plan.planning_status != PLAN_READY:
            raise MvpError("Exploration did not close all implementation evidence gaps.")
    else:
        raise MvpError(
            f"ImplementationPlan {implementation_plan.planning_status}: "
            + "；".join(implementation_plan.blockers)
        )

    patch_dir = ROOT / "generated" / "patches"
    patch_dir.mkdir(parents=True, exist_ok=True)
    patch_path = patch_dir / f"{_safe_name(testspec.test_name)}.patch"
    patch_path.write_text(generated.patch, encoding="utf-8")

    guard = patch_guard(generated.patch, dependency_fix=False)
    if guard["status"] != "pass":
        raise MvpError("PatchGuard failed: " + json.dumps(guard["errors"], ensure_ascii=False))

    execution_workspace = None
    effective_config_path = config_path
    should_build = args.execute_build or args.execute_test
    if should_build:
        execution_workspace = prepare_execution_workspace(
            config_path,
            generated.patch,
            ROOT / "generated" / "execution_workspaces",
        )
        effective_config_path = execution_workspace.config_path
    target_module_build = run_unreal_build(
        effective_config_path,
        execute=should_build,
        module=testspec.target_module if should_build else None,
    )
    if args.execute_test and target_module_build.get("passed") is True:
        build = run_unreal_build(effective_config_path, execute=True)
    else:
        build = target_module_build
    build_scope = assess_build_scope(
        target_module_build,
        build,
        generated.test_file,
        testspec.target_module,
    )
    discovery: dict[str, Any]
    if should_build and build.get("passed") is not True:
        discovery = {"executed": False, "status": "skipped", "found": None, "reason": "Build failed."}
        test = {
            "executed": False,
            "passed": None,
            "status": "skipped",
            "reason": "Isolated build failed; discovery and execution were skipped.",
        }
    else:
        discovery = run_automation_discovery(
            effective_config_path,
            testspec.test_name,
            execute=args.execute_test,
            patch_text=generated.patch,
        )
        if args.execute_test and discovery.get("status") != "found":
            test = {
                "executed": False,
                "passed": None,
                "status": "skipped",
                "reason": "Automation discovery did not find the generated test.",
            }
        else:
            test = run_automation_test(
                effective_config_path,
                testspec.test_name,
                execute=args.execute_test,
                patch_text=generated.patch,
                similar_tests=similar_tests,
                execute_required_runner=not args.plan_required_runner_only,
            )
    diagnosis = _diagnose_execution(build, test)
    def rerun_patch(repaired_patch: str, attempt: int) -> dict[str, Any]:
        workspace = prepare_execution_workspace(
            config_path,
            repaired_patch,
            ROOT / "generated" / "execution_workspaces",
        )
        target_build = run_unreal_build(workspace.config_path, execute=True, module=testspec.target_module)
        next_build = (
            run_unreal_build(workspace.config_path, execute=True)
            if args.execute_test and target_build.get("passed") is True
            else target_build
        )
        next_build_scope = assess_build_scope(
            target_build,
            next_build,
            generated.test_file,
            testspec.target_module,
        )
        if next_build.get("passed") is not True:
            return {
                "workspace": workspace.to_dict(),
                "target_module_build": target_build,
                "build": next_build,
                "build_scope": next_build_scope,
                "discovery": {"executed": False, "status": "skipped", "found": None},
                "test": {"executed": False, "status": "skipped", "passed": None},
            }
        next_discovery = run_automation_discovery(
            workspace.config_path,
            testspec.test_name,
            execute=args.execute_test,
            patch_text=repaired_patch,
        )
        if args.execute_test and next_discovery.get("status") != "found":
            next_test = {"executed": False, "status": "skipped", "passed": None}
        else:
            next_test = run_automation_test(
                workspace.config_path,
                testspec.test_name,
                execute=args.execute_test,
                patch_text=repaired_patch,
                similar_tests=similar_tests,
                execute_required_runner=not args.plan_required_runner_only,
            )
        return {
            "workspace": workspace.to_dict(),
            "target_module_build": target_build,
            "build": next_build,
            "build_scope": next_build_scope,
            "discovery": next_discovery,
            "test": next_test,
        }

    repair = _run_repair_if_requested(
        args=args,
        patch_text=generated.patch,
        patch_path=patch_path,
        build=build,
        test=test,
        symbols_index=symbols_index,
        cqtest_index=cqtest_index,
        rerun_patch=rerun_patch if args.repair_on_failure else None,
    )
    if isinstance(repair.get("final_execution"), dict):
        final_execution = repair["final_execution"]
        build = final_execution.get("build", build)
        discovery = final_execution.get("discovery", discovery)
        test = final_execution.get("test", test)
        diagnosis = _diagnose_execution(build, test)
    final_patch_text = repair.get("patch_text") or generated.patch
    final_guard = patch_guard(str(final_patch_text), dependency_fix=False)
    if final_guard["status"] != "pass":
        raise MvpError("Final patch failed PatchGuard: " + json.dumps(final_guard["errors"], ensure_ascii=False))

    quality = _quality_gate(testspec, str(final_patch_text), implementation_plan.implementation_spec)
    quality["trace_review"] = generated.trace_review
    quality["semantic_trace_coverage"] = generated.trace_review.get("semantic_trace_coverage", 0.0)
    quality["oracle_coverage"] = generated.trace_review.get("oracle_coverage", 0.0)
    quality["requirement_coverage"] = min(
        float(quality.get("requirement_coverage") or 0.0),
        float(generated.trace_review.get("semantic_trace_coverage") or 0.0),
        float(generated.trace_review.get("oracle_coverage") or 0.0),
    )
    execution = {
        "target_module_build": target_module_build,
        "build": build,
        "build_scope": build_scope,
        "discovery": discovery,
        "test": test,
        "mutation": build_mutation_plan(testspec),
    }
    requested_platforms = list(getattr(args, "target_platform", []) or [])
    if not requested_platforms:
        configured_platform = str(config.get("default_platform") or "Win64").lower()
        requested_platforms = ["android" if "android" in configured_platform else "windows"]
    verification = assess_execution_verification(execution, requested_platforms)
    execution["verification"] = verification
    quality["verification"] = verification
    if not verification["runtime_verified"]:
        quality["issues"].append(
            "执行验证：尚未通过真实 Automation Test，当前产物只能视为未验证草稿。"
        )
    if verification["unverified_platforms"]:
        quality["issues"].append(
            "执行验证：以下目标平台尚未验证：" + "、".join(verification["unverified_platforms"])
        )
    if not verification["mutation_verified"]:
        quality["issues"].append("执行验证：尚未通过 mutation 验证，不能证明测试能捕获目标回归。")
    payload = {
        "status": "completed" if verification["runtime_verified"] else "completed_unverified",
        "task": args.request,
        "testspec": testspec.to_dict(),
        "grounding": {
            "similar_tests": similar_tests,
            "related_sources": related_sources,
            "generation_mode": "llm" if has_llm_config(llm_config) else "local_planner",
            "llm_provider": llm_config.get("provider") or "",
            "llm_model": llm_config.get("model") or "",
        },
        "execution": execution,
        "implementation_plan": implementation_plan.to_dict(),
        "diagnosis": diagnosis,
        "repair": {
            key: value
            for key, value in repair.items()
            if key != "patch_text"
        },
        "safety": final_guard,
        "quality": quality,
        "artifacts": {
            "patch": str(patch_path),
            "test_file": generated.test_file,
        },
    }
    if execution_workspace is not None:
        payload["artifacts"]["execution_workspace"] = execution_workspace.to_dict()
    if repair.get("repaired_patch"):
        payload["artifacts"]["repaired_patch"] = repair["repaired_patch"]
    report_path = generate_report(payload, ROOT / "generated" / "reports")
    payload_json_path = report_path.with_suffix(".json")
    payload["artifacts"]["report"] = str(report_path)
    payload["artifacts"]["payload_json"] = str(payload_json_path)
    payload_json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path.write_text(render_report(payload), encoding="utf-8")
    blocking_failures: list[str] = []
    if should_build and build.get("passed") is not True:
        blocking_failures.append("Isolated Lyra build did not pass.")
    if args.execute_test and not args.plan_required_runner_only:
        if discovery.get("status") != "found":
            blocking_failures.append("Automation discovery did not find the generated test.")
        if test.get("passed") is not True:
            blocking_failures.append("Generated Automation Test did not pass.")
    if blocking_failures:
        payload["status"] = "failed"
        payload["blocking_failures"] = blocking_failures
        payload_json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        report_path.write_text(render_report(payload), encoding="utf-8")
    if execution_workspace is not None:
        mark_execution_workspace(execution_workspace, "failed" if blocking_failures else "passed")
        cleanup_finished_workspaces(config_path, keep=5)
    return payload


def _build_indexes(project_root: Path, platform_db_path: Path) -> None:
    platform_cases = build_platform_case_index(platform_db_path)
    implementations = build_cqtest_implementation_index(project_root)
    methods = build_cqtest_method_index(project_root)
    controllers = build_execution_controller_index(project_root)
    if not platform_cases:
        raise MvpError(f"No platform test cases found in {platform_db_path}.")
    if not implementations:
        raise MvpError(f"No CQTest implementation files found under ShooterTestsRuntime in {project_root}.")
    if not controllers:
        raise MvpError(f"No execution controller files found under Source/LyraGame/Tests in {project_root}.")
    attach_implementations(platform_cases, implementations)
    tests = [*platform_cases, *implementations, *controllers]
    symbols, dependencies = build_symbol_index(project_root)
    if not symbols:
        raise MvpError(f"No Lyra symbols found under {project_root}.")
    if not dependencies:
        raise MvpError(f"No module dependencies found under {project_root}.")
    write_tests_jsonl(tests, ROOT / "indexes" / "existing_tests.jsonl")
    write_tests_jsonl(platform_cases, ROOT / "indexes" / "platform_test_cases.jsonl")
    write_tests_jsonl(implementations, ROOT / "indexes" / "cqtest_implementations.jsonl")
    write_tests_jsonl(controllers, ROOT / "indexes" / "execution_controllers.jsonl")
    write_tests_jsonl(methods, ROOT / "indexes" / "cqtest_methods.jsonl")
    write_symbols_jsonl(symbols, ROOT / "indexes" / "lyra_symbols.jsonl")
    write_symbols_jsonl(dependencies, ROOT / "indexes" / "module_dependencies.jsonl")
    write_capability_audit(
        audit_capabilities(
            ROOT / "indexes" / "cqtest_methods.jsonl",
            ROOT / "indexes" / "lyra_symbols.jsonl",
        ),
        ROOT / "artifacts" / "capability_coverage.json",
    )


def _run_repair_if_requested(
    args: argparse.Namespace,
    patch_text: str,
    patch_path: Path,
    build: dict[str, Any],
    test: dict[str, Any],
    symbols_index: Path,
    cqtest_index: Path,
    rerun_patch: Callable[[str, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    log_path: Path | None = None
    reason = "Repair not requested."
    if args.repair_log:
        log_path = Path(args.repair_log)
        reason = "Repair requested from explicit log."
        if not log_path.exists():
            raise MvpError(f"Repair log does not exist: {log_path}")
    elif args.repair_on_failure:
        log_path = _failure_log_path(build, test)
        reason = "Repair requested after failed build/test execution."
        if log_path is None:
            return {
                "attempted": False,
                "repair_count": 0,
                "reason": "Repair-on-failure was requested, but no executed failing build/test log was available.",
            }

    if log_path is None:
        return {
            "attempted": False,
            "repair_count": 0,
            "reason": reason,
        }

    current_patch = patch_text
    current_build = build
    current_test = test
    actions: list[dict[str, Any]] = []
    rounds: list[dict[str, Any]] = []
    repaired_path: Path | None = None
    last_parsed: dict[str, Any] = {}
    final_execution: dict[str, Any] | None = None
    max_rounds = 1 if args.repair_log else max(1, min(int(args.max_repair_rounds), 3))
    for round_number in range(1, max_rounds + 1):
        if round_number > 1:
            log_path = _failure_log_path(current_build, current_test)
        if log_path is None:
            break
        result = repair_patch_from_log(current_patch, log_path, symbols_index, cqtest_index)
        last_parsed = result.parsed_log
        if not result.repaired:
            if args.repair_log and round_number == 1:
                raise MvpError(f"Repair requested but no repair was applied: {result.reason}")
            break
        current_patch = result.patch
        actions.extend({"round": round_number, **action} for action in result.actions)
        repaired_path = patch_path.with_name(patch_path.stem + f".repair{round_number}.patch")
        repaired_path.write_text(current_patch, encoding="utf-8")
        round_record: dict[str, Any] = {"round": round_number, "log": str(log_path), "actions": result.actions}
        if rerun_patch is not None:
            final_execution = rerun_patch(current_patch, round_number)
            current_build = final_execution.get("build", {})
            current_test = final_execution.get("test", {})
            round_record["execution"] = final_execution
            passed = current_build.get("passed") is True and (
                not args.execute_test or current_test.get("passed") is True
            )
            round_record["passed"] = passed
            rounds.append(round_record)
            if passed:
                break
        else:
            rounds.append(round_record)
            break
    return {
        "attempted": True,
        "repair_count": len(rounds),
        "reason": reason if rounds else "No supported repair could be applied.",
        "actions": actions,
        "rounds": rounds,
        "parsed_log": last_parsed,
        "repaired_patch": str(repaired_path) if repaired_path else "",
        "patch_text": current_patch if rounds else patch_text,
        "final_execution": final_execution or {},
    }


def _failure_log_path(build: dict[str, Any], test: dict[str, Any]) -> Path | None:
    build_log = _build_failure_log_path(build)
    if build_log is not None:
        return build_log
    test_log = _test_failure_log_path(test)
    if test_log is not None:
        return test_log
    required_runner = test.get("required_runner")
    if isinstance(required_runner, dict) and required_runner.get("executed") and required_runner.get("status") == "failed":
        path = Path(str(required_runner.get("log_path") or ""))
        return path if path.exists() else None
    return None


def _diagnose_execution(build: dict[str, Any], test: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "build_log": {},
        "test_log": {},
        "runner_summary": {},
    }
    build_log = _build_failure_log_path(build)
    if build_log is not None:
        result["build_log"] = parse_unreal_log(build_log)

    test_log = _test_failure_log_path(test)
    if test_log is not None:
        result["test_log"] = parse_unreal_log(test_log)

    required_runner = test.get("required_runner")
    if isinstance(required_runner, dict):
        summary = required_runner.get("run_summary")
        if isinstance(summary, dict):
            result["runner_summary"] = summary
        runner_log = Path(str(required_runner.get("log_path") or ""))
        if runner_log.exists():
            result["runner_log"] = parse_unreal_log(runner_log)
    return result


def _build_failure_log_path(build: dict[str, Any]) -> Path | None:
    if build.get("executed") and build.get("passed") is False:
        log_dir = ROOT / "generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "last_build_failure.log"
        path.write_text(
            str(build.get("stdout") or "") + "\n" + str(build.get("stderr") or ""),
            encoding="utf-8",
        )
        return path
    return None


def _test_failure_log_path(test: dict[str, Any]) -> Path | None:
    if test.get("executed") and test.get("passed") is False and test.get("log_path"):
        path = Path(str(test["log_path"]))
        return path if path.exists() else None
    return None


def _quality_gate(testspec, patch_text: str, implementation_spec: dict[str, Any] | None = None) -> dict[str, Any]:
    issues: list[str] = []
    if not testspec.assert_:
        issues.append("TestSpec has no assertions.")
    if any("todo" in item.lower() for item in testspec.assert_):
        issues.append("Assertion text contains TODO.")
    if not testspec.similar_tests:
        issues.append("No similar tests were recorded.")
    if not testspec.related_sources:
        issues.append("No related sources were recorded.")
    if "TODO:" in patch_text:
        issues.append("Generated C++ still contains placeholder assertion bodies; it is a grounded draft, not a ready test.")
    if "IsTrue(false)" in patch_text or "false /* TODO" in patch_text:
        issues.append("Generated C++ intentionally fails until assertions are implemented from the referenced Lyra APIs.")
    requirement_count = len(testspec.arrange) + len(testspec.act) + len(testspec.assert_)
    trace_ids = set(re.findall(r"LYRA_TRACE\s+([A-Z]+-\d+)", patch_text))
    traced_coverage = len(trace_ids) / max(1, requirement_count)
    spec_coverage = float((implementation_spec or {}).get("coverage") or 0.0)
    requirement_coverage = min(traced_coverage, spec_coverage) if implementation_spec else traced_coverage
    executable_method = first_test_method(added_text_from_patch(patch_text))
    assertion_count = (
        executable_method.count("ASSERT_THAT(")
        + executable_method.count("TestTrue(")
        + executable_method.count("TestEqual(")
    )
    assertion_quality = min(5, assertion_count) if assertion_count else 0
    if requirement_coverage < 1.0:
        issues.append(f"Requirement-to-code trace coverage is {requirement_coverage:.2f}, expected 1.00.")
    return {
        "assertion_quality": assertion_quality,
        "assertion_count": assertion_count,
        "requirement_coverage": round(requirement_coverage, 4),
        "trace_count": len(trace_ids),
        "requirement_count": requirement_count,
        "stability_risk": "medium" if testspec.risk else "low",
        "issues": issues,
    }


def _require_non_empty(path: Path, label: str) -> None:
    if not path.exists() or not path.read_text(encoding="utf-8", errors="ignore").strip():
        raise MvpError(f"{label} is empty: {path}. Run with --build-indexes after checking lyra_paths.json.")


def _require_platform_cases(path: Path) -> None:
    platform_count = 0
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        if isinstance(value, dict) and value.get("source") == "platform_test_case":
            platform_count += 1
    if platform_count == 0:
        raise MvpError(
            f"existing tests index has no platform_test_case entries: {path}. "
            "Run with --build-indexes and a valid --platform-db."
        )


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise MvpError(f"Missing config file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _llm_config_from_args(args: argparse.Namespace) -> dict[str, Any]:
    if not (args.llm_model or args.llm_base_url or args.llm_api_key):
        return {}
    return {
        "provider": args.llm_provider,
        "model": args.llm_model,
        "base_url": args.llm_base_url,
        "api_key": args.llm_api_key,
    }


def _safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value) or "generated_test"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the strict LyraTestAgent Phase 1 MVP.")
    parser.add_argument("request", help="Natural-language test requirement.")
    parser.add_argument("--build-indexes", action="store_true", help="Rebuild indexes from the configured Lyra project.")
    parser.add_argument(
        "--platform-db",
        default="data/platform.db",
        help="Fallback SQLite path when DATABASE_URL is not configured.",
    )
    parser.add_argument("--execute-build", action="store_true", help="Actually run the Unreal build command.")
    parser.add_argument("--execute-test", action="store_true", help="Actually run the Unreal Automation Test command.")
    parser.add_argument(
        "--plan-required-runner-only",
        action="store_true",
        help="When --execute-test needs a specialized runner, emit the runner plan without running it.",
    )
    parser.add_argument("--repair-log", help="Run one strict repair round from a UE build/test log.")
    parser.add_argument("--repair-on-failure", action="store_true", help="After executed build/test failure, parse the produced log and run one repair round.")
    parser.add_argument("--max-repair-rounds", type=int, default=3, help="Maximum strict repair/build/test rounds (capped at 3).")
    parser.add_argument("--similar-limit", type=int, default=5)
    parser.add_argument("--source-limit", type=int, default=8)
    parser.add_argument(
        "--target-platform",
        action="append",
        default=[],
        help="Requested verification platform. Repeat for multiple platforms (for example windows and android).",
    )
    parser.add_argument("--llm-provider", default="compatible", help="LLM provider label, for reporting and env-key lookup.")
    parser.add_argument("--llm-model", default="", help="OpenAI-compatible chat model used for TestSpec planning.")
    parser.add_argument("--llm-base-url", default="", help="OpenAI-compatible base URL, for example https://dashscope.aliyuncs.com/compatible-mode/v1.")
    parser.add_argument("--llm-api-key", default="", help="LLM API key. If omitted, provider-specific environment variables may be used.")
    return parser.parse_args()


def main() -> int:
    try:
        payload = run_mvp(parse_args())
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    status = str(payload.get("status") or "failed")
    output = {"status": status, "artifacts": payload["artifacts"]}
    if payload.get("blocking_failures"):
        output["blocking_failures"] = payload["blocking_failures"]
    print(json.dumps(output, ensure_ascii=False, indent=2), file=sys.stderr if status == "failed" else sys.stdout)
    return 0 if status in {"completed", "completed_unverified"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
