from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
import threading
from pathlib import Path

from LyraTestAgent.tools.project_metadata import module_for_file


FUNC_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_:<>*&\s]+)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(")
SYMBOL_INDEX_SCHEMA_VERSION = 6
_INDEX_BUILD_LOCK = threading.Lock()
DEPENDENCY_START_RE = re.compile(r"(?:Public|Private)DependencyModuleNames\.AddRange")
QUOTED_RE = re.compile(r'"([^"]+)"')


def build_symbol_index(project_root: Path) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    symbols: list[dict[str, object]] = []
    dependencies: list[dict[str, object]] = []
    accessor_contract = _attribute_accessor_contract(project_root)
    source_by_stem: dict[str, list[Path]] = {}
    for path in (
        path
        for pattern in ("Source/**/*.cpp", "Plugins/**/Source/**/*.cpp")
        for path in project_root.glob(pattern)
    ):
        source_by_stem.setdefault(path.stem, []).append(path)

    for build_file in (
        path
        for pattern in ("Source/**/*.Build.cs", "Plugins/**/Source/**/*.Build.cs")
        for path in project_root.glob(pattern)
    ):
        text = build_file.read_text(encoding="utf-8", errors="ignore")
        module = build_file.stem.removesuffix(".Build")
        dependencies.append(
            {
                "module": module,
                "file": build_file.relative_to(project_root).as_posix(),
                "dependencies": sorted(set(_extract_dependencies(text))),
            }
        )

    for header in (
        path for pattern in ("Source/**/*.h", "Plugins/**/Source/**/*.h") for path in project_root.glob(pattern)
    ):
        text = header.read_text(encoding="utf-8", errors="ignore")
        rel = header.relative_to(project_root).as_posix()
        module = module_for_file(header, project_root)
        matching_sources = [
            path for path in source_by_stem.get(header.stem, [])
            if module_for_file(path, project_root) == module
        ]
        source = matching_sources[0] if len(matching_sources) == 1 else None
        declarations = _unreal_declarations(text)
        for kind, symbol, parent, body in declarations:
            if _valid_symbol(symbol):
                symbols.append(
                    _symbol_entry(
                        symbol, kind, header, source, module, parent, body, project_root, accessor_contract
                    )
                )
        reflected_symbols = {symbol for _, symbol, _, _ in declarations}
        for kind, symbol, parent, body in _plain_declarations(text):
            if _valid_symbol(symbol) and symbol not in reflected_symbols:
                symbols.append(
                    _symbol_entry(
                        symbol, kind, header, source, module, parent, body, project_root, accessor_contract
                    )
                )
    return symbols, dependencies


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


def ensure_symbol_indexes_fresh(
    project_root: Path,
    symbols_output: Path,
    dependencies_output: Path,
) -> dict[str, object]:
    with _INDEX_BUILD_LOCK:
        reason = _symbol_index_rebuild_reason(project_root, symbols_output, dependencies_output)
        if not reason:
            return {"status": "fresh", "rebuilt": False, "reason": "", "schema_version": SYMBOL_INDEX_SCHEMA_VERSION}
        symbols, dependencies = build_symbol_index(project_root)
        if not symbols:
            raise RuntimeError(f"No Lyra symbols found under {project_root}.")
        if not dependencies:
            raise RuntimeError(f"No module dependencies found under {project_root}.")
        write_jsonl(symbols, symbols_output)
        write_jsonl(dependencies, dependencies_output)
        return {
            "status": "rebuilt",
            "rebuilt": True,
            "reason": reason,
            "schema_version": SYMBOL_INDEX_SCHEMA_VERSION,
            "symbol_count": len(symbols),
            "dependency_count": len(dependencies),
        }


def _symbol_index_rebuild_reason(project_root: Path, symbols_output: Path, dependencies_output: Path) -> str:
    if not symbols_output.exists() or symbols_output.stat().st_size == 0:
        return "symbol_index_missing"
    if not dependencies_output.exists() or dependencies_output.stat().st_size == 0:
        return "dependency_index_missing"
    first_line = next(
        (line for line in symbols_output.read_text(encoding="utf-8", errors="ignore").splitlines() if line.strip()), ""
    )
    try:
        first_entry = json.loads(first_line)
    except (json.JSONDecodeError, TypeError):
        return "symbol_index_invalid"
    if int(first_entry.get("schema_version") or 0) != SYMBOL_INDEX_SCHEMA_VERSION:
        return "symbol_index_schema_changed"
    source_files = [
        path
        for pattern in (
            "Source/**/*.h",
            "Source/**/*.Build.cs",
            "Plugins/**/Source/**/*.h",
            "Plugins/**/Source/**/*.Build.cs",
        )
        for path in project_root.glob(pattern)
    ]
    newest_source = max((path.stat().st_mtime for path in source_files), default=0.0)
    if newest_source > min(symbols_output.stat().st_mtime, dependencies_output.stat().st_mtime):
        return "lyra_source_newer_than_index"
    return ""


def _symbol_entry(
    symbol: str,
    kind: str,
    header: Path,
    source: Path | None,
    module: str,
    parent: str | None,
    text: str,
    project_root: Path,
    accessor_contract: dict[str, str] | None = None,
) -> dict[str, object]:
    function_details = _extract_type_function_details(text, symbol, kind)
    if accessor_contract:
        code = _strip_comments_preserve_layout(text)
        for match in re.finditer(r"\bATTRIBUTE_ACCESSORS\s*\(\s*" + re.escape(symbol) + r"\s*,\s*([A-Za-z_]\w*)\s*\)", code):
            attribute = match.group(1)
            labels = list(re.finditer(r"\b(public|protected|private)\s*:", code[:match.start()]))
            access = labels[-1].group(1) if labels else ("public" if kind.lower() in {"struct", "ustruct"} else "private")
            for name, declaration in (
                (f"Get{attribute}", f"float Get{attribute}() const"),
                (f"Get{attribute}Attribute", f"static FGameplayAttribute Get{attribute}Attribute()"),
                (f"Set{attribute}", f"void Set{attribute}(float NewVal)"),
                (f"Init{attribute}", f"void Init{attribute}(float NewVal)"),
            ):
                if not any(item["name"] == name for item in function_details):
                    function_details.append({"name": name, "access": access, "declarations": [declaration],
                                             "generated_by": "ATTRIBUTE_ACCESSORS", "macro_contract": accessor_contract})
        function_details.sort(key=lambda item: str(item["name"]))
    return {
        "symbol": symbol,
        "schema_version": SYMBOL_INDEX_SCHEMA_VERSION,
        "type": kind,
        "header": header.relative_to(project_root).as_posix(),
        "source": source.relative_to(project_root).as_posix() if source else "",
        "module": module,
        "parent": parent or "",
        "source_revision": hashlib.sha256(header.read_bytes()).hexdigest(),
        # Keep all methods for retrieval, but expose only public methods to the
        # code generator.  A semantically relevant protected/private method is
        # useful search evidence but is not a safe callable API.
        "functions": [item["name"] for item in function_details],
        "callable_functions": [item["name"] for item in function_details if item["access"] == "public"],
        "function_details": function_details,
        "keywords": _keywords(symbol, header),
    }


def _attribute_accessor_contract(project_root: Path) -> dict[str, str] | None:
    relative = "Source/LyraGame/AbilitySystem/Attributes/LyraAttributeSet.h"
    provider = project_root / relative
    if not provider.is_file():
        return None
    code = _strip_comments_preserve_layout(provider.read_text(encoding="utf-8", errors="replace"))
    match = re.search(r"^\s*#define\s+ATTRIBUTE_ACCESSORS\s*\(ClassName,\s*PropertyName\)[^\r\n]*(?:\r?\n[^\r\n]*){4}", code, re.M)
    expected = ("GAMEPLAYATTRIBUTE_PROPERTY_GETTER(ClassName,PropertyName)",
                "GAMEPLAYATTRIBUTE_VALUE_GETTER(PropertyName)",
                "GAMEPLAYATTRIBUTE_VALUE_SETTER(PropertyName)",
                "GAMEPLAYATTRIBUTE_VALUE_INITTER(PropertyName)")
    compact = re.sub(r"\s+|\\", "", match.group(0)) if match else ""
    if not all(token in compact for token in expected):
        return None
    return {"file": relative, "sha256": hashlib.sha256(provider.read_bytes()).hexdigest()}


def _module_from_path(rel: str) -> str:
    parts = rel.split("/")
    if "Source" in parts:
        index = parts.index("Source")
        if index + 1 < len(parts):
            return parts[index + 1]
    return ""


def _keywords(symbol: str, path: Path) -> list[str]:
    text = f"{symbol} {path.stem} {' '.join(path.parts)}".lower()
    candidates = ["health", "damage", "weapon", "inventory", "ability", "tag", "pawn", "component", "gameplay"]
    return [item for item in candidates if item in text]


def _extract_dependencies(text: str) -> list[str]:
    dependencies: list[str] = []
    collecting = False
    for line in text.splitlines():
        if DEPENDENCY_START_RE.search(line):
            collecting = True
        if collecting:
            dependencies.extend(QUOTED_RE.findall(line))
            if "});" in line or ");" in line:
                collecting = False
    return dependencies


def _valid_symbol(symbol: str) -> bool:
    return symbol not in {"class", "struct", "enum", "public", "private", "protected"}


def _unreal_declarations(text: str) -> list[tuple[str, str, str, str]]:
    declarations: list[tuple[str, str, str, str]] = []
    for macro in re.finditer(r"\b(UCLASS|USTRUCT|UENUM)\s*\(", text):
        macro_end = _matching_delimiter(text, text.find("(", macro.start()), "(", ")")
        if macro_end < 0:
            continue
        declaration_start = _skip_space_and_comments(text, macro_end + 1)
        declaration = re.match(
            r"(?:class|struct|enum(?:\s+class)?)\s+"
            r"(?:(?:[A-Za-z_][A-Za-z0-9_]*_API|UE_API)\s+)?"
            r"([A-Za-z_][A-Za-z0-9_]*)"
            r"\s*(?:\:\s*([^\{;]+))?\s*\{",
            text[declaration_start:],
        )
        if not declaration:
            continue
        symbol = declaration.group(1)
        bases = str(declaration.group(2) or "")
        parent_match = re.search(r"(?:public|protected|private)?\s*([A-Za-z_][A-Za-z0-9_:<>]*)", bases)
        parent = parent_match.group(1) if parent_match else ""
        open_brace = declaration_start + declaration.end() - 1
        close_brace = _matching_delimiter(text, open_brace, "{", "}")
        if close_brace < 0:
            continue
        declarations.append((macro.group(1), symbol, parent, text[open_brace + 1 : close_brace]))
    return declarations


def _plain_declarations(text: str) -> list[tuple[str, str, str, str]]:
    text = _strip_comments_preserve_layout(text)
    declarations: list[tuple[str, str, str, str]] = []
    pattern = re.compile(
        r"\b(class|struct)\s+(?:(?:[A-Za-z_][A-Za-z0-9_]*_API|UE_API)\s+)?"
        r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:\:\s*([^\{;]+))?\s*\{"
    )
    for match in pattern.finditer(text):
        bases = str(match.group(3) or "")
        parent_match = re.search(r"(?:public|protected|private)?\s*([A-Za-z_][A-Za-z0-9_:<>]*)", bases)
        open_brace = match.end() - 1
        close_brace = _matching_delimiter(text, open_brace, "{", "}")
        if close_brace >= 0:
            declarations.append(
                (
                    match.group(1),
                    match.group(2),
                    parent_match.group(1) if parent_match else "",
                    text[open_brace + 1 : close_brace],
                )
            )
    return declarations


def _extract_type_functions(body: str, symbol: str) -> list[str]:
    return [item["name"] for item in _extract_type_function_details(body, symbol, "class")]


def _extract_type_function_details(body: str, symbol: str, kind: str) -> list[dict[str, object]]:
    blocked = {
        symbol,
        "GENERATED_BODY",
        "UFUNCTION",
        "UPROPERTY",
        "ATTRIBUTE_ACCESSORS",
        "UE_DECLARE_GAMEPLAY_TAG_EXTERN",
        "if",
        "for",
        "while",
        "switch",
    }
    code = _strip_comments_preserve_layout(body)
    default_access = "public" if str(kind).lower() in {"struct", "ustruct"} else "private"
    details: dict[str, dict[str, object]] = {}
    for match in FUNC_RE.finditer(code):
        name = match.group(2)
        if name in blocked or name.startswith("GENERATED_"):
            continue
        # FUNC_RE may start at the access label itself because its return-type
        # prefix is intentionally broad.  Resolve access at the function name,
        # not at the beginning of the whole declaration match.
        labels = list(re.finditer(r"\b(public|protected|private)\s*:", code[: match.start(2)]))
        access = labels[-1].group(1) if labels else default_access
        current = details.get(name)
        opening = match.end() - 1
        closing = _matching_delimiter(code, opening, "(", ")")
        declaration = ""
        if closing >= opening:
            prefix = re.split(r"[;{}]|\b(?:public|protected|private)\s*:", match.group(1))[-1].strip()
            suffix = re.match(r"\s*(?:const\b|noexcept\b|override\b|final\b|\s)*", code[closing + 1 :])
            declaration = re.sub(
                r"\s+", " ", prefix + " " + code[match.start(2) : closing + 1] + (suffix.group(0) if suffix else "")
            ).strip()
        if current is None or (current["access"] != "public" and access == "public"):
            details[name] = {"name": name, "access": access, "declarations": [declaration] if declaration else []}
        elif access == current["access"] and declaration and declaration not in current["declarations"]:
            current["declarations"].append(declaration)
    return [details[name] for name in sorted(details)]


def _strip_comments_preserve_layout(text: str) -> str:
    return re.sub(
        r"/\*[\s\S]*?\*/|//[^\r\n]*",
        lambda match: re.sub(r"[^\r\n]", " ", match.group(0)),
        text,
    )


def _skip_space_and_comments(text: str, start: int) -> int:
    index = start
    while index < len(text):
        whitespace = re.match(r"\s+", text[index:])
        if whitespace:
            index += whitespace.end()
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index + 2)
            index = len(text) if newline < 0 else newline + 1
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
            continue
        break
    return index


def _matching_delimiter(text: str, start: int, opening: str, closing: str) -> int:
    if start < 0 or start >= len(text) or text[start] != opening:
        return -1
    depth = 0
    quote = ""
    escaped = False
    index = start
    while index < len(text):
        char = text[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            index += 1
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index + 2)
            index = len(text) if newline < 0 else newline + 1
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
            continue
        if char in {'"', "'"}:
            quote = char
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--symbols-output", default="LyraTestAgent/indexes/lyra_symbols.jsonl")
    parser.add_argument("--dependencies-output", default="LyraTestAgent/indexes/module_dependencies.jsonl")
    args = parser.parse_args()
    symbols, dependencies = build_symbol_index(Path(args.project_root))
    write_jsonl(symbols, Path(args.symbols_output))
    write_jsonl(dependencies, Path(args.dependencies_output))


if __name__ == "__main__":
    main()
