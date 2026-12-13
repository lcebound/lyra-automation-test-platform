"""Run real model test design in isolated state, with code-free domain context.

Read provider credentials from environment or the project's ignored .env. Never
print/save the key. Outputs preserve model input/output for manual diagnosis.
"""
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
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue  # noqa: E402
from app.services.test_design.orchestrator import TestDesignOrchestrator  # noqa: E402
from app.services.test_design.schemas import TestDesignJobCreate  # noqa: E402
from app.services.test_design.schemas import AutomationTaskCreate  # noqa: E402
from app.services.test_design.review_policy import blocks_implementation  # noqa: E402
from app.services.agent.orchestrator import AgentOrchestrator  # noqa: E402
from LyraTestAgent.tools import llm_client  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="TestDesignJobCreate JSON without credentials")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument("--provider", choices=["qwen", "deepseek", "compatible"], default="qwen")
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--execute", action="store_true", help="Exercise approved production gates through real isolated UE execution")
    parser.add_argument("--resume", action="store_true", help="Resume this output directory's unchanged design job")
    parser.add_argument("--regenerate-implementation", action="store_true", help="Regenerate through current implementation gates while retaining the approved design")
    args = parser.parse_args()
    local = dotenv_values(ROOT / ".env")

    def setting(*names: str, default: str = "") -> str:
        return next((str(os.environ.get(name) or local.get(name)) for name in names
                     if os.environ.get(name) or local.get(name)), default)

    provider = args.provider
    provider_settings = {
        "qwen": {"keys": ("DASHSCOPE_API_KEY", "QWEN_API_KEY"), "base": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
        "deepseek": {"keys": ("DEEPSEEK_API_KEY",), "base": "https://api.deepseek.com", "model": "deepseek-flash"},
        "compatible": {"keys": ("OPENAI_API_KEY",), "base": "", "model": ""},
    }[provider]
    key = setting("CASE_PROBE_API_KEY", *provider_settings["keys"])
    if not key:
        print(json.dumps({"status": "credentials_missing", "key_logged": False}))
        return 2
    base = setting("CASE_PROBE_BASE_URL", f"{provider.upper()}_BASE_URL", default=provider_settings["base"])
    model = args.model or setting("CASE_PROBE_MODEL", f"{provider.upper()}_MODEL", default=provider_settings["model"])
    hostname = urlsplit(base).hostname or ""
    allowed = {host for host in os.getenv("LYRA_LLM_ALLOWED_HOSTS", "").split(",") if host}
    allowed.add(hostname)
    os.environ["LYRA_LLM_ALLOWED_HOSTS"] = ",".join(sorted(allowed))
    config = {"provider": provider,
              "base_url": base, "model": model, "api_key": key, "enable_thinking": args.thinking,
              "max_tokens": 16000, "timeout_seconds": args.timeout, "stream": True,
              "max_generation_attempts": 3, "max_context_chars": 120000}
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)

    def save(name: str, value) -> None:
        raw = json.dumps(value, ensure_ascii=False, indent=2, default=str).replace(key, "[REDACTED]")
        target = out / name
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_text(raw, encoding="utf-8")
        temp.replace(target)

    calls = json.loads((out / "model-calls.json").read_text(encoding="utf8")) if args.resume else []
    original_post = llm_client._post_json

    def post(endpoint, payload, api_key, timeout):
        sequence = len(calls) + 1
        call = {"sequence": sequence, "model": payload.get("model"), "status": "running"}
        calls.append(call)
        save("model-calls.json", calls)
        save(f"call-{sequence:02d}-input.json", payload)
        started = time.monotonic()
        try:
            response = original_post(endpoint, payload, api_key, timeout)
            save(f"call-{sequence:02d}-output.json", response)
            call.update(status="completed", usage=response.get("usage"))
            return response
        except Exception as exc:
            call.update(status="failed", error_type=type(exc).__name__,
                        error_message=str(exc).replace(key, "[REDACTED]")[:500])
            if isinstance(exc, llm_client.LlmHttpError):
                call.update(http_status=exc.status, provider_code=getattr(exc, "provider_code", None))
            raise
        finally:
            call["seconds"] = round(time.monotonic() - started, 2)
            save("model-calls.json", calls)
            print(json.dumps(call), flush=True)

    request_data = json.loads(args.input.read_text(encoding="utf-8-sig"))
    if request_data.get("llm"):
        raise ValueError("Input JSON must not contain LLM credentials; use environment/.env")
    request = TestDesignJobCreate.model_validate({**request_data, "llm": config})
    if args.resume and json.loads((out / "input.json").read_text(encoding="utf8")) != request_data:
        raise ValueError("Resume input differs from the recorded original requirement")
    save("input.json", request_data)
    database = Database.for_sqlite(out / "state.sqlite3")
    queue = PersistentExecutionQueue(database)
    agent = AgentOrchestrator(workspace_root=ROOT, database=database) if args.execute else None
    service = TestDesignOrchestrator(database=database, job_queue=queue, agent_orchestrator=agent)
    worker = ExecutionWorker(queue, worker_id="game-domain-live-probe")
    worker.register("test_design_generation", service.execute_queue_job)
    started = time.monotonic()
    llm_client._post_json = post
    try:
        llm_client.probe_llm_config(config)
        if args.resume:
            job_id = json.loads((out / "job-id.json").read_text(encoding="utf8"))["job_id"]
            service._remember_llm_config(job_id, config)
        else:
            job = service.create_job(request)
            job_id = job.id
            save("job-id.json", {"job_id": job_id})
            if not worker.run_once():
                raise RuntimeError("Worker did not claim the submitted design job")
        result = service.get_job(job_id)
        if args.resume and result["status"] == "PARTIAL_SUCCESS":
            service.retry_partial(job_id, config)
            if not worker.run_once():
                raise RuntimeError("Worker did not claim the resumed design job")
            result = service.get_job(job_id)
        cases = service.cases(job_id)
        save("design.json", {"job": result, "cases": cases, "blocks": service.blocks(job_id), "units": service.units(job_id)})
        summary = {"status": result["status"], "case_count": len(cases), "model": model,
                   "seconds": round(time.monotonic() - started, 2), "error": result.get("error"),
                   "review": result["result"].get("review"),
                   "game_domain": result["result"].get("test_knowledge", {}).get("game_domain"),
                   "unit_failures": result["result"].get("unit_failures", {}),
                   "code_generated": False, "ue_executed": False, "mock_model": False}
        save("summary.json", summary)
        print(json.dumps({key: summary[key] for key in ("status", "case_count", "model", "seconds", "error")}, ensure_ascii=True), flush=True)
        if args.execute and summary["status"] in {"WAITING_CASE_REVIEW", "CASE_DESIGN_COMPLETED"} and cases:
            issues = result["result"].get("review", {}).get("issues", [])
            if result["result"].get("review_error") or any(blocks_implementation(item) for item in issues):
                raise RuntimeError("Independent design review has unresolved errors; no override is allowed in this probe")
            # --execute is an explicitly requested unattended acceptance run.
            # Preserve existing production approval gates and the exact model
            # design; never edit the resulting case, TestSpec or C++ here.
            approval = "Delegated acceptance run requested by user; unchanged model design, no manual code repair."
            case_ids = [item["case"]["case_id"] for item in cases]
            pending_ids = [item["case"]["case_id"] for item in cases if item["case"]["review_status"] != "human_approved"]
            if pending_ids:
                service.batch_review(pending_ids, "approve", approval)
            tasks = []
            for case_id in case_ids:
                task = service.create_automation_task(case_id, AutomationTaskCreate(llm=config))
                task_id = task["task"]["id"]
                save(f"{case_id}-import.json", task)
                print(json.dumps({"stage": "implementation", "task_id": task_id}), flush=True)
                if task["task"]["status"] == "TESTSPEC_REVIEW_REQUIRED":
                    response = agent.approve_testspec(task_id, task["task"]["result"]["testspec"], [approval])
                elif args.regenerate_implementation or task["task"]["status"] in {"IMPLEMENTATION_BLOCKED", "EXPLORATION_REQUIRED", "CAPABILITY_GAP", "FAILED"}:
                    response = agent.regenerate_patch(task_id, user_feedback="Retry through the current implementation framework; preserve the approved design and all expected values.", llm_config=config)
                else:
                    response = agent.get_task_response(task_id)
                save(f"{case_id}-implementation-{len(calls):02d}.json", response.model_dump())
                if response.task.status == "PATCH_REVIEW_REQUIRED":
                    print(json.dumps({"stage": "isolated_build_and_run", "task_id": task_id}), flush=True)
                    response = agent.approve_patch(task_id, execute_build=True, execute_test=True, review_comments=[approval], llm_config=config)
                    if (response.task.status == "PATCH_REVIEW_REQUIRED"
                            and response.task.result.get("execution", {}).get("test", {}).get("passed") is True):
                        response = agent.approve_patch(task_id, review_comments=[approval], llm_config=config)
                tasks.append(response.model_dump())
                save("execution.json", tasks)
            passed = all(item["task"]["status"] == "COMPLETED" for item in tasks)
            summary.update(
                code_generated=any(bool(item["task"].get("result", {}).get("patch")) for item in tasks),
                ue_executed=any(item["task"].get("result", {}).get("execution", {}).get("test", {}).get("executed") is True
                                for item in tasks),
                e2e_passed=passed,
                seconds=round(time.monotonic() - started, 2),
            )
            save("summary.json", summary)
            save("e2e-summary.json", {"passed": passed, "manual_code_repair": False,
                                      "mock_model": False, "original_requirement": request.content,
                                      "tasks": [{"id": item["task"]["id"], "status": item["task"]["status"]} for item in tasks]})
            return 0 if passed else 1
        return 0 if summary["status"] == "WAITING_CASE_REVIEW" and cases else 1
    except Exception as exc:
        save("error.json", {"error_type": type(exc).__name__, "message": str(exc), "model": model})
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 1
    finally:
        llm_client._post_json = original_post
        service.close()
        database.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
