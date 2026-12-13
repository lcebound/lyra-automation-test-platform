"""Generate an isolated CQTest candidate from an explicitly reviewed TestSpec."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from dotenv import dotenv_values  # noqa: E402
from app.database import Database  # noqa: E402
from app.services.agent.orchestrator import AgentOrchestrator  # noqa: E402
from app.services.agent.schemas import AgentTaskRequest  # noqa: E402
from LyraTestAgent.tools import llm_client  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument("--context-chars", type=int, default=80000)
    args = parser.parse_args()
    local = dotenv_values(ROOT / ".env")

    def setting(*names, default=""):
        return next((os.environ.get(name) or local.get(name) for name in names
                     if os.environ.get(name) or local.get(name)), default)

    key = setting("CASE_PROBE_API_KEY", "DASHSCOPE_API_KEY", "QWEN_API_KEY")
    if not key:
        raise RuntimeError("Missing local Qwen key")
    base = setting("CASE_PROBE_BASE_URL", "QWEN_BASE_URL", default="https://dashscope.aliyuncs.com/compatible-mode/v1")
    os.environ["LYRA_LLM_ALLOWED_HOSTS"] = urlsplit(base).hostname or ""
    config = {"provider": "qwen" if urlsplit(base).hostname == "dashscope.aliyuncs.com" else "compatible",
              "base_url": base, "model": args.model or setting("CASE_PROBE_MODEL", "QWEN_MODEL", default="qwen-plus"),
              "api_key": key, "enable_thinking": False, "max_tokens": 16000,
              "timeout_seconds": 120, "max_generation_attempts": 3, "max_exploration_batches": 1, "stream": True}
    config["max_context_chars"] = args.context_chars
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)

    def save(name, value):
        raw = json.dumps(value, ensure_ascii=False, indent=2, default=str).replace(key, "[REDACTED]")
        (out / name).write_text(raw + "\n", encoding="utf-8")

    calls = []
    original = llm_client._post_json

    def post(endpoint, payload, api_key, timeout):
        row = {"sequence": len(calls) + 1, "model": payload.get("model"), "status": "running"}
        calls.append(row)
        save(f"call-{row['sequence']:02d}-input.json", payload)
        save("model-calls.json", calls)
        started = time.monotonic()
        try:
            result = original(endpoint, payload, api_key, timeout)
            save(f"call-{row['sequence']:02d}-output.json", result)
            row.update(status="completed", usage=result.get("usage"))
            return result
        except Exception as exc:
            row.update(status="failed", error_type=type(exc).__name__)
            raise
        finally:
            row["seconds"] = round(time.monotonic() - started, 2)
            save("model-calls.json", calls)
            print(json.dumps(row), flush=True)

    db = Database.for_sqlite(out / "state.sqlite3")
    agent = AgentOrchestrator(workspace_root=ROOT, database=db)
    llm_client._post_json = post
    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8-sig"))
        response = agent.import_testspec(AgentTaskRequest(
            message=spec["target_behavior"], target_platforms=["windows"],
            context={"llm": config, "generation_policy": {"token_budget": 200000, "max_duration_seconds": 900}},
        ), spec)
        save("import.json", response.model_dump())
        save("task-id.json", {"task_id": response.task.id})
        response = agent.approve_testspec(response.task.id, response.task.result["testspec"],
                                         ["Agent reviewed the explicit user scenario for this isolated diagnostic; not an automatic design success."])
        save("implementation.json", response.model_dump())
        print(json.dumps({"task_id": response.task.id, "status": response.task.status,
                          "summary": response.task.summary}, ensure_ascii=True))
        return 0 if response.task.status == "PATCH_REVIEW_REQUIRED" else 1
    finally:
        llm_client._post_json = original
        db.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
