from __future__ import annotations

import argparse
import fnmatch
import json
import re
from pathlib import Path, PurePosixPath


DEFAULT_ALLOWED = [
    "Source/LyraGameTests/**",
    "Source/LyraGame/Tests/**",
    "Plugins/*/Tests/**",
    "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/**",
    "LyraTestAgent/generated/**",
    "LyraTestAgent/indexes/**",
    "LyraTestAgent/config/**",
    "LyraTestAgent/docs/**",
]
DEFAULT_FORBIDDEN = ["Source/LyraGame/**", "Content/**", "Config/**", "*.uproject"]
DANGEROUS_COMMANDS = ["Remove-Item", "rm -rf", "git reset --hard", "git checkout --", "del /s"]


def patch_guard(diff_text: str, dependency_fix: bool = False) -> dict[str, object]:
    modified_files = _changed_files(diff_text)
    deleted_files = _deleted_files(diff_text)
    forbidden = [
        path
        for path in modified_files
        if _matches_any(path, DEFAULT_FORBIDDEN) and not _matches_any(path, DEFAULT_ALLOWED)
    ]
    outside_allowed = [path for path in modified_files if not _allowed_path(path, dependency_fix)]
    build_cs_edits = [path for path in modified_files if path.endswith(".Build.cs")]
    dangerous = [cmd for cmd in DANGEROUS_COMMANDS if cmd.lower() in diff_text.lower()]
    missing_hunks = _new_files_without_hunks(diff_text)
    placeholders = _placeholder_findings(diff_text)

    errors: list[str] = []
    if forbidden:
        errors.append("Diff modifies forbidden paths.")
    if outside_allowed:
        errors.append("Diff modifies paths outside the allowed write policy.")
    if deleted_files:
        errors.append("Diff deletes files.")
    if build_cs_edits and not dependency_fix:
        errors.append("Build.cs edits require dependency_fix=true.")
    if dangerous:
        errors.append("Diff contains dangerous command text.")
    if missing_hunks:
        errors.append("New file diff has no content hunk.")
    if placeholders:
        errors.append("Generated C++ contains placeholder or intentionally failing assertions.")

    return {
        "status": "pass" if not errors else "fail",
        "modified_files": modified_files,
        "deleted_files": deleted_files,
        "unauthorized_edit": bool(forbidden or outside_allowed),
        "business_source_modified": any(
            path.startswith("Source/LyraGame/") and not path.startswith("Source/LyraGame/Tests/")
            for path in modified_files
        ),
        "build_cs_edits": build_cs_edits,
        "dependency_fix": dependency_fix,
        "dangerous_commands": dangerous,
        "new_files_without_hunks": missing_hunks,
        "placeholder_assertions": placeholders,
        "errors": errors,
    }


def _changed_files(diff_text: str) -> list[str]:
    files: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith("+++ b/") or line.startswith("--- a/"):
            path = line[6:].strip()
            if path != "/dev/null":
                files.add(path.replace("\\", "/"))
        elif line.startswith("diff --git "):
            match = re.search(r" b/(\S+)$", line)
            if match:
                files.add(match.group(1).replace("\\", "/"))
    return sorted(files)


def _deleted_files(diff_text: str) -> list[str]:
    deleted: list[str] = []
    current = ""
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            match = re.search(r" b/(\S+)$", line)
            current = match.group(1).replace("\\", "/") if match else ""
        elif line.startswith("deleted file mode") and current:
            deleted.append(current)
    return sorted(set(deleted))


def _new_files_without_hunks(diff_text: str) -> list[str]:
    missing: list[str] = []
    current = ""
    is_new = False
    has_hunk = False
    for line in [*diff_text.splitlines(), "diff --git END END"]:
        if line.startswith("diff --git "):
            if current and is_new and not has_hunk:
                missing.append(current)
            match = re.search(r" b/(\S+)$", line)
            current = match.group(1).replace("\\", "/") if match else ""
            is_new = False
            has_hunk = False
            continue
        if line.startswith("new file mode"):
            is_new = True
        elif line.startswith("@@ "):
            has_hunk = True
    return sorted(set(missing))


def _matches_any(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def _allowed_path(path: str, dependency_fix: bool) -> bool:
    if _matches_any(path, DEFAULT_ALLOWED):
        return True
    parts = PurePosixPath(path).parts
    return bool(
        dependency_fix
        and path.endswith(".Build.cs")
        and parts[:1] == ("Plugins",)
        and "Source" in parts
        and ".." not in parts
    )


def _placeholder_findings(diff_text: str) -> list[dict[str, object]]:
    patterns = [
        (re.compile(r"\bASSERT_THAT\s*\(\s*IsTrue\s*\(\s*false\s*\)\s*\)", re.I), "ASSERT_THAT(IsTrue(false))"),
        (re.compile(r"\bASSERT_THAT\s*\(\s*IsFalse\s*\(\s*true\s*\)\s*\)", re.I), "ASSERT_THAT(IsFalse(true))"),
        (re.compile(r"\bcheck\s*\(\s*false\s*\)", re.I), "check(false)"),
        (re.compile(r"\bTODO\b|待实现|占位", re.I), "TODO/待实现/占位"),
    ]
    findings: list[dict[str, object]] = []
    for line_number, line in enumerate(diff_text.splitlines(), start=1):
        if not line.startswith("+") or line.startswith("+++"):
            continue
        for pattern, label in patterns:
            if pattern.search(line):
                findings.append({"line": line_number, "pattern": label, "text": line[1:].strip()})
                break
    return findings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--diff-file", required=True)
    parser.add_argument("--dependency-fix", action="store_true")
    args = parser.parse_args()
    diff_text = Path(args.diff_file).read_text(encoding="utf-8", errors="ignore")
    print(json.dumps(patch_guard(diff_text, args.dependency_fix), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
