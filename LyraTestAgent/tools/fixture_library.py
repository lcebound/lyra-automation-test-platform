"""Deterministic, versioned CQTest environment contracts, independent of RAG.

Only explicit capability mappings discharge Arrange requirements. Selecting a
world does not prove arbitrary business state (weapon, health, ammo, etc.).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.implementation_spec import RequirementBinding, requirements_for_testspec
from LyraTestAgent.tools.testspec import TestSpec

REGISTRY = Path(__file__).resolve().parents[1] / "config" / "fixtures.json"


def select_fixture(testspec: TestSpec) -> dict[str, Any]:
    env = testspec.environment
    if testspec.test_type != "CQTest":
        return _gap("", "Predefined lifecycle templates require CQTest.")
    fixture_id = str(env.get("fixture_id") or "")
    # Structured requirements drive selection; these conservative hints keep
    # older TestSpecs usable without mistaking a component world for gameplay.
    context = " ".join([*testspec.arrange, *testspec.source_dependencies, testspec.target_behavior]).lower()
    network = (env.get("network") not in (None, False, "", "none", "standalone")
               or env.get("net_mode", "standalone") != "standalone"
               or env.get("client_count", 1) != 1) or any(
        word in context for word in ("服务端", "客户端同步", "多客户端", "联机", "replication", "server/client")
    )
    requested = env.get("fixture_requirements") or {}
    if not isinstance(requested, dict) or any(
        not isinstance(value, list) or not value or any(not isinstance(cap, str) for cap in value)
        for value in requested.values()
    ):
        return _gap(fixture_id, "environment.fixture_requirements must map Arrange IDs to nonempty capability lists.")
    caps = {cap for values in requested.values() for cap in values}
    gameplay = bool(env.get("map_name") or env.get("map_directory") or caps & {"experience", "controlled_character"}) or any(
        word in context for word in ("角色", "人物", "玩家", "跳跃", "开火", "武器", "复活", "character", "player", "weapon", "experience")
    )
    if not fixture_id:
        fixture_id = "network" if network else "gameplay_map" if gameplay else (
            "inventory_component" if "inventory_component" in caps or "inventory" in context or "背包" in context else "minimal_world"
        )
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    fixture = next((item for item in registry["fixtures"] if item["id"] == fixture_id), None)
    if not fixture:
        return _gap(fixture_id, f"Unknown predefined fixture: {fixture_id}")
    if not fixture.get("enabled", True):
        return _gap(fixture_id, fixture["unavailable_reason"])
    if network:
        return _gap(fixture_id, "Network requirements cannot use a single-world fixture.")
    if env.get("experience") or env.get("game_feature_plugins"):
        return _gap(fixture_id, "Named Experience/plugin activation needs a fixture that verifies those identities; gameplay_map only verifies that an Experience is loaded.")
    mode = testspec.execution_mode.lower()
    if mode not in {"编辑器自动化", "editor automation"}:
        return _gap(fixture_id, "These predefined fixtures support the editor runner; configure a packaged/network fixture for this execution mode.")
    parameters: dict[str, Any] = {}
    if fixture_id == "gameplay_map":
        directory, name = str(env.get("map_directory") or ""), str(env.get("map_name") or "")
        if not re.fullmatch(r"/(?:Game|[A-Za-z_][A-Za-z0-9_]*)(?:/[A-Za-z0-9_]+)*", directory) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            return _gap(fixture_id, "gameplay_map requires explicit environment.map_directory and map_name; no asset path is guessed.")
        timeout = env.get("timeout_seconds", 30)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 300:
            return _gap(fixture_id, "Fixture timeout_seconds must be a number from 1 to 300.")
        parameters = {"map_directory": directory, "map_name": name, "timeout_seconds": timeout}
    arrange_ids = {rid for rid, phase, _ in requirements_for_testspec(testspec) if phase == "arrange"}
    if set(requested) - arrange_ids:
        return _gap(fixture_id, "Fixture capability mappings may refer only to existing Arrange requirement IDs.")
    unsupported = caps - set(fixture["provides"])
    if unsupported:
        return _gap(fixture_id, "Fixture cannot prepare capabilities: " + ", ".join(sorted(unsupported)))
    revision = _revision(fixture)
    return {"status": "selected", "fixture_id": fixture_id, "version": fixture["version"],
            "revision": revision, "parameters": parameters, "provides": fixture["provides"],
            "objects": fixture["objects"], "covered_requirements": requested,
            "description": fixture["description"], "verification_level": "template_defined",
            "runtime_requirements": fixture.get("runtime_requirements", {"rendering": False}),
            "runtime_verified": False}


def load_fixture(selection: dict[str, Any]) -> dict[str, Any]:
    """Recheck the contract against the local registry before assembling code."""
    if selection.get("status") != "selected":
        raise ValueError(str(selection.get("reason") or "No selected fixture"))
    # Re-select from structured data to reject stale/tampered persisted plans.
    mapping = selection.get("covered_requirements") or {}
    if any(not re.fullmatch(r"ARRANGE-[1-9][0-9]*", rid) for rid in mapping):
        raise ValueError("Fixture mappings must use Arrange IDs")
    count = max((int(rid.split("-")[-1]) for rid in mapping), default=0)
    if count > 1000:
        raise ValueError("Too many fixture requirements")
    spec = TestSpec(test_name="FixtureValidation", arrange=["fixture" for _ in range(count)],
                    environment={"fixture_id": selection["fixture_id"], "fixture_requirements": mapping,
                                 **selection.get("parameters", {})})
    expected = select_fixture(spec)
    for key in ("status", "fixture_id", "version", "revision", "parameters", "provides", "objects", "covered_requirements", "runtime_verified", "runtime_requirements"):
        if selection.get(key) != expected.get(key):
            raise ValueError(f"Fixture contract changed or is invalid: {key}")
    fixture = next(item for item in json.loads(REGISTRY.read_text(encoding="utf-8"))["fixtures"]
                   if item["id"] == selection["fixture_id"])
    result = dict(fixture)
    for key in ("members", "setup", "teardown"):
        for name, value in selection["parameters"].items():
            result[key] = result[key].replace("{{" + name + "}}", str(value))
    return result


def fixture_binding(selection: dict[str, Any], rid: str, text: str) -> RequirementBinding:
    if rid not in selection.get("covered_requirements", {}):
        raise ValueError(f"Fixture does not cover {rid}")
    load_fixture(selection)
    return RequirementBinding(requirement_id=rid, phase="arrange", requirement=text,
                              semantic_keys=[], symbols=[], headers=[], functions=[], reference_file="",
                              reference_method="", evidence=["fixture:" + selection["revision"]], status="bound",
                              binding_kind="fixture", fixture_id=selection["fixture_id"],
                              fixture_revision=selection["revision"])


def apply_fixture_bindings(spec: Any, selection: dict[str, Any], requirements: list[tuple[str, str, str]]) -> Any:
    if selection.get("status") != "selected":
        return spec
    covered = selection.get("covered_requirements", {})
    by_id = {binding.requirement_id: binding for binding in spec.bindings}
    for rid, phase, text in requirements:
        if rid in covered and phase == "arrange":
            by_id[rid] = fixture_binding(selection, rid, text)
    return replace(spec, bindings=[by_id[rid] for rid, _, _ in requirements if rid in by_id])


def _gap(fixture_id: str, reason: str) -> dict[str, Any]:
    return {"status": "capability_gap", "fixture_id": fixture_id, "reason": reason,
            "runtime_verified": False, "covered_requirements": {}}


def rendering_required_for_patch(patch_text: str) -> bool:
    """Read the assembler's versioned fixture marker, never infer from behavior."""
    from LyraTestAgent.tools.execution_plan import added_text_from_patch

    markers = re.findall(r"^\s*// Predefined fixture: ([A-Za-z_]\w*) revision=([a-f0-9]{64})\s*$",
                         added_text_from_patch(patch_text), flags=re.M)
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))["fixtures"]
    requires_rendering = False
    for fixture_id, revision in markers:
        fixture = next((item for item in registry if item["id"] == fixture_id), None)
        if fixture is None or not fixture.get("enabled", True) or _revision(fixture) != revision:
            raise ValueError("Cannot execute a stale predefined fixture contract")
        requires_rendering |= bool(fixture.get("runtime_requirements", {}).get("rendering"))
    return requires_rendering


def _revision(fixture: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(fixture, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
