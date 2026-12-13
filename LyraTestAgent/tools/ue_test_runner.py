from __future__ import annotations

import argparse
import json
import subprocess
import sys
import re
from pathlib import Path
from uuid import uuid4

WORKSPACE = Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from LyraTestAgent.tools.execution_plan import (
    added_text_from_patch,
    cqtest_automation_name,
    infer_execution_plan,
    strip_cpp_comments,
)
from LyraTestAgent.tools.packaged_client_server_runner import plan_packaged_client_server_run
from LyraTestAgent.tools.ue_log_parser import parse_unreal_log


def run_automation_test(
    config_path: Path,
    test_name: str,
    execute: bool = False,
    patch_text: str = "",
    similar_tests: list[dict[str, object]] | None = None,
    force_editor_cmd: bool = False,
    execute_required_runner: bool = True,
    timeout_seconds: int = 1800,
) -> dict[str, object]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    workspace = config_path.resolve().parent if config.get("execution_source_project_root") else config_path.resolve().parents[2]
    log_dir = workspace / "LyraTestAgent" / "generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    automation_name = cqtest_automation_name(test_name, patch_text)
    plan = infer_execution_plan(patch_text, similar_tests)
    log_path = log_dir / f"{_safe_name(automation_name)}_{uuid4().hex[:8]}.log"
    command = [
        config["editor_cmd"],
        config["project_path"],
        *_context_args(patch_text),
        *_editor_service_args(config),
        "-unattended",
        "-buildmachine",
        "-nop4",
        *_rendering_args(patch_text),
        *([] if config.get("headless_audio_enabled") else ["-nosound"]),
        "-stdout",
        "-FullStdOutLogOutput",
        f"-ExecCmds=Automation RunTests {automation_name}",
        "-TestExit=Automation Test Queue Empty",
        f"-ABSLOG={log_path}",
    ]
    result: dict[str, object] = {
        "command": command,
        "requested_test_name": test_name,
        "automation_name": automation_name,
        "log_path": str(log_path),
        "executed": execute,
        "execution_plan": plan.to_dict(),
    }
    if execute and not plan.can_run_with_editor_cmd and not force_editor_cmd:
        required_runner: dict[str, object] = {}
        if plan.required_runner == "packaged_client_server":
            required_runner = plan_packaged_client_server_run(
                config_path,
                plan.to_dict(),
                execute=execute_required_runner,
            )
        if execute_required_runner:
            result.update(
                {
                    "executed": bool(required_runner.get("executed")),
                    "passed": required_runner.get("status") == "passed",
                    "status": required_runner.get("status") or "failed",
                    "reason": plan.reason,
                    "required_runner": required_runner,
                    "log_path": required_runner.get("log_path") or result["log_path"],
                }
            )
            return result
        result.update(
            {
                "executed": False,
                "passed": None,
                "status": "requires_runner",
                "reason": plan.reason,
                "required_runner": required_runner,
            }
        )
        return result
    if not execute:
        return result
    try:
        completed = subprocess.run(
            command,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        result.update(
            {
                "returncode": None,
                "passed": False,
                "status": "timeout",
                "timeout_seconds": timeout_seconds,
                "stdout_tail": (exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else "",
                "stderr_tail": (exc.stderr or "")[-4000:] if isinstance(exc.stderr, str) else "",
            }
        )
        return result
    verdict = evaluate_automation_result(
        log_path=log_path,
        automation_name=automation_name,
        returncode=completed.returncode,
        output="\n".join([completed.stdout or "", completed.stderr or ""]),
    )
    result.update(
        {
            "returncode": completed.returncode,
            "passed": verdict["passed"],
            "status": verdict["status"],
            "log_verdict": verdict,
            "stdout_tail": (completed.stdout or "")[-4000:],
            "stderr_tail": (completed.stderr or "")[-4000:],
        }
    )
    return result


def evaluate_automation_result(
    *,
    log_path: Path,
    automation_name: str,
    returncode: int,
    output: str = "",
) -> dict[str, object]:
    log_text = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.exists() else ""
    combined = "\n".join([output, log_text])
    parsed = parse_unreal_log(log_path, automation_name) if log_path.exists() else {"status": "missing", "errors": []}
    escaped = re.escape(automation_name)
    completion_results = _matching_completion_results(combined, automation_name)
    accepted_results = {"success", "passed", "succeeded", "成功"}
    success_patterns = (
        rf"(?:Automation Test Succeeded|Test succeeded)[^\n]*{escaped}(?=$|[\s}}])",
    )
    explicit_success = (
        bool(completion_results)
        and all(result.casefold() in accepted_results for result in completion_results)
    ) if completion_results else any(re.search(pattern, combined, flags=re.I | re.M) for pattern in success_patterns)
    reasons: list[str] = []
    if returncode != 0:
        reasons.append(f"Unreal process returned {returncode}.")
    if parsed.get("status") == "failed":
        reasons.append("Unreal log contains structured failures.")
    if not explicit_success:
        reasons.append("No explicit successful completion record was found for the requested test.")
    passed = not reasons
    return {
        "passed": passed,
        "status": "passed" if passed else "failed",
        "explicit_success": explicit_success,
        "completion_results": completion_results,
        "parsed_log": parsed,
        "reasons": reasons,
    }


def _matching_completion_results(text: str, automation_name: str) -> list[str]:
    results: list[str] = []
    seen: set[tuple[str, str]] = set()
    requested = automation_name.casefold()
    for line in text.splitlines():
        if "Test Completed." not in line or requested not in line.casefold():
            continue
        match = re.search(r"Result=\{([^}]+)\}", line, flags=re.I)
        if match:
            result = match.group(1).strip()
            path_match = re.search(r"Path=\{([^}]+)\}", line, flags=re.I) or re.search(r"Name=\{([^}]+)\}", line, flags=re.I)
            if not path_match:
                continue
            path = path_match.group(1).strip()
            if path.casefold() != requested and not path.casefold().startswith(requested + "."):
                continue
            key = (path.casefold(), result.casefold())
            if key not in seen:
                seen.add(key)
                results.append(result)
    return results


def run_automation_discovery(
    config_path: Path,
    test_name: str,
    execute: bool = False,
    patch_text: str = "",
    timeout_seconds: int = 600,
) -> dict[str, object]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    workspace = config_path.resolve().parent if config.get("execution_source_project_root") else config_path.resolve().parents[2]
    log_dir = workspace / "LyraTestAgent" / "generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    automation_name = cqtest_automation_name(test_name, patch_text)
    log_path = log_dir / f"automation_discovery_{_safe_name(automation_name)}_{uuid4().hex[:8]}.log"
    command = [
        config["editor_cmd"],
        config["project_path"],
        *_context_args(patch_text),
        *_editor_service_args(config),
        "-unattended",
        "-nop4",
        *_rendering_args(patch_text),
        "-stdout",
        "-FullStdOutLogOutput",
        "-ExecCmds=Automation List",
        "-TestExit=Automation Test Queue Empty",
        "-buildmachine",
        "-nosound",
        f"-ABSLOG={log_path}",
    ]
    result: dict[str, object] = {
        "command": command,
        "automation_name": automation_name,
        "log_path": str(log_path),
        "executed": execute,
        "status": "not_run",
        "found": None,
    }
    if not execute:
        return result
    try:
        completed = subprocess.run(
            command,
            text=True,
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        result.update(
            {
                "executed": True,
                "status": "timeout",
                "found": False,
                "timeout_seconds": timeout_seconds,
                "stdout_tail": (exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else "",
                "stderr_tail": (exc.stderr or "")[-4000:] if isinstance(exc.stderr, str) else "",
            }
        )
        return result
    log_text = ""
    if log_path.exists():
        log_text = log_path.read_text(encoding="utf-8", errors="ignore")
    output = "\n".join([completed.stdout or "", completed.stderr or "", log_text])
    listed = _automation_list_contains(output, automation_name)
    found = completed.returncode == 0 and listed
    result.update(
        {
            "returncode": completed.returncode,
            "listed": listed,
            "found": found,
            "status": "found" if found else "failed" if completed.returncode != 0 else "not_found",
            "stdout_tail": (completed.stdout or "")[-4000:],
            "stderr_tail": (completed.stderr or "")[-4000:],
        }
    )
    return result


def _automation_list_contains(output: str, automation_name: str) -> bool:
    needle = automation_name.strip().lower()
    if not needle:
        return False
    for line in output.splitlines():
        cleaned = line.strip().strip("'\"").lower()
        if needle == cleaned:
            return True
        listed = re.search(r"LogAutomationCommandLine:\s+Display:\s*['\"]?([^'\"]+?)['\"]?\s*$", line)
        if listed and listed.group(1).strip().lower() == needle:
            return True
    return False


def _editor_service_args(config: dict[str, object]) -> list[str]:
    # Command-line overrides affect this automation process only. Interactive
    # editor settings and the source project's config files stay untouched.
    if config.get("automation_mcp_server_enabled") is True:
        return []
    return ["-ini:EditorPerProjectUserSettings:[/Script/ModelContextProtocolEngine.ModelContextProtocolSettings]:bAutoStartServer=False"]


def _context_args(patch_text: str) -> list[str]:
    text = strip_cpp_comments(added_text_from_patch(patch_text))
    if "EAutomationTestFlags::ClientContext" in text:
        return ["-game"]
    return []


def _rendering_args(patch_text: str) -> list[str]:
    from LyraTestAgent.tools.fixture_library import rendering_required_for_patch

    return ["-RenderOffScreen"] if rendering_required_for_patch(patch_text) else ["-NullRHI"]


def _safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value) or "automation_test"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("test_name")
    parser.add_argument("--config", default="LyraTestAgent/config/lyra_paths.json")
    parser.add_argument("--patch-file", help="Generated patch used to derive the concrete CQTest automation name.")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--force-editor-cmd", action="store_true")
    args = parser.parse_args()
    patch_text = Path(args.patch_file).read_text(encoding="utf-8", errors="ignore") if args.patch_file else ""
    print(
        json.dumps(
            run_automation_test(
                Path(args.config),
                args.test_name,
                args.execute,
                patch_text,
                force_editor_cmd=args.force_editor_cmd,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
