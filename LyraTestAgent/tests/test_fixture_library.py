from __future__ import annotations

import copy
import json
from dataclasses import replace
from unittest.mock import patch

import pytest

from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError
from LyraTestAgent.tools.fixture_library import load_fixture, select_fixture
from LyraTestAgent.tools.implementation_plan import ImplementationPlan, build_implementation_plan, promote_plan_with_bindings
from LyraTestAgent.tools.implementation_spec import ImplementationSpec, requirements_for_testspec
from LyraTestAgent.tools.llm_cqtest_generator import _render_structured_cpp, _validate_candidate_response, generate_cqtest_with_llm
from LyraTestAgent.tools.testspec import TestSpec as Spec


def inventory_spec() -> Spec:
    return Spec(test_name="FixtureInventory", target_module="ShooterTestsRuntime",
                arrange=["创建背包组件"], act=["添加一个物品"], assert_=["背包包含一个物品"],
                environment={"fixture_id": "inventory_component",
                             "fixture_requirements": {"ARRANGE-1": ["inventory_component"]}})


def sources() -> list[dict]:
    return [{"symbol": "ULyraInventoryManagerComponent", "header": "Source/LyraGame/Inventory/LyraInventoryManagerComponent.h",
             "include": "Inventory/LyraInventoryManagerComponent.h", "functions": ["AddItemDefinition", "GetAllItems"]},
            {"symbol": "ULyraInventoryItemDefinition", "header": "Source/LyraGame/Inventory/LyraInventoryItemDefinition.h",
             "include": "Inventory/LyraInventoryItemDefinition.h", "functions": []}]


def response() -> dict:
    return {"format": "segments", "includes": ["Inventory/LyraInventoryItemDefinition.h"],
            "segments": [{"requirement_id": "ARRANGE-1", "cpp": ""},
                         {"requirement_id": "ACT-1", "cpp": "Inventory->AddItemDefinition(ULyraInventoryItemDefinition::StaticClass(), 1);"},
                         {"requirement_id": "ASSERT-1", "cpp": "ASSERT_THAT(IsTrue(Inventory->GetAllItems().Num() == 1));"}],
            "bindings": [{"requirement_id": "ARRANGE-1", "binding_kind": "fixture"},
                         {"requirement_id": "ACT-1", "api_bindings": [{"owner": "ULyraInventoryManagerComponent", "method": "AddItemDefinition"}]},
                         {"requirement_id": "ASSERT-1", "api_bindings": [{"owner": "ULyraInventoryManagerComponent", "method": "GetAllItems"}]}]}


def validate(candidate: dict, spec: Spec | None = None):
    spec = spec or inventory_spec()
    selection = select_fixture(spec)
    return _validate_candidate_response(response=candidate, requirements=requirements_for_testspec(spec),
                                        allowed_sources=sources(), allowed_includes=["CQTest.h", *load_fixture(selection)["includes"], "Inventory/LyraInventoryItemDefinition.h"],
                                        references=[], testspec=spec, fixture_selection=selection)


def test_selection_uses_structured_capabilities_without_retrieval():
    spec = inventory_spec()
    spec.environment.pop("fixture_id")
    selected = select_fixture(spec)
    assert selected["fixture_id"] == "inventory_component"
    assert selected["runtime_verified"] is False
    assert selected["objects"]["Inventory"] == "ULyraInventoryManagerComponent*"


def test_llm_testspec_conversion_preserves_fixture_environment():
    from LyraTestAgent.tools.testspec_generator import _testspec_from_dict
    spec = inventory_spec()
    assert _testspec_from_dict(spec.to_dict()).environment == spec.environment


@pytest.mark.parametrize("environment", [
    {"fixture_id": "unknown"}, {"net_mode": "client_server"}, {"client_count": 2},
    {"network": True, "fixture_id": "minimal_world"},
    {"fixture_id": "gameplay_map"},
    {"fixture_id": "gameplay_map", "map_directory": '/Game/Maps\");Injected();', "map_name": "Map"},
    {"fixture_id": "minimal_world", "fixture_requirements": {"ACT-1": ["world"]}},
    {"fixture_id": "minimal_world", "fixture_requirements": {"ARRANGE-1": ["equipped_weapon"]}},
    {"experience": "B_ShooterGame_Elimination"},
])
def test_invalid_or_unsupported_contract_is_an_explicit_gap(environment):
    assert select_fixture(Spec(test_name="Gap", arrange=["prepare"], environment=environment))["status"] == "capability_gap"


@pytest.mark.parametrize("mode", ["Android 自动化", "Gauntlet", "Packaged Client"])
def test_editor_template_is_not_used_for_another_runner(mode):
    assert select_fixture(Spec(test_name="Mode", execution_mode=mode))["status"] == "capability_gap"


def test_selection_does_not_claim_arbitrary_business_arrange():
    spec = inventory_spec()
    spec.arrange.append("将弹药填充到三十发")
    selection = select_fixture(spec)
    assert set(selection["covered_requirements"]) == {"ARRANGE-1"}


@pytest.mark.parametrize("field,value", [("revision", "stale"), ("objects", {"Inventory": "AActor*"}), ("runtime_verified", True)])
def test_persisted_contract_cannot_change_types_version_or_verification(field, value):
    selection = select_fixture(inventory_spec())
    selection[field] = value
    with pytest.raises(ValueError):
        load_fixture(selection)


def test_fixture_coverage_closes_only_arrange_and_survives_plan_serialization(tmp_path):
    spec = inventory_spec()
    plan = build_implementation_plan(spec, tmp_path, [], [], {"candidates": [
        {"asset_id": "old_setup", "role": "fixture", "semantic_keys": ["inventory"]}]})
    assert "ARRANGE-1" in plan.plan_verification["resolved_requirements"]
    assert "ACT-1" not in plan.plan_verification["resolved_requirements"]
    assert not plan.ready
    assert not plan.capability_assets["candidates"]
    assert not any(item["kind"] == "reference_implementation" for item in plan.evidence)
    assert ImplementationPlan.from_dict(plan.to_dict()).fixture_selection == plan.fixture_selection


def test_missing_map_blocks_even_when_action_api_was_retrieved(tmp_path):
    spec = Spec(test_name="Player", target_behavior="角色跳跃", act=["跳跃"], assert_=["腾空"])
    plan = build_implementation_plan(spec, tmp_path, [], sources())
    assert plan.planning_status == "capability_gap"
    assert "map_directory" in plan.summary


def test_local_assembly_validates_business_apis_and_promotes_exact_fixture(tmp_path):
    spec = inventory_spec()
    cpp, implementation = validate(response())
    assert "BEFORE_EACH()" in cpp and "AFTER_EACH()" in cpp
    assert cpp.count("FixtureSpawner.Reset();") == 1
    assert "Inventory->RegisterComponent();" in cpp
    binding = implementation.bindings[0]
    assert binding.binding_kind == "fixture" and not binding.api_bindings
    roundtrip = ImplementationSpec.from_dict(implementation.to_dict())
    assert roundtrip.bindings[0] == binding
    plan = build_implementation_plan(spec, tmp_path, [], sources())
    promoted = promote_plan_with_bindings(plan, roundtrip)
    assert promoted.ready and promoted.requires_synthesis
    assert promoted.fixture_selection["runtime_verified"] is False
    bad = replace(implementation, bindings=[replace(binding, fixture_revision="stale"), *implementation.bindings[1:]])
    with pytest.raises(ValueError, match="fixture contract"):
        promote_plan_with_bindings(plan, bad)


@pytest.mark.parametrize("code", ["Inventory = nullptr;", "auto Inventory = Other;", "ULyraInventoryManagerComponent *Inventory;", "FixtureSpawner.Reset();", "Inventory->RegisterComponent();"])
def test_model_cannot_replace_fixture_or_borrow_its_api_allowlist(code):
    candidate = response()
    candidate["segments"][1]["cpp"] = code
    with pytest.raises(CqTestGenerationError):
        validate(candidate)


def test_model_cannot_override_fixture_arrange_or_claim_it_for_assertion():
    candidate = response()
    candidate["segments"][0]["cpp"] = "Inventory->GetAllItems();"
    with pytest.raises(CqTestGenerationError, match="empty segment"):
        validate(candidate)
    candidate = response()
    candidate["bindings"][2] = {"requirement_id": "ASSERT-1", "binding_kind": "fixture"}
    with pytest.raises(CqTestGenerationError, match="unsupported binding_kind"):
        validate(candidate)


def test_full_file_cannot_bypass_frozen_lifecycle():
    with pytest.raises(CqTestGenerationError, match="segments protocol"):
        validate({"format": "full_file", "cpp": "replaced lifecycle"})


def test_business_preparation_cannot_be_skipped_with_a_noop_reason():
    spec = inventory_spec()
    spec.arrange.append("将弹药填充到三十发")
    candidate = response()
    candidate["segments"].insert(1, {"requirement_id": "ARRANGE-2", "cpp": ""})
    candidate["bindings"].append({"requirement_id": "ARRANGE-2", "binding_kind": "no_op", "no_op_reason": "fixture already prepared it"})
    with pytest.raises(CqTestGenerationError, match="business preparation needs API evidence"):
        validate(candidate, spec)


def test_gameplay_body_runs_after_queued_readiness_and_has_bounded_wait():
    spec = Spec(test_name="Map", arrange=["加载地图"], assert_=["world exists"],
                environment={"fixture_id": "gameplay_map", "map_directory": "/ShooterTests/Maps",
                             "map_name": "L_ShooterTest_FireWeapon", "timeout_seconds": 10})
    selection = select_fixture(spec)
    cpp = _render_structured_cpp({"segments": [{"requirement_id": "ARRANGE-1", "cpp": ""},
                                             {"requirement_id": "ASSERT-1", "cpp": "ASSERT_THAT(IsNotNull(World));"}]},
                                 requirements_for_testspec(spec), [], [], spec, selection)
    assert cpp.index("AddWaitUntilLoadedCommand") < cpp.index("IsExperienceLoaded") < cpp.index("TestCommandBuilder.Then")
    assert "FTimespan::FromSeconds(10)" in cpp
    assert "Player->GetController()" in cpp


def test_map_fixture_uses_rendering_for_both_discovery_and_execution(tmp_path):
    from LyraTestAgent.tools.cqtest_generator import _new_file_patch
    from LyraTestAgent.tools.ue_test_runner import run_automation_discovery, run_automation_test
    spec = Spec(test_name="Map", environment={"fixture_id": "gameplay_map", "map_directory": "/ShooterTests/Maps", "map_name": "L_ShooterTest_FireWeapon"})
    selected = select_fixture(spec)
    marker = f"// Predefined fixture: {selected['fixture_id']} revision={selected['revision']}\n"
    candidate_patch = _new_file_patch("Test.cpp", marker)
    config = tmp_path / "paths.json"
    config.write_text(json.dumps({"project_path": "Test.uproject", "editor_cmd": "Editor-Cmd.exe", "execution_source_project_root": str(tmp_path)}), encoding="utf-8")
    for runner in (run_automation_discovery, run_automation_test):
        result = runner(config, "Map", patch_text=candidate_patch)
        assert "-RenderOffScreen" in result["command"]
        assert "-NullRHI" not in result["command"]
        legacy = runner(config, "Map", patch_text="")
        assert "-NullRHI" in legacy["command"]
    stale_patch = candidate_patch.replace(selected["revision"], "0" * 64)
    with pytest.raises(ValueError, match="stale predefined fixture"):
        run_automation_test(config, "Map", patch_text=stale_patch)


def test_generation_uses_template_segments_even_with_reference_fixture(tmp_path):
    spec = inventory_spec()
    module = tmp_path / "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime"
    module.mkdir(parents=True)
    selection = select_fixture(spec)
    legacy_reference = [{"file": "Old.cpp", "method": "Old", "excerpt": "OldPrivateHelper();",
                         "fixture_support": "void OldPrivateHelper() {}", "local_api_sources": []}]
    prompts = []

    def model(**kwargs):
        payload = json.loads(kwargs["user_prompt"])
        prompts.append(payload)
        if "nodes" in payload:
            assert "JSON" in kwargs["system_prompt"]
            statements = {item["requirement_id"]: item["cpp"] for item in response()["segments"]}
            return {"checks": [{"requirement_id": item["requirement_id"], "satisfied": True,
                                "evidence_lines": [next(line["line"] for line in item["code"]
                                                        if line["text"].strip() == statements[item["requirement_id"]].strip())],
                                "reason": "Fixture test mock verifies exact supplied statement."}
                               for item in payload["nodes"]]}
        candidate = response()
        candidate["state_fields"] = []
        candidate["segments"] = [{"requirement_id": item["requirement_id"],
                                   "operations": [{"kind": "then", "cpp": item["cpp"]}] if item["cpp"] else []}
                                  for item in candidate["segments"]]
        return candidate

    with patch("LyraTestAgent.tools.llm_cqtest_generator._reference_context", return_value=([], legacy_reference)), \
         patch("LyraTestAgent.tools.llm_cqtest_generator.chat_json", side_effect=model):
        generated, implementation = generate_cqtest_with_llm(testspec=spec, project_root=tmp_path, related_sources=sources(),
                                               similar_tests=[], llm_config={}, implementation_plan={"fixture_selection": selection})
    assert prompts[0]["response_contract"]["format"] == "segments"
    assert not prompts[0]["references"]
    assert prompts[0]["behavior_references"][0]["excerpt"] == "OldPrivateHelper();"
    assert "void OldPrivateHelper" not in generated.patch
    assert "BEFORE_EACH" in generated.patch
    assert implementation.semantic_review["status"] == "passed"
    assert len(prompts) == 2


def test_forged_fixture_evidence_does_not_resolve_plan(tmp_path):
    from LyraTestAgent.tools.plan_verifier import verify_execution_plan
    plan = build_implementation_plan(inventory_spec(), tmp_path, [], [])
    evidence = copy.deepcopy(plan.evidence)
    next(item for item in evidence if item["kind"] == "predefined_fixture")["detail"] = "{}"
    result = verify_execution_plan(plan.requirements, plan.execution_graph, evidence)
    assert "ARRANGE-1" not in result.resolved_requirements


def test_template_plan_does_not_treat_old_file_local_command_as_available(tmp_path):
    relative = "Tests/Reference.cpp"
    path = tmp_path / relative
    path.parent.mkdir()
    path.write_text('''class FPrivateActions { public: void Fire() {} };
        TEST_CLASS_WITH_FLAGS(FReference, "Tests", Flags) {
            FPrivateActions* Actions;
            TEST_METHOD(FireWeapon) { Actions->Fire(); ASSERT_THAT(IsTrue(true)); }
        };''', encoding="utf-8")
    spec = Spec(test_name="Fire", act=["开火"], assert_=["弹药减少"],
                environment={"fixture_id": "minimal_world"})
    local = {"symbol": "FPrivateActions", "header": relative, "include": "",
             "functions": ["Fire"], "origin": "reference_file_local",
             "capabilities": {"weapon_fire": {"act": ["Fire"]}}}
    references = [{"implementation": {"file": relative, "run_filter": "FireWeapon"}}]
    with patch("LyraTestAgent.tools.reference_dependencies.reference_api_sources", return_value=[local]):
        plan = build_implementation_plan(spec, tmp_path, references, [])
    assert not any(item["symbol"] == "FPrivateActions" for item in plan.capability_candidates)
    assert not any(node.get("symbol") == "FPrivateActions" and node.get("status") == "resolved"
                   for node in plan.execution_graph["nodes"])
