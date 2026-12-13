"""Resolve C++ module ownership from build files, including flat plugin layouts."""
from __future__ import annotations

from pathlib import Path


def module_for_file(path: Path, project_root: Path) -> str:
    root = project_root.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        return ""
    for parent in resolved.parents:
        if not parent.is_relative_to(root):
            break
        builds = sorted(parent.glob("*.Build.cs"))
        if len(builds) == 1:
            return builds[0].name.removesuffix(".Build.cs")
        if len(builds) > 1:
            return ""  # Ambiguous ownership must not become a guessed dependency.
    parts = resolved.relative_to(root).parts
    if "Source" in parts:
        index = parts.index("Source") + 1
        if index < len(parts) - 1 and parts[index] not in {"Public", "Private", "Classes"}:
            return parts[index]
    return ""
