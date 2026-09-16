from __future__ import annotations

import hmac
import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.database import Database

_audit_lock = threading.Lock()


def supplied_api_token(header_token: str, authorization: str) -> str:
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return header_token.strip()


def is_valid_api_token(configured: str, header_token: str = "", authorization: str = "") -> bool:
    if not configured:
        return True
    supplied = supplied_api_token(header_token, authorization)
    return hmac.compare_digest(supplied, configured)


def matches_any_api_token(configured_tokens: tuple[str, ...], supplied: str) -> bool:
    return any(token and hmac.compare_digest(supplied, token) for token in configured_tokens)


def append_audit_event(path: Path, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **event,
    }
    with _audit_lock, path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def record_audit_event(database: Database, fallback_path: Path, event: dict) -> bool:
    """Persist audit data centrally, retaining a file fallback for database outages."""
    event_time = datetime.now(timezone.utc).isoformat()
    try:
        with database.connect() as connection:
            connection.execute(
                """
                INSERT INTO audit_events (
                  id, event_time, method, path, status_code, client, role
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    event_time,
                    str(event.get("method") or "")[:16],
                    str(event.get("path") or "")[:1024],
                    int(event.get("status_code") or 0),
                    str(event.get("client") or "unknown")[:255],
                    str(event.get("role") or "unknown")[:64],
                ),
            )
        return True
    except Exception:
        try:
            append_audit_event(fallback_path, {"event_time": event_time, **event})
        except Exception:
            return False
        return False
