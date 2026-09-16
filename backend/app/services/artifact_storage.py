from __future__ import annotations

import hashlib
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol
from urllib.parse import quote


class ArtifactStorageBackend(Protocol):
    root: Path
    allowed_roots: tuple[Path, ...]

    def resolve(self, requested_path: str | Path, *, require_file: bool = False) -> Path: ...
    def resolve_key(self, artifact_id: str, *, require_file: bool = False) -> Path: ...
    def key_for(self, path: str | Path) -> str: ...
    def manifest(self, requested_path: str | Path = ".", *, include_sha256: bool = False, max_items: int = 1000) -> dict[str, Any]: ...
    def health(self) -> dict[str, Any]: ...
    def cleanup(self, *, older_than_days: int, namespaces: Iterable[str], dry_run: bool = True, max_items: int = 1000) -> dict[str, Any]: ...


class FilesystemArtifactBackend:
    """Local/shared-filesystem backend behind the public logical artifact API."""

    def __init__(self, root: Path, *, additional_roots: Iterable[Path] = ()) -> None:
        self.root = root.expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        roots = [self.root, *(Path(item).expanduser().resolve() for item in additional_roots)]
        self.allowed_roots = tuple(dict.fromkeys(roots))
        self._aliases = {"root": self.root}
        self._aliases.update(
            {f"external-{index}": root for index, root in enumerate(self.allowed_roots[1:], start=1)}
        )

    def resolve(self, requested_path: str | Path, *, require_file: bool = False) -> Path:
        requested = Path(requested_path).expanduser()
        candidate = requested.resolve() if requested.is_absolute() else (self.root / requested).resolve()
        if not any(candidate == root or candidate.is_relative_to(root) for root in self.allowed_roots):
            raise ValueError("Artifact path is outside the configured artifact roots")
        if not candidate.exists():
            raise FileNotFoundError(candidate)
        if require_file and not candidate.is_file():
            raise IsADirectoryError(candidate)
        return candidate

    def resolve_key(self, artifact_id: str, *, require_file: bool = False) -> Path:
        value = str(artifact_id).strip().replace("\\", "/")
        if not value or Path(value).is_absolute() or value.startswith("/"):
            raise ValueError("Artifact ID must be a relative logical identifier")
        alias = "root"
        relative = value
        if value.startswith("@"):
            prefix, separator, relative = value[1:].partition("/")
            if not separator or prefix not in self._aliases:
                raise ValueError("Unknown artifact storage namespace")
            alias = prefix
        return self._resolve_under(self._aliases[alias], relative, require_file=require_file)

    def manifest(
        self,
        requested_path: str | Path = ".",
        *,
        include_sha256: bool = False,
        max_items: int = 1000,
    ) -> dict[str, Any]:
        base = self.resolve(requested_path)
        paths = [base] if base.is_file() else sorted(base.rglob("*"))
        limit = max(1, min(int(max_items), 5000))
        items: list[dict[str, Any]] = []
        for path in paths[:limit]:
            resolved = path.resolve()
            if not any(resolved == root or resolved.is_relative_to(root) for root in self.allowed_roots):
                continue
            stat = resolved.stat()
            item: dict[str, Any] = {
                "artifact_id": self.key_for(resolved),
                "relative_path": self.key_for(resolved),
                "type": "file" if resolved.is_file() else "directory",
                "size_bytes": stat.st_size if resolved.is_file() else 0,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            }
            if include_sha256 and resolved.is_file():
                item["sha256"] = self._sha256(resolved)
            if resolved.is_file():
                item["download_url"] = f"/api/artifacts/download?artifact_id={quote(item['artifact_id'])}"
            items.append(item)
        return {
            "prefix": self.key_for(base),
            "backend": "filesystem",
            "items": items,
            "truncated": len(paths) > limit,
            "max_items": limit,
        }

    def health(self) -> dict[str, Any]:
        usage = shutil.disk_usage(self.root)
        return {
            "status": "ok" if self.root.is_dir() and os.access(self.root, os.W_OK) else "error",
            "backend": "filesystem",
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
        }

    def cleanup(
        self,
        *,
        older_than_days: int,
        namespaces: Iterable[str],
        dry_run: bool = True,
        max_items: int = 1000,
    ) -> dict[str, Any]:
        days = max(1, int(older_than_days))
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        candidates: list[Path] = []
        for namespace in namespaces:
            name = str(namespace).strip()
            if not name or Path(name).name != name or name in {".", ".."}:
                raise ValueError(f"Invalid artifact namespace: {namespace}")
            parent = (self.root / name).resolve()
            if parent.parent != self.root or not parent.exists():
                continue
            for child in parent.iterdir():
                resolved = child.resolve()
                if resolved.parent != parent:
                    continue
                if resolved.is_dir() and (resolved / ".retain").exists():
                    continue
                modified = datetime.fromtimestamp(self._latest_mtime(resolved), timezone.utc)
                if modified < cutoff:
                    candidates.append(resolved)

        candidates.sort(key=self._latest_mtime)
        limited = candidates[: max(1, min(int(max_items), 5000))]
        reclaimed_bytes = sum(self._size(item) for item in limited)
        removed: list[str] = []
        if not dry_run:
            for candidate in limited:
                if (
                    candidate.parent.parent != self.root
                    or datetime.fromtimestamp(self._latest_mtime(candidate), timezone.utc) >= cutoff
                    or (candidate.is_dir() and (candidate / ".retain").exists())
                ):
                    continue
                if candidate.is_dir():
                    shutil.rmtree(candidate)
                else:
                    candidate.unlink()
                removed.append(self.key_for(candidate))
        return {
            "dry_run": bool(dry_run),
            "older_than_days": days,
            "cutoff": cutoff.isoformat(),
            "candidates": [self.key_for(item) for item in limited],
            "candidate_count": len(limited),
            "truncated": len(candidates) > len(limited),
            "reclaimable_bytes": reclaimed_bytes,
            "removed": removed,
        }

    def key_for(self, path: str | Path) -> str:
        resolved = Path(path).expanduser().resolve()
        for alias, root in self._aliases.items():
            if resolved == root or resolved.is_relative_to(root):
                relative = resolved.relative_to(root).as_posix() or "."
                return relative if alias == "root" else f"@{alias}/{relative}"
        raise ValueError("Artifact path is outside the configured artifact roots")

    @staticmethod
    def _resolve_under(root: Path, relative: str, *, require_file: bool) -> Path:
        candidate = (root / relative).resolve()
        if candidate != root and not candidate.is_relative_to(root):
            raise ValueError("Artifact path is outside the configured artifact roots")
        if not candidate.exists():
            raise FileNotFoundError(candidate)
        if require_file and not candidate.is_file():
            raise IsADirectoryError(candidate)
        return candidate

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def _size(cls, path: Path) -> int:
        if path.is_file():
            return path.stat().st_size
        return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())

    @staticmethod
    def _latest_mtime(path: Path) -> float:
        latest = path.stat().st_mtime
        if path.is_dir():
            for item in path.rglob("*"):
                latest = max(latest, item.stat().st_mtime)
        return latest


class ArtifactStorage:
    """Backend-neutral artifact façade used by API and retention services."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        additional_roots: Iterable[Path] = (),
        backend: ArtifactStorageBackend | None = None,
    ) -> None:
        if backend is None:
            if root is None:
                raise ValueError("Artifact root or backend is required")
            backend = FilesystemArtifactBackend(root, additional_roots=additional_roots)
        self.backend = backend

    @property
    def root(self) -> Path:
        return self.backend.root

    @property
    def allowed_roots(self) -> tuple[Path, ...]:
        return self.backend.allowed_roots

    def resolve(self, requested_path: str | Path, *, require_file: bool = False) -> Path:
        return self.backend.resolve(requested_path, require_file=require_file)

    def resolve_key(self, artifact_id: str, *, require_file: bool = False) -> Path:
        return self.backend.resolve_key(artifact_id, require_file=require_file)

    def key_for(self, path: str | Path) -> str:
        return self.backend.key_for(path)

    def manifest(self, requested_path: str | Path = ".", *, include_sha256: bool = False, max_items: int = 1000) -> dict[str, Any]:
        return self.backend.manifest(requested_path, include_sha256=include_sha256, max_items=max_items)

    def health(self) -> dict[str, Any]:
        return self.backend.health()

    def cleanup(self, *, older_than_days: int, namespaces: Iterable[str], dry_run: bool = True, max_items: int = 1000) -> dict[str, Any]:
        return self.backend.cleanup(older_than_days=older_than_days, namespaces=namespaces, dry_run=dry_run, max_items=max_items)
