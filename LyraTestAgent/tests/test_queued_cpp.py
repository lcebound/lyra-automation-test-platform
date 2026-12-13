from __future__ import annotations

import pytest

from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError
from LyraTestAgent.tools.queued_cpp import compile_queued_program
from LyraTestAgent.tools.execution_environment import resolve_execution_environment


def program():
    return {"state_fields": [{"type": "float", "name": "InitialValue"}], "segments": [
        {"requirement_id": "ACT-1", "operations": [
            {"kind": "then", "cpp": "State->InitialValue = Sensor->Read();"},
            {"kind": "until", "cpp": "return Sensor->Read() > State->InitialValue;", "timeout_seconds": 12},
        ]},
        {"requirement_id": "ASSERT-1", "operations": [
            {"kind": "then", "cpp": "ASSERT_THAT(IsTrue(Sensor->Read() > State->InitialValue));"},
        ]},
    ]}


def test_callbacks_own_state_and_assertions_follow_waits():
    state, segments = compile_queued_program(program())
    assert "float InitialValue{};" in state
    assert "MakeShared<FGeneratedState>()" in state
    assert "[this, State]() -> bool" in segments["ACT-1"]
    assert "FTimespan::FromSeconds(12)" in segments["ACT-1"]
    assert "Then([this, State]" in segments["ASSERT-1"]


@pytest.mark.parametrize("mutation", [
    lambda p: p["state_fields"].append({"type": "int32; Inject()", "name": "Bad"}),
    lambda p: p["segments"][0]["operations"][0].update(cpp="State->Undeclared = 1;"),
    lambda p: p["segments"][0]["operations"][1].update(timeout_seconds=0),
    lambda p: p["segments"][0]["operations"][1].update(timeout_seconds=True),
    lambda p: p["segments"][0]["operations"][1].update(cpp="ASSERT_THAT(IsTrue(true)); return true;"),
    lambda p: p["segments"][0]["operations"][0].update(cpp="TestCommandBuilder.Then([&](){ Run(); });"),
    lambda p: p["segments"][0]["operations"][0].update(cpp="while (!Ready()) {}"),
])
def test_malformed_async_contract_is_rejected_before_cpp_generation(mutation):
    value = program()
    mutation(value)
    with pytest.raises(CqTestGenerationError):
        compile_queued_program(value)


@pytest.mark.parametrize("capability", ["weapon", "movement", "health", "damage"])
def test_profile_selection_uses_capability_ids_and_preserves_business_contracts(capability):
    spec = {"source_dependencies": [capability], "arrange": ["business setup"],
            "act": ["original action"], "assert": ["original oracle"],
            "design_contracts": [{"requirement_id": "ARRANGE-1", "goal": "business setup"}]}
    resolved = resolve_execution_environment(spec)
    assert resolved["act"] == spec["act"] and resolved["assert"] == spec["assert"]
    assert resolved["design_contracts"][0] == spec["design_contracts"][0]
    assert resolved["environment"]["fixture_requirements"] == {"ARRANGE-2": ["world", "experience", "controlled_character"]}
    assert len(spec["arrange"]) == 1


@pytest.mark.parametrize("environment", [
    {"map_name": "ExplicitMap"}, {"fixture_id": "minimal_world"}, {"net_mode": "client_server"},
    {"client_count": 2}, {"experience": "ExplicitExperience"},
])
def test_profiles_never_override_explicit_environment_or_network_requirements(environment):
    spec = {"source_dependencies": ["movement"], "environment": environment}
    assert resolve_execution_environment(spec) == spec


def test_api_binding_derivation_requires_the_actual_observation_in_assertion():
    from LyraTestAgent.tools.llm_cqtest_generator import _derive_bindings_from_code
    from LyraTestAgent.tools.testspec import TestSpec

    sources = [{"symbol": "USensor", "functions": ["Read"], "capabilities": {"sample": {"assert": ["Read"]}}}]
    spec = TestSpec(test_name="Sensor")
    requirements = [("ASSERT-1", "assert", "检查实际读数")]
    prefix = "TEST_METHOD(Check) {\n// LYRA_TRACE ASSERT-1 phase=assert\n"
    code = prefix + "ASSERT_THAT(IsTrue(Sensor->Read() > 0));\n}"
    bindings = _derive_bindings_from_code(code, requirements, sources, spec, None)
    assert bindings[0]["api_bindings"] == [{"owner": "USensor", "method": "Read"}]
    with pytest.raises(CqTestGenerationError):
        _derive_bindings_from_code(prefix + "Sensor->Read(); ASSERT_THAT(IsTrue(1 > 0));\n}", requirements, sources, spec, None)


def test_queued_gameplay_program_is_built_before_latent_execution():
    from LyraTestAgent.tools.llm_cqtest_generator import _render_structured_cpp
    from LyraTestAgent.tools.fixture_library import select_fixture
    from LyraTestAgent.tools.testspec import TestSpec

    spec = TestSpec(test_name="Move", arrange=["环境"], act=["移动"], assert_=["位移"],
                    environment={"fixture_id": "gameplay_map", "map_directory": "/Game/Tests", "map_name": "Map",
                                 "fixture_requirements": {"ARRANGE-1": ["world", "experience", "controlled_character"]}})
    result = _render_structured_cpp({"state_fields": [], "segments": [
        {"requirement_id": "ACT-1", "operations": [{"kind": "then", "cpp": "Player->Move();"}]},
        {"requirement_id": "ASSERT-1", "operations": [{"kind": "then", "cpp": "ASSERT_THAT(IsTrue(Player->HasMoved()));"}]},
    ]}, [("ARRANGE-1", "arrange", "环境"), ("ACT-1", "act", "移动"), ("ASSERT-1", "assert", "位移")], [], [], spec, select_fixture(spec))
    assert "TestCommandBuilder.Then([this]()" not in result
    assert "TestCommandBuilder.Then([this, State]()" in result
    assert "LYRA_TRACE ARRANGE-1" in result


def test_versioned_cases_have_distinct_automation_method_names():
    from LyraTestAgent.tools.cqtest_generator import _method_name

    first = _method_name("Lyra.Generated.Case.GTC001.V3")
    second = _method_name("Lyra.Generated.Case.GTC002.V3")
    assert first != second
    assert first != _method_name("Lyra.Generated.Case.GTC001.V4")
