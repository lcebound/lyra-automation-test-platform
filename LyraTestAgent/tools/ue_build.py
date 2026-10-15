from __future__ import annotations

import argparse
import json
import subprocess
import re
from pathlib import Path


def run_unreal_build(
    config_path: Path,
    target: str | None = None,
    execute: bool = False,
    timeout_seconds: int = 3600,
    module: str | None = None,
) -> dict[str, object]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    command = [
        config["build_bat"],
        target or config.get("default_target", "LyraEditor"),
        config.get("default_platform", "Win64"),
        config.get("default_configuration", "Development"),
        f'-Project={config["project_path"]}',
        "-WaitMutex",
    ]
    if module:
        command.append(f"-Module={module}")
    if config.get("execution_source_project_root"):
        command.append("-NoEngineChanges")
    result: dict[str, object] = {"command": command, "executed": execute, "module": module or ""}
    if not execute:
        return result
    baseline = config.get("execution_editor_baseline")
    build_marker = config_path.parent / ".lyra_target_module_build.json"
    if module is None and target is None and isinstance(baseline, dict):
        project_root = Path(str(config["project_root"]))
        try:
            marker = json.loads(build_marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            marker = {}
        staged_files = baseline.get("files")
        missing: list[str] = []
        if isinstance(staged_files, list):
            for entry in staged_files:
                relative = Path(str(entry.get("path") or "")) if isinstance(entry, dict) else Path("")
                if not relative.parts or relative.is_absolute() or ".." in relative.parts or not (project_root / relative).is_file():
                    missing.append(str(relative))
        if not isinstance(staged_files, list) or not staged_files or missing or not marker.get("module") or marker.get("project_root") != str(project_root):
            result.update({"executed": False, "passed": False, "status": "baseline_not_ready", "missing_files": missing,
                           "reason": "A successful target module build is required before using the staged baseline."})
            return result
        result.update({
            "executed": False,
            "passed": True,
            "status": "staged_editor_baseline",
            "baseline_bytes": baseline.get("bytes", 0),
            "engine_build_id": baseline.get("engine_build_id", ""),
            "target_module": marker["module"],
            "note": "Target module compiled separately; other Editor modules use the staged baseline.",
        })
        return result
    if module and isinstance(baseline, dict):
        build_marker.unlink(missing_ok=True)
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
                "passed": False,
                "status": "timeout",
                "timeout_seconds": timeout_seconds,
                "stdout": (exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else "",
                "stderr": (exc.stderr or "")[-4000:] if isinstance(exc.stderr, str) else "",
            }
        )
        return result
    result.update(
        {
            "returncode": completed.returncode,
            "stdout": (completed.stdout or "")[-4000:],
            "stderr": (completed.stderr or "")[-4000:],
            "passed": completed.returncode == 0,
            "status": "passed" if completed.returncode == 0 else "failed",
        }
    )
    if module and isinstance(baseline, dict) and result["passed"]:
        build_marker.write_text(json.dumps({"module": module, "project_root": str(config["project_root"])}), encoding="utf-8")
    return result


def assess_build_scope(
    target_module_build: dict[str, object],
    full_build: dict[str, object],
    generated_file: str,
    target_module: str,
) -> dict[str, object]:
    target_passed = target_module_build.get("passed") is True
    full_passed = full_build.get("passed") is True
    output = "\n".join(
        [
            str(full_build.get("stdout") or ""),
            str(full_build.get("stderr") or ""),
        ]
    )
    generated_name = Path(generated_file).name.lower()
    error_lines = [line.strip() for line in output.splitlines() if re.search(r"\berror\b|fatal error|LNK\d+", line, flags=re.I)]
    generated_error = any(generated_name and generated_name in line.lower() for line in error_lines)
    if target_passed and full_passed and full_build.get("status") == "staged_editor_baseline":
        scope = "target_module_plus_staged_baseline"
    elif target_passed and full_passed:
        scope = "passed"
    elif not target_passed or generated_error:
        scope = "generated_target"
    elif target_passed and not full_passed:
        scope = "baseline_or_unrelated_module"
    else:
        scope = "unknown"
    return {
        "scope": scope,
        "target_module": target_module,
        "target_module_passed": target_passed,
        "full_build_passed": full_passed and full_build.get("executed") is True,
        "full_build_executed": full_build.get("executed") is True,
        "staged_baseline_passed": full_build.get("status") == "staged_editor_baseline" and full_passed,
        "generated_file": generated_file,
        "generated_file_in_error": generated_error,
        "error_lines": error_lines[:20],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="LyraTestAgent/config/lyra_paths.json")
    parser.add_argument("--target")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run_unreal_build(Path(args.config), args.target, args.execute), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
