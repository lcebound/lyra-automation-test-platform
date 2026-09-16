from __future__ import annotations

from datetime import datetime, timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn
class InvestigationWorkflow:
    def __init__(self) -> None:
        self._commands: list[dict] = []
        self._cancel_requested = False

    @workflow.signal
    async def input(self, command: dict) -> None:
        command_id = command.get("command_id")
        if command_id and all(item.get("command_id") != command_id for item in self._commands):
            self._commands.append(command)

    @workflow.signal
    async def cancel(self, command: dict) -> None:
        self._cancel_requested = True
        await self.input(command)

    @workflow.query
    def state(self) -> dict:
        return {"cancel_requested": self._cancel_requested, "queued_commands": len(self._commands)}

    @workflow.run
    async def run(self, workflow_input: str | dict) -> dict:
        if isinstance(workflow_input, dict):
            investigation_id = str(workflow_input["investigation_id"])
            round_offset = int(workflow_input.get("round_offset", 0))
        else:
            investigation_id = workflow_input
            round_offset = 0
        # Preserve a stable compatibility marker in workflow histories before
        # changing orchestration semantics in future releases.
        workflow.patched("investigation-multiround-v2")
        retryable = RetryPolicy(maximum_attempts=5)
        await workflow.execute_activity(
            "update_projection", {"investigation_id": investigation_id, "status": "discovering", "seq": 1},
            start_to_close_timeout=timedelta(seconds=30), retry_policy=retryable,
        )
        capabilities = await workflow.execute_activity(
            "discover_capabilities", investigation_id,
            start_to_close_timeout=timedelta(seconds=30), retry_policy=retryable,
        )
        context = await workflow.execute_activity(
            "load_context", investigation_id,
            start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
        )
        await workflow.execute_activity(
            "ingest_evidence", {"investigation_id": investigation_id, "context": context},
            start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
        )
        await workflow.execute_activity(
            "update_projection", {"investigation_id": investigation_id, "status": "planning", "seq": 2},
            start_to_close_timeout=timedelta(seconds=30), retry_policy=retryable,
        )
        max_rounds = max(1, min(int((context.get("investigation", {}).get("budget") or {}).get("max_rounds", 4)), 20))
        max_wall_seconds = max(30, int((context.get("investigation", {}).get("budget") or {}).get("max_wall_seconds", 1800)))
        created_at = str(context.get("investigation", {}).get("created_at") or "")
        try:
            workflow_started_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError:
            workflow_started_at = workflow.now()
        next_step: dict = {"kind": "report", "reason_summary": "No investigation round ran."}
        action_result = None
        stopped = False
        final_round = min(max_rounds, round_offset + 8)
        for round_number in range(round_offset + 1, final_round + 1):
            if workflow.now() - workflow_started_at >= timedelta(seconds=max_wall_seconds):
                next_step = {"kind": "report", "reason_summary": "Investigation wall-clock deadline reached."}
                stopped = True
                break
            next_step = await workflow.execute_activity(
                "reason_next_step_activity", {"investigation_id": investigation_id, "round": round_number,
                                               "context": context, "capabilities": capabilities},
                start_to_close_timeout=timedelta(minutes=5), heartbeat_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
            if next_step.get("kind") == "request_input" and not self._cancel_requested:
                try:
                    await workflow.wait_condition(
                        lambda: bool(self._commands) or self._cancel_requested,
                        timeout=timedelta(minutes=5),
                    )
                except TimeoutError:
                    break
                self._commands.clear()
            if self._cancel_requested or next_step.get("kind") in {"report", "request_input"}:
                stopped = True
                break
            if next_step.get("kind") != "experiment":
                # Read-only queries are performed when context is rebuilt; no model-driven
                # arbitrary tool call crosses the policy boundary.
                stopped = True
                break
            action_result = await workflow.execute_activity(
                "dispatch_action", {"investigation_id": investigation_id, "next_step": next_step,
                                    "context": context, "capabilities": capabilities},
                start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
            )
            for _ in range(30):
                if action_result.get("terminal") or self._cancel_requested:
                    break
                await workflow.sleep(timedelta(seconds=10))
                action_result = await workflow.execute_activity(
                    "query_operation", action_result,
                    start_to_close_timeout=timedelta(seconds=30), retry_policy=retryable,
                )
            if self._cancel_requested:
                break
            context = await workflow.execute_activity(
                "load_context", investigation_id,
                start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
            )
            ingested = await workflow.execute_activity(
                "ingest_evidence", {"investigation_id": investigation_id, "context": context,
                                    "action_result": action_result},
                start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
            )
            # A terminal action that yielded no new evidence is the soft stop: another
            # reasoning turn cannot manufacture stronger evidence.
            if action_result.get("terminal") and not ingested.get("new_records"):
                stopped = True
                break
        if self._cancel_requested:
            if action_result and action_result.get("run_ref") and not action_result.get("terminal"):
                action_result = await workflow.execute_activity(
                    "cancel_operation", action_result,
                    start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
                )
            await workflow.execute_activity(
                "persist_report", {"investigation_id": investigation_id, "next_step": next_step,
                                   "action_result": action_result, "final_status": "canceled"},
                start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
            )
            return {"investigation_id": investigation_id, "status": "canceled"}
        if not stopped and final_round < max_rounds:
            workflow.continue_as_new({
                "investigation_id": investigation_id,
                "round_offset": final_round,
                "schema_version": "2",
            })
        evaluation = await workflow.execute_activity(
            "evaluate_report", {"investigation_id": investigation_id, "next_step": next_step,
                                "action_result": action_result},
            start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
        )
        await workflow.execute_activity(
            "persist_report", {"investigation_id": investigation_id, "next_step": next_step,
                               "action_result": action_result, "evaluation": evaluation},
            start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
        )
        return {"investigation_id": investigation_id, "status": "completed"}
