from __future__ import annotations

import asyncio
import json
import os
import threading
from temporalio import activity

from game_test_agent.events import RabbitPublisher, consume_forever, publish_once
from game_test_agent.reasoning import deterministic_report, reason_next_step
from game_test_agent.reports import validate_report
from game_test_agent.providers import PlatformProvider
from game_test_agent.mcp_gateway import PlatformMcpGateway
from game_test_agent.runtime import Dispatcher, LocalWorkflowBackend, TemporalWorkflowBackend
from game_test_agent.storage import AgentStore


def _store() -> AgentStore:
    return AgentStore(os.environ["AGENT_DATABASE_URL"])


async def _provider_call(tool_name: str, arguments: dict, direct_method: str) -> dict:
    if os.getenv("PLATFORM_MCP_URL"):
        async with PlatformMcpGateway() as gateway:
            return await gateway.call(tool_name, arguments)
    provider = PlatformProvider()
    method = getattr(provider, direct_method)
    if direct_method in {"capabilities"}:
        direct_args = (arguments["project_id"],)
    elif direct_method in {"get_run", "evidence", "cancel"}:
        direct_args = ({"run_id": arguments["run_id"], "project_id": arguments["project_id"]},)
    elif direct_method == "find_by_action":
        direct_args = (arguments["project_id"], arguments["action_id"])
    else:
        direct_args = (arguments["request"],)
    return await asyncio.to_thread(method, *direct_args)


@activity.defn(name="update_projection")
async def update_projection(request: dict) -> bool:
    return _store().transition(request["investigation_id"], request["status"], int(request["seq"]))


@activity.defn(name="load_context")
async def load_context(investigation_id: str) -> dict:
    store = _store()
    investigation = store.get(investigation_id)
    observations = store.observations(investigation_id)
    runs: list[dict] = []
    for item in observations:
        run_ref = item["payload"].get("data", {}).get("run_ref")
        if not run_ref or not (os.getenv("PLATFORM_MCP_URL") or os.getenv("PLATFORM_API_TOKEN")):
            continue
        try:
            runs.append({
                "result": await _provider_call(
                    "gt_runs_get", {"run_id": run_ref["run_id"], "project_id": run_ref["project_id"]}, "get_run"
                ),
                "evidence": await _provider_call(
                    "gt_evidence_list", {"run_id": run_ref["run_id"], "project_id": run_ref["project_id"]},
                    "evidence"
                ),
            })
        except Exception as exc:
            runs.append({"run_ref": run_ref, "provider_error": str(exc)[:500]})
    return {"investigation": investigation, "observations": observations, "provider_runs": runs}


@activity.defn(name="discover_capabilities")
async def discover_capabilities(investigation_id: str) -> dict:
    investigation = _store().get(investigation_id)
    if not (os.getenv("PLATFORM_MCP_URL") or os.getenv("PLATFORM_API_TOKEN")):
        return {"capabilities": [], "availability": "not_configured"}
    try:
        return await _provider_call(
            "gt_capabilities_list", {"project_id": investigation["project_id"]}, "capabilities"
        )
    except Exception as exc:
        return {"capabilities": [], "availability": "unavailable", "error": str(exc)[:500]}


@activity.defn(name="reason_next_step_activity")
async def reason_next_step_activity(request: dict) -> dict:
    activity.heartbeat({"phase": "reasoning"})
    model = os.getenv("AGENT_MODEL", "").strip()
    if not model or not os.getenv("OPENAI_API_KEY"):
        return {
            "kind": "report", "objective_id": "initial-triage", "hypothesis_ids": [],
            "capability_id": None, "provider_id": None, "evidence_ids": [],
            "expected_observation": "", "reason_summary": "Model reasoning is not configured; preserve observations.",
        }
    step = await reason_next_step(json.dumps(request, ensure_ascii=False, default=str), model)
    return step.model_dump(mode="json")


@activity.defn(name="dispatch_action")
async def dispatch_action(request: dict) -> dict:
    store = _store()
    investigation_id = request["investigation_id"]
    investigation = store.get(investigation_id)
    step = request["next_step"]
    available = {
        item.get("capability_id") for item in request.get("capabilities", {}).get("capabilities", [])
    }
    if step.get("capability_id") != "test.run" or "test.run" not in available:
        return {"terminal": True, "status": "capability_missing", "reason": "test.run is unavailable"}
    provider_runs = request.get("context", {}).get("provider_runs") or []
    source = next((item.get("result") for item in provider_runs if item.get("result")), None)
    if not source or not source.get("test_ref"):
        return {"terminal": True, "status": "capability_missing", "reason": "No reproducible test reference"}
    environment = source.get("environment") or {}
    target_kind = environment.get("target_kind") or environment.get("target_os")
    if target_kind not in {"android", "windows_client", "windows_server"}:
        return {"terminal": True, "status": "capability_missing", "reason": "Target kind is unavailable"}
    action_key = f"plan-{investigation['revision']}:{step.get('objective_id', 'experiment')}"
    parameters = {"capture_profile": "standard"}
    action = store.reserve_action(
        investigation_id, action_key, "platform-local", "test.run", {
            "test_ref": source["test_ref"], "target_kind": target_kind,
            "target_id": environment.get("target_id") or environment.get("device_id"),
            "parameters": parameters,
        }, int(os.getenv("AGENT_REPRO_DEVICE_MINUTES", "5")),
    )
    if action["status"] == "waiting" and action.get("operation_ref"):
        return {"action_id": action["id"], "run_ref": action["operation_ref"], "terminal": False}
    payload = {
        "schema_version": "1.0", "project_id": investigation["project_id"],
        "investigation_id": investigation_id, "action_id": action["id"],
        "idempotency_key": f"{investigation_id}/{action_key}", "capability_id": "test.run",
        "capability_version": "1.0.0", "test_ref": source["test_ref"],
        "target_selector": {
            "target_kind": target_kind,
            "target_id": environment.get("target_id") or environment.get("device_id"),
            "environment_fingerprint": environment.get("environment_fingerprint"),
        },
        "parameters": parameters,
        "constraints": {"timeout_seconds": 300, "max_device_minutes": 5},
        "origin": "agent", "root_event_id": investigation["root_event_id"],
        "causation_id": action["id"], "investigation_depth": 1,
    }
    try:
        accepted = await _provider_call("gt_runs_submit", {"request": payload}, "submit_run")
        run_ref = accepted["run_ref"]
    except Exception:
        # Resolve the side-effect uncertainty by stable action identity before retrying submission.
        try:
            reconciled = await _provider_call(
                "gt_runs_find_by_action",
                {"project_id": investigation["project_id"], "action_id": action["id"]},
                "find_by_action",
            )
            run_ref = reconciled["run_ref"]
        except Exception:
            store.settle_action(action["id"], "unknown", {}, 0)
            raise
    store.mark_action_waiting(action["id"], run_ref)
    return {"action_id": action["id"], "run_ref": run_ref, "terminal": False}


@activity.defn(name="query_operation")
async def query_operation(request: dict) -> dict:
    store = _store()
    run_ref = request["run_ref"]
    result = await _provider_call(
        "gt_runs_get", {"run_id": run_ref["run_id"], "project_id": run_ref["project_id"]}, "get_run"
    )
    terminal = result.get("execution_status") in {"succeeded", "failed", "canceled", "unknown"}
    if not terminal:
        return request
    evidence = await _provider_call(
        "gt_evidence_list", {"run_id": run_ref["run_id"], "project_id": run_ref["project_id"]}, "evidence"
    )
    action_state = {
        "succeeded": "succeeded", "failed": "failed", "canceled": "canceled", "unknown": "unknown"
    }[result["execution_status"]]
    action = store.action(request["action_id"])
    store.settle_action(
        request["action_id"], action_state, request["run_ref"],
        int(action["reserved_device_minutes"]) if action_state != "unknown" else 0,
    )
    return {**request, "terminal": True, "status": action_state, "result": result, "evidence": evidence}


@activity.defn(name="cancel_operation")
async def cancel_operation(request: dict) -> dict:
    store = _store()
    try:
        run_ref = request["run_ref"]
        result = await _provider_call(
            "gt_runs_cancel", {"run_id": run_ref["run_id"], "project_id": run_ref["project_id"]}, "cancel"
        )
        confirmed = result.get("execution_status") == "canceled"
        if confirmed:
            store.settle_action(request["action_id"], "canceled", request["run_ref"], 0)
        return {
            **request, "terminal": confirmed,
            "status": "canceled" if confirmed else "cancel_requested", "result": result,
        }
    except Exception as exc:
        return {**request, "terminal": False, "status": "cancel_unknown", "error": str(exc)[:500]}


@activity.defn(name="persist_report")
async def persist_report(request: dict) -> dict:
    store = AgentStore(os.environ["AGENT_DATABASE_URL"])
    investigation_id = request["investigation_id"]
    store.transition(investigation_id, "reporting", 3)
    observations = store.observations(investigation_id)
    activity.heartbeat({"observations": len(observations)})
    report = deterministic_report(observations)
    step = request.get("next_step") or {}
    if step.get("reason_summary"):
        report["recommendations"].append(step["reason_summary"])
        report["recommended_actions"].append(step["reason_summary"])
    action_result = request.get("action_result") or {}
    if action_result:
        report["facts"].append({
            "statement": f"Controlled follow-up action ended with {action_result.get('status', 'timeout')}.",
            "action_id": action_result.get("action_id"),
        })
        if not action_result.get("terminal"):
            report["limitations"].append("The follow-up run did not reach a terminal state before the investigation deadline.")
            report["outstanding_operations"] = [action_result.get("run_ref")]
    validate_report(report)
    event = store.publish_report(
        investigation_id, report, completed=True, final_status=request.get("final_status", "completed")
    )
    return {"event_id": event["event_id"], "status": "completed"}


async def dispatcher_loop(store: AgentStore, backend) -> None:
    dispatcher = Dispatcher(store, backend)
    broker_url = os.getenv("AGENT_RABBITMQ_URL")
    publisher = RabbitPublisher(broker_url) if broker_url else None
    while True:
        did_work = False
        try:
            did_work = await dispatcher.dispatch_once()
        except Exception:
            await asyncio.sleep(1)
        if publisher:
            try:
                did_work = publish_once(store, publisher) or did_work
            except Exception:
                await asyncio.sleep(1)
        if not did_work:
            await asyncio.sleep(0.5)


async def main() -> None:
    database_url = os.getenv("AGENT_DATABASE_URL", "sqlite:///game-test-agent.db")
    store = AgentStore(database_url)
    store.create_schema()
    broker_url = os.getenv("AGENT_RABBITMQ_URL")
    if broker_url:
        threading.Thread(target=consume_forever, args=(store,), daemon=True, name="agent-intake").start()

    temporal_address = os.getenv("AGENT_TEMPORAL_ADDRESS")
    if temporal_address:
        from temporalio.client import Client
        from temporalio.worker import Worker
        from game_test_agent.workflows import InvestigationWorkflow

        namespace = os.getenv("AGENT_TEMPORAL_NAMESPACE", "default")
        task_queue = os.getenv("AGENT_TEMPORAL_TASK_QUEUE", "game-test-investigations")
        client = await Client.connect(temporal_address, namespace=namespace)
        backend = TemporalWorkflowBackend(client, task_queue)
        worker = Worker(
            client, task_queue=task_queue, workflows=[InvestigationWorkflow],
            activities=[
                update_projection, discover_capabilities, load_context, reason_next_step_activity,
                dispatch_action, query_operation, cancel_operation, persist_report,
            ],
        )
        async with worker:
            await dispatcher_loop(store, backend)
    else:
        # Deliberately opt-in for development; production deployment sets Temporal address.
        if os.getenv("AGENT_ALLOW_LOCAL_WORKFLOW", "false").lower() != "true":
            raise RuntimeError("AGENT_TEMPORAL_ADDRESS is required unless AGENT_ALLOW_LOCAL_WORKFLOW=true")
        await dispatcher_loop(store, LocalWorkflowBackend(store))


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
