from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


PATTERNS = [
    (
        "MissingInclude",
        re.compile(
            r"Cannot open include file: '([^']+)'|['\"]([^'\"]+\.h)['\"].*file not found|file not found: ['\"]([^'\"]+\.h)['\"]",
            re.I,
        ),
    ),
    (
        "UnknownType",
        re.compile(
            r"unknown type name ['\"]?([A-Za-z_][A-Za-z0-9_]*)|use of undeclared identifier ['\"]?([A-Za-z_][A-Za-z0-9_]*)|identifier ['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]? is undefined|error C2065: '([^']+)'",
            re.I,
        ),
    ),
    ("CompileError", re.compile(r"\berror C\d+:", re.I)),
    ("LinkError", re.compile(r"LNK\d+|unresolved external symbol", re.I)),
    ("TestNotDiscovered", re.compile(r"No automation tests matched|0 tests? found", re.I)),
    ("RuntimeCrash", re.compile(r"Fatal error|Unhandled Exception", re.I)),
    ("EnvironmentPortConflict", re.compile(r"(?:HttpListener unable to bind|address already in use|WSAEADDRINUSE)", re.I)),
    ("AssetLoadFailed", re.compile(r"Can't find file|LogStreaming: Error", re.I)),
    ("GameplayTagMissing", re.compile(r"GameplayTag.*not found|Missing GameplayTag", re.I)),
    ("GASInitFailed", re.compile(r"(AbilitySystem|ASC|GameplayAbility).*failed", re.I)),
    ("AssertionFailed", re.compile(r"Assertion failed|Condition failed|Test failed|Expected .* Actual|Expected condition to be (?:true|false)", re.I)),
    ("BlueprintRuntimeError", re.compile(r"(?:^|\])\s*PIE:\s*Error:|LogAutomationController:\s*Error:\s*PIE:", re.I)),
    ("GauntletTimeout", re.compile(
        r"Gauntlet.*(?:timeout|timed out)|Latent command timed out|"
        r"(?:LogAutomation\w*|LogCqTest):\s*(?:Error|Fatal):.*(?:Timed out|timeout)", re.I)),
    ("AndroidDeviceLost", re.compile(r"device .* offline|device lost|adb.*failed", re.I)),
]


def parse_unreal_log(log_path: Path, automation_name: str = "") -> dict[str, object]:
    text = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.exists() else ""
    errors: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    ignored_pre_session_errors = 0
    session_started = not automation_name
    for index, line in enumerate(text.splitlines(), start=1):
        line = line.lstrip("\ufeff")
        if automation_name and _starts_requested_test(line, automation_name):
            session_started = True
        if re.search(r"\bWarning:\s*.*(?:timed out|timeout)", line, re.I):
            warnings.append({"line": index, "message": line.strip(), "kind": "background_timeout_warning"})
        for error_type, pattern in PATTERNS:
            if pattern.search(line):
                if error_type in {"AssertionFailed", "BlueprintRuntimeError"} and not session_started:
                    ignored_pre_session_errors += 1
                    break
                errors.append(
                    {
                        "stage": _stage(error_type),
                        "status": "failed",
                        "error_type": error_type,
                        "file": _file_from_line(line),
                        "line": index,
                        "source_line": _source_line(line),
                        "message": line.strip(),
                        "details": _details(error_type, pattern, line),
                        "repair_hint": _repair_hint(error_type),
                    }
                )
                break
    return {
        "status": "failed" if errors else "passed",
        "error_count": len(errors),
        "errors": errors[:20],
        "ignored_pre_session_errors": ignored_pre_session_errors,
        "warning_count": len(warnings),
        "warnings": warnings[:20],
    }


def _starts_requested_test(line: str, automation_name: str) -> bool:
    return "Test Started." in line and automation_name.casefold() in line.casefold()


def _stage(error_type: str) -> str:
    if error_type in {"MissingInclude", "UnknownType", "CompileError", "LinkError"}:
        return "build"
    if error_type == "TestNotDiscovered":
        return "discovery"
    return "test"


def _file_from_line(line: str) -> str:
    location = re.search(r"([A-Za-z]:[\\/][^\r\n\[\]]+?\.(?:cpp|h|cs))(?=\(\d+(?:,\s*\d+)?\)|:\d+)", line)
    if location:
        return location.group(1)
    match = re.search(r"([A-Za-z]:\\[^:(]+|[\w./-]+\.(?:cpp|h|cs))", line)
    return match.group(1) if match else ""


def _source_line(line: str) -> int | None:
    match = re.search(r"\.(?:cpp|h|cs)(?:\((\d+)(?:,\s*\d+)?\)|:(\d+)(?::\d+)?)", line)
    return int(next(group for group in match.groups() if group)) if match else None


def _repair_hint(error_type: str) -> list[str]:
    hints = {
        "MissingInclude": ["Look up the missing symbol header.", "Add the include to the generated test file."],
        "UnknownType": ["Look up the undeclared symbol in lyra_symbols.jsonl.", "Add the indexed header if the symbol is known."],
        "CompileError": ["Inspect the compiler error and related symbol definitions."],
        "LinkError": ["Check module dependencies. Build.cs changes require dependency_fix."],
        "TestNotDiscovered": ["Check test macro, test name, and Automation flags."],
        "GASInitFailed": ["Retrieve existing GAS tests and reuse their initialization pattern."],
        "AssertionFailed": ["Verify expected behavior against Lyra source. Do not delete assertions."],
    }
    return hints.get(error_type, ["Inspect related generated test code and Lyra source."])


def _details(error_type: str, pattern: re.Pattern[str], line: str) -> dict[str, str]:
    match = pattern.search(line)
    if not match:
        return {}
    if error_type == "MissingInclude":
        include = next((group for group in match.groups() if group), "")
        return {"include": include}
    if error_type == "UnknownType":
        symbol = next((group for group in match.groups() if group), "")
        return {"symbol": symbol}
    return {}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("log_path")
    args = parser.parse_args()
    print(json.dumps(parse_unreal_log(Path(args.log_path)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
