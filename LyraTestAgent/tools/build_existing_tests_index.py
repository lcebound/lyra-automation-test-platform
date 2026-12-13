from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tempfile
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from LyraTestAgent.tools.semantic_resolver import semantic_keys
from LyraTestAgent.tools.test_ir import method_ir, parse_test_classes, matching_brace


TEST_PATTERNS = ["Source/**/Tests/**/*.cpp", "Plugins/**/Tests/**/*.cpp", "Source/**/*Test*.cpp"]
CQTEST_IMPLEMENTATION_PATTERNS = [
    "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/**/*.cpp",
    "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/**/*.h",
    "Source/LyraGame/Tests/**/*Test*.cpp",
]
_CQTEST_INDEX_BUILD_LOCK = threading.Lock()
CQTEST_METHOD_SCHEMA_VERSION = 4
EXECUTION_CONTROLLER_PATTERNS = ["Source/LyraGame/Tests/**/*.cpp", "Source/LyraGame/Tests/**/*.h"]
MACRO_RE = re.compile(r"\b(TEST_CLASS|TEST_METHOD|ACTOR_ANIMATION(?:_NETWORK)?_TEST(?:_WITH_FLAGS)?|IMPLEMENT_SIMPLE_AUTOMATION_TEST|IMPLEMENT_COMPLEX_AUTOMATION_TEST|BEGIN_DEFINE_SPEC|CQTEST)\b")
CLASS_RE = re.compile(r"\b[UFAS][A-Za-z][A-Za-z0-9_]+\b")
ASSERT_RE = re.compile(r"\b(TestTrue|TestFalse|TestEqual|TestNotNull|ASSERT_[A-Z_]+|EXPECT_[A-Z_]+)\b")
TEST_CLASS_RE = re.compile(r"\b(TEST_CLASS(?:_WITH_BASE)?(?:_AND_FLAGS|_WITH_FLAGS)?)\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*,\s*\"([^\"]+)\"", re.M)
TEST_METHOD_RE = re.compile(r"\bTEST_METHOD\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)")
AUTOMATION_TEST_RE = re.compile(
    r"\b(IMPLEMENT_(?:SIMPLE|COMPLEX)_AUTOMATION_TEST)\s*\(\s*"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*,\s*\"([^\"]+)\"",
    re.M,
)


def build_index(
    project_root: Path,
    platform_db_path: Path | None = None,
) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    if platform_db_path is not None:
        platform_cases = build_platform_case_index(platform_db_path)
        implementations = build_cqtest_implementation_index(project_root)
        attach_implementations(platform_cases, implementations)
        entries.extend(platform_cases)
        entries.extend(implementations)
    else:
        entries.extend(build_cqtest_implementation_index(project_root))
    entries.extend(build_execution_controller_index(project_root))
    return entries


def build_platform_case_index(
    db_path: Path,
    database_url: str | None = None,
) -> list[dict[str, object]]:
    configured_url = (database_url or os.getenv("DATABASE_URL", "")).strip()
    if configured_url:
        engine = create_engine(configured_url, pool_pre_ping=True, pool_recycle=1800)
        try:
            with engine.connect() as connection:
                rows = connection.execute(text("""
                    SELECT id, name, framework, suite, description, target_platforms,
                           automation_path, run_filter, map_name, tags, status, priority,
                           category_id, skip_reason, assumptions, performance_budget,
                           created_at, updated_at
                    FROM test_cases
                    ORDER BY priority DESC, created_at ASC
                """)).mappings().all()
        finally:
            engine.dispose()
        return [_platform_case_entry(dict(row)) for row in rows]
    if not db_path.exists():
        raise FileNotFoundError(f"Platform test case database does not exist: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, name, framework, suite, description, target_platforms,
                   automation_path, run_filter, map_name, tags, status, priority,
                   category_id, skip_reason, assumptions, performance_budget,
                   created_at, updated_at
            FROM test_cases
            ORDER BY priority DESC, created_at ASC
            """
        ).fetchall()
    finally:
        conn.close()
    return [_platform_case_entry(dict(row)) for row in rows]


def build_cqtest_implementation_index(project_root: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    seen: set[Path] = set()
    for pattern in CQTEST_IMPLEMENTATION_PATTERNS:
        for path in project_root.glob(pattern):
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            text = path.read_text(encoding="utf-8", errors="ignore")
            methods = _test_methods(text)
            if not methods and "CQTest" not in text and "TEST_METHOD" not in text:
                continue
            rel = path.relative_to(project_root).as_posix()
            test_type = _test_type(text)
            entries.append(
                {
                    "name": path.stem,
                    "file": rel,
                    "type": f"{test_type}Implementation",
                    "module": _module_from_path(rel),
                    "used_classes": sorted(set(CLASS_RE.findall(text)))[:80],
                    "used_macros": sorted(set(MACRO_RE.findall(text))),
                    "assert_style": sorted(set(ASSERT_RE.findall(text))),
                    "summary": _summary(path.stem, text),
                    "source": "cqtest_implementation" if test_type == "CQTest" else "automation_test_implementation",
                    "test_classes": _test_classes(text),
                    "test_methods": methods,
                }
            )
    return entries


def build_cqtest_method_index(project_root: Path) -> list[dict[str, object]]:
    """Index each TEST_METHOD independently so retrieval can select behavior, not a whole file."""
    from LyraTestAgent.tools.project_metadata import module_for_file

    entries: list[dict[str, object]] = []
    for implementation in build_cqtest_implementation_index(project_root):
        relative = str(implementation.get("file") or "")
        path = project_root / relative
        text = path.read_text(encoding="utf-8", errors="ignore")
        classes = implementation.get("test_classes", []) or []
        for method in implementation.get("test_methods", []) or []:
            if not isinstance(method, dict):
                continue
            name = str(method.get("run_filter") or "")
            block = _extract_test_method(text, name, str(method.get("class_name") or ""))
            if not name or not block:
                continue
            class_info = _owning_test_class(classes, int(method.get("line") or 0))
            class_info = {**class_info, "support_text": text[:min(
                (int(item.get("start") or 0) for item in parse_test_classes(text)), default=0,
            )]}
            is_automation = implementation.get("type") == "AutomationTestImplementation"
            ir = method_ir(block, class_info)
            entries.append(
                {
                    "id": f"{relative}::{name}",
                    "schema_version": CQTEST_METHOD_SCHEMA_VERSION,
                    "name": name,
                    "run_filter": name,
                    "file": relative,
                    "line": method.get("line") or 0,
                    "type": "AutomationTestMethod" if is_automation else "CQTestMethod",
                    "source": "automation_test_method" if is_automation else "cqtest_method",
                    "module": module_for_file(path, project_root),
                    "class_name": class_info.get("class_name") or "",
                    "class_macro": class_info.get("macro") or "",
                    "test_dir": class_info.get("test_dir") or "",
                    "base_fixture": class_info.get("base_fixture") or "",
                    "summary": _method_summary(name, block),
                    "body": block,
                    "used_classes": sorted(set(CLASS_RE.findall(block)))[:40],
                    "assert_style": sorted(set(ASSERT_RE.findall(block))),
                    "semantic_terms": _semantic_terms(name + " " + block),
                    "test_ir": ir,
                    "quality": ir["quality"],
                }
            )
    return entries


def ensure_cqtest_indexes_fresh(
    project_root: Path,
    implementations_output: Path,
    methods_output: Path,
) -> dict[str, object]:
    """Keep behavior retrieval indexes aligned with the CQTest source tree.

    Symbol freshness alone is insufficient for generation: a newly added test or
    helper can be the best implementation example even when no public Lyra header
    changed. Rebuild both outputs together so retrieval never observes mismatched
    implementation and method snapshots.
    """
    with _CQTEST_INDEX_BUILD_LOCK:
        reason = _cqtest_index_rebuild_reason(project_root, implementations_output, methods_output)
        if not reason:
            return {"status": "fresh", "rebuilt": False, "reason": ""}
        implementations = build_cqtest_implementation_index(project_root)
        methods = build_cqtest_method_index(project_root)
        if not implementations:
            raise RuntimeError(f"No CQTest implementations found under {project_root}.")
        if not methods:
            raise RuntimeError(f"No CQTest methods found under {project_root}.")
        write_jsonl(implementations, implementations_output)
        write_jsonl(methods, methods_output)
        return {
            "status": "rebuilt",
            "rebuilt": True,
            "reason": reason,
            "implementation_count": len(implementations),
            "method_count": len(methods),
        }


def _cqtest_index_rebuild_reason(
    project_root: Path,
    implementations_output: Path,
    methods_output: Path,
) -> str:
    if not implementations_output.exists() or implementations_output.stat().st_size == 0:
        return "cqtest_implementation_index_missing"
    if not methods_output.exists() or methods_output.stat().st_size == 0:
        return "cqtest_method_index_missing"
    first_line = next((line for line in methods_output.read_text(encoding="utf-8").splitlines() if line.strip()), "{}")
    try:
        if json.loads(first_line).get("schema_version") != CQTEST_METHOD_SCHEMA_VERSION:
            return "cqtest_method_schema_changed"
    except (ValueError, AttributeError):
        return "cqtest_method_schema_changed"
    source_files = {
        path
        for pattern in CQTEST_IMPLEMENTATION_PATTERNS
        for path in project_root.glob(pattern)
        if path.is_file()
    }
    newest_source = max((path.stat().st_mtime for path in source_files), default=0.0)
    oldest_index = min(implementations_output.stat().st_mtime, methods_output.stat().st_mtime)
    if newest_source > oldest_index:
        return "cqtest_source_newer_than_index"
    return ""


def build_execution_controller_index(project_root: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    seen: set[Path] = set()
    for pattern in EXECUTION_CONTROLLER_PATTERNS:
        for path in project_root.glob(pattern):
            if not path.is_file() or path in seen:
                continue
            seen.add(path)
            text = path.read_text(encoding="utf-8", errors="ignore")
            if _test_type(text) != "Unknown":
                continue
            rel = path.relative_to(project_root).as_posix()
            entries.append(
                {
                    "name": path.stem,
                    "file": rel,
                    "type": "ExecutionController",
                    "module": _module_from_path(rel),
                    "used_classes": sorted(set(CLASS_RE.findall(text)))[:80],
                    "used_macros": sorted(set(MACRO_RE.findall(text))),
                    "assert_style": sorted(set(ASSERT_RE.findall(text))),
                    "summary": _summary(path.stem, text),
                    "source": "execution_controller",
                }
            )
    return entries


def attach_implementations(
    platform_cases: list[dict[str, object]],
    implementations: list[dict[str, object]],
) -> None:
    implementation_by_filter = {
        str(method.get("run_filter")): {"file": entry.get("file"), **method}
        for entry in implementations
        for method in entry.get("test_methods", [])  # type: ignore[union-attr]
        if isinstance(method, dict) and method.get("run_filter")
    }
    for case in platform_cases:
        run_filter = str(case.get("run_filter") or "")
        if run_filter in implementation_by_filter:
            case["implementation"] = implementation_by_filter[run_filter]


def write_jsonl(entries: list[dict[str, object]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            delete=False,
            dir=output.parent,
            prefix=output.name + ".",
            suffix=".tmp",
        ) as handle:
            temporary_path = Path(handle.name)
            for entry in entries:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        temporary_path.replace(output)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _test_type(text: str) -> str:
    if "CQTEST" in text or "TEST_CLASS" in text or "ACTOR_ANIMATION_TEST" in text or "ACTOR_ANIMATION_NETWORK_TEST" in text:
        return "CQTest"
    if "IMPLEMENT_SIMPLE_AUTOMATION_TEST" in text or "BEGIN_DEFINE_SPEC" in text:
        return "AutomationTest"
    return "Unknown"


def _module_from_path(rel: str) -> str:
    parts = rel.split("/")
    if "Source" in parts:
        index = parts.index("Source")
        if index + 1 < len(parts):
            return parts[index + 1]
    return ""


def _summary(name: str, text: str) -> str:
    first_comment = next((line.strip(" /") for line in text.splitlines() if line.strip().startswith("//")), "")
    return first_comment or f"Existing test file {name}"


def _platform_case_entry(row: dict[str, Any]) -> dict[str, object]:
    tags = _json_list(row.get("tags"))
    target_platforms = _json_list(row.get("target_platforms"))
    return {
        "name": row.get("name") or row.get("id") or "",
        "file": "",
        "type": str(row.get("framework") or "platform_case"),
        "module": "LyraGame",
        "used_classes": [],
        "used_macros": [],
        "assert_style": [],
        "summary": row.get("description") or row.get("name") or "",
        "source": "platform_test_case",
        "platform_case_id": row.get("id") or "",
        "framework": row.get("framework") or "",
        "suite": row.get("suite") or "",
        "automation_path": row.get("automation_path") or "",
        "run_filter": row.get("run_filter") or "",
        "map_name": row.get("map_name") or "",
        "tags": tags,
        "target_platforms": target_platforms,
        "status": row.get("status") or "",
        "priority": int(row.get("priority") or 0),
        "category_id": row.get("category_id") or "",
    }


def _test_classes(text: str) -> list[dict[str, object]]:
    classes: list[dict[str, object]] = [
        {
            "macro": item.get("macro") or "",
            "class_name": item.get("class_name") or "",
            "test_dir": item.get("test_dir") or "",
            "flags": item.get("flags") or "",
            "line": item.get("line") or 0,
            "custom_macro": bool(item.get("custom_macro")),
            "cloneable": bool(item.get("cloneable")),
            "base_fixture": item.get("base_fixture") or "",
            "setup_text": item.get("setup_text") or "",
            "teardown_text": item.get("teardown_text") or "",
            "class_text": item.get("class_text") or "",
        }
        for item in parse_test_classes(text)
    ]
    for match in AUTOMATION_TEST_RE.finditer(text):
        classes.append(
            {
                "macro": match.group(1),
                "class_name": match.group(2),
                "test_dir": match.group(3),
                "line": _line_number(text, match.start()),
            }
        )
    classes.sort(key=lambda value: int(value.get("line") or 0))
    return classes


def _test_methods(text: str) -> list[dict[str, object]]:
    methods: list[dict[str, object]] = []
    for match in TEST_METHOD_RE.finditer(text):
        methods.append(
            {
                "run_filter": match.group(1),
                "line": _line_number(text, match.start()),
            }
        )
    for match in AUTOMATION_TEST_RE.finditer(text):
        methods.append(
            {
                "run_filter": match.group(3),
                "class_name": match.group(2),
                "line": _line_number(text, match.start()),
            }
        )
    methods.sort(key=lambda value: int(value.get("line") or 0))
    return methods


def _extract_test_method(text: str, method_name: str, class_name: str = "") -> str:
    match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method_name) + r"\s*\)\s*\{", text)
    if not match and class_name:
        match = re.search(
            r"\bbool\s+" + re.escape(class_name) + r"::RunTest\s*\([^)]*\)\s*\{",
            text,
        )
    if not match:
        return ""
    open_index = text.find("{", match.start())
    closing = matching_brace(text, open_index)
    return text[match.start():closing + 1] if closing >= 0 else ""


def _owning_test_class(classes: list[object], method_line: int) -> dict[str, object]:
    candidates = [value for value in classes if isinstance(value, dict) and int(value.get("line") or 0) <= method_line]
    return max(candidates, key=lambda value: int(value.get("line") or 0), default={})


def _method_summary(name: str, block: str) -> str:
    comments = [line.strip(" /\t") for line in block.splitlines() if line.strip().startswith("//")]
    return comments[0] if comments else re.sub(r"_+", " ", name)


def _semantic_terms(text: str) -> list[str]:
    return semantic_keys(text)


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if not isinstance(value, str) or not value.strip():
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--output", default="LyraTestAgent/indexes/existing_tests.jsonl")
    parser.add_argument("--platform-output", default="LyraTestAgent/indexes/platform_test_cases.jsonl")
    parser.add_argument("--cqtest-output", default="LyraTestAgent/indexes/cqtest_implementations.jsonl")
    parser.add_argument("--controllers-output", default="LyraTestAgent/indexes/execution_controllers.jsonl")
    parser.add_argument("--methods-output", default="LyraTestAgent/indexes/cqtest_methods.jsonl")
    parser.add_argument("--platform-db", default="data/platform.db")
    args = parser.parse_args()
    project_root = Path(args.project_root)
    platform_db = Path(args.platform_db)
    platform_cases = build_platform_case_index(platform_db)
    implementations = build_cqtest_implementation_index(project_root)
    attach_implementations(platform_cases, implementations)
    controllers = build_execution_controller_index(project_root)
    methods = build_cqtest_method_index(project_root)
    write_jsonl(platform_cases + implementations + controllers, Path(args.output))
    write_jsonl(platform_cases, Path(args.platform_output))
    write_jsonl(implementations, Path(args.cqtest_output))
    write_jsonl(controllers, Path(args.controllers_output))
    write_jsonl(methods, Path(args.methods_output))
    from LyraTestAgent.tools.capability_audit import audit_capabilities, write_capability_audit

    symbol_index = Path("LyraTestAgent/indexes/lyra_symbols.jsonl")
    if symbol_index.exists():
        write_capability_audit(
            audit_capabilities(Path(args.methods_output), symbol_index),
            Path("LyraTestAgent/artifacts/capability_coverage.json"),
        )


if __name__ == "__main__":
    main()
