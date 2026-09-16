from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from game_test_agent.workflows import InvestigationWorkflow


@activity.defn(name="update_projection")
async def update_projection(_request: dict) -> bool:
    return True


@activity.defn(name="discover_capabilities")
async def discover_capabilities(_investigation_id: str) -> dict:
    return {"capabilities": [], "availability": "test"}


@activity.defn(name="load_context")
async def load_context(investigation_id: str) -> dict:
    return {
        "investigation": {"id": investigation_id, "budget": {"max_rounds": 1, "max_wall_seconds": 60}},
        "observations": [], "provider_runs": [], "evidence_ledger": [],
    }


@activity.defn(name="ingest_evidence")
async def ingest_evidence(_request: dict) -> dict:
    return {"evidence_ids": [], "new_records": 0}


@activity.defn(name="reason_next_step_activity")
async def reason_next_step_activity(_request: dict) -> dict:
    return {"kind": "report", "reason_summary": "fixture complete"}


@activity.defn(name="evaluate_report")
async def evaluate_report(_request: dict) -> dict:
    return {"accepted": True, "blocking_issues": []}


@activity.defn(name="persist_report")
async def persist_report(_request: dict) -> dict:
    return {"status": "completed"}


async def _run_and_replay() -> None:
    environment = await WorkflowEnvironment.start_time_skipping()
    task_queue = f"replay-{uuid.uuid4()}"
    workflow_id = f"investigation/replay-{uuid.uuid4()}"
    try:
        async with Worker(
            environment.client, task_queue=task_queue, workflows=[InvestigationWorkflow],
            activities=[
                update_projection, discover_capabilities, load_context, ingest_evidence,
                reason_next_step_activity, evaluate_report, persist_report,
            ],
        ):
            handle = await environment.client.start_workflow(
                InvestigationWorkflow.run, "inv-replay", id=workflow_id, task_queue=task_queue,
            )
            assert await handle.result() == {"investigation_id": "inv-replay", "status": "completed"}
            history = await handle.fetch_history()
        await Replayer(workflows=[InvestigationWorkflow]).replay_workflow(history)
    finally:
        await environment.shutdown()


@pytest.mark.skipif(
    os.getenv("RUN_TEMPORAL_E2E", "false").lower() != "true",
    reason="Temporal test server download is enabled only in the integration lane",
)
def test_temporal_workflow_executes_and_history_replays() -> None:
    asyncio.run(_run_and_replay())
