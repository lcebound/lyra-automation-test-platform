from __future__ import annotations

import asyncio
import hashlib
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
    seen_runs: set[tuple[str, str]] = set()
    for item in observations:
        run_ref = item["payload"].get("data", {}).get("run_ref")
        if not run_ref or not (os.getenv("PLATFORM_MCP_URL") or os.getenv("PLATFORM_API_TOKEN")):
            continue
        identity = (str(run_ref.get("provider_id")), str(run_ref.get("run_id")))
        if identity in seen_runs:
            continue
        seen_runs.add(identity)
        try:
            store.consume_budget(investigation_id, "tool_reads", 2)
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
            if "budget exhausted" in str(exc):
                break
    return {
        "investigation": investigation, "observations": observations, "provider_runs": runs,
        "facts": store.ledger("facts", investigation_id),
        "evidence_ledger": store.ledger("evidence_records", investigation_id),
        "hypothesis_ledger": store.ledger("hypotheses", investigation_id),
        "budget": store.budget_summary(investigation_id),
    }


@activity.defn(name="discover_capabilities")
async def discover_capabilities(investigation_id: str) -> dict:
    store = _store()
    investigation = store.get(investigation_id)
    if not (os.getenv("PLATFORM_MCP_URL") or os.getenv("PLATFORM_API_TOKEN")):
        return {"capabilities": [], "availability": "not_configured"}
    try:
        store.consume_budget(investigation_id, "tool_reads")
        result = await _provider_call(
            "gt_capabilities_list", {"project_id": investigation["project_id"]}, "capabilities"
        )
        snapshot_id = "cap-" + hashlib.sha256(
            json.dumps(result, sort_keys=True, default=str).encode()
        ).hexdigest()[:32]
        store.append_ledger("capability_snapshots", investigation_id, result, record_id=snapshot_id)
        return result
    except Exception as exc:
        return {"capabilities": [], "availability": "unavailable", "error": str(exc)[:500]}


@activity.defn(name="reason_next_step_activity")
async def reason_next_step_activity(request: dict) -> dict:
    activity.heartbeat({"phase": "reasoning"})
    store = _store()
    investigation_id = request["investigation_id"]
    round_number = int(request.get("round", 1))
    step_id = "reason-" + hashlib.sha256(
        f"{investigation_id}:{round_number}:reason-v2".encode()
    ).hexdigest()[:32]
    cached = store.reasoning_cached(investigation_id, step_id)
    if cached:
        return cached["output"]
    try:
        store.consume_budget(investigation_id, "rounds")
    except RuntimeError as exc:
        return {
            "kind": "report", "objective_id": "budget-stop", "hypothesis_ids": [],
            "capability_id": None, "provider_id": None, "evidence_ids": [],
            "expected_observation": "", "reason_summary": str(exc), "stop_reason": "budget_exhausted",
        }
    model = os.getenv("AGENT_MODEL", "").strip()
    if not model or not os.getenv("OPENAI_API_KEY"):
        output = {
            "kind": "report", "objective_id": "initial-triage", "hypothesis_ids": [],
            "capability_id": None, "provider_id": None, "evidence_ids": [],
            "expected_observation": "", "reason_summary": "Model reasoning is not configured; preserve observations.",
        }
        store.append_ledger("reasoning_steps", investigation_id, {
            "step_id": step_id, "round": round_number, "model": None,
            "prompt_version": "reason-v2", "output": output, "usage": {"model_calls": 0, "model_tokens": 0},
        }, record_id=step_id)
        return output
    try:
        store.consume_budget(investigation_id, "model_calls")
    except RuntimeError as exc:
        return {
            "kind": "report", "objective_id": "budget-stop", "hypothesis_ids": [],
            "capability_id": None, "provider_id": None, "evidence_ids": [],
            "expected_observation": "", "reason_summary": str(exc), "stop_reason": "budget_exhausted",
        }
    estimated_tokens = max(1, len(json.dumps(request, ensure_ascii=False, default=str)) // 4)
    try:
        store.consume_budget(investigation_id, "model_tokens", min(estimated_tokens, 8_000))
    except RuntimeError as exc:
        return {
            "kind": "report", "objective_id": "budget-stop", "hypothesis_ids": [],
            "capability_id": None, "provider_id": None, "evidence_ids": [],
            "expected_observation": "", "reason_summary": str(exc), "stop_reason": "budget_exhausted",
        }
    step = await reason_next_step(json.dumps(request, ensure_ascii=False, default=str), model)
    output = step.model_dump(mode="json")
    store.append_ledger("reasoning_steps", investigation_id, {
        "step_id": step_id, "round": round_number, "model": model,
        "prompt_version": "reason-v2", "output": output,
        "usage": {"model_calls": 1, "model_tokens_reserved": min(estimated_tokens, 8_000)},
    }, record_id=step_id)
    store.append_ledger("investigation_plans", investigation_id, {
        "round": round_number, "status": "proposed", "next_step": output,
        "capability_snapshot_ids": [item["id"] for item in store.ledger("capability_snapshots", investigation_id)],
    }, record_id=f"plan-{step_id}")
    return output


@activity.defn(name="ingest_evidence")
async def ingest_evidence(request: dict) -> dict:
    """Build immutable evidence and hypothesis ledgers from provider-owned facts."""
    store = _store()
    investigation_id = request["investigation_id"]
    context = request.get("context") or {}
    evidence_ids: list[str] = []
    kinds: set[str] = set()
    before = len(store.ledger("evidence_records", investigation_id))
    candidates: list[tuple[dict, dict]] = []
    for observation in context.get("observations", []):
        payload = observation.get("payload") or {}
        data = payload.get("data") or {}
        kind = str(data.get("kind") or "unknown")
        kinds.add(kind)
        fact_id = "fact-" + hashlib.sha256(
            f"{payload.get('source')}:{payload.get('event_id')}:{kind}".encode()
        ).hexdigest()[:32]
        store.append_ledger("facts", investigation_id, {
            "fact_id": fact_id,
            "statement": f"Provider rule {(data.get('rule') or {}).get('id', 'unknown')} observed {kind}.",
            "source_event_id": payload.get("event_id"), "finding_id": data.get("finding_id"),
            "status": "observed", "limitations": ["An anomaly observation does not establish root cause."],
        }, record_id=fact_id)
        refs = list(data.get("evidence_refs") or []) + list(data.get("artifacts") or [])
        candidates.extend((payload, ref) for ref in refs)
    for provider_run in context.get("provider_runs", []):
        result = provider_run.get("result") or {}
        if result.get("test_verdict") == "failed":
            kinds.add("test_failure")
        provider_payload = {
            "source": (result.get("run_ref") or {}).get("provider_id"),
            "project_id": (result.get("run_ref") or {}).get("project_id"),
            "event_id": None,
        }
        candidates.extend((provider_payload, ref) for ref in (provider_run.get("evidence") or {}).get("items", []))
    for payload, ref in candidates:
        artifact_id = str(ref.get("artifact_id") or "")
        if not artifact_id:
            continue
        evidence_id = "ev-" + hashlib.sha256(
            f"{payload.get('source')}:{artifact_id}:{json.dumps(ref, sort_keys=True)}".encode()
        ).hexdigest()[:32]
        store.append_ledger("evidence_records", investigation_id, {
            "evidence_id": evidence_id, "artifact_id": artifact_id,
            "source_event_id": payload.get("event_id"), "provider_id": payload.get("source"),
            "project_id": payload.get("project_id"), "kind": ref.get("kind"),
            "availability": ref.get("availability", "ready"), "quality": ref.get("quality", "unknown"),
            "original": ref,
        }, record_id=evidence_id)
        evidence_ids.append(evidence_id)
    for kind in sorted(kinds):
        hypothesis_id = "hyp-" + hashlib.sha256(f"{investigation_id}:{kind}".encode()).hexdigest()[:32]
        body = {
            "hypothesis_id": hypothesis_id,
            "statement": f"The observed {kind} has a reproducible game or test cause.",
            "status": "unresolved", "supporting_evidence_ids": sorted(set(evidence_ids)),
            "contradicting_evidence_ids": [], "missing_evidence": ["controlled reproduction"],
            "falsifiable_prediction": "A controlled matching-environment rerun distinguishes reproducible from transient failure.",
        }
        revision_id = "hyprev-" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:32]
        store.append_ledger("hypotheses", investigation_id, body, record_id=revision_id)
        for evidence_id in sorted(set(evidence_ids)):
            relation_id = "rel-" + hashlib.sha256(
                f"{hypothesis_id}:supports:{evidence_id}".encode()
            ).hexdigest()[:32]
            store.append_ledger("evidence_relations", investigation_id, {
                "relation_id": relation_id, "hypothesis_id": hypothesis_id,
                "evidence_id": evidence_id, "relation": "supports_observation",
                "strength": "unassessed",
            }, record_id=relation_id)
    after = len(store.ledger("evidence_records", investigation_id))
    return {"evidence_ids": sorted(set(evidence_ids)), "hypothesis_kinds": sorted(kinds),
            "new_records": max(0, after - before)}


@activity.defn(name="evaluate_report")
async def evaluate_report(request: dict) -> dict:
    store = _store()
    investigation_id = request["investigation_id"]
    report = deterministic_report(store.observations(investigation_id))
    report["hypotheses"] = [item["body"] for item in store.ledger("hypotheses", investigation_id)]
    issues: list[str] = []
    try:
        validate_report(report)
    except Exception as exc:
        issues.append(str(exc))
    if report.get("resolution") == "diagnosed" and not any(
        item.get("status") in {"supported", "confirmed"} for item in report.get("hypotheses", [])
    ):
        issues.append("diagnosed conclusion lacks a supported hypothesis")
    return {"accepted": not issues, "blocking_issues": issues,
            "missing_evidence": report.get("unresolved_questions", []),
            "recommended_action": "downgrade conclusion and report limitations" if issues else None}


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
    try:
        # Reserve both dimensions atomically before creating an external side
        # effect. Reconciliation itself is never blocked later.
        store.consume_budgets(investigation_id, {"real_retests": 1, "tool_reads": 32})
    except RuntimeError as exc:
        return {"terminal": True, "status": "budget_exhausted", "reason": str(exc)}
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
    action = store.action(request["action_id"])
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
    report["evidence_ledger"] = [item["body"] for item in store.ledger("evidence_records", investigation_id)]
    report["hypotheses"] = [item["body"] for item in store.ledger("hypotheses", investigation_id)]
    report["budget"] = store.budget_summary(investigation_id)
    step = request.get("next_step") or {}
    if step.get("reason_summary"):
        report["recommendations"].append(step["reason_summary"])
        report["recommended_actions"].append(step["reason_summary"])
    if step.get("stop_reason") == "budget_exhausted":
        report["resolution"] = "budget_exhausted"
    action_result = request.get("action_result") or {}
    evaluation = request.get("evaluation") or {}
    report["evaluation"] = evaluation
    report["limitations"].extend(evaluation.get("blocking_issues") or [])
    if action_result:
        report["facts"].append({
            "statement": f"Controlled follow-up action ended with {action_result.get('status', 'timeout')}.",
            "action_id": action_result.get("action_id"),
        })
        if action_result.get("status") == "budget_exhausted":
            report["resolution"] = "budget_exhausted"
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
    publisher_id = f"publisher-{os.getpid()}"
    while True:
        did_work = False
        try:
            did_work = await dispatcher.dispatch_once()
        except Exception:
            await asyncio.sleep(1)
        if publisher:
            try:
                did_work = publish_once(store, publisher, publisher_id) or did_work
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
                ingest_evidence, evaluate_report, dispatch_action, query_operation,
                cancel_operation, persist_report,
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
