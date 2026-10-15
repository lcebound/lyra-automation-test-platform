from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.intent_analyzer import analyze_intent
from LyraTestAgent.tools.semantic_resolver import semantic_keys


_ASSERTION = re.compile(r"\b(?:ASSERT_THAT|TestTrue|TestFalse|TestEqual|TestNotNull|EXPECT_[A-Z_]+)\s*\(")
_CALL = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\s*\(")
_ROLE_FOR_PHASE = {"arrange": "fixture", "act": "command", "assert": "observer"}


def retrieve_capability_assets(
    query: str, project_root: Path, method_index_path: Path, *, limit: int = 16,
) -> dict[str, Any]:
    """Retrieve source-backed fragments independently of whole-test clone eligibility."""
    if not method_index_path.is_file():
        return {"candidates": [], "rejection_reasons": ["method_index_missing"], "evidence_refs": []}
    intent = analyze_intent(query)
    requested = intent.keys | set(intent.condition_keys)
    supporting = {"inventory"} if requested & {"weapon_fire", "ammo"} else set()
    if "jump" in requested:
        supporting.add("movement")
    ranked: list[tuple[int, dict[str, Any]]] = []
    rejected: list[str] = []
    for line in method_index_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            method = json.loads(line)
        except ValueError:
            rejected.append("invalid_method_index_row")
            continue
        if not isinstance(method, dict) or bool((method.get("quality") or {}).get("placeholder")):
            continue
        for asset in extract_method_assets(project_root, method):
            keys = set(asset["semantic_keys"])
            matched = keys & (requested | (supporting if asset["role"] == "fixture" else set()))
            if not matched:
                continue
            if asset["role"] == "command" and keys & set(intent.forbidden_keys):
                rejected.append(f"{asset['asset_id']}:forbidden_command")
                continue
            if not verify_asset_source(project_root, asset):
                rejected.append(f"{asset['asset_id']}:stale_source")
                continue
            asset["matched_semantics"] = sorted(matched)
            asset["unrequested_semantics"] = sorted(keys - requested - supporting)
            score = 10 * len(matched) - len(asset["unrequested_semantics"])
            if asset["role"] == "observer":
                score += 2
            ranked.append((score, asset))
    ranked.sort(key=lambda item: (item[0], item[1]["asset_id"]), reverse=True)
    candidates = [asset for _, asset in ranked[:max(0, limit)]]
    return {
        "candidates": candidates,
        "rejection_reasons": sorted(set(rejected)),
        "evidence_refs": [asset["asset_id"] for asset in candidates],
    }


def extract_method_assets(project_root: Path, method: dict[str, Any]) -> list[dict[str, Any]]:
    relative = Path(str(method.get("file") or ""))
    path = _indexed_source_path(project_root, relative)
    if path is None:
        return []
    source = path.read_text(encoding="utf-8", errors="replace")
    source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    body = str(method.get("body") or "")
    if not body or body not in source:
        return []
    ir = method.get("test_ir") if isinstance(method.get("test_ir"), dict) else {}
    setup = str((ir.get("setup") or {}).get("text") or "")
    fragments: list[tuple[str, str]] = []
    if setup and setup in source:
        fragments.append(("fixture", setup[:2400]))
    for statement in _statements(body):
        if _ASSERTION.search(statement):
            fragments.append(("observer", statement))
        elif _CALL.search(statement) and semantic_keys(statement):
            fragments.append(("command", statement))
    assets: list[dict[str, Any]] = []
    for role, snippet in fragments:
        keys = semantic_keys(snippet)
        if not keys or snippet not in source:
            continue
        asset_id = "CA-" + hashlib.sha256(
            f"{relative.as_posix()}|{method.get('run_filter')}|{role}|{snippet}".encode("utf-8")
        ).hexdigest()[:16]
        assets.append({
            "schema_version": 1,
            "asset_id": asset_id,
            "role": role,
            "semantic_keys": keys,
            "snippet": snippet,
            "source_file": relative.as_posix(),
            "source_sha256": source_hash,
            "run_filter": str(method.get("run_filter") or ""),
            "evidence_refs": [str(method.get("id") or "")],
            "verification_level": "source_indexed",
            "composition_ready": False,
            "requires_context": True,
        })
    return assets


def verify_asset_source(project_root: Path, asset: dict[str, Any]) -> bool:
    relative = Path(str(asset.get("source_file") or ""))
    path = _indexed_source_path(project_root, relative)
    if path is None:
        return False
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest() == asset.get("source_sha256") and str(asset.get("snippet") or "") in content.decode("utf-8", errors="replace")


def _indexed_source_path(project_root: Path, relative: Path) -> Path | None:
    if not relative.parts or relative.is_absolute() or relative.drive or ".." in relative.parts:
        return None
    root = project_root.resolve()
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root) and candidate.is_file() else None


def compose_capability_assets(requirements: list[dict[str, Any]], assets: list[dict[str, Any]]) -> dict[str, Any]:
    selected: list[dict[str, Any]] = []
    missing: list[str] = []
    for requirement in requirements:
        requirement_id = str(requirement.get("requirement_id") or "")
        phase = str(requirement.get("phase") or "")
        keys = set(semantic_keys(str(requirement.get("goal") or requirement.get("text") or "")))
        compatible = [
            asset for asset in assets
            if asset.get("role") == _ROLE_FOR_PHASE.get(phase)
            and keys.intersection(asset.get("semantic_keys") or [])
        ]
        if not compatible:
            missing.append(requirement_id)
            continue
        for asset in compatible[:2]:
            found = next((item for item in selected if item["asset_id"] == asset["asset_id"]), None)
            if found is None:
                found = {**asset, "matched_requirements": []}
                selected.append(found)
            found["matched_requirements"].append(requirement_id)
    return {
        "candidates": selected,
        "matched_requirements": sorted({value for item in selected for value in item["matched_requirements"]}),
        "missing_requirements": missing,
        "evidence_refs": [item["asset_id"] for item in selected],
        "rejection_reasons": [],
    }


def _statements(body: str) -> list[str]:
    # Only extract complete, bounded statements. Control-flow dependencies remain
    # explicit in requires_context; these fragments are never pasted into a test.
    result: list[str] = []
    for raw in body.split(";"):
        line = raw.rsplit("\n", 1)[-1].strip(" {}\t\r\n")
        if not line or len(line) > 600:
            continue
        statement = line + ";"
        if statement in body:
            result.append(statement)
    return result
