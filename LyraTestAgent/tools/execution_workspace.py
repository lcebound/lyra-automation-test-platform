from __future__ import annotations

import json
import hashlib
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.patch_applier import apply_new_file_patch
from LyraTestAgent.tools.editor_baseline import stage_editor_baseline, verify_editor_baseline


class ExecutionWorkspaceError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExecutionWorkspace:
    run_id: str
    root: Path
    project_root: Path
    config_path: Path
    source_project_root: Path
    applied_files: list[str]
    strategy: str = "git_worktree"
    manifest_path: Path | None = None
    baseline: dict[str, Any] | None = None
    disk_preflight: dict[str, Any] | None = None
    source_snapshot: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "root": str(self.root),
            "project_root": str(self.project_root),
            "config_path": str(self.config_path),
            "source_project_root": str(self.source_project_root),
            "applied_files": self.applied_files,
            "strategy": self.strategy,
            "manifest_path": str(self.manifest_path) if self.manifest_path else "",
            "baseline": self.baseline or {},
            "disk_preflight": self.disk_preflight or {},
            "source_snapshot": self.source_snapshot or {},
        }


def prepare_execution_workspace(
    config_path: Path,
    patch_text: str,
    artifacts_root: Path,
    run_id: str | None = None,
) -> ExecutionWorkspace:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    source_root = Path(str(config["project_root"])).resolve()
    if not source_root.exists():
        raise ExecutionWorkspaceError(f"Lyra project root does not exist: {source_root}")
    _require_git_repository(source_root)

    identifier = run_id or uuid.uuid4().hex[:12]
    directory_id = re.sub(r"[^A-Za-z0-9_-]", "_", identifier)
    if len(directory_id) > 20:
        directory_id = hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:12]
    configured_root = str(config.get("execution_workspace_root") or "").strip()
    workspace_parent = Path(configured_root) if configured_root else artifacts_root
    workspace_parent = workspace_parent.resolve()
    if workspace_parent == source_root or source_root in workspace_parent.parents:
        raise ExecutionWorkspaceError("execution_workspace_root must be outside the source Git repository.")
    workspace_parent.mkdir(parents=True, exist_ok=True)
    disk_preflight = _check_disk_budget(source_root, workspace_parent, config)
    root = (workspace_parent / directory_id).resolve()
    project_root = root / "project"
    if root.exists():
        raise ExecutionWorkspaceError(f"Execution workspace already exists: {root}")
    root.mkdir(parents=True, exist_ok=False)

    command = ["git", "-C", str(source_root), "worktree", "add", "--detach", str(project_root), "HEAD"]
    completed = subprocess.run(
        command, text=True, capture_output=True, check=False, timeout=120, encoding="utf-8", errors="replace"
    )
    if completed.returncode != 0:
        shutil.rmtree(root, ignore_errors=True)
        raise ExecutionWorkspaceError(
            "Unable to create isolated Git worktree: " + (completed.stderr or completed.stdout).strip()
        )

    try:
        # Retrieval reads the current checkout, not HEAD. Preserve those exact
        # existing inputs in isolation; this is not a generated business patch.
        snapshot = _stage_source_snapshot(source_root, project_root)
        applied = apply_new_file_patch(patch_text, project_root)
        baseline = None
        if config.get("execution_reuse_editor_baseline"):
            engine_root = Path(str(config.get("ue_root") or "")).resolve()
            baseline = stage_editor_baseline(source_root, project_root, engine_root)
            if not verify_editor_baseline(project_root, baseline):
                raise ExecutionWorkspaceError("Staged Editor baseline failed integrity verification.")
            baseline.update(_git_provenance(source_root))
        isolated_config = dict(config)
        isolated_config["project_root"] = str(project_root)
        if baseline:
            isolated_config["default_target"] = "UnrealEditor"
        source_project_path = Path(str(config["project_path"]))
        try:
            relative_project_path = source_project_path.resolve().relative_to(source_root)
        except ValueError as exc:
            raise ExecutionWorkspaceError("project_path must be inside project_root for isolated execution.") from exc
        isolated_config["project_path"] = str(project_root / relative_project_path)
        isolated_config["execution_source_project_root"] = str(source_root)
        isolated_config["execution_source_snapshot"] = snapshot
        if baseline:
            isolated_config["execution_editor_baseline"] = baseline
        workspace_config = root / "lyra_paths.json"
        workspace_config.write_text(json.dumps(isolated_config, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest_path = root / ".lyra_agent_workspace.json"
        workspace = ExecutionWorkspace(
            run_id=identifier,
            root=root,
            project_root=project_root,
            config_path=workspace_config,
            source_project_root=source_root,
            applied_files=applied,
            manifest_path=manifest_path,
            baseline=baseline,
            disk_preflight=disk_preflight,
            source_snapshot=snapshot,
        )
        mark_execution_workspace(workspace, "prepared")
        return workspace
    except Exception:
        _remove_worktree(source_root, project_root)
        shutil.rmtree(root, ignore_errors=True)
        raise


def remove_execution_workspace(workspace: ExecutionWorkspace) -> None:
    _remove_worktree(workspace.source_project_root, workspace.project_root)
    shutil.rmtree(workspace.root, ignore_errors=True)


def mark_execution_workspace(workspace: ExecutionWorkspace, status: str) -> None:
    manifest_path = workspace.manifest_path or workspace.root / ".lyra_agent_workspace.json"
    existing: dict[str, Any] = {}
    if manifest_path.exists():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload = {
        **existing,
        **workspace.to_dict(),
        "status": status,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "created_at": existing.get("created_at") or datetime.now(timezone.utc).isoformat(),
    }
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def cleanup_finished_workspaces(config_path: Path, keep: int = 5) -> list[str]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    configured_parent = str(config.get("execution_workspace_root") or "").strip()
    if not configured_parent:
        return []
    parent = Path(configured_parent)
    if not parent.exists() or not parent.is_dir():
        return []
    candidates: list[tuple[float, Path, dict[str, Any]]] = []
    for manifest in parent.glob("*/.lyra_agent_workspace.json"):
        value = json.loads(manifest.read_text(encoding="utf-8"))
        if value.get("status") not in {"passed", "failed", "blocked"}:
            continue
        candidates.append((manifest.stat().st_mtime, manifest.parent, value))
    candidates.sort(reverse=True)
    removed: list[str] = []
    for _, root, value in candidates[max(0, keep) :]:
        source_root = Path(str(value.get("source_project_root") or "")).resolve()
        project_root = Path(str(value.get("project_root") or "")).resolve()
        if root.resolve().parent != parent.resolve() or project_root.parent != root.resolve():
            continue
        _remove_worktree(source_root, project_root)
        shutil.rmtree(root, ignore_errors=True)
        removed.append(str(root))
    return removed


def _require_git_repository(project_root: Path) -> None:
    completed = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", "--show-toplevel"],
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        raise ExecutionWorkspaceError(
            "Real execution requires a Git project so LyraTestAgent can create an isolated worktree."
        )
    top_level = Path(completed.stdout.strip()).resolve()
    if top_level != project_root:
        raise ExecutionWorkspaceError(f"Configured project_root is not the Git repository root: {project_root}")


def _check_disk_budget(source_root: Path, workspace_parent: Path, config: dict[str, Any]) -> dict[str, Any]:
    completed = subprocess.run(
        ["git", "-C", str(source_root), "ls-files", "-z", "--cached"],
        capture_output=True, check=False, timeout=120,
    )
    if completed.returncode != 0:
        raise ExecutionWorkspaceError("Unable to estimate tracked project size before worktree checkout.")
    tracked_bytes = 0
    tracked_files = 0
    for encoded in completed.stdout.split(b"\0"):
        if not encoded:
            continue
        path = source_root / encoded.decode("utf-8", errors="surrogateescape")
        try:
            tracked_bytes += path.stat().st_size
            tracked_files += 1
        except FileNotFoundError:
            continue
    free_bytes = shutil.disk_usage(workspace_parent).free
    reserve_gib = float(config.get("execution_disk_reserve_gib", 8))
    max_worktree_gib = float(config.get("execution_max_worktree_gib", 0))
    if reserve_gib < 0 or max_worktree_gib < 0:
        raise ExecutionWorkspaceError("Execution disk budgets must be nonnegative.")
    gib = 1024 ** 3
    if max_worktree_gib and tracked_bytes > max_worktree_gib * gib:
        raise ExecutionWorkspaceError(
            f"Tracked project checkout needs {tracked_bytes / gib:.2f} GiB, "
            f"above execution_max_worktree_gib={max_worktree_gib:g}."
        )
    if free_bytes < tracked_bytes + reserve_gib * gib:
        raise ExecutionWorkspaceError(
            f"Insufficient disk for isolated checkout: {free_bytes / gib:.2f} GiB free, "
            f"{tracked_bytes / gib:.2f} GiB tracked files, {reserve_gib:g} GiB build reserve."
        )
    return {
        "tracked_bytes": tracked_bytes,
        "tracked_files": tracked_files,
        "free_bytes_before": free_bytes,
        "build_reserve_bytes": int(reserve_gib * gib),
    }


def _git_provenance(source_root: Path) -> dict[str, Any]:
    head = subprocess.run(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()
    status = subprocess.run(
        ["git", "-C", str(source_root), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout
    return {"source_revision": head, "source_tracked_files_dirty": bool(status.strip())}


def _snapshot_paths(source_root: Path) -> list[str]:
    def names(*args: str) -> list[str]:
        result = subprocess.run(["git", "-C", str(source_root), *args], capture_output=True,
                                check=True, timeout=60)
        return [value.decode("utf-8") for value in result.stdout.split(b"\0") if value]

    changed = names("diff", "HEAD", "--name-only", "-z", "--no-renames")
    # Untracked source and configuration can be indexed and referenced by tracked
    # code. Build outputs and unrelated local content are never copied wholesale.
    inputs = {".h", ".hpp", ".cpp", ".c", ".cs", ".ini", ".uplugin", ".uproject"}
    untracked = [name for name in names("ls-files", "--others", "--exclude-standard", "-z")
                 if Path(name).suffix.lower() in inputs
                 and Path(name).parts[0] in {"Source", "Plugins", "Config", "Platforms", "Restricted"}
                 and not set(Path(name).parts) & {"Binaries", "Intermediate", "Saved"}]
    return sorted(set(changed + untracked))


def _stage_source_snapshot(source_root: Path, project_root: Path) -> dict[str, Any]:
    provenance = _git_provenance(source_root)
    if provenance["source_revision"] != _git_provenance(project_root)["source_revision"]:
        raise ExecutionWorkspaceError("Source revision changed while creating the isolated worktree.")
    names = _snapshot_paths(source_root)
    entries = []
    for name in names:
        relative = Path(name)
        source = source_root / relative
        target = project_root / relative
        if relative.is_absolute() or ".." in relative.parts:
            raise ExecutionWorkspaceError(f"Unsafe snapshot input: {name}")
        if not target.resolve().is_relative_to(project_root):
            raise ExecutionWorkspaceError(f"Unsafe snapshot destination: {name}")
        if not source.exists():
            if source.is_symlink():
                raise ExecutionWorkspaceError(f"Dangling snapshot input: {name}")
            target.unlink(missing_ok=True)
            entries.append({"path": name, "deleted": True})
            continue
        if not source.is_file():
            raise ExecutionWorkspaceError(f"Snapshot input is not a regular file: {name}")
        resolved_source = str(source.resolve())
        data = source.read_bytes()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        entries.append({"path": name, "resolved_source": resolved_source, "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest()})
    # Fail rather than silently mixing inputs if a concurrent edit occurs.
    if provenance != _git_provenance(source_root) or names != _snapshot_paths(source_root):
        raise ExecutionWorkspaceError("Source checkout changed while staging its snapshot; retry with stable inputs.")
    for entry in entries:
        source = source_root / entry["path"]
        if entry.get("deleted"):
            unchanged = not source.exists()
        else:
            unchanged = (source.is_file() and str(source.resolve()) == entry["resolved_source"]
                         and hashlib.sha256(source.read_bytes()).hexdigest() == entry["sha256"])
        if not unchanged:
            raise ExecutionWorkspaceError(f"Source input changed while staging snapshot: {entry['path']}")
    digest = hashlib.sha256(json.dumps(entries, sort_keys=True).encode("utf-8")).hexdigest()
    return {**provenance, "policy": "head_plus_current_tracked_and_untracked_source_inputs",
            "files": entries, "digest": digest}


def _remove_worktree(source_root: Path, project_root: Path) -> None:
    subprocess.run(
        ["git", "-C", str(source_root), "worktree", "remove", "--force", str(project_root)],
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
        encoding="utf-8",
        errors="replace",
    )
