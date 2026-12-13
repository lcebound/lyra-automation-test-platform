from __future__ import annotations

import json
import hashlib
from unittest.mock import patch

from LyraTestAgent.tools.build_lyra_symbols_index import build_symbol_index
from LyraTestAgent.tools.capability_assets import extract_method_assets, retrieve_capability_assets
from LyraTestAgent.tools.context_builder import build_testspec_context
from LyraTestAgent.tools.implementation_plan import build_implementation_plan
from LyraTestAgent.tools.symbol_lookup import augment_sources_for_testspec
from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.api_capabilities import load_api_catalog
from LyraTestAgent.tools.reference_dependencies import reference_api_sources
from LyraTestAgent.tools.implementation_spec import _assertion_matches_requested_change, build_implementation_spec, _source_bindings
from LyraTestAgent.tools.test_ir import parse_test_classes, method_ir


def test_flat_plugin_module_and_same_named_cpp_are_resolved_by_owner(tmp_path):
    for module, folder in (("AsyncMixin", "Plugins/AsyncMixin/Source"), ("Other", "Source/Other")):
        root = tmp_path / folder
        (root / "Public").mkdir(parents=True)
        (root / "Private").mkdir()
        (root / f"{module}.Build.cs").write_text("", encoding="utf-8")
        (root / "Public/Shared.h").write_text(f"struct F{module} {{ void Read(); }};", encoding="utf-8")
        (root / "Private/Shared.cpp").write_text("", encoding="utf-8")
    sources, _ = build_symbol_index(tmp_path)
    by_name = {source["symbol"]: source for source in sources}
    assert by_name["FAsyncMixin"]["module"] == "AsyncMixin"
    assert by_name["FAsyncMixin"]["source"] == "Plugins/AsyncMixin/Source/Private/Shared.cpp"
    assert by_name["FOther"]["source"] == "Source/Other/Private/Shared.cpp"


def test_late_assertion_gets_a_source_slot_before_generic_results(tmp_path):
    sources = [{"symbol": str(i), "header": f"{i}.h"} for i in range(9)]
    path = tmp_path / "symbols.jsonl"
    path.write_text("\n".join(json.dumps(source) for source in sources), encoding="utf-8")
    spec = TestSpec(test_name="Delivery", arrange=["setup"], act=["action"], assert_=["observe"])
    pools = {"setup": sources[3:5], "action": sources[5:7], "observe": sources[7:9]}
    with patch("LyraTestAgent.tools.symbol_lookup.search_lyra_source", side_effect=lambda q, *a, **k: pools[q]):
        result = augment_sources_for_testspec(spec, path, sources[:3], limit=3)
    assert [source["symbol"] for source in result] == ["3", "5", "7"]
    assert result[-1]["retrieval"]["matched_requirements"] == ["ASSERT-1"]


def test_planning_context_delivers_matching_signature_beyond_first_18_methods():
    source = {"symbol": "UAmmo", "functions": [f"Other{i}" for i in range(30)] + ["GetMagazineAmmo"],
              "callable_functions": ["GetMagazineAmmo"], "function_details": [
                  {"name": "GetMagazineAmmo", "access": "public", "declarations": ["int32 GetMagazineAmmo() const"]}]}
    context = build_testspec_context(user_request="验证弹匣弹药减少", similar_tests=[], related_sources=[source])
    delivered = context["related_sources"][0]
    assert delivered["functions"][0] == "GetMagazineAmmo"
    assert delivered["function_details"][0]["declarations"] == ["int32 GetMagazineAmmo() const"]


def test_multiline_oracle_and_complete_long_setup_survive_asset_extraction(tmp_path):
    setup = "BEFORE_EACH() { EquipWeapon();\n" + "// init\n" * 400 + "ValidateAmmo(); }"
    oracle = "ASSERT_THAT(IsTrue(\n    CurrentAmmo < StartingAmmo\n));"
    body = "TEST_METHOD(FireAmmo) { FireWeapon();\n" + oracle + " }"
    (tmp_path / "Test.cpp").write_text(setup + "\n" + body, encoding="utf-8")
    method = {"file": "Test.cpp", "run_filter": "FireAmmo", "body": body, "test_ir": {"setup": {"text": setup}}}
    assets = extract_method_assets(tmp_path, method)
    assert next(a for a in assets if a["role"] == "fixture")["snippet"] == setup
    assert oracle in [a["snippet"] for a in assets if a["role"] == "observer"]


def test_method_retrieval_can_seed_assets_for_unrecognized_paraphrase(tmp_path):
    body = "TEST_METHOD(Leap) { Character->Jump();\nASSERT_THAT(IsTrue(Move->IsFalling())); }"
    (tmp_path / "Test.cpp").write_text(body, encoding="utf-8")
    path = tmp_path / "methods.jsonl"
    path.write_text(json.dumps({"file": "Test.cpp", "run_filter": "Leap", "body": body}), encoding="utf-8")
    refs = [{"implementation": {"file": "Test.cpp", "run_filter": "Leap"},
             "retrieval": {"mode": "hybrid_rerank", "confidence": .8}}]
    assets = retrieve_capability_assets("人物先腾空，再回到地面", tmp_path, path, similar_tests=refs)
    assert assets["candidates"]
    assert all(a["verification_level"] == "source_indexed" for a in assets["candidates"])
    assert all(not a["composition_ready"] for a in assets["candidates"])


def test_reference_api_evidence_matches_execution_nodes_and_excludes_unused_methods(tmp_path):
    code = ('TEST_CLASS_WITH_FLAGS(FJump, "Project.Jump", EAutomationTestFlags::EditorContext) {'
            'ACharacter* Character; UCharacterMovementComponent* Movement; '
            'BEFORE_EACH() { LoadMap(); } TEST_METHOD(JumpOnce) { Character->Jump(); '
            'ASSERT_THAT(IsTrue(Movement->IsFalling())); } };')
    (tmp_path / "Test.cpp").write_text(code, encoding="utf-8")
    spec = TestSpec(test_name="Jump", arrange=["加载地图"], act=["跳跃"], assert_=["跳跃后 IsFalling 返回 true"])
    refs = [{"implementation": {"file": "Test.cpp", "run_filter": "JumpOnce"}}]
    sources = [{"symbol": "ACharacter", "header": "GameFramework/Character.h", "functions": ["Jump", "UnusedJump"],
                "callable_functions": ["Jump", "UnusedJump"]}]
    plan = build_implementation_plan(spec, tmp_path, refs, sources)
    command = next(node for node in plan.execution_graph["nodes"] if node["operator"] == "command")
    assert command["status"] == "resolved"
    assert command["function"] == "Jump"
    assert all(binding["method"] != "UnusedJump" for item in plan.implementation_spec["bindings"]
               for binding in item["api_bindings"])
    assert any(e["symbol"] == "ACharacter" and e["function"] == "Jump" for e in plan.evidence)


def test_same_named_api_on_wrong_receiver_does_not_resolve_action(tmp_path):
    code = ('TEST_CLASS_WITH_FLAGS(FJump, "Project.Jump", EAutomationTestFlags::EditorContext) {'
            'UUnrelated* Character; BEFORE_EACH() { LoadMap(); } '
            'TEST_METHOD(JumpOnce) { Character->Jump(); ASSERT_THAT(IsTrue(true)); } };')
    (tmp_path / "Test.cpp").write_text(code, encoding="utf-8")
    plan = build_implementation_plan(TestSpec(test_name="WrongOwner", act=["跳跃"]), tmp_path,
                                     [{"implementation": {"file": "Test.cpp", "run_filter": "JumpOnce"}}], [])
    command = next(node for node in plan.execution_graph["nodes"] if node["operator"] == "command")
    assert command["status"] == "unresolved"
    assert not plan.ready


def test_indexed_catalog_revalidates_header_hash_and_never_grants_private_api(tmp_path):
    header = tmp_path / "Ammo.h"
    header.write_text("class UAmmo {};", encoding="utf-8")
    index, catalog = tmp_path / "symbols.jsonl", tmp_path / "catalog.json"
    index.write_text(json.dumps({"symbol": "UAmmo", "header": "Ammo.h", "functions": ["ReadAmmo", "WriteAmmo"],
                                 "callable_functions": ["ReadAmmo"],
                                 "source_revision": hashlib.sha256(header.read_bytes()).hexdigest()}), encoding="utf-8")
    catalog.write_text(json.dumps([{"symbol": "UAmmo", "origin": "indexed", "capabilities": {
        "ammo": {"assert": ["ReadAmmo"], "act": ["WriteAmmo"]}}}]), encoding="utf-8")
    sources = load_api_catalog(catalog, symbol_index_path=index, project_root=tmp_path)
    assert sources[0]["functions"] == ["ReadAmmo"]
    assert sources[0]["capabilities"]["ammo"]["act"] == []
    header.write_text("class UAmmo { /* changed */ };", encoding="utf-8")
    assert load_api_catalog(catalog, symbol_index_path=index, project_root=tmp_path) == []


def test_reference_dependencies_include_public_local_helper_and_parent_chain(tmp_path):
    source = ('class FActions { public: void FireWeapon() {} private: void HiddenFire() {} };\n'
              'TEST_CLASS_WITH_FLAGS(FTest, "Project.Test", EAutomationTestFlags::EditorContext) {'
              'TUniquePtr<FActions> Actions; UChild* Item; TEST_METHOD(Fire) { Actions->FireWeapon(); } };')
    (tmp_path / "Test.cpp").write_text(source, encoding="utf-8")
    index = tmp_path / "symbols.jsonl"
    index.write_text('\n'.join(json.dumps(item) for item in [
        {"symbol": "UChild", "parent": "UBase", "header": "Child.h"},
        {"symbol": "UBase", "header": "Base.h"},
        {"symbol": "UUnrelated", "header": "Other.h"},
    ]), encoding="utf-8")
    sources = reference_api_sources(tmp_path, [{"implementation": {"file": "Test.cpp", "run_filter": "Fire"}}], index)
    assert {item["symbol"] for item in sources} == {"UChild", "UBase", "FActions"}
    helper = next(item for item in sources if item["symbol"] == "FActions")
    assert helper["functions"] == ["FireWeapon"]
    assert helper["origin"] == "reference_file_local"
    assert helper["include"] == ""


def test_damage_permission_and_assertion_message_cannot_prove_health_decrease():
    requirement = "目标受到伤害且生命值下降"
    assert not _assertion_matches_requested_change('ASSERT_THAT(IsTrue(Teams->CanCauseDamage()));', requirement)
    assert not _assertion_matches_requested_change('ASSERT_THAT(IsTrue(true, TEXT("Health < InitialHealth")));', requirement)
    assert _assertion_matches_requested_change('ASSERT_THAT(IsTrue(\nTarget->GetHealth() < StartingHealth));', requirement)


def test_fixture_cleanup_is_kept_out_of_arrange_evidence():
    code = ('TEST_CLASS_WITH_FLAGS(FTest, "Project.Test", EAutomationTestFlags::EditorContext) {'
            'BEFORE_EACH() { SpawnWeapon(); } AFTER_EACH() { DestroyWeapon(); } '
            'TEST_METHOD(Fire) { FireWeapon(); } };')
    fixture = parse_test_classes(code)[0]
    ir = method_ir('FireWeapon();', fixture)
    assert "SpawnWeapon" in ir["setup"]["text"]
    assert "DestroyWeapon" not in ir["setup"]["text"]
    assert "DestroyWeapon" in ir["teardown"]["text"]
    assert "AFTER_EACH" in ir["dependencies"]["teardown_text"]


def test_gas_accessors_require_verified_macro_and_keep_access_control(tmp_path):
    folder = tmp_path / "Source/LyraGame/AbilitySystem/Attributes"
    folder.mkdir(parents=True)
    provider = folder / "LyraAttributeSet.h"
    provider.write_text('#define ATTRIBUTE_ACCESSORS(ClassName, PropertyName) \\\n'
                        'GAMEPLAYATTRIBUTE_PROPERTY_GETTER(ClassName, PropertyName) \\\n'
                        'GAMEPLAYATTRIBUTE_VALUE_GETTER(PropertyName) \\\n'
                        'GAMEPLAYATTRIBUTE_VALUE_SETTER(PropertyName) \\\n'
                        'GAMEPLAYATTRIBUTE_VALUE_INITTER(PropertyName)\n', encoding="utf-8")
    (folder / "Health.h").write_text('class UHealth { public: ATTRIBUTE_ACCESSORS(UHealth, Health); '
                                   'private: ATTRIBUTE_ACCESSORS(UHealth, Secret); };', encoding="utf-8")
    sources, _ = build_symbol_index(tmp_path)
    health = next(source for source in sources if source["symbol"] == "UHealth")
    assert "GetHealth" in health["callable_functions"]
    assert "GetSecret" not in health["callable_functions"]
    detail = next(detail for detail in health["function_details"] if detail["name"] == "GetHealth")
    assert detail["declarations"] == ["float GetHealth() const"]
    assert detail["macro_contract"]["sha256"] == hashlib.sha256(provider.read_bytes()).hexdigest()
    provider.write_text('#define ATTRIBUTE_ACCESSORS(ClassName, PropertyName) UnsupportedExpansion()\n', encoding="utf-8")
    sources, _ = build_symbol_index(tmp_path)
    health = next(source for source in sources if source["symbol"] == "UHealth")
    assert "GetHealth" not in health["functions"]


def test_file_local_api_from_another_reference_cannot_authorize_a_binding(tmp_path):
    (tmp_path / "Test.cpp").write_text(
        'TEST_CLASS_WITH_FLAGS(FTest, "Project.Test", EAutomationTestFlags::EditorContext) {'
        'FActions* Actions; TEST_METHOD(Fire) { Actions->FireWeapon(); } };', encoding="utf-8")
    spec = build_implementation_spec(TestSpec(test_name="Fire", act=["开火"]), tmp_path,
                                     [{"implementation": {"file": "Test.cpp", "run_filter": "Fire"}}],
                                     [{"symbol": "FActions", "header": "Other.cpp", "origin": "reference_file_local",
                                       "functions": ["FireWeapon"], "callable_functions": ["FireWeapon"]}])
    assert not spec.bindings[0].api_bindings


def test_timer_in_mixed_predicate_cannot_bind_ammo_observation():
    source = {"symbol": "UWeapon", "header": "Weapon.h", "functions": ["GetTimeSinceLastInteractedWith"],
              "capabilities": {"weapon_fire": {"assert": ["GetTimeSinceLastInteractedWith"]}}}
    code = 'ASSERT_THAT(IsTrue(GetMagazineAmmo() < StartingAmmo && Weapon->GetTimeSinceLastInteractedWith() < 1.0));'
    assert not _source_bindings(["ammo", "weapon_fire"], [source], code, phase="assert",
                                type_context="UWeapon* Weapon;", requirement="当前弹药数量小于开火前数量")
    health = {"symbol": "UHealth", "header": "Health.h", "functions": ["GetHealth"],
              "capabilities": {"damage": {"assert": ["GetHealth"]}}}
    code = 'ASSERT_THAT(IsTrue(Health->GetHealth() > 0 && CurrentHealth < StartingHealth));'
    assert not _source_bindings(["damage"], [health], code, phase="assert",
                                type_context="UHealth* Health;", requirement="生命值下降")
