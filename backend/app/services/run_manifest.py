from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class RunArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def pipeline_dir(self, pipeline_id: str) -> Path:
        path = self.root / pipeline_id
        for child in ("devices", "cases", "logs", "performance", "traces", "crash"):
            (path / child).mkdir(parents=True, exist_ok=True)
        return path

    def write_json(self, pipeline_id: str, name: str, payload: dict[str, Any]) -> Path:
        destination = self.pipeline_dir(pipeline_id) / name
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=destination.parent, delete=False, suffix=".tmp"
        ) as handle:
            handle.write(serialized)
            temporary = Path(handle.name)
        os.replace(temporary, destination)
        return destination

    @staticmethod
    def file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def now() -> str:
        return datetime.now(timezone.utc).isoformat()
