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
    result: dict[str, object] = {"command": command, "executed": execute, "module": module or ""}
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
    if target_passed and full_passed:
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
        "full_build_passed": full_passed,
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
