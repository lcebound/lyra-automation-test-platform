"""Resume a real CQTest generation/build/run probe from a reviewed design case.

The credential is read only by the generate process and is never saved. Each
stage is separate so the candidate patch can be inspected before execution.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from app.database import Database  # noqa: E402
from app.services.agent.orchestrator import AgentOrchestrator  # noqa: E402
from app.services.agent.schemas import AgentTaskRequest  # noqa: E402
from app.services.test_design.automation_router import AutomationRouter  # noqa: E402
from app.services.test_design.schemas import GameTestCase, TestKnowledgeContext  # noqa: E402
from app.services.test_design.store import TestDesignStore  # noqa: E402
from app.services.test_design.testspec_adapter import TestSpecAdapter  # noqa: E402
from app.services.test_design.validators import validate_cases  # noqa: E402

SOURCE = ROOT / "artifacts" / "case-generation-diagnosis-20260924" / "design-fire.json"
SOURCE_DB = SOURCE.parent / "design.sqlite3"
OUTPUT = ROOT / "artifacts" / "case-generation-full-flow-20260925"
STATE = OUTPUT / "probe.json"
BASE_URL = "https://llm-cbz0pnzbigddpn9q.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"


def _agent() -> AgentOrchestrator:
    return AgentOrchestrator(state_db_path=OUTPUT / "agent_tasks.sqlite3")


def _task_id() -> str:
    return str(json.loads(STATE.read_text(encoding="utf-8"))["task_id"])


def _compact(response: object) -> None:
    task = response.task  # type: ignore[attr-defined]
    result = task.result
    plan = result.get("implementation_plan") or {}
    execution = result.get("execution") or {}
    print(json.dumps({
        "task_id": task.id,
        "status": task.status,
        "summary": task.summary,
        "plan_status": plan.get("planning_status"),
        "plan_mode": plan.get("mode"),
        "patch_path": (result.get("artifacts") or {}).get("patch"),
        "patch_guard": (result.get("patch_guard") or {}).get("status"),
        "build": {key: (execution.get("build") or {}).get(key) for key in ("status", "executed", "passed")},
        "discovery": {key: (execution.get("discovery") or {}).get(key) for key in ("status", "executed", "found")},
        "test": {key: (execution.get("test") or {}).get(key) for key in ("status", "executed", "passed")},
        "verification": ((result.get("quality") or {}).get("verification") or {}).get("level"),
    }, ensure_ascii=False, indent=2))


def plan() -> None:
    if STATE.exists():
        raise RuntimeError(f"probe already exists: {STATE}")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    artifact = json.loads(SOURCE.read_text(encoding="utf-8"))
    source_job_id = str(artifact["job"]["id"])
    source_database = Database.for_sqlite(SOURCE_DB)
    try:
        source = TestDesignStore(source_database)
        blocks = source.blocks(source_job_id)
        original = GameTestCase.model_validate(artifact["cases"][0]["case"])
        unit = next(item for item in source.units(source_job_id) if item.unit_id == original.source_unit_id)
        knowledge = TestKnowledgeContext.model_validate(artifact["job"]["result"].get("test_knowledge") or {})
        # The earlier model candidate used DO-001 as a BLOCK reference. Review
        # removes that invalid reference and preserves the source's relative
        # ammo-decrease rule as a before/after oracle.
        oracle = original.oracles[0].model_copy(update={
            "operator": "less_than_baseline",
            "expected": "弹匣弹药@before_action",
            "evidence_refs": ["B-001"],
        })
        case = original.model_copy(update={
            "oracles": [oracle], "review_status": "human_approved", "version": original.version + 1,
        })
        report = validate_cases([case], unit, blocks, {item.evidence_id for item in knowledge.evidence})
        if not report.valid:
            raise ValueError("reviewed design failed validation: " + "; ".join(report.errors))
        decision = AutomationRouter().route(case, knowledge)
        if decision.decision != "cqtest":
            raise ValueError(f"reviewed design cannot enter CQTest: {decision.reason}")
        testspec = TestSpecAdapter().adapt(case, decision)
        agent = _agent()
        request = AgentTaskRequest(
            message=f"验证开火成功后弹匣弹药减少（来源 {case.case_id}）",
            task_type="test_case_generation", target_platforms=["windows"],
            context={"test_design": {"source_case_id": case.case_id, "design_version": case.version}},
        )
        imported = agent.import_testspec(request, testspec)
        if imported.task.status != "TESTSPEC_REVIEW_REQUIRED":
            raise RuntimeError(f"unexpected import status: {imported.task.status}")
        response = agent.approve_testspec(
            imported.task.id, testspec,
            review_comments=["用户要求执行完整流程；已复核来源和基线 Oracle，并记录原候选引用修正。"],
        )
        if response is None:
            raise RuntimeError("TestSpec approval did not return a task")
        STATE.write_text(json.dumps({
            "task_id": imported.task.id, "source_job_id": source_job_id,
            "source_case_id": case.case_id, "review_edit": "DO-001 removed; relative ammo baseline restored",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        _compact(response)
    finally:
        source_database.engine.dispose()


def generate() -> None:
    host = urlsplit(BASE_URL).hostname
    if not host:
        raise ValueError("model host missing")
    os.environ["LYRA_LLM_ALLOWED_HOSTS"] = host
    os.environ["OPENAI_API_KEY"] = getpass.getpass("API key: ")
    config = {
        "provider": "compatible", "base_url": BASE_URL, "model": "qwen3.8-flash",
        "enable_thinking": False, "max_tokens": 12000,
        "timeout_seconds": 120, "max_generation_attempts": 1,
    }
    agent = _agent()
    response = agent.regenerate_patch(_task_id(), llm_config=config)
    if response is None:
        raise RuntimeError("task missing")
    _compact(response)


def verify() -> None:
    agent = _agent()
    task_id = _task_id()
    current = agent.get_task_response(task_id)
    if current is None or current.task.status != "PATCH_REVIEW_REQUIRED":
        raise RuntimeError("no reviewed candidate patch ready for verification")
    if (current.task.result.get("patch_guard") or {}).get("status") != "pass":
        raise RuntimeError("PatchGuard did not pass")
    response = agent.approve_patch(
        task_id, execute_build=True, execute_test=True,
        review_comments=["用户要求执行完整隔离编译、发现和真实运行；补丁已完成代码审查。"],
    )
    if response is None:
        raise RuntimeError("task missing")
    _compact(response)


def status() -> None:
    response = _agent().get_task_response(_task_id())
    if response is None:
        raise RuntimeError("task missing")
    _compact(response)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("plan", "generate", "verify", "status"))
    args = parser.parse_args()
    {"plan": plan, "generate": generate, "verify": verify, "status": status}[args.stage]()
