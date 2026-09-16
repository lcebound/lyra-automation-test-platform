from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.requirement_contract import RequirementContract


def default_registry_path() -> Path:
    return Path(__file__).resolve().parents[1] / "indexes" / "verified_capabilities.jsonl"


def load_matching_capabilities(
    contracts: list[RequirementContract],
    path: Path | None = None,
    *,
    per_requirement_limit: int = 6,
) -> dict[str, list[dict[str, Any]]]:
    entries = _read_jsonl(path or default_registry_path())
    result: dict[str, list[dict[str, Any]]] = {}
    for contract in contracts:
        ranked: list[tuple[float, dict[str, Any]]] = []
        for entry in entries:
            if str(entry.get("phase") or "") != contract.phase:
                continue
            similarity = _text_similarity(contract.goal, str(entry.get("goal") or ""))
            if similarity < 0.18:
                continue
            ranked.append((similarity, entry))
        ranked.sort(key=lambda item: (item[0], float(item[1].get("confidence") or 0.0)), reverse=True)
        result[contract.requirement_id] = [
            {**dict(entry), "similarity": round(score, 4)}
            for score, entry in ranked[:per_requirement_limit]
        ]
    return result


def persist_runtime_verified_plan(
    plan: dict[str, Any],
    *,
    task_id: str,
    path: Path | None = None,
) -> dict[str, Any]:
    registry_path = path or default_registry_path()
    requirements = {
        str(item.get("requirement_id") or ""): item
        for item in plan.get("requirements", []) or []
        if isinstance(item, dict)
    }
    evidence = {
        str(item.get("evidence_id") or ""): item
        for item in plan.get("evidence", []) or []
        if isinstance(item, dict)
    }
    additions: list[dict[str, Any]] = []
    for node in (plan.get("execution_graph") or {}).get("nodes", []) or []:
        if not isinstance(node, dict) or node.get("status") != "resolved":
            continue
        if not str(node.get("symbol") or "") and not str(node.get("function") or ""):
            continue
        verified = [
            evidence.get(str(evidence_id), {})
            for evidence_id in node.get("evidence_ids", []) or []
            if evidence.get(str(evidence_id), {}).get("level") in {"mutation_verified", "regression_verified"}
        ]
        if not verified:
            continue
        requirement_id = str(node.get("requirement_id") or "")
        requirement = requirements.get(requirement_id, {})
        additions.append(
            {
                "schema_version": 2,
                "capability_id": _capability_id(
                    str(requirement.get("phase") or ""),
                    str(node.get("symbol") or ""),
                    str(node.get("function") or ""),
                    str(requirement.get("goal") or node.get("goal") or ""),
                ),
                "phase": str(requirement.get("phase") or ""),
                "intent": str(requirement.get("intent") or ""),
                "goal": str(requirement.get("goal") or node.get("goal") or ""),
                "operator": str(requirement.get("operator") or ""),
                "symbol": str(node.get("symbol") or ""),
                "function": str(node.get("function") or ""),
                "role": str(node.get("role") or ""),
                "confidence": 1.0,
                "verification_level": "mutation_verified",
                "task_id": task_id,
                "verified_at": datetime.now(timezone.utc).isoformat(),
                "evidence_sources": [str(item.get("verification_source") or item.get("source") or "") for item in verified],
            }
        )
    existing = _read_jsonl(registry_path)
    by_id = {str(item.get("capability_id") or ""): item for item in existing if item.get("capability_id")}
    for item in additions:
        by_id[item["capability_id"]] = item
    _write_jsonl_atomic(registry_path, list(by_id.values()))
    return {"path": str(registry_path), "added_or_updated": len(additions), "total": len(by_id)}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    result: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            result.append(value)
    return result


def _write_jsonl_atomic(path: Path, values: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(prefix=".capabilities-", suffix=".jsonl", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            for value in values:
                stream.write(json.dumps(value, ensure_ascii=False, default=str) + "\n")
        Path(temporary_name).replace(path)
    finally:
        temporary = Path(temporary_name)
        if temporary.exists():
            temporary.unlink()


def _capability_id(phase: str, symbol: str, function: str, goal: str) -> str:
    import hashlib

    return hashlib.sha1("\x1f".join((phase, symbol, function, goal)).encode("utf-8")).hexdigest()[:20]


def _text_similarity(left: str, right: str) -> float:
    left_tokens = _tokens(left)
    right_tokens = _tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def _tokens(text: str) -> set[str]:
    lowered = text.lower()
    words = set(re.findall(r"[a-z0-9_]{2,}", lowered))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    words.update(chinese[index : index + 2] for index in range(max(0, len(chinese) - 1)))
    return {value for value in words if value}
