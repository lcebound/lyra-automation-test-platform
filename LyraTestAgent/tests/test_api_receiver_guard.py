import pytest

from LyraTestAgent.tools.api_receiver_guard import validate_known_receivers
from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError


SOURCES = [
    {"symbol": "USensor", "parent": "UObject", "functions": ["Read"]},
    {"symbol": "UCounter", "parent": "UObject", "functions": ["Count"]},
    {"symbol": "UDerivedSensor", "parent": "USensor", "functions": ["Calibrate"]},
]


def test_known_method_name_on_unrelated_receiver_is_rejected():
    with pytest.raises(CqTestGenerationError) as raised:
        validate_known_receivers('USensor* Sensor = Find(); Sensor->Count();', SOURCES)
    assert raised.value.code == 'invalid_api_receiver'
    assert raised.value.diagnostics['issues'][0]['allowed_declaring_owners'] == ['UCounter']


def test_indexed_inheritance_and_exact_fixture_types_are_supported():
    validate_known_receivers('UDerivedSensor* Probe = Find(); Probe->Read(); Probe->Calibrate();', SOURCES)
    validate_known_receivers('Probe->Read();', SOURCES, {'Probe': 'UDerivedSensor*'})
    with pytest.raises(CqTestGenerationError):
        validate_known_receivers('Probe->Count();', SOURCES, {'Probe': 'UDerivedSensor*'})


def test_ambiguous_variables_unknown_bases_and_auto_types_defer_to_compiler():
    validate_known_receivers('void A(){ USensor* Probe; Probe->Read(); } void B(){ UCounter* Probe; Probe->Count(); }', SOURCES)
    validate_known_receivers('UOpaque* Probe; Probe->Count();', [*SOURCES, {'symbol': 'UOpaque', 'parent': 'UUnknownBase', 'functions': []}])
    validate_known_receivers('auto* Probe = Find(); Probe->Count();', SOURCES)


def test_comments_literals_and_member_access_do_not_fake_local_receiver_types():
    validate_known_receivers('USensor* Probe; Log("Probe->Count()"); /* Probe->Count(); */ State->Probe->Count();', SOURCES)
