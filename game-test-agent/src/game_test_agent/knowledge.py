from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class KnowledgePackError(ValueError):
    pass


def load_pack(pack_id: str, root: Path | None = None) -> dict[str, Any]:
    """Load reviewed data-only guidance from the bundled allowlisted pack directory."""
    if not pack_id.replace("-", "").replace("_", "").isalnum():
        raise KnowledgePackError("invalid knowledge pack id")
    base = (root or Path(__file__).resolve().parents[2] / "packs").resolve()
    path = (base / f"{pack_id}.json").resolve()
    if base not in path.parents or not path.is_file():
        raise KnowledgePackError(f"unknown knowledge pack: {pack_id}")
    raw = path.read_bytes()
    value = json.loads(raw)
    if value.get("status") != "reviewed" or not value.get("version"):
        raise KnowledgePackError("knowledge packs must be reviewed and versioned")
    value["sha256"] = hashlib.sha256(raw).hexdigest()
    return value
