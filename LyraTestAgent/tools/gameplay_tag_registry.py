"""Exact project GameplayTag names from config and native registrations.

This is implementation metadata, not a source of product expectations.
"""
from __future__ import annotations

import re
from pathlib import Path

from LyraTestAgent.tools.execution_plan import strip_cpp_comments


def registered_gameplay_tags(project_root: Path) -> list[str]:
    tags = set()
    config_files = list((project_root / "Config").rglob("*.ini"))
    config_files.extend((project_root / "Plugins").glob("**/Config/**/*.ini"))
    for path in config_files:
        text = path.read_text(encoding="utf8", errors="replace")
        tags.update(re.findall(r'(?m)^\s*\+?GameplayTagList\s*=\s*\(\s*Tag\s*=\s*"([A-Za-z0-9_.]+)"', text))
    for folder in (project_root / "Source", project_root / "Plugins"):
        for path in folder.rglob("*"):
            if path.suffix not in {".h", ".cpp"} or set(path.parts) & {"Intermediate", "Binaries"}:
                continue
            text = strip_cpp_comments(path.read_text(encoding="utf8", errors="replace"))
            tags.update(re.findall(r'\bUE_DEFINE_GAMEPLAY_TAG(?:_COMMENT|_STATIC)?\s*\(\s*\w+\s*,\s*"([A-Za-z0-9_.]+)"', text))
    # Parent tags are registered implicitly by the GameplayTag manager.
    tags.update(".".join(parts[:index]) for tag in list(tags)
                for parts in [tag.split(".")] for index in range(1, len(parts)))
    return sorted(tags)


def unknown_requested_tags(cpp: str, registered: list[str]) -> list[str]:
    code = strip_cpp_comments(cpp)
    requests = re.findall(r'\bRequestGameplayTag\s*\(\s*(?:FName\s*\(\s*)?(?:TEXT\s*\(\s*)?"([A-Za-z0-9_.]+)"', code)
    return sorted(set(requests) - set(registered))
