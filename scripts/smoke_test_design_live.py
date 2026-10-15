"""Run one isolated test-design job against a configured OpenAI-compatible model.

The API key is read from CASE_PROBE_API_KEY or a non-echoing terminal prompt.
Only a compact status summary is printed; no credential or model prompt is saved.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

SCENARIOS = {
    "fire": "玩家初始装备武器。\n玩家使用当前装备武器开火。\n开火成功后，当前武器弹药减少。",
    "reload": (
        "弹匣容量为30发。\n"
        "弹匣剩余10发、备用弹药50发时完成换弹，弹匣变为30发、备用弹药变为30发。\n"
        "备用弹药为0时触发换弹，弹匣和备用弹药数量都不变。\n"
        "弹匣已满时触发换弹，不消耗备用弹药。"
    ),
    "jump_fire": (
        "玩家先跳跃两次，再使用已装备且有弹药的武器成功开火。"
        "验证两次跳跃均发生，开火后弹匣弹药减少；不得用直接修改弹药值代替真实开火。"
    ),
}

from app.database import Database  # noqa: E402
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue  # noqa: E402
from app.services.test_design.orchestrator import TestDesignOrchestrator  # noqa: E402
from app.services.test_design.schemas import GenerationPolicy, TestDesignJobCreate  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("CASE_PROBE_BASE_URL", ""))
    parser.add_argument("--model", default=os.getenv("CASE_PROBE_MODEL", "qwen3.8-flash"))
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--max-attempts", type=int, choices=(1, 2), default=2)
    parser.add_argument("--queued", action="store_true", help="exercise the production queue worker path")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="fire")
    args = parser.parse_args()
    if not args.base_url:
        parser.error("set CASE_PROBE_BASE_URL or pass --base-url")
    host = urlsplit(args.base_url).hostname or ""
    if not host:
        parser.error("base URL must contain a hostname")
    os.environ["LYRA_LLM_ALLOWED_HOSTS"] = host
    key = os.getenv("CASE_PROBE_API_KEY") or getpass.getpass("API key: ")
    config = {
        "provider": "compatible",
        "base_url": args.base_url,
        "model": args.model,
        "api_key": key,
        "enable_thinking": False,
        "max_tokens": 8192,
        "timeout_seconds": 90,
    }
    with tempfile.TemporaryDirectory(prefix="test-design-live-") as temporary:
        database = Database.for_sqlite(Path(temporary) / "design.sqlite3")
        queue = PersistentExecutionQueue(database) if args.queued else None
        service = TestDesignOrchestrator(database=database, job_queue=queue)
        started = time.perf_counter()
        try:
            job = service.create_job(TestDesignJobCreate(
                title=f"真实模型 {args.scenario} 烟测",
                content=SCENARIOS[args.scenario],
                generation_policy=GenerationPolicy(
                    token_budget=80000, max_duration_seconds=args.timeout,
                    max_attempts_per_stage=args.max_attempts,
                ),
                llm=config,
            ))
            if queue is not None:
                worker = ExecutionWorker(queue)
                worker.register("test_design_generation", service.execute_queue_job)
                if not worker.run_once():
                    raise RuntimeError("queue worker did not claim the design job")
            if not service.wait_for_idle(job.id, args.timeout + 10):
                service.cancel(job.id)
                raise TimeoutError("test-design job did not finish within the smoke test timeout")
            result = service.get_job(job.id)
            assert result is not None
            review = result["result"].get("review") or {}
            checkpoints = result["checkpoints"]
            summary = {
                "status": result["status"],
                "scenario": args.scenario,
                "dispatch": "persistent_queue" if args.queued else "local_thread",
                "duration_seconds": round(time.perf_counter() - started, 2),
                "case_count": len(service.cases(job.id)),
                "case_oracles": [
                    {"operator": oracle["operator"], "expected": oracle["expected"], "checkpoint_after": oracle["checkpoint_after"]}
                    for item in service.cases(job.id) for oracle in item["case"].get("oracles") or []
                ],
                "step_repeats": [
                    step["repeat"] for item in service.cases(job.id) for step in item["case"]["steps"]
                    if step.get("repeat", 1) > 1
                ],
                "case_forbidden_behaviors": sorted({
                    value for item in service.cases(job.id)
                    for value in item["case"].get("forbidden_behaviors") or []
                }),
                "semantic_forbidden_behaviors": (result["result"].get("semantic_requirement") or {}).get("forbidden_behaviors") or [],
                "semantic_ordered_actions": (result["result"].get("semantic_requirement") or {}).get("ordered_actions") or [],
                "coverage_valid": (result["result"].get("coverage") or {}).get("valid"),
                "review_issue_count": len(review.get("issues") or []),
                "review_issues": [
                    {"type": item.get("issue_type"), "severity": item.get("severity"), "message": item.get("message")}
                    for item in review.get("issues") or []
                ],
                "case_review_statuses": [item["case"]["review_status"] for item in service.cases(job.id)],
                "planning_modes": {
                    item["step_name"]: item["payload"].get("planning_mode")
                    for item in checkpoints if item["step_name"] in {"blocks", "units"}
                },
                "unit_failures": result["result"].get("unit_failures") or {},
                "llm_usage": result["result"].get("llm_usage") or {},
                "llm_calls": [
                    {
                        "role": item["payload"].get("role"),
                        "status": item["status"],
                        "error_category": item["payload"].get("error_category"),
                        "duration_seconds": item["payload"].get("duration_seconds"),
                    }
                    for item in checkpoints if item["step_name"].startswith("llm_call:")
                ],
                "validation_rejections": [
                    {"stage": item["step_name"], "errors": (item["payload"].get("validation") or {}).get("errors") or []}
                    for item in checkpoints if item["status"] == "rejected"
                ],
                "error": result.get("error") or result["result"].get("review_error") or "",
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "WAITING_CASE_REVIEW" and summary["case_count"] else 1
        finally:
            service.close()
            database.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
