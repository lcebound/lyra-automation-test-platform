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
