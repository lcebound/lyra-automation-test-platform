from __future__ import annotations

import tempfile
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError
from LyraTestAgent.tools.llm_cqtest_generator import _generate_validated_candidate, _model_plan_view, _validate_bindings, _validate_candidate_response, _render_structured_cpp, _output_contract, _fixture_support, _reference_context, generate_cqtest_with_llm
from LyraTestAgent.tools.llm_client import LlmClientError, LlmHttpError
from LyraTestAgent.tools.testspec import TestSpec


CPP = r'''#include "CQTest.h"
#include "GameFramework/Character.h"
#include "GameFramework/CharacterMovementComponent.h"

#if WITH_AUTOMATION_TESTS
TEST_CLASS_WITH_FLAGS(FGeneratedJump, "Project.CQTest.Generated", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
{
    ACharacter* Character = nullptr;
    // LYRA_TRACE ARRANGE-1 phase=arrange semantics=harness
    BEFORE_EACH() { Character = NewObject<ACharacter>(); }

    TEST_METHOD(B_Test_JumpFive)
    {
        // LYRA_TRACE ACT-1 phase=act semantics=jump
        for (int32 Index = 0; Index < 5; ++Index) { Character->Jump(); }
        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));
    }
};
#endif
'''

COMPOSITE_CPP = r'''#include "CQTest.h"
#include "GameFramework/Character.h"
#include "GameFramework/CharacterMovementComponent.h"
#include "Components/CapsuleComponent.h"

#if WITH_AUTOMATION_TESTS
TEST_CLASS_WITH_FLAGS(FGeneratedComposite, "Project.CQTest.Generated", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
{
    ACharacter* Character = nullptr;
    // LYRA_TRACE ARRANGE-1 phase=arrange semantics=harness
    BEFORE_EACH() { Character = NewObject<ACharacter>(); }

    TEST_METHOD(B_Test_JumpLandCrouch)
    {
        // LYRA_TRACE ACT-1 phase=act semantics=jump
        Character->Jump();
        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));
        // LYRA_TRACE ACT-2 phase=act semantics=grounded
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsMovingOnGround()));
        // LYRA_TRACE ASSERT-2 phase=assert semantics=grounded
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsMovingOnGround()));
        // LYRA_TRACE ACT-3 phase=act semantics=crouch
        Character->Crouch();
        // LYRA_TRACE ASSERT-3 phase=assert semantics=crouch,capsule
        ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsCrouching()));
        ASSERT_THAT(IsTrue(Character->GetCapsuleComponent()->GetUnscaledCapsuleHalfHeight() > 0.0f));
    }
};
#endif
'''

RUNNING_JUMP_CPP = r'''#include "CQTest.h"
#include "GameFramework/Actor.h"
#include "GameFramework/Character.h"
#include "GameFramework/Pawn.h"

#if WITH_AUTOMATION_TESTS
TEST_CLASS_WITH_FLAGS(FGeneratedRunningJump, "Project.CQTest.Generated", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
{
    ACharacter* Character = nullptr;
    APawn* Pawn = nullptr;
    FVector StartLocation = FVector::ZeroVector;
    // LYRA_TRACE ARRANGE-1 phase=arrange semantics=harness
    BEFORE_EACH() { Character = NewObject<ACharacter>(); Pawn = Character; }

    TEST_METHOD(B_Test_RunningJump)
    {
        // LYRA_TRACE ACT-1 phase=act semantics=move_forward
        StartLocation = Character->GetActorLocation();
        Pawn->AddMovementInput(FVector::ForwardVector, 1.0f);
        // LYRA_TRACE ACT-2 phase=act semantics=jump
        Character->Jump();
        // LYRA_TRACE ASSERT-1 phase=assert semantics=horizontal_displacement
        AActor* Actor = Character;
        ASSERT_THAT(IsTrue(FVector::DistSquared2D(StartLocation, Actor->GetActorLocation()) > 0.0f));
    }
};
#endif
'''


class LlmCqTestGeneratorTests(unittest.TestCase):
    def test_implementation_context_uses_exact_owner_and_method_inside_project(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _api_implementation_context
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'Sensor.cpp').write_text('int32 USensor::Read() const { return StoredCount; }\nvoid USensor::Override() { StoredCount = 7; }', encoding='utf8')
            context = _api_implementation_context(root, [
                {'symbol':'USensor','source':'Sensor.cpp','functions':['Read']},
                {'symbol':'UOther','source':'Sensor.cpp','functions':['Read']},
                {'symbol':'USensor','source':'../outside.cpp','functions':['Read']},
            ])
        self.assertEqual(len(context), 1)
        self.assertIn('return StoredCount', context[0]['implementation'])
        self.assertNotIn('Override', context[0]['implementation'])
        self.assertEqual(len(context[0]['source_sha256']), 64)

    def test_exhausted_exploration_cannot_widen_to_all_indexed_apis(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration
        with self.assertRaises(CqTestGenerationError) as raised:
            _scope_sources_to_active_exploration([{'symbol':'USensor','functions':['Read','Override']}],
                {'exploration':{'status':'exhausted','active_candidate_ids':[]}}, [])
        self.assertEqual(raised.exception.code, 'exploration_exhausted')

    def test_fixture_context_keeps_setup_and_transitive_helpers_without_other_actions(self) -> None:
        source = '''TEST_CLASS_WITH_FLAGS(FReference, "Tests", Flags) {
            USensor* Sensor = nullptr;
            int32 ReadValue() { return Sensor->Read(); }
            int32 ReadCurrent() { return ReadValue(); }
            void ResetOtherState() { Sensor->Override(); }
            void Prepare() { Sensor = CreateSensor(); }
            BEFORE_EACH() { Prepare(); }
            TEST_METHOD(Check) { ASSERT_THAT(IsTrue(ReadCurrent() > 0)); }
        };'''
        support = _fixture_support(source, 'BEFORE_EACH() { Prepare(); } ASSERT_THAT(IsTrue(ReadCurrent() > 0));')
        self.assertIn('USensor* Sensor', support)
        self.assertIn('int32 ReadValue()', support)
        self.assertIn('int32 ReadCurrent()', support)
        self.assertIn('void Prepare()', support)
        self.assertNotIn('ResetOtherState', support)
        self.assertNotIn('Override()', support)

    def test_file_local_reference_dependencies_include_real_public_helpers_only(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _file_local_reference_support
        text = '''struct FAction { bool Enabled = true; };
        class FActions { public: void Invoke() { Send(FAction{}); } private: void ResetPrivate(); };
        class FUnrelated { public: void Unwanted(); };
        TEST_CLASS_WITH_FLAGS(FReference, "Tests", Flags) {
            FActions* Actions; TEST_METHOD(Check) { Actions->Invoke(); }
        };'''
        support, sources = _file_local_reference_support(text, 'FActions* Actions;', 'Reference.cpp')
        self.assertIn('struct FAction', support)
        self.assertIn('class FActions', support)
        self.assertNotIn('FUnrelated', support)
        actions = next(item for item in sources if item['symbol'] == 'FActions')
        self.assertEqual(actions['functions'], ['Invoke'])
        self.assertEqual(actions['origin'], 'reference_file_local')

    def test_reflection_name_only_authorizes_indexed_method_on_referenced_type(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration
        sources = [{'symbol':'USensor','header':'Sensor.h','functions':['Read','Override']},
                   {'symbol':'UOther','header':'Other.h','functions':['Read']}]
        plan = {'exploration':{'active_candidate_ids':['C1']}, 'capability_candidates':[]}
        refs = [{'fixture_support':'USensor* Sensor; auto Fn = Sensor->FindFunction(TEXT("Read")); UE_LOG(LogTemp, Log, TEXT("Override()"));'}]
        scoped = _scope_sources_to_active_exploration(sources, plan, refs)
        self.assertEqual([(item['symbol'], item['functions']) for item in scoped], [('USensor',['Read'])])

    def test_observation_follows_multiline_values_and_reachable_helper_returns(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _validate_api_usage, _validate_assertion_dataflow
        from LyraTestAgent.tools.implementation_spec import RequirementBinding
        binding = RequirementBinding("ASSERT-1", "assert", "状态满足契约", [], ["USensor"], ["Sensor.h"],
                                     ["ReadValue"], "", "", [], "bound")
        prefix = 'USensor* Sensor; int32 ReadCurrent() const { const auto Value = Sensor->ReadValue(); return Value; }\n'
        for expression in ('ASSERT_THAT(\n IsTrue(ReadCurrent() == 7)\n);',
                           'auto Value = ReadCurrent(); const auto Compared = Value; ASSERT_THAT(IsTrue(Compared == 7));'):
            cpp = prefix + '// LYRA_TRACE ASSERT-1 phase=assert\n' + expression
            _validate_api_usage(cpp, [binding])
            _validate_assertion_dataflow(cpp, [binding])

    def test_discarded_overwritten_string_and_unreachable_observations_fail(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _validate_assertion_dataflow, _validate_api_usage
        from LyraTestAgent.tools.implementation_spec import RequirementBinding
        binding = RequirementBinding("ASSERT-1", "assert", "状态满足契约", [], ["USensor"], ["Sensor.h"],
                                     ["ReadValue"], "", "", [], "bound")
        cases = [
            ('int32 Fake() { Sensor->ReadValue(); return 7; }', 'ASSERT_THAT(IsTrue(Fake() == 7));'),
            ('', 'auto Value = Sensor->ReadValue(); Value = 7; ASSERT_THAT(IsTrue(Value == 7));'),
            ('', 'auto Value = Sensor->ReadValue(); ASSERT_THAT(IsTrue(true)); // ReadValue()'),
            ('', 'ASSERT_THAT(IsTrue(TEXT("ReadValue()")));'),
        ]
        for helper, segment in cases:
            with self.subTest(segment=segment), self.assertRaises(CqTestGenerationError):
                _validate_assertion_dataflow('USensor* Sensor; ' + helper + '\n// LYRA_TRACE ASSERT-1 phase=assert\n' + segment, [binding])
        cpp = 'USensor* Sensor; int32 Unused() { return Sensor->ReadValue(); }\n// LYRA_TRACE ASSERT-1 phase=assert\nASSERT_THAT(IsTrue(true));'
        with self.assertRaises(CqTestGenerationError):
            _validate_api_usage(cpp, [binding])
        cpp = '''USensor* Sensor; TEST_METHOD(Check) {
            // LYRA_TRACE ASSERT-1 phase=assert
            ASSERT_THAT(IsTrue(true));
        }
        int32 Unused() { return Sensor->ReadValue(); }'''
        with self.assertRaises(CqTestGenerationError):
            _validate_api_usage(cpp, [binding])

    def test_receiver_inheritance_requires_indexed_chain_and_declaring_owner(self) -> None:
        sources = [{"symbol": "UBase", "functions": ["Read"], "header": "Base.h"},
                   {"symbol": "UChild", "parent": "UBase", "functions": [], "header": "Child.h"},
                   {"symbol": "UOther", "functions": [], "header": "Other.h"}]
        raw = {"requirement_id": "ASSERT-1", "api_bindings": [{"owner": "UBase", "method": "Read", "receiver_type": "UChild"}]}
        result = _validate_bindings([("ASSERT-1", "assert", "read state")], [raw], sources)
        self.assertEqual(result[0].api_bindings[0].receiver_type, "UChild")
        raw["api_bindings"][0]["receiver_type"] = "UOther"
        with self.assertRaisesRegex(CqTestGenerationError, "inheritance"):
            _validate_bindings([("ASSERT-1", "assert", "read state")], [raw], sources)
        raw["api_bindings"][0].update(owner="UChild", receiver_type="UChild")
        with self.assertRaisesRegex(CqTestGenerationError, "declaring"):
            _validate_bindings([("ASSERT-1", "assert", "read state")], [raw], sources)

    def test_active_context_omits_alternative_graphs_and_assets_but_keeps_dependencies(self) -> None:
        plan = {"exploration": {"active_candidate_ids": ["C1"]},
                "capability_candidates": [{"candidate_id": "C1", "requirement_id": "ACT-1"},
                                          {"candidate_id": "C2", "requirement_id": "ACT-1"}],
                "execution_graph": {"nodes": [
                    {"node_id": "SETUP", "goal": "required setup", "asset_ids": ["A1"]},
                    {"node_id": "N1", "requirement_id": "ACT-1", "candidate_ids": ["C1"]},
                    {"node_id": "N2", "requirement_id": "ACT-1", "candidate_ids": ["C2"]}],
                    "edges": [{"source": "SETUP", "target": "N1"}]},
                "capability_assets": {"candidates": [{"asset_id": "A1"}, {"asset_id": "A2", "snippet": "x"*10000}]}}
        view = _model_plan_view(plan)
        self.assertEqual({item["node_id"] for item in view["execution_graph"]["nodes"]}, {"SETUP", "N1"})
        self.assertEqual(view["capability_assets"]["candidates"], [{"asset_id": "A1"}])

    def test_audit_and_repair_preserve_output_protocol_without_inventing_fields(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _candidate_snapshot
        full = {"format": "full_file", "cpp": CPP, "bindings": []}
        self.assertEqual(_candidate_snapshot(full), full)
        malformed = {"format": "segments", "segments": "invalid", "bindings": []}
        self.assertEqual(_candidate_snapshot(malformed), malformed)

    def test_nested_template_api_call_is_checked_as_a_real_observer(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _validate_api_usage, _validate_assertion_dataflow, _validate_unbound_member_calls
        from LyraTestAgent.tools.implementation_spec import RequirementBinding
        binding = RequirementBinding(requirement_id="ASSERT-1", phase="assert", requirement="存在对象",
            semantic_keys=[], symbols=["UComponent"], headers=["Component.h"], functions=["Read"],
            reference_file="", reference_method="", evidence=[], status="bound")
        cpp = '''UComponent* Component;
        // LYRA_TRACE ASSERT-1 phase=assert semantics=none
        ASSERT_THAT(IsNotNull(Component->Read<TObjectPtr<UValue>>()));'''
        _validate_api_usage(cpp, [binding])
        _validate_assertion_dataflow(cpp, [binding])
        with self.assertRaisesRegex(CqTestGenerationError, "Read"):
            _validate_unbound_member_calls(cpp, [], [])

    def test_active_scope_keeps_verified_fixture_dependencies_without_widening_other_apis(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration
        sources = [
            {"symbol": "UDevice", "header": "Device.h", "functions": ["Primary", "Alternative"]},
            {"symbol": "UFixture", "header": "Fixture.h", "functions": ["GetDevice", "GetTypedDevice", "DangerousOverride"]},
        ]
        plan = {"exploration": {"active_candidate_ids": ["C1"]},
                "capability_candidates": [{"candidate_id": "C1", "symbol": "UDevice", "function": "Primary"}]}
        refs = [{"fixture_support": 'void Setup() { Fixture->GetDevice(); Fixture->GetTypedDevice<TObjectPtr<UDevice>>(); UE_LOG(LogTemp, Log, TEXT("DangerousOverride()")); }'}]
        scoped = _scope_sources_to_active_exploration(sources, plan, refs)
        self.assertEqual({s['symbol']:s['functions'] for s in scoped}, {"UDevice": ["Primary"], "UFixture": ["GetDevice", "GetTypedDevice"]})
        self.assertEqual(scoped[1]['reference_dependency_functions'], ['GetDevice', 'GetTypedDevice'])

    def test_active_command_scope_keeps_curated_observers_but_not_other_commands(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration
        sources = [{"symbol": "UDevice", "header": "Device.h", "functions": ["Fire", "Reload", "ReadAmmo"],
                    "capabilities": {"ammo": {"assert": ["ReadAmmo"]}}}]
        plan = {"exploration": {"active_candidate_ids": ["C1"]},
                "capability_candidates": [{"candidate_id": "C1", "symbol": "UDevice", "function": "Fire"}]}
        scoped = _scope_sources_to_active_exploration(sources, plan)
        self.assertEqual(scoped[0]["functions"], ["Fire", "ReadAmmo"])

    def test_active_input_path_keeps_verified_companions_and_rejects_unknown_dependencies(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration
        sources = [{"symbol": "UInput", "header": "Input.h", "functions": ["Press", "Process", "Release", "Reload"],
                    "method_dependencies": {"Press": ["Process", "Release", "Unknown"], "Process": ["Press"]}}]
        plan = {"exploration": {"active_candidate_ids": ["C1"]},
                "capability_candidates": [{"candidate_id": "C1", "symbol": "UInput", "function": "Press"}]}
        scoped = _scope_sources_to_active_exploration(sources, plan)
        self.assertEqual(scoped[0]["functions"], ["Press", "Process", "Release"])

    def test_reference_keeps_fixture_fields_and_helpers_without_unrelated_actions(self) -> None:
        source = '''TEST_CLASS_WITH_FLAGS(FReference, "Tests", EAutomationTestFlags::EditorContext)
        {
            int32 Counter = 0;
            BEFORE_EACH() { Counter = 0; }
            void Invoke() { ++Counter; }
            TEST_METHOD(Selected) { Invoke(); }
            TEST_METHOD(Unrelated) { DangerousOtherAction(); }
        };'''
        support = _fixture_support(source)
        self.assertIn("int32 Counter", support)
        self.assertIn("void Invoke()", support)
        self.assertNotIn("DangerousOtherAction", support)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Reference.cpp").write_text(source, encoding="utf-8")
            _, refs = _reference_context(root, [{"implementation": {"file": "Reference.cpp", "run_filter": "Selected"}}]*2)
        self.assertEqual(len(refs), 1)
        self.assertIn("void Invoke()", refs[0]["fixture_support"])
        self.assertTrue(refs[0]["fixture_context_complete"])

    def test_mixed_output_protocol_is_rejected_before_code_validation(self) -> None:
        for response in ({"cpp": CPP, "segments": []}, {"format": "full_file", "segments": []},
                         {"format": "segments", "cpp": CPP}, {"segments": "not a list"}):
            with self.subTest(response=response), self.assertRaises(CqTestGenerationError) as raised:
                _validate_candidate_response(response=response, requirements=[], allowed_sources=[],
                    allowed_includes=[], references=[], testspec=self._testspec())
            self.assertEqual(raised.exception.code, "invalid_output_protocol")

    def test_structured_nodes_cannot_smuggle_fixture_or_trace_macros(self) -> None:
        for snippet in ("// LYRA_TRACE ACT-1 phase=act", "BEFORE_EACH() {}",
                        'TEST_CLASS_WITH_FLAGS(F, "X", Flags) {}', '#include "Unsafe.h"'):
            with self.subTest(snippet=snippet), self.assertRaises(CqTestGenerationError) as raised:
                _render_structured_cpp({"segments": [{"requirement_id": "ACT-1", "cpp": snippet}]},
                    [("ACT-1", "act", "invoke")], [], [], self._testspec())
            self.assertEqual(raised.exception.code, "invalid_segment")

    def test_duplicate_binding_ids_are_rejected(self) -> None:
        binding = {"requirement_id": "ACT-1", "api_bindings": [{"owner": "ACharacter", "method": "Jump"}]}
        with self.assertRaisesRegex(CqTestGenerationError, "unique requirement IDs"):
            _validate_bindings([("ACT-1", "act", "invoke")], [binding, binding], self._sources())

    def test_fixture_protocol_is_selected_before_generation(self) -> None:
        self.assertEqual(_output_contract([])["format"], "segments")
        self.assertEqual(_output_contract([{"fixture": "FWorldFixture"}])["format"], "full_file")

    def test_protocol_failure_is_repaired_in_same_candidate_with_feedback(self) -> None:
        bindings = [
            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture setup"},
            {"requirement_id": "ACT-1", "api_bindings": [{"owner": "ACharacter", "method": "Jump"}]},
            {"requirement_id": "ASSERT-1", "api_bindings": [{"owner": "UCharacterMovementComponent", "method": "IsFalling"}]},
        ]
        request = {"response_contract": {"version": 1, "format": "full_file"}}
        with patch("LyraTestAgent.tools.llm_cqtest_generator.chat_json", side_effect=[
            {"format": "segments", "segments": []}, {"format": "full_file", "cpp": CPP, "bindings": bindings},
        ]) as chat:
            cpp, spec = _generate_validated_candidate(request=request,
                requirements=[("ARRANGE-1", "arrange", "setup"), ("ACT-1", "act", "jump five times"),
                              ("ASSERT-1", "assert", "falling")],
                allowed_sources=self._sources(),
                allowed_includes=["CQTest.h", "GameFramework/Character.h", "GameFramework/CharacterMovementComponent.h"],
                references=[], testspec=self._testspec(), llm_config={"max_generation_attempts": 2},
                attempt_artifact_dir=None)
        self.assertEqual(spec.generation_attempts, 2)
        self.assertIn("TEST_METHOD", cpp)
        repair = json.loads(chat.call_args_list[1].kwargs["user_prompt"])["repair"]
        self.assertIn("Expected output protocol full_file", repair["validation_error"])
        self.assertEqual(repair["previous_candidate"]["format"], "segments")
        self.assertNotIn('输出协议 segments，版本1', chat.call_args.kwargs['system_prompt'])

    def test_requirement_segments_are_assembled_into_valid_cpp_locally(self) -> None:
        response = {
            "includes": ["GameFramework/Character.h", "GameFramework/CharacterMovementComponent.h"],
            "segments": [
                {"requirement_id": "ASSERT-1", "cpp": "ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));"},
                {"requirement_id": "ACT-1", "cpp": "for (int32 Index = 0; Index < 5; ++Index) { Character->Jump(); }"},
                {"requirement_id": "ARRANGE-1", "cpp": "ACharacter* Character = NewObject<ACharacter>();"},
            ],
            "bindings": [
                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "local object construction", "symbols": [], "functions": []},
                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                {"requirement_id": "ASSERT-1", "symbols": ["UCharacterMovementComponent"], "functions": ["IsFalling"]},
            ],
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=self._testspec(), project_root=root, related_sources=self._sources(),
                similar_tests=[], llm_config={"mock_response": response},
            )
        self.assertEqual(spec.status, "executable")
        self.assertLess(generated.patch.index("LYRA_TRACE ARRANGE-1"), generated.patch.index("LYRA_TRACE ACT-1"))
        self.assertLess(generated.patch.index("LYRA_TRACE ACT-1"), generated.patch.index("LYRA_TRACE ASSERT-1"))
        self.assertIn("TEST_CLASS_WITH_FLAGS", generated.patch)

    def test_model_plan_includes_source_indexed_assets_without_promoting_evidence(self) -> None:
        view = _model_plan_view({
            "capability_assets": {
                "candidates": [{
                    "asset_id": "CA-test", "role": "observer", "snippet": "ASSERT_THAT(IsTrue(CurrentAmmo < StartingAmmo));",
                    "verification_level": "source_indexed", "composition_ready": False,
                    "matched_requirements": ["ASSERT-1"],
                }],
                "missing_requirements": ["ACT-1"],
            },
        })
        self.assertEqual(view["capability_assets"]["candidates"][0]["asset_id"], "CA-test")
        self.assertEqual(view["capability_assets"]["missing_requirements"], ["ACT-1"])

    def test_transport_timeout_is_bounded_and_persisted_without_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch("LyraTestAgent.tools.llm_cqtest_generator.chat_json", side_effect=LlmClientError("timeout")) as model_call, patch("LyraTestAgent.tools.llm_cqtest_generator.time.sleep"):
                with self.assertRaises(CqTestGenerationError) as raised:
                    _generate_validated_candidate(
                        request={"requirements": []}, requirements=[], allowed_sources=[], allowed_includes=[],
                        references=[], testspec=self._testspec(),
                        llm_config={"max_generation_attempts": 2}, attempt_artifact_dir=Path(temp),
                    )
            self.assertEqual(model_call.call_count, 2)
            self.assertEqual(raised.exception.code, "llm_transport_exhausted")
            self.assertTrue(raised.exception.diagnostics["retryable"])
            self.assertEqual(len(raised.exception.diagnostics["attempt_artifacts"]), 2)
            self.assertTrue((Path(temp) / "attempt-02.json").exists())

    def test_nonretryable_model_http_error_uses_one_attempt(self) -> None:
        with patch("LyraTestAgent.tools.llm_cqtest_generator.chat_json", side_effect=LlmHttpError(400, "bad request")) as model_call:
            with self.assertRaises(CqTestGenerationError) as raised:
                _generate_validated_candidate(
                    request={}, requirements=[], allowed_sources=[], allowed_includes=[],
                    references=[], testspec=self._testspec(), llm_config={"max_generation_attempts": 3},
                    attempt_artifact_dir=None,
                )
        self.assertEqual(model_call.call_count, 1)
        self.assertEqual(raised.exception.code, "llm_transport_exhausted")
        self.assertFalse(raised.exception.diagnostics["retryable"])
        self.assertEqual(raised.exception.diagnostics["attempt_diagnostics"][0]["http_status"], 400)

    def test_cross_owner_binding_is_rejected(self) -> None:
        with self.assertRaisesRegex(CqTestGenerationError, "owner/method pair"):
            _validate_bindings(
                [("ACT-1", "act", "perform action")],
                [{"requirement_id": "ACT-1", "api_bindings": [{"owner": "UDataAsset", "method": "Fire"}]}],
                [
                    {"symbol": "UDataAsset", "header": "DataAsset.h", "functions": []},
                    {"symbol": "UWeapon", "header": "Weapon.h", "functions": ["Fire"]},
                ],
            )

    def test_model_plan_view_keeps_dependency_closure_without_audit_spec(self) -> None:
        plan = {
            "requirements": [{"requirement_id": "ACT-1", "phase": "act"}],
            "implementation_spec": {"large_audit_field": "x" * 1000},
            "execution_graph": {
                "nodes": [
                    {"node_id": "SETUP", "status": "unresolved"},
                    {"node_id": "ACT", "status": "resolved", "evidence_ids": ["E1"]},
                ],
                "edges": [{"source": "SETUP", "target": "ACT", "relation": "sequence"}],
            },
            "evidence": [{"evidence_id": "E1", "source": "Weapon.h", "symbol": "UWeapon", "function": "Fire", "level": "source_verified"}],
        }
        view = _model_plan_view(plan)
        self.assertNotIn("implementation_spec", view)
        self.assertEqual({node["node_id"] for node in view["execution_graph"]["nodes"]}, {"SETUP", "ACT"})
        self.assertEqual(len(view["execution_graph"]["edges"]), 1)
        self.assertEqual(len(view["evidence"]), 1)

    def test_active_exploration_batch_limits_exposed_functions(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _scope_sources_to_active_exploration

        sources = [{"symbol": "UComponent", "functions": ["Primary", "Alternative"]}]
        plan = {
            "exploration": {"active_candidate_ids": ["C2"]},
            "capability_candidates": [
                {"candidate_id": "C1", "symbol": "UComponent", "function": "Primary"},
                {"candidate_id": "C2", "symbol": "UComponent", "function": "Alternative"},
            ],
            "execution_graph": {"nodes": []},
        }
        scoped = _scope_sources_to_active_exploration(sources, plan)
        self.assertEqual(scoped[0]["functions"], ["Alternative"])

    def test_running_jump_accepts_add_movement_input_and_displacement_oracle(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.RunningJump",
            target_module="ShooterTestsRuntime",
            arrange=["准备角色"],
            act=["向前移动使角色达到奔跑速度", "在奔跑过程中触发跳跃"],
            assert_=["断言角色在跳跃期间水平位移增加"],
        )
        bindings = [
            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
            {"requirement_id": "ACT-1", "symbols": ["APawn"], "functions": ["AddMovementInput"]},
            {"requirement_id": "ACT-2", "symbols": ["ACharacter"], "functions": ["Jump"]},
            {"requirement_id": "ASSERT-1", "symbols": ["AActor"], "functions": ["GetActorLocation"]},
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            from LyraTestAgent.tools.llm_client import chat_json

            with patch("LyraTestAgent.tools.llm_cqtest_generator.chat_json", wraps=chat_json) as model_call:
                generated, spec = generate_cqtest_with_llm(
                    testspec=testspec,
                    project_root=root,
                    related_sources=[],
                    similar_tests=[],
                    llm_config={
                        "mock_response": {"cpp": RUNNING_JUMP_CPP, "bindings": bindings},
                        "timeout_seconds": 137,
                    },
                )
            self.assertEqual(model_call.call_args.kwargs["timeout_seconds"], 137)
        self.assertEqual(spec.status, "executable")
        self.assertIn("AddMovementInput", generated.patch)
        assertion = next(binding for binding in spec.bindings if binding.requirement_id == "ASSERT-1")
        self.assertEqual(assertion.semantic_keys, ["horizontal_displacement"])

    def test_unbound_member_call_is_rejected_even_when_omitted_from_bindings(self) -> None:
        invented = CPP.replace("Character->Jump()", "Character->InventedJump()")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "InventedJump"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": invented,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": [], "functions": []},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_single_retry_feedback_aggregates_independent_cpp_errors(self) -> None:
        invalid = CPP.replace(
            "// LYRA_TRACE ACT-1 phase=act semantics=jump",
            "// LYRA_TRACE TEMP phase=act semantics=jump",
        ).replace(
            "// LYRA_TRACE ASSERT-1 phase=assert semantics=jump",
            "// LYRA_TRACE ACT-1 phase=act semantics=jump",
        ).replace(
            "// LYRA_TRACE TEMP phase=act semantics=jump",
            "// LYRA_TRACE ASSERT-1 phase=assert semantics=jump",
        ).replace(
            "ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));",
            "const bool bFalling = Character->GetCharacterMovement()->IsFalling();",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaises(CqTestGenerationError) as raised:
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "max_generation_attempts": 1,
                        "mock_response": {
                            "cpp": invalid,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        },
                    },
                )
        diagnostics = raised.exception.diagnostics
        messages = "\n".join(
            issue["message"]
            for issue in diagnostics["last_error"]["issues"]
        )
        self.assertIn("trace order", messages)
        self.assertIn("no meaningful assertion", messages)
        self.assertEqual(len(diagnostics["attempt_diagnostics"]), 1)

    def test_assertion_macro_allows_whitespace_before_parenthesis(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _contains_assertion

        self.assertTrue(_contains_assertion("ASSERT_THAT (IsTrue(Value));"))
        self.assertTrue(_contains_assertion("TestTrue (TEXT(\"value\"), Value);"))

    def test_each_assert_trace_requires_its_own_assertion(self) -> None:
        missing_assert = CPP.replace(
            "ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));",
            "const bool bFalling = Character->GetCharacterMovement()->IsFalling();",
        ).replace(
            "BEFORE_EACH() { Character = NewObject<ACharacter>(); }",
            "BEFORE_EACH() { Character = NewObject<ACharacter>(); ASSERT_THAT(IsNotNull(Character)); }",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "ASSERT-1"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": missing_assert,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_observer_call_must_feed_the_assertion(self) -> None:
        disconnected = CPP.replace(
            "ASSERT_THAT(IsTrue(Character->GetCharacterMovement()->IsFalling()));",
            "const bool bFalling = Character->GetCharacterMovement()->IsFalling();\n"
            "        ASSERT_THAT(IsTrue(true));",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "does not use a value"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": disconnected,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_allowed_type_name_is_not_treated_as_a_function_binding(self) -> None:
        from LyraTestAgent.tools.llm_cqtest_generator import _validate_bindings

        with self.assertRaises(CqTestGenerationError):
            _validate_bindings(
                [("ARRANGE-1", "arrange", "创建 Lyra 角色")],
                [
                    {
                        "requirement_id": "ARRANGE-1",
                        "symbols": ["ALyraCharacter"],
                        "functions": ["ALyraCharacter"],
                    }
                ],
                [
                    {
                        "symbol": "ALyraCharacter",
                        "header": "Source/LyraGame/Character/LyraCharacter.h",
                        "include": "Character/LyraCharacter.h",
                        "functions": ["ToggleCrouch"],
                    }
                ],
            )

    def test_composite_state_checkpoints_follow_action_sequence(self) -> None:
        testspec = TestSpec(
            test_name="Lyra.JumpLandCrouch",
            target_module="ShooterTestsRuntime",
            arrange=["准备角色"],
            act=["触发角色跳跃", "等待角色落地恢复站立", "触发角色蹲伏"],
            assert_=[
                "跳跃后 IsFalling 返回 true",
                "落地后 IsMovingOnGround 返回 true",
                "蹲伏后 IsCrouching 返回 true且胶囊体高度缩小",
            ],
        )
        bindings = [
            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
            {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
            {
                "requirement_id": "ACT-2",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsMovingOnGround"],
            },
            {"requirement_id": "ACT-3", "symbols": ["ACharacter"], "functions": ["Crouch"]},
            {
                "requirement_id": "ASSERT-1",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsFalling"],
            },
            {
                "requirement_id": "ASSERT-2",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsMovingOnGround"],
            },
            {
                "requirement_id": "ASSERT-3",
                "symbols": ["UCharacterMovementComponent", "ACharacter", "UCapsuleComponent"],
                "functions": ["IsCrouching", "GetCapsuleComponent", "GetUnscaledCapsuleHalfHeight"],
            },
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=testspec,
                project_root=root,
                related_sources=[],
                similar_tests=[],
                llm_config={"mock_response": {"cpp": COMPOSITE_CPP, "bindings": bindings}},
            )
        self.assertEqual(spec.status, "executable")
        self.assertIn("LYRA_TRACE ASSERT-1", generated.patch)

    def test_unique_function_owner_is_inferred_for_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            _, spec = generate_cqtest_with_llm(
                testspec=self._testspec(),
                project_root=root,
                related_sources=self._sources(),
                similar_tests=[],
                llm_config={
                    "mock_response": {
                        "cpp": CPP,
                        "bindings": [
                            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                            {"requirement_id": "ACT-1", "symbols": [], "functions": ["Jump"]},
                            {
                                "requirement_id": "ASSERT-1",
                                "symbols": ["UCharacterMovementComponent"],
                                "functions": ["IsFalling"],
                            },
                        ],
                    }
                },
            )
        act_binding = next(binding for binding in spec.bindings if binding.requirement_id == "ACT-1")
        self.assertEqual(act_binding.symbols, ["ACharacter"])

    def test_grounded_llm_cpp_produces_traced_patch(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module = root / "Plugins/Test/Source/ShooterTestsRuntime"
            module.mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=self._testspec(),
                project_root=root,
                related_sources=self._sources(),
                similar_tests=[],
                llm_config={
                    "mock_response": {
                        "cpp": CPP,
                        "bindings": [
                            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                            {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                            {
                                "requirement_id": "ASSERT-1",
                                "symbols": ["UCharacterMovementComponent"],
                                "functions": ["IsFalling"],
                            },
                        ],
                    }
                },
            )
        self.assertEqual(spec.status, "executable")
        self.assertEqual(spec.strategy, "llm_new_implementation")
        self.assertEqual(generated.trace_review["status"], "pass")
        self.assertIn("Character->Jump()", generated.patch)

    def test_non_indexed_include_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "non-indexed includes"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": CPP.replace('#include "CQTest.h"', '#include "CQTest.h"\n#include "Invented/Unsafe.h"'),
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    def test_validation_feedback_retries_with_a_corrected_candidate(self) -> None:
        invalid = CPP.replace('#include "CQTest.h"', '#include "CQTest.h"\n#include "Invented/Unsafe.h"')
        bindings = [
            {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
            {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
            {
                "requirement_id": "ASSERT-1",
                "symbols": ["UCharacterMovementComponent"],
                "functions": ["IsFalling"],
            },
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            generated, spec = generate_cqtest_with_llm(
                testspec=self._testspec(),
                project_root=root,
                related_sources=self._sources(),
                similar_tests=[],
                llm_config={
                    "max_generation_attempts": 2,
                    "mock_responses": [
                        {"cpp": invalid, "bindings": bindings},
                        {"cpp": CPP, "bindings": bindings},
                    ],
                },
            )
        self.assertEqual(spec.status, "executable")
        self.assertEqual(spec.generation_attempts, 2)
        self.assertTrue(any("non-indexed includes" in item for item in spec.validation_feedback))
        self.assertNotIn("Invented/Unsafe.h", generated.patch)

    def test_validation_feedback_stops_after_bounded_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            artifacts = root / "attempts"
            with self.assertRaisesRegex(CqTestGenerationError, "after 2 attempts") as raised:
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    attempt_artifact_dir=artifacts,
                    llm_config={
                        "max_generation_attempts": 2,
                        "mock_responses": [{"cpp": "", "bindings": []}],
                    },
                )
            first_artifact_exists = (artifacts / "attempt-01.json").exists()
            second_artifact_text = (artifacts / "attempt-02.json").read_text(encoding="utf-8")
        self.assertEqual(raised.exception.code, "llm_validation_exhausted")
        self.assertEqual(raised.exception.diagnostics["attempts"], 2)
        self.assertEqual(len(raised.exception.diagnostics["validation_feedback"]), 2)
        self.assertEqual(len(raised.exception.diagnostics["attempt_artifacts"]), 2)
        self.assertTrue(first_artifact_exists)
        self.assertIn('"status": "rejected"', second_artifact_text)

    def test_requirement_cannot_use_code_from_another_trace_segment(self) -> None:
        misplaced = CPP.replace(
            "for (int32 Index = 0; Index < 5; ++Index) { Character->Jump(); }\n"
            "        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump",
            "// action intentionally missing from ACT-1\n"
            "        // LYRA_TRACE ASSERT-1 phase=assert semantics=jump\n"
            "        for (int32 Index = 0; Index < 5; ++Index) { Character->Jump(); }",
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Plugins/Test/Source/ShooterTestsRuntime").mkdir(parents=True)
            with self.assertRaisesRegex(CqTestGenerationError, "ACT-1"):
                generate_cqtest_with_llm(
                    testspec=self._testspec(),
                    project_root=root,
                    related_sources=self._sources(),
                    similar_tests=[],
                    llm_config={
                        "mock_response": {
                            "cpp": misplaced,
                            "bindings": [
                                {"requirement_id": "ARRANGE-1", "binding_kind": "no_op", "no_op_reason": "fixture owns setup", "symbols": [], "functions": []},
                                {"requirement_id": "ACT-1", "symbols": ["ACharacter"], "functions": ["Jump"]},
                                {
                                    "requirement_id": "ASSERT-1",
                                    "symbols": ["UCharacterMovementComponent"],
                                    "functions": ["IsFalling"],
                                },
                            ],
                        }
                    },
                )

    @staticmethod
    def _testspec() -> TestSpec:
        return TestSpec(
            test_name="Lyra.JumpFive",
            target_module="ShooterTestsRuntime",
            arrange=["准备角色"],
            act=["连续跳 5 下"],
            assert_=["角色跳跃后 IsFalling 为真"],
            source_dependencies=["ACharacter", "UCharacterMovementComponent"],
        )

    @staticmethod
    def _sources() -> list[dict[str, object]]:
        return [
            {
                "symbol": "ACharacter",
                "header": "Source/Engine/GameFramework/Character.h",
                "functions": ["Jump", "GetCharacterMovement"],
            },
            {
                "symbol": "UCharacterMovementComponent",
                "header": "Source/Engine/GameFramework/CharacterMovementComponent.h",
                "functions": ["IsFalling"],
            },
        ]


if __name__ == "__main__":
    unittest.main()
