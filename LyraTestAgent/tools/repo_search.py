from __future__ import annotations

from pathlib import Path


TEXT_SUFFIXES = {".h", ".hpp", ".cpp", ".cs", ".ini", ".uproject", ".uplugin", ".md", ".txt"}


def iter_source_files(root: Path, patterns: list[str] | None = None) -> list[Path]:
    patterns = patterns or ["**/*"]
    files: list[Path] = []
    for pattern in patterns:
        for path in root.glob(pattern):
            if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
                files.append(path)
    return sorted(set(files))


def search_text(root: Path, query: str, patterns: list[str] | None = None, limit: int = 50) -> list[dict[str, object]]:
    query_lower = query.lower()
    results: list[dict[str, object]] = []
    for path in iter_source_files(root, patterns):
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for index, line in enumerate(lines, start=1):
            if query_lower in line.lower():
                results.append({"file": str(path), "line": index, "text": line.strip()})
                if len(results) >= limit:
                    return results
    return results

