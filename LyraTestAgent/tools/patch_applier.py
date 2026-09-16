from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


class PatchApplyError(RuntimeError):
    pass


@dataclass(frozen=True)
class PatchFile:
    path: str
    content: str


def parse_new_file_patch(patch_text: str) -> list[PatchFile]:
    """Parse the deliberately small patch format emitted by LyraTestAgent.

    The agent currently only creates new C++ files. Keeping this parser strict is
    safer than accepting arbitrary diffs with incomplete update semantics.
    """
    files: list[PatchFile] = []
    current_path = ""
    current_lines: list[str] = []
    in_hunk = False
    is_new = False

    def flush() -> None:
        nonlocal current_path, current_lines, in_hunk, is_new
        if not current_path:
            return
        if not is_new or not in_hunk:
            raise PatchApplyError(f"Only complete new-file patches are supported: {current_path}")
        files.append(PatchFile(current_path, "\n".join(current_lines) + "\n"))
        current_path = ""
        current_lines = []
        in_hunk = False
        is_new = False

    for line in [*patch_text.splitlines(), "diff --git a/__end__ b/__end__"]:
        if line.startswith("diff --git "):
            flush()
            match = re.match(r"diff --git a/(.+) b/(.+)$", line)
            if not match or match.group(1) != match.group(2):
                if "__end__" not in line:
                    raise PatchApplyError("Patch paths are malformed or rename a file.")
                continue
            current_path = _safe_relative_path(match.group(2))
            continue
        if not current_path:
            continue
        if line == "new file mode 100644":
            is_new = True
        elif line.startswith("@@ "):
            in_hunk = True
        elif in_hunk:
            if line.startswith("+") and not line.startswith("+++"):
                current_lines.append(line[1:])
            elif line.startswith(("-", " ")):
                raise PatchApplyError(f"Patch updates existing content: {current_path}")

    if not files:
        raise PatchApplyError("Patch contains no new files.")
    return files


def apply_new_file_patch(patch_text: str, project_root: Path) -> list[str]:
    root = project_root.resolve()
    applied: list[str] = []
    for patch_file in parse_new_file_patch(patch_text):
        target = (root / patch_file.path).resolve()
        if root not in target.parents:
            raise PatchApplyError(f"Patch escapes project root: {patch_file.path}")
        if target.exists():
            raise PatchApplyError(f"Generated file already exists; refusing to overwrite: {patch_file.path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(patch_file.content, encoding="utf-8")
        applied.append(patch_file.path)
    return applied


def _safe_relative_path(value: str) -> str:
    normalized = value.replace("\\", "/").strip()
    path = Path(normalized)
    if not normalized or path.is_absolute() or ".." in path.parts:
        raise PatchApplyError(f"Unsafe patch path: {value}")
    return normalized
