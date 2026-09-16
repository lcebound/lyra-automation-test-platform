from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from LyraTestAgent.tools.patch_guard import patch_guard
from LyraTestAgent.tools.symbol_lookup import symbol_lookup
from LyraTestAgent.tools.ue_log_parser import parse_unreal_log


SUPPORTED_ERRORS = {"MissingInclude", "UnknownType", "TestNotDiscovered"}


class RepairError(RuntimeError):
    pass


@dataclass(frozen=True)
class RepairResult:
    repaired: bool
    patch: str
    actions: list[dict[str, str]]
    parsed_log: dict[str, Any]
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "repaired": self.repaired,
            "actions": self.actions,
            "parsed_log": self.parsed_log,
            "reason": self.reason,
        }


def repair_patch_from_log(
    patch_text: str,
    log_path: Path,
    symbols_index: Path,
    cqtest_index: Path | None = None,
) -> RepairResult:
    parsed = parse_unreal_log(log_path)
    errors = parsed.get("errors") if isinstance(parsed.get("errors"), list) else []
    if not errors:
        return RepairResult(False, patch_text, [], parsed, "No structured log errors were found.")

    unsupported = [error for error in errors if error.get("error_type") not in SUPPORTED_ERRORS]
    if unsupported and not any(error.get("error_type") in SUPPORTED_ERRORS for error in errors):
        raise RepairError("No supported repairable errors found. Supported: MissingInclude, UnknownType, TestNotDiscovered.")

    actions: list[dict[str, str]] = []
    current = patch_text
    for error in errors:
        error_type = str(error.get("error_type") or "")
        if error_type not in SUPPORTED_ERRORS:
            continue
        if error_type == "MissingInclude":
            current, action = _repair_missing_include(current, error, symbols_index, cqtest_index)
        elif error_type == "UnknownType":
            current, action = _repair_unknown_type(current, error, symbols_index, cqtest_index)
        elif error_type == "TestNotDiscovered":
            current, action = _repair_test_not_discovered(current)
        else:
            continue
        actions.append(action)
        break

    if not actions:
        raise RepairError("Structured errors were found, but no strict repair action could be derived.")

    guard = patch_guard(current, dependency_fix=False)
    if guard["status"] != "pass":
        raise RepairError("Repaired patch failed PatchGuard: " + json.dumps(guard["errors"], ensure_ascii=False))

    return RepairResult(True, current, actions, parsed)


def _repair_missing_include(
    patch_text: str,
    error: dict[str, Any],
    symbols_index: Path,
    cqtest_index: Path | None,
) -> tuple[str, dict[str, str]]:
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    include = str(details.get("include") or "")
    if not include:
        raise RepairError("MissingInclude error did not provide an include name.")
    if _patch_has_include(patch_text, include):
        raise RepairError(f"Patch already contains the missing include: {include}")

    basename = Path(include).stem
    symbol = _symbol_from_header_stem(basename, symbols_index)
    source = "lyra_symbols"
    if not symbol and cqtest_index is not None:
        symbol = _cqtest_header_from_stem(basename, cqtest_index)
        source = "cqtest_implementations"
    if not symbol:
        raise RepairError(f"No indexed symbol owns missing include: {include}")
    header = _indexed_include_path(symbol)
    if not header:
        raise RepairError(f"Indexed symbol has no header for missing include: {include}")
    return _insert_include(patch_text, header), {"type": "add_include", "header": header, "source": f"MissingInclude:{source}"}


def _repair_unknown_type(
    patch_text: str,
    error: dict[str, Any],
    symbols_index: Path,
    cqtest_index: Path | None,
) -> tuple[str, dict[str, str]]:
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    symbol_name = str(details.get("symbol") or "")
    if not symbol_name:
        raise RepairError("UnknownType error did not provide a symbol name.")
    symbol = symbol_lookup(symbol_name, symbols_index)
    source = "lyra_symbols"
    if not symbol and cqtest_index is not None:
        symbol = _cqtest_symbol_lookup(symbol_name, cqtest_index)
        source = "cqtest_implementations"
    if not symbol:
        raise RepairError(f"Unknown symbol is not present in lyra_symbols or CQTest implementation indexes: {symbol_name}")
    header = _indexed_include_path(symbol)
    if not header:
        raise RepairError(f"Indexed symbol has no header: {symbol_name}")
    if _patch_has_include(patch_text, header):
        raise RepairError(f"Patch already contains include for symbol {symbol_name}: {header}")
    return _insert_include(patch_text, header), {"type": "add_include", "header": header, "symbol": symbol_name, "source": f"UnknownType:{source}"}


def _repair_test_not_discovered(patch_text: str) -> tuple[str, dict[str, str]]:
    if "EAutomationTestFlags::EngineFilter" in patch_text:
        repaired = patch_text.replace("EAutomationTestFlags::EngineFilter", "EAutomationTestFlags::ProductFilter", 1)
        return repaired, {"type": "replace_flag", "from": "EngineFilter", "to": "ProductFilter", "source": "TestNotDiscovered"}
    if "TEST_CLASS_WITH_FLAGS" in patch_text and "EAutomationTestFlags::ProductFilter" in patch_text:
        raise RepairError("CQTest patch already uses TEST_CLASS_WITH_FLAGS with ProductFilter; no strict TestNotDiscovered repair is available.")
    if "TEST_CLASS_WITH_FLAGS" in patch_text:
        raise RepairError("CQTest patch uses TEST_CLASS_WITH_FLAGS, but no strict flag replacement rule matched.")
    if "IMPLEMENT_SIMPLE_AUTOMATION_TEST" not in patch_text:
        raise RepairError("Patch contains neither CQTest TEST_CLASS_WITH_FLAGS nor IMPLEMENT_SIMPLE_AUTOMATION_TEST.")
    raise RepairError("No strict TestNotDiscovered repair rule matched.")


def _insert_include(patch_text: str, header: str) -> str:
    plus_include = f'+#include "{header}"'
    if plus_include in patch_text:
        return patch_text
    lines = patch_text.splitlines()
    insert_at = -1
    for index, line in enumerate(lines):
        if line.startswith("+#include "):
            insert_at = index
    if insert_at < 0:
        raise RepairError("Patch does not contain an include block.")
    lines.insert(insert_at + 1, plus_include)
    return "\n".join(lines) + ("\n" if patch_text.endswith("\n") else "")


def _patch_has_include(patch_text: str, include: str) -> bool:
    normalized = include.replace("\\", "/")
    return f'#include "{normalized}"' in patch_text or f"#include <{normalized}>" in patch_text


def _symbol_from_header_stem(stem: str, symbols_index: Path) -> dict[str, Any] | None:
    if not symbols_index.exists():
        return None
    for line in symbols_index.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        header = str(entry.get("header") or "")
        if Path(header).stem.lower() == stem.lower():
            return entry
    return None


def _cqtest_symbol_lookup(symbol_name: str, cqtest_index: Path) -> dict[str, Any] | None:
    if not cqtest_index.exists():
        return None
    for line in cqtest_index.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        file = str(entry.get("file") or "")
        used_classes = {str(item) for item in entry.get("used_classes", []) or []}
        if symbol_name in used_classes and file.endswith(".h"):
            return {"symbol": symbol_name, "header": file}
    return None


def _cqtest_header_from_stem(stem: str, cqtest_index: Path) -> dict[str, Any] | None:
    if not cqtest_index.exists():
        return None
    for line in cqtest_index.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        file = str(entry.get("file") or "")
        if file.endswith(".h") and Path(file).stem.lower() == stem.lower():
            return {"symbol": stem, "header": file}
    return None


def _indexed_include_path(entry: dict[str, Any]) -> str:
    return _ue_include_path(str(entry.get("header") or ""))


def _ue_include_path(index_header: str) -> str:
    parts = index_header.replace("\\", "/").split("/")
    if "Private" in parts:
        private_index = parts.index("Private")
        if private_index + 1 < len(parts):
            return "/".join(parts[private_index + 1 :])
    if "Source" in parts:
        source_index = parts.index("Source")
        if source_index + 2 < len(parts):
            return "/".join(parts[source_index + 2 :])
    return index_header.replace("\\", "/")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--patch", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--symbols", default="LyraTestAgent/indexes/lyra_symbols.jsonl")
    parser.add_argument("--cqtest-index", default="LyraTestAgent/indexes/cqtest_implementations.jsonl")
    parser.add_argument("--output")
    args = parser.parse_args()

    patch_path = Path(args.patch)
    try:
        result = repair_patch_from_log(
            patch_path.read_text(encoding="utf-8"),
            Path(args.log),
            Path(args.symbols),
            Path(args.cqtest_index),
        )
    except Exception as exc:
        print(json.dumps({"repaired": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        raise SystemExit(1)
    if args.output:
        Path(args.output).write_text(result.patch, encoding="utf-8")
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
