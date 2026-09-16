from __future__ import annotations

from datetime import timedelta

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
    async def run(self, investigation_id: str) -> dict:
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
            "update_projection", {"investigation_id": investigation_id, "status": "planning", "seq": 2},
            start_to_close_timeout=timedelta(seconds=30), retry_policy=retryable,
        )
        next_step = await workflow.execute_activity(
            "reason_next_step_activity", {"investigation_id": investigation_id, "context": context,
                                           "capabilities": capabilities},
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
                pass
        if self._cancel_requested:
            await workflow.execute_activity(
                "persist_report", {"investigation_id": investigation_id, "next_step": next_step,
                                   "action_result": None, "final_status": "canceled"},
                start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
            )
            return {"investigation_id": investigation_id, "status": "canceled"}
        action_result = None
        if next_step.get("kind") == "experiment":
            action_result = await workflow.execute_activity(
                "dispatch_action", {
                    "investigation_id": investigation_id, "next_step": next_step,
                    "context": context, "capabilities": capabilities,
                },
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
        await workflow.execute_activity(
            "persist_report", {"investigation_id": investigation_id, "next_step": next_step,
                               "action_result": action_result},
            start_to_close_timeout=timedelta(minutes=2), retry_policy=retryable,
        )
        return {"investigation_id": investigation_id, "status": "completed"}
