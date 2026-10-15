"""Three real-model generation probes using isolated state and durable workers.

Credentials are supplied through CASE_PROBE_API_KEY only. Design, implementation
and UE verification are separate stages so generated contracts and patches can
be reviewed before proceeding. No draft is promoted to the platform catalog.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from app.database import Database
from app.services.agent.orchestrator import AgentOrchestrator
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue
from app.services.test_design.orchestrator import TestDesignOrchestrator
from app.services.test_design.schemas import AutomationTaskCreate, GenerationPolicy, TestDesignJobCreate
from LyraTestAgent.tools import llm_client

SCENARIOS = [
    {"name": "fire", "title": "成功开火后弹匣弹药减少", "content":
     "玩家出生时已经装备有弹药的武器。\n"
     "记录当前武器开火前的弹匣弹药数量。\n"
     "玩家使用当前装备武器成功开火一次。\n"
     "开火后当前武器弹匣弹药比开火前减少。"},
    {"name": "damage", "title": "非致命伤害正确扣血且角色存活", "content":
     "受击角色生命值在受击前为100。\n"
     "对该角色施加一次30点非致命伤害。\n"
     "伤害结算后生命值为70，角色仍然存活。\n"
     "不得通过直接设置生命值为70替代伤害结算。"},
    {"name": "jump_fire", "title": "实际跳跃两次后开火", "content":
     "玩家出生时已经装备有弹药的武器。\n"
     "玩家先完成两次跳跃，然后使用当前武器成功开火一次。\n"
     "验证两次实际跳跃均发生，且顺序在开火之前。\n"
     "开火后当前武器弹匣弹药比开火前减少。\n"
     "不得直接修改弹药值，且不得用两次按键发送代替两次实际跳跃。"},
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["design", "redesign", "implement", "retry", "verify"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="qwen3.8-flash")
    parser.add_argument("--only")
    parser.add_argument("--scenario-file", type=Path, help="JSON list of probe scenarios with name, title and content")
    parser.add_argument("--token-budget", type=int, default=200000)
    parser.add_argument("--base-url", default="https://llm-cbz0pnzbigddpn9q.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
    args = parser.parse_args()
    scenarios = SCENARIOS
    if args.scenario_file:
        scenarios = json.loads(args.scenario_file.read_text(encoding="utf-8"))
        if not isinstance(scenarios, list) or not scenarios:
            parser.error("--scenario-file must contain a nonempty JSON list")
        names = set()
        for item in scenarios:
            if not isinstance(item, dict) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}", str(item.get("name") or "")):
                parser.error("Scenario names must use letters, numbers or underscores")
            if item["name"] in names or any(not isinstance(item.get(field), str) or not item[field].strip() for field in ("title", "content")):
                parser.error("Scenarios require unique names and nonempty title/content strings")
            names.add(item["name"])
    if args.only and args.only not in {item["name"] for item in scenarios}:
        parser.error("--only must identify a scenario in the selected scenario list")
    if args.token_budget < 1000 or args.token_budget > 2000000:
        parser.error("--token-budget must be between 1000 and 2000000")
    if args.stage in {"retry", "redesign"} and not args.only:
        parser.error("retry/redesign requires --only for a controlled single-case rerun")
    key = os.environ.get("CASE_PROBE_API_KEY", "")
    if args.stage != "verify" and not key:
        raise RuntimeError("CASE_PROBE_API_KEY must be supplied in process memory")
    os.environ["LYRA_LLM_ALLOWED_HOSTS"] = urlsplit(args.base_url).hostname or ""
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    config = {"provider": "compatible", "model": args.model, "base_url": args.base_url,
              "api_key": key, "enable_thinking": False, "max_tokens": 12000,
              "timeout_seconds": 90, "max_generation_attempts": 2, "stream": True}

    def save(name, payload):
        value = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        if key:
            value = value.replace(key, "[REDACTED]")
        path = out / name
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(value, encoding="utf-8")
        temporary.replace(path)

    def emit(payload):
        value = json.dumps(payload, ensure_ascii=False, default=str)
        print(value.replace(key, "[REDACTED]") if key else value, flush=True)

    call_log = json.loads((out / "model-calls.json").read_text(encoding="utf-8")) if (out / "model-calls.json").exists() else []
    original_post = llm_client._post_json
    def traced_post(endpoint, payload, api_key, timeout):
        row = {"sequence": len(call_log) + 1, "stage": args.stage, "model": payload.get("model"), "status": "running",
               "stream": bool(payload.get("stream")),
               "input_characters": sum(len(str(item.get("content") or "")) for item in payload.get("messages", []))}
        call_log.append(row)
        save("model-calls.json", call_log)
        emit({"event": "model_call_start", **row})
        started = time.monotonic()
        try:
            result = original_post(endpoint, payload, api_key, timeout)
            row.update(status="completed", usage=result.get("usage", {}))
            return result
        except Exception as exc:
            row.update(status="failed", error_type=type(exc).__name__, error=str(exc))
            raise
        finally:
            row["seconds"] = round(time.monotonic() - started, 2)
            save("model-calls.json", call_log)
            emit({"event": "model_call_end", **row})
    llm_client._post_json = traced_post
    database = Database.for_sqlite(out / "state.sqlite3")
    queue = PersistentExecutionQueue(database)
    agent = AgentOrchestrator(workspace_root=ROOT, database=database, job_queue=queue)
    design = TestDesignOrchestrator(database=database, agent_orchestrator=agent, job_queue=queue)
    worker = ExecutionWorker(queue, worker_id="live-three-case-probe")
    worker.register("test_design_generation", design.execute_queue_job)
    worker.register("agent_generation", agent.generation_jobs.execute)
    worker.register("agent_execution", agent.generation_jobs.execute)
    state_path = out / "probe.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"model": args.model, "scenarios": []}
    try:
        if args.stage in {"design", "redesign"}:
            if args.stage == "design" and state["scenarios"]:
                raise RuntimeError("This output already contains a design run")
            llm_client.probe_llm_config(config)
            for scenario in scenarios:
                if args.only and scenario["name"] != args.only:
                    continue
                previous = next((row for row in state["scenarios"] if row["name"] == scenario["name"]), None)
                if previous and previous.get("task_id"):
                    raise RuntimeError("Cannot redesign a case with an implementation task in this probe")
                history = []
                if previous:
                    history = previous.get("previous_designs", []) + [{k:v for k,v in previous.items() if k != "previous_designs"}]
                    old_file = out / f"{scenario['name']}-design.json"
                    if old_file.exists():
                        shutil.copyfile(old_file, out / f"{scenario['name']}-design-{previous['job_id']}.json")
                job = design.create_job(TestDesignJobCreate(
                    title="真实模型验证 · " + scenario["title"], content=scenario["content"],
                    target_platforms=["windows"], llm=config,
                    generation_policy=GenerationPolicy(input_mode="quick", token_budget=args.token_budget,
                        max_duration_seconds=900, max_attempts_per_stage=2),
                ))
                row = {**scenario, "job_id": job.id}
                if history:
                    row["previous_designs"] = history
                if previous:
                    state["scenarios"][state["scenarios"].index(previous)] = row
                else:
                    state["scenarios"].append(row)
                save("probe.json", state)
                emit({"event": "design_start", "name": row["name"], "job_id": job.id})
                if not worker.run_once():
                    raise RuntimeError("Design worker could not claim submitted job")
                record = design.get_job(job.id)
                cases = design.cases(job.id)
                save(f"{row['name']}-design.json", {"job": record, "cases": cases,
                    "blocks": design.blocks(job.id), "units": design.units(job.id)})
                row.update(design_status=record["status"], case_count=len(cases), error=record.get("error"))
                save("probe.json", state)
                emit({"event": "design_end", **row})
        else:
            reviews = json.loads((out / "review.json").read_text(encoding="utf-8"))
            for row in state["scenarios"]:
                if args.only and row["name"] != args.only:
                    continue
                review = reviews.get(row["name"], {})
                case_id = review.get("case_id")
                if not case_id or not review.get("approved"):
                    emit({"event": "review_blocked", "name": row["name"], "reason": review.get("reason", "No approved review")})
                    continue
                if args.stage == "implement":
                    if row.get("task_id"):
                        raise RuntimeError("An implementation task already exists; use retry")
                    design.batch_review([case_id], "approve", review.get("comment", ""))
                    response = design.create_automation_task(case_id, AutomationTaskCreate(llm=config))
                    row["task_id"] = response["task"]["id"]
                    save("probe.json", state)
                    agent.generation_jobs.submit(row["task_id"], "approve_testspec", {
                        "edited_testspec": response["task"]["result"]["testspec"],
                        "review_comments": [review.get("comment", "Contracts reviewed for live probe")], "llm_config": config,
                    })
                elif args.stage == "retry":
                    record = agent._refresh_record(row["task_id"])
                    if record is None or not record.approved_testspec:
                        raise RuntimeError("Retry requires an existing approved TestSpec")
                    attempt = len(row.get("retries", [])) + 1
                    save(f"{row['name']}-before-retry-{attempt}.json", agent.get_task_response(record.id).model_dump())
                    candidate_root = ROOT / "LyraTestAgent" / "generated" / "candidates" / record.id
                    if candidate_root.is_dir():
                        shutil.copytree(candidate_root, out / f"{row['name']}-candidates-before-retry-{attempt}")
                    old_budget = record.context.get("generation_policy", {}).get("token_budget")
                    record.context.setdefault("generation_policy", {})["token_budget"] = args.token_budget
                    agent._response(record, record.summary, [])
                    row.setdefault("retries", []).append({"attempt": attempt,
                        "previous_token_budget": old_budget, "token_budget": args.token_budget,
                        "reason": "Retest with platform default budget; approved contracts unchanged"})
                    save("probe.json", state)
                    agent.generation_jobs.submit(record.id, "regenerate_patch", {
                        "user_feedback": "", "llm_config": config,
                    })
                else:
                    if not review.get("patch_approved"):
                        continue
                    agent.generation_jobs.submit(row["task_id"], "approve_patch", {
                        "execute_build": True, "execute_test": True,
                        "review_comments": ["Reviewed patch; verify in an isolated execution worktree"],
                    })
                emit({"event": args.stage + "_start", "name": row["name"], "task_id": row["task_id"]})
                if not worker.run_once():
                    raise RuntimeError("Agent worker could not claim submitted operation")
                response = agent.get_task_response(row["task_id"])
                suffix = f"retry-{attempt}" if args.stage == "retry" else args.stage
                save(f"{row['name']}-{suffix}.json", response.model_dump())
                row[args.stage + "_status"] = response.task.status
                row[args.stage + "_summary"] = response.task.summary
                save("probe.json", state)
                emit({"event": args.stage + "_end", "name": row["name"], "status": response.task.status, "summary": response.task.summary})
        return 0
    finally:
        design.close()
        database.engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        import traceback
        detail = traceback.format_exc()
        supplied_key = os.environ.get("CASE_PROBE_API_KEY", "")
        print(detail.replace(supplied_key, "[REDACTED]") if supplied_key else detail, file=sys.stderr)
        raise SystemExit(1)
