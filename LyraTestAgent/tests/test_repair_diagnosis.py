import json
from unittest.mock import patch

import pytest

from LyraTestAgent.tools.cqtest_generator import CqTestGenerationError
from LyraTestAgent.tools.repair_diagnosis import diagnose_execution, repair_model_view


def test_diagnosis_keeps_source_owner_evidence_and_does_not_mutate_audit(tmp_path):
    request = {
        "requirements": [{"requirement_id": "ARRANGE-1", "text": "sensor ready"}],
        "allowed_sources": [{"symbol": "USensor", "usage_notes": ["Owned by host"], "functions": ["Read"]}],
        "execution_feedback": {"previous_patch": "old failed code", "diagnostics": ["timeout"]},
        "repair": {"validation_error": "unchanged", "previous_candidate": {"cpp": "failed candidate"}},
    }
    response = {"root_cause": "Lookup uses the wrong host.", "changes": [
        {"requirement_id": "ARRANGE-1", "source_owners": ["USensor"], "change": "Use the declared host."}]}
    with patch("LyraTestAgent.tools.repair_diagnosis.chat_json", return_value=response) as chat:
        result = diagnose_execution(request, {}, tmp_path)
    payload = json.loads(chat.call_args.kwargs["user_prompt"])
    assert payload["source_contracts"][0]["usage_notes"] == ["Owned by host"]
    assert payload["failure"]["previous_patch"] == "old failed code"
    assert result["evidence_level"] == "model_diagnosis"
    request["execution_feedback"]["diagnosis"] = result
    view = repair_model_view(request)
    assert "previous_patch" not in view["execution_feedback"]
    assert "previous_candidate" not in view["repair"]
    assert request["execution_feedback"]["previous_patch"] == "old failed code"
    assert request["repair"]["previous_candidate"]
    assert (tmp_path / "execution-diagnosis.json").exists()


@pytest.mark.parametrize("field,value", [("requirement_id", "UNKNOWN"), ("requirement_id", []),
                                         ("source_owners", ["Invented"]), ("change", "")])
def test_diagnosis_rejects_invented_or_missing_evidence(field, value):
    response = {"root_cause": "Timeout", "changes": [
        {"requirement_id": "ACT-1", "source_owners": ["USensor"], "change": "Correct host"}]}
    response["changes"][0][field] = value
    request = {"requirements": [{"requirement_id": "ACT-1"}], "allowed_sources": [{"symbol": "USensor"}]}
    with patch("LyraTestAgent.tools.repair_diagnosis.chat_json", return_value=response):
        with pytest.raises(CqTestGenerationError) as exc:
            diagnose_execution(request, {})
    assert exc.value.code == "invalid_execution_diagnosis"
