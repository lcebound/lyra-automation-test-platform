"""Replay captured design calls with thinking disabled; no production changes."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
from LyraTestAgent.tools.llm_client import _post_json, _validate_llm_endpoint, _extract_content, _parse_json_object
from app.services.test_design.schemas import CaseBatch, LogicalUnit, RequirementBlock
from app.services.test_design.validators import validate_cases

out = Path(os.environ.get("CASE_PROBE_OUTPUT", str(ROOT / "artifacts/case-generation-diagnosis-20260924")))
host = os.environ["CASE_PROBE_HOST"]
key = os.environ["CASE_PROBE_API_KEY"]
os.environ["LYRA_LLM_ALLOWED_HOSTS"] = host
endpoint = _validate_llm_endpoint("compatible", f"https://{host}/compatible-mode/v1")
results = []
for number in (2, 5):
    original = json.loads((out / f"call-{number:02d}.json").read_text(encoding="utf-8"))
    request = original["request"]
    request["enable_thinking"] = False
    started = time.perf_counter()
    row = {"baseline_call": number, "change": "enable_thinking=false"}
    try:
        response = _post_json(endpoint, request, key, 120)
        parsed = _parse_json_object(_extract_content(response))
        row.update(usage=response.get("usage"), finish_reason=response["choices"][0].get("finish_reason"), response=response)
        if number == 5:
            context = json.loads(request["messages"][1]["content"])["input"]
            cases = CaseBatch.model_validate(parsed)
            row["validation"] = validate_cases(cases.cases, LogicalUnit.model_validate(context["unit"]), [RequirementBlock.model_validate(b) for b in context["blocks"]]).model_dump()
    except Exception as exc:
        row["error"] = str(exc)
    row["seconds"] = round(time.perf_counter() - started, 2)
    results.append(row)
    (out / "ab-thinking.json").write_text(json.dumps(results, ensure_ascii=False, indent=2).replace(key, "[REDACTED]"), encoding="utf-8")
    print(json.dumps({k:v for k,v in row.items() if k != "response"}, ensure_ascii=False).replace(key, "[REDACTED]"), flush=True)
