"""Resolve missing execution setup from explicit project profiles, never prose.

This happens after design. It adds an audited environment contract and cannot
discharge any model-authored business precondition or change an oracle.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

REGISTRY = Path(__file__).resolve().parents[1] / "config/execution_profiles.json"


def resolve_execution_environment(spec: dict[str, Any], registry: Path = REGISTRY) -> dict[str, Any]:
    result = copy.deepcopy(spec)
    env = result.get("environment") or {}
    # Explicit environment contracts and unsupported network topologies are
    # preserved. Missing profiles remain a visible fixture capability gap.
    if (env.get("fixture_id") or env.get("map_name") or env.get("map_directory")
            or env.get("experience") or env.get("game_feature_plugins")
            or env.get("net_mode", "standalone") != "standalone"
            or env.get("client_count", 1) != 1):
        return result
    catalog = json.loads(registry.read_text(encoding="utf8"))
    capabilities = set(result.get("source_dependencies") or [])
    profile = next((item for item in catalog["profiles"] if capabilities.intersection(item["select_any_capability"])), None)
    if profile is None:
        return result
    selected = copy.deepcopy(profile["environment"])
    selected.update(env)
    selected.update(profile["environment"])
    arrange = list(result.get("arrange") or [])
    rid = f"ARRANGE-{len(arrange) + 1}"
    # The local fixture's setup precedes the test body regardless of the textual
    # position of this empty, fixture-owned node. Business nodes keep their IDs.
    goal = "初始化执行环境：" + profile["id"]
    arrange.append(goal)
    selected["fixture_requirements"] = {**env.get("fixture_requirements", {}), rid: profile["provides"]}
    selected["execution_profile"] = {
        "id": profile["id"], "version": catalog["version"], "source": str(registry),
        "sha256": hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest(),
        "authority": "execution_setup_only",
    }
    result.update(environment=selected, arrange=arrange)
    if result.get("design_contracts"):
        result["design_contracts"].append({
            "requirement_id": rid, "phase": "arrange", "goal": goal,
            "source_kind": "execution_profile", "source_id": profile["id"], "evidence_refs": [],
        })
    return result
