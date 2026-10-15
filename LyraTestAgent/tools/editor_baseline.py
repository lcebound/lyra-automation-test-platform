from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any


class EditorBaselineError(RuntimeError):
    pass


def stage_editor_baseline(source_root: Path, project_root: Path, engine_root: Path) -> dict[str, Any]:
    """Copy only matching Editor module manifests and DLLs into a new worktree."""
    engine_manifest = engine_root / "Engine" / "Binaries" / "Win64" / "UnrealEditor.modules"
    engine_build_id = _read_manifest(engine_manifest).get("BuildId")
    if not engine_build_id:
        raise EditorBaselineError(f"Engine module manifest has no BuildId: {engine_manifest}")

    manifest_paths = [source_root / "Binaries" / "Win64" / "UnrealEditor.modules"]
    manifest_paths.extend((source_root / "Plugins").glob("**/Binaries/Win64/UnrealEditor.modules"))
    staged: list[dict[str, Any]] = []
    total_bytes = 0
    for source_manifest in sorted(manifest_paths):
        if not source_manifest.is_file():
            raise EditorBaselineError(f"Project Editor module manifest is missing: {source_manifest}")
        relative_dir = source_manifest.parent.relative_to(source_root)
        destination_dir = project_root / relative_dir
        if relative_dir.parts[0] == "Plugins":
            plugin_root = project_root / source_manifest.parent.parent.parent.relative_to(source_root)
            if not plugin_root.is_dir():
                raise EditorBaselineError(f"Plugin directory is missing from worktree: {plugin_root}")
        manifest = _read_manifest(source_manifest)
        if manifest.get("BuildId") != engine_build_id:
            raise EditorBaselineError(f"Editor BuildId mismatch: {source_manifest}")
        modules = manifest.get("Modules")
        if not isinstance(modules, dict) or not modules:
            raise EditorBaselineError(f"Editor module manifest has no modules: {source_manifest}")
        for module, filename in sorted(modules.items()):
            if not isinstance(filename, str) or Path(filename).name != filename or not filename.lower().endswith(".dll"):
                raise EditorBaselineError(f"Unsafe Editor module filename in {source_manifest}: {module}")
            source_file = source_manifest.parent / filename
            if not source_file.is_file():
                raise EditorBaselineError(f"Editor module binary is missing: {source_file}")
            destination = destination_dir / filename
            if destination.exists():
                raise EditorBaselineError(f"Refusing to replace workspace binary: {destination}")
            destination_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, destination)
            size = destination.stat().st_size
            total_bytes += size
            staged.append({"path": str(destination.relative_to(project_root)), "bytes": size, "sha256": _sha256(destination)})
        destination_manifest = destination_dir / "UnrealEditor.modules"
        if destination_manifest.exists():
            raise EditorBaselineError(f"Refusing to replace workspace module manifest: {destination_manifest}")
        shutil.copy2(source_manifest, destination_manifest)
        size = destination_manifest.stat().st_size
        total_bytes += size
        staged.append({"path": str(destination_manifest.relative_to(project_root)), "bytes": size, "sha256": _sha256(destination_manifest)})
    target_info = stage_target_info_cache(source_root, project_root)
    return {"engine_build_id": engine_build_id, "files": staged, "bytes": total_bytes, "source_root": str(source_root),
            "target_info_cache": target_info}


def stage_target_info_cache(source_root: Path, project_root: Path) -> dict[str, Any]:
    """Reuse target discovery only when every target rule matches the source."""
    source = source_root / "Intermediate" / "TargetInfo.json"
    destination = project_root / "Intermediate" / "TargetInfo.json"
    if not source.is_file() or destination.exists():
        return {"staged": False, "reason": "missing_source_or_existing_destination"}
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
        targets = payload["Targets"]
        if not isinstance(targets, list) or not targets:
            return {"staged": False, "reason": "invalid_target_cache"}
        copied = []
        paths = set()
        for target in targets:
            path = (source.parent / target["Path"]).resolve()
            if not path.is_relative_to(source_root.resolve()) or not path.is_file() or not path.name.endswith(".Target.cs"):
                return {"staged": False, "reason": "unsafe_target_path"}
            relative = path.relative_to(source_root.resolve())
            other = (project_root / relative).resolve()
            if not other.is_relative_to(project_root.resolve()) or not other.is_file() or _sha256(path) != _sha256(other):
                return {"staged": False, "reason": "target_rules_differ"}
            if path.stat().st_mtime > source.stat().st_mtime:
                return {"staged": False, "reason": "source_cache_is_stale"}
            paths.add(relative.as_posix())
            copied.append({**target, "Path": str(Path("..") / relative)})
        actual = {path.relative_to(source_root).as_posix() for folder in ("Source", "Plugins", "Platforms", "Restricted")
                  for path in (source_root / folder).glob("**/*.Target.cs")}
        if paths != actual:
            return {"staged": False, "reason": "target_set_differs"}
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps({**payload, "Targets": copied}, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"staged": True, "target_count": len(copied), "sha256": _sha256(destination)}
    except (KeyError, TypeError, ValueError, OSError):
        return {"staged": False, "reason": "invalid_target_cache"}


def verify_editor_baseline(project_root: Path, baseline: dict[str, Any]) -> bool:
    files = baseline.get("files")
    if not isinstance(files, list) or not files:
        return False
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            return False
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts:
            return False
        path = project_root / relative
        if not path.is_file() or path.stat().st_size != entry.get("bytes") or _sha256(path) != entry.get("sha256"):
            return False
    return True


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise EditorBaselineError(f"Unable to read Editor module manifest: {path}") from exc
    if not isinstance(value, dict):
        raise EditorBaselineError(f"Invalid Editor module manifest: {path}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
