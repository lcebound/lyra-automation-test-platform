from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ReplayEvidenceRecorder:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def start(self, run_id: str, recording: dict, platform: str, device_id: str, options: dict) -> Path:
        run_dir = self.root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self._write_json(
            run_dir / "plan.json",
            {
                "run_id": run_id,
                "recording_id": recording.get("id"),
                "schema_version": recording.get("schema_version"),
                "profile": recording.get("profile"),
                "platform": platform,
                "device_id": device_id,
                "map_name": recording.get("map_name"),
                "viewport": recording.get("viewport"),
                "options": options,
                "planned_actions": recording.get("actions", []),
                "started_at": self._now(),
            },
        )
        self._write_json(run_dir / "actual_timeline.json", {"events": []})
        return run_dir

    def append(self, run_dir: Path, event: dict[str, Any]) -> None:
        path = run_dir / "actual_timeline.json"
        with self._lock:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {"events": []}
            data.setdefault("events", []).append({"recorded_at": self._now(), **event})
            self._write_json(path, data)

    def finish(self, run_dir: Path, status: str, summary: str, environment: dict | None = None) -> None:
        checkpoint_screenshots = [
            str(path) for path in sorted((run_dir / "checkpoints").glob("*.png"))
        ] if (run_dir / "checkpoints").exists() else []
        self._write_json(
            run_dir / "result.json",
            {
                "status": status,
                "summary": summary,
                "environment": environment or {},
                "finished_at": self._now(),
                "artifacts": {
                    "plan": str(run_dir / "plan.json"),
                    "timeline": str(run_dir / "actual_timeline.json"),
                    "screenshot": str(run_dir / "final.png") if (run_dir / "final.png").exists() else "",
                    "checkpoint_screenshots": checkpoint_screenshots,
                    "trace": str(run_dir / "trace" / "action_window.utrace")
                    if (run_dir / "trace" / "action_window.utrace").exists()
                    else "",
                },
            },
        )

    @staticmethod
    def _write_json(path: Path, data: dict) -> None:
        temp = path.with_suffix(f"{path.suffix}.tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
