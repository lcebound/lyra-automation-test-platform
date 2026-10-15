"""Live diagnosis; credentials are read only from environment, never saved.

Run with backend/.venv/Scripts/python.exe scripts/probe_case_generation.py.
Uses isolated SQLite state and generates drafts only; no Unreal build/run/apply.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
from LyraTestAgent.tools import llm_client
from app.database import Database
from app.services.test_design.orchestrator import TestDesignOrchestrator
from app.services.test_design.schemas import TestDesignJobCreate
from app.services.agent.orchestrator import AgentOrchestrator
from app.services.agent.schemas import AgentTaskRequest

OUT = Path(os.environ.get("CASE_PROBE_OUTPUT", str(ROOT / "artifacts" / "case-generation-diagnosis-20260924")))
OUT.mkdir(parents=True, exist_ok=True)
KEY = os.environ["CASE_PROBE_API_KEY"]
HOST = os.environ["CASE_PROBE_HOST"]
CONFIG = {"provider": "compatible", "api_key": KEY,
          "base_url": f"https://{HOST}/compatible-mode/v1",
          "model": os.environ.get("CASE_PROBE_MODEL", "qwen3.8-flash")}
CALLS = []
original_post = llm_client._post_json

def save(name, value):
    text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    (OUT / name).write_text(text.replace(KEY, "[REDACTED]"), encoding="utf-8")

def traced_post(endpoint, payload, api_key, timeout):
    started = time.perf_counter()
    row = {"sequence": len(CALLS) + 1, "model": payload["model"],
           "input_chars": sum(len(m["content"]) for m in payload["messages"]),
           "system_prefix": payload["messages"][0]["content"][:150]}
    CALLS.append(row)
    try:
        body = original_post(endpoint, payload, api_key, timeout)
        row.update(usage=body.get("usage"), response_id=body.get("id"),
                   finish_reason=(body.get("choices") or [{}])[0].get("finish_reason"))
        save(f"call-{row['sequence']:02d}.json", {"request": payload, "response": body})
        return body
    except Exception as exc:
        row.update(error=str(exc), error_type=type(exc).__name__)
        raise
    finally:
        row["seconds"] = round(time.perf_counter() - started, 2)
        save("calls.json", CALLS)
        print(json.dumps(row, ensure_ascii=False).replace(KEY, "[REDACTED]"), flush=True)

llm_client._post_json = traced_post

def main():
    preflight = []
    for provider in ("qwen", "compatible"):
        try:
            llm_client._validate_llm_endpoint(provider, CONFIG["base_url"])
            preflight.append({"provider": provider, "valid": True})
        except Exception as exc:
            preflight.append({"provider": provider, "error": str(exc)})
    save("preflight.json", preflight)
    print(json.dumps(preflight, ensure_ascii=False), flush=True)
    # Explicit per-process allowlist: preserve SSRF checks, do not edit deployment config.
    os.environ["LYRA_LLM_ALLOWED_HOSTS"] = HOST
    result = llm_client.chat_json(config=CONFIG, system_prompt="Return a JSON object.",
                                 user_prompt='Return {"ok":true}', timeout_seconds=45)
    save("connectivity.json", result)
    scenarios = [
        ("fire", "玩家装备有弹药的武器后成功开火，弹匣弹药减少。"),
        ("reload", "弹匣容量为30发。\n弹匣剩余10发、备用弹药50发时完成换弹，弹匣变为30发、备用弹药变为30发。\n备用弹药为0时触发换弹，弹匣和备用弹药数量都不变。\n弹匣已满时触发换弹，不消耗备用弹药。"),
        ("jump_fire", "玩家先跳跃两次，再使用已装备且有弹药的武器成功开火。验证两次跳跃均发生，开火后弹匣弹药减少；不得用直接修改弹药值代替真实开火。"),
    ]
    design = TestDesignOrchestrator(database=Database.for_sqlite(OUT / "design.sqlite3"))
    summary = []
    for name, content in scenarios:
        started = time.perf_counter()
        job = design.create_job(TestDesignJobCreate(title=f"probe-{name}", content=content, llm=CONFIG))
        while not design.wait_for_idle(job.id, timeout_seconds=1):
            pass
        record = design.get_job(job.id)
        cases = design.cases(job.id)
        save(f"design-{name}.json", {"job": record, "cases": cases})
        row = {"chain": "design", "scenario": name, "status": record["status"],
               "seconds": round(time.perf_counter()-started, 2), "case_count": len(cases), "error": record.get("error")}
        summary.append(row)
        save("summary.json", summary)
        print(json.dumps(row, ensure_ascii=False).replace(KEY, "[REDACTED]"), flush=True)
    design.close()
    agent = AgentOrchestrator(workspace_root=ROOT, state_db_path=OUT / "agent.sqlite3")
    for name, content in scenarios:
        started = time.perf_counter()
        response = agent.generate_testspec(AgentTaskRequest(message=content, target_platforms=["windows"], context={"llm": CONFIG}))
        save(f"agent-{name}-spec.json", response.model_dump())
        spec_status = response.task.status
        if spec_status == "TESTSPEC_REVIEW_REQUIRED":
            # Test-only acceptance in isolated state; stops before patch approval/build.
            response = agent.approve_testspec(response.task.id, response.task.result["testspec"], ["isolated diagnostic draft generation only"])
        save(f"agent-{name}-patch.json", response.model_dump())
        row = {"chain": "agent", "scenario": name, "spec_status": spec_status,
               "status": response.task.status, "summary": response.task.summary,
               "seconds": round(time.perf_counter()-started, 2)}
        summary.append(row)
        save("summary.json", summary)
        print(json.dumps(row, ensure_ascii=False).replace(KEY, "[REDACTED]"), flush=True)

if __name__ == "__main__":
    main()
