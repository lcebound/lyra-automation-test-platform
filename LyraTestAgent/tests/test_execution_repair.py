from pathlib import Path
from unittest.mock import patch

import pytest

from LyraTestAgent.tools.cqtest_generator import _new_file_patch
from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError
from LyraTestAgent.tools.execution_repair import execution_feedback, executable_fingerprint
from LyraTestAgent.tools.testspec import TestSpec as Spec


CPP = '''#include "Sensor.h"
struct FGeneratedState
{
    float Initial{};
    bool Unused{};
};
TEST_METHOD(Check) {
const auto State = MakeShared<FGeneratedState>();
// LYRA_TRACE ACT-1 phase=act
State->Initial = Sensor->Read();
Sensor->Start();
// LYRA_TRACE ASSERT-1 phase=assert
ASSERT_THAT(IsTrue(Sensor->Read() > State->Initial));
}
'''


def test_unused_fields_comments_and_formatting_do_not_count_as_execution_repair():
    renamed = CPP.replace('Unused', 'OtherUnused').replace('Sensor->Start();', '// comment\nSensor -> Start ( );')
    assert executable_fingerprint(CPP) == executable_fingerprint(renamed)


@pytest.mark.parametrize('before,after', [
    ('float Initial', 'double Initial'), ('Sensor.h', 'OtherSensor.h'),
    ('Sensor->Start();', 'Sensor->Start();\nSensor->Wait();'),
    ('TEST_METHOD(Check)', 'TEST_METHOD(Discoverable)'),
    ('> State->Initial', '> 2 * State->Initial'),
])
def test_real_code_header_type_and_discovery_changes_are_retained(before, after):
    assert executable_fingerprint(CPP) != executable_fingerprint(CPP.replace(before, after))


def test_comment_markers_inside_literals_remain_executable_inputs():
    assert executable_fingerprint('Use("https://first");') != executable_fingerprint('Use("https://second");')
    assert executable_fingerprint('Use("/*first*/");') != executable_fingerprint('Use("/*second*/");')


def test_operator_token_changes_are_not_discarded_as_whitespace():
    assert executable_fingerprint('return left++ + right;') != executable_fingerprint('return left + + + right;')
    assert executable_fingerprint('Sensor - > Read();') != executable_fingerprint('Sensor->Read();')
    assert executable_fingerprint('Use(0xFF);') != executable_fingerprint('Use(0 xFF);')


def test_cqtest_diagnostic_maps_source_line_to_immutable_requirement(tmp_path: Path):
    source = 'Plugins/Tests/Generated/Check.cpp'
    line = CPP.splitlines().index('ASSERT_THAT(IsTrue(Sensor->Read() > State->Initial));') + 1
    log = tmp_path / 'test.log'
    log.write_text(f'LogAutomationController: Display: Test Started. Name={{Check}} Path={{Sensor.Check}}\n'
                   f'LogAutomationController: Error: Expected condition to be true. [E:\\runs\\project\\{source}({line})]\n', encoding='utf8')
    with patch('LyraTestAgent.tools.execution_repair.cqtest_automation_name', return_value='Sensor.Check'):
        feedback = execution_feedback(_new_file_patch(source, CPP), log,
                                      Spec(test_name='Sensor.Check', act=['start measurement'], assert_=['reading increases']))
    diagnostic = feedback['diagnostics'][0]
    assert diagnostic['source_line'] == line
    assert diagnostic['line'] == 2
    assert diagnostic['requirement_id'] == 'ASSERT-1'
    assert diagnostic['requirement']['goal'] == 'reading increases'
    assert 'Sensor->Read() > State->Initial' in diagnostic['source_excerpt']


@pytest.mark.parametrize('location', ['(11,93)', '(11)', ':11:93'])
def test_compiler_source_locations_include_line_and_optional_column(tmp_path: Path, location):
    from LyraTestAgent.tools.ue_log_parser import parse_unreal_log

    log = tmp_path / 'build.log'
    log.write_text(f'E:\\project with space\\Test.cpp{location}: error C2039: invalid member', encoding='utf8')
    diagnostic = parse_unreal_log(log)['errors'][0]
    assert diagnostic['file'] == r'E:\project with space\Test.cpp'
    assert diagnostic['source_line'] == 11 and diagnostic['line'] == 1


def test_no_progress_candidate_is_retried_before_acceptance():
    from LyraTestAgent.tools.llm_cqtest_generator import _generate_validated_candidate
    from LyraTestAgent.tools.implementation_spec import ImplementationSpec

    spec = ImplementationSpec(status='executable', strategy='llm_generated', reference_file='', reference_method='')
    changed = CPP.replace('Sensor->Start();', 'Sensor->Start();\nSensor->Wait();')
    request = {'response_contract': {'format': 'full_file'},
               'execution_feedback': {'previous_patch': _new_file_patch('Check.cpp', CPP)}}
    with patch('LyraTestAgent.tools.llm_cqtest_generator.chat_json', return_value={}) as chat, \
         patch('LyraTestAgent.tools.llm_cqtest_generator._validate_candidate_response',
               side_effect=[(CPP.replace('Unused', 'OtherUnused'), spec), (changed, spec)]):
        cpp, result = _generate_validated_candidate(request=request, requirements=[], allowed_sources=[],
            allowed_includes=[], references=[], testspec=Spec(test_name='Sensor'),
            llm_config={'max_generation_attempts': 2}, attempt_artifact_dir=None)
    assert cpp == changed and result.generation_attempts == 2
    assert 'no executable change' in chat.call_args.kwargs['user_prompt']


def test_editor_service_isolation_can_be_explicitly_opted_out():
    from LyraTestAgent.tools.ue_test_runner import _editor_service_args

    assert _editor_service_args({'automation_mcp_server_enabled': True}) == []


def test_listener_failure_routes_to_environment_instead_of_model_code_repair(tmp_path: Path):
    from LyraTestAgent.tools.failure_routing import classify_execution_failure
    from LyraTestAgent.tools.ue_log_parser import parse_unreal_log

    log = tmp_path / 'test.log'
    log.write_text('LogAutomationController: Error: LogHttpListener: HttpListener unable to bind to 127.0.0.1:8090', encoding='utf8')
    parsed = parse_unreal_log(log)
    assert parsed['errors'][0]['error_type'] == 'EnvironmentPortConflict'
    route = classify_execution_failure({'build': {'passed': True}, 'test': {'passed': False, 'parsed_log': parsed}})
    assert route.route == 'execution_environment'


def test_independent_implementation_review_retains_missing_business_precondition():
    from LyraTestAgent.tools.llm_cqtest_generator import _review_queued_semantics

    code = 'TEST_METHOD(Check) {\n// LYRA_TRACE ARRANGE-1 phase=arrange\nASSERT_THAT(IsNotNull(Sensor));\n}'
    check = {'requirement_id': 'ARRANGE-1', 'satisfied': False,
             'evidence_lines': [2],
             'reason': 'Object existence does not establish or read back the required initial reading.'}
    with patch('LyraTestAgent.tools.llm_cqtest_generator.chat_json', return_value={'checks': [check]}):
        with pytest.raises(CqTestGenerationError) as raised:
            _review_queued_semantics(code, [('ARRANGE-1', 'arrange', 'reading is below capacity')],
                                     Spec(test_name='Sensor'), {}, {})
    assert raised.value.code == 'implementation_contract_mismatch'
    assert raised.value.diagnostics['issues'][0]['requirement_id'] == 'ARRANGE-1'


@pytest.mark.parametrize('mutation', ['missing', 'false_line', 'untyped_verdict'])
def test_implementation_review_cannot_approve_without_complete_real_code_evidence(mutation):
    from LyraTestAgent.tools.llm_cqtest_generator import _review_queued_semantics

    check = {'requirement_id': 'ASSERT-1', 'satisfied': True,
             'evidence_lines': [2], 'reason': 'Observed reading increases.'}
    if mutation == 'false_line':
        check['evidence_lines'] = [999999]
    if mutation == 'untyped_verdict':
        check['satisfied'] = 'true'
    with patch('LyraTestAgent.tools.llm_cqtest_generator.chat_json', return_value={'checks': [] if mutation == 'missing' else [check]}):
        with pytest.raises(CqTestGenerationError):
            _review_queued_semantics(CPP, [('ASSERT-1', 'assert', 'reading increases')], Spec(test_name='Sensor'), {}, {})


def test_reviewed_implementation_keeps_model_review_separate_from_runtime_proof():
    from LyraTestAgent.tools.llm_cqtest_generator import _review_queued_semantics
    from LyraTestAgent.tools.implementation_spec import ImplementationSpec

    check = {'requirement_id': 'ASSERT-1', 'satisfied': True,
             'evidence_lines': ['2'], 'reason': 'Actual read compared with baseline.'}
    with patch('LyraTestAgent.tools.llm_cqtest_generator.chat_json', return_value={'checks': [check]}):
        review = _review_queued_semantics(CPP, [('ASSERT-1', 'assert', 'reading increases')], Spec(test_name='Sensor'), {}, {})
    assert review['evidence_level'] == 'model_reviewed'
    assert review['checks'][0]['evidence_lines'] == [2]
    assert review['checks'][0]['evidence'] == 'ASSERT_THAT(IsTrue(Sensor->Read() > State->Initial));'
    spec = ImplementationSpec(status='executable', strategy='llm', reference_file='', reference_method='', semantic_review=review)
    assert ImplementationSpec.from_dict(spec.to_dict()).semantic_review == review
