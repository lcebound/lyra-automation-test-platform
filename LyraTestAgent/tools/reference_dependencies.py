"""Read-only dependency expansion for retrieved CQTest implementations."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.build_lyra_symbols_index import _plain_declarations, _extract_type_function_details
from LyraTestAgent.tools.cpp_value_flow import observation_code, local_helper_bodies, reachable_helper_code
from LyraTestAgent.tools.test_ir import parse_test_classes, owning_test_class, matching_brace


def reference_api_sources(
    project_root: Path, references: list[dict[str, Any]], symbol_index: Path | None = None,
) -> list[dict[str, Any]]:
    """Include referenced types, their parents and public file-local helpers.

    File-local declarations are evidence for copying their definitions, not
    permission to include a .cpp or call its private functions from elsewhere.
    """
    root = project_root.resolve()
    files = {}
    contexts = []
    for reference in references:
        relative = str((reference.get("implementation") or {}).get("file") or "")
        path = (root / relative).resolve()
        if relative and path.is_relative_to(root) and path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            method = str((reference.get("implementation") or {}).get("run_filter") or "")
            match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method) + r"\s*\)\s*\{", text) if method else None
            if not match:
                continue
            closing = matching_brace(text, match.end() - 1)
            if closing < 0:
                continue
            info = owning_test_class(parse_test_classes(text), match.start())
            class_text = str(info.get("class_text") or "")
            first_class = min((int(item.get("start") or 0) for item in parse_test_classes(text)), default=0)
            support = text[:first_class]
            active = text[match.start():closing + 1] + "\n" + str(info.get("setup_text") or "")
            active = reachable_helper_code(active, local_helper_bodies(support + "\n" + class_text))
            # Include declared field types, without borrowing other test bodies.
            fields = re.findall(r"\b(?:[A-Za-z_]\w*\s*[*&]|T\w+\s*<[^;{}]+>)\s*\w+\s*(?:=[^;]+)?;", observation_code(class_text))
            contexts.append(active + "\n" + support + "\n" + "\n".join(fields))
            files[relative] = text
    identifiers = set(re.findall(r"\b[A-Za-z_]\w*\b", observation_code("\n".join(contexts))))
    index = symbol_index or Path(__file__).resolve().parents[1] / "indexes/lyra_symbols.jsonl"
    indexed = [json.loads(line) for line in index.read_text(encoding="utf-8").splitlines() if line.strip()] if index.exists() else []
    selected = [source for source in indexed if source.get("symbol") in identifiers]
    while True:
        parents = {source.get("parent") for source in selected}
        additions = [source for source in indexed if source.get("symbol") in parents and source not in selected]
        if not additions:
            break
        selected.extend(additions)
    for relative, text in files.items():
        first_test = re.search(r"\b(?:TEST_CLASS\w*|ACTOR_ANIMATION\w*_TEST)\s*\(", observation_code(text))
        if not first_test:
            continue
        prefix = text[:first_test.start()]
        for kind, name, parent, body in _plain_declarations(prefix):
            if name not in identifiers:
                continue
            details = _extract_type_function_details(body, name, kind)
            public = [item["name"] for item in details if item["access"] == "public"]
            if not public:
                continue
            selected.append({"symbol": name, "parent": parent or "", "header": relative,
                             "source": relative, "include": "", "functions": public,
                             "callable_functions": public, "function_details": details,
                             "source_revision": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                             "origin": "reference_file_local", "capabilities": {}})
    return selected
