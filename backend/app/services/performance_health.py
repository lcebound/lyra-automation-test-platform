"""Small atomic health snapshots shared by the consumer and its supervisor."""
from __future__ import annotations

import json
import os
from pathlib import Path
import time


def write_health(path, instance, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(dict(instance=instance, updated_at=time.time(), **state),
                                        allow_nan=False), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_health(path, instance, *, stale_seconds=5):
    try:
        with Path(path).open("r", encoding="utf-8") as source:
            text = source.read(65537)
        if len(text) > 65536:
            raise ValueError("Oversized consumer health snapshot")
        state = json.loads(text)
        if not isinstance(state, dict) or not instance or state.get("instance") != instance:
            raise ValueError("Consumer instance does not match")
        age = time.time() - float(state["updated_at"])
        fresh = 0 <= age <= stale_seconds
        healthy = (fresh and state.get("thread_alive") is True and state.get("connected") is True
                   and not state.get("last_error") and float(state.get("pending_age_seconds", 0)) <= stale_seconds)
        return dict(state, heartbeat_age_seconds=max(0, age), fresh=fresh, healthy=bool(healthy))
    except (OSError, ValueError, TypeError, KeyError):
        return dict(fresh=False, healthy=False, status="unavailable")
