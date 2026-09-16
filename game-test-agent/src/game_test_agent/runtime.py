from __future__ import annotations

import asyncio
from typing import Protocol

from game_test_agent.reasoning import deterministic_report
from game_test_agent.reports import validate_report
from game_test_agent.storage import AgentStore


class WorkflowBackend(Protocol):
    async def start(self, workflow_id: str, investigation_id: str) -> None: ...
    async def signal(self, workflow_id: str, signal_name: str, payload: dict) -> None: ...


class LocalWorkflowBackend:
    """Explicit development fallback; production uses TemporalWorkflowBackend."""
    def __init__(self, store: AgentStore) -> None:
        self.store = store
        self.started: set[str] = set()

    async def start(self, workflow_id: str, investigation_id: str) -> None:
        if workflow_id in self.started:
            return
        self.started.add(workflow_id)
        self.store.transition(investigation_id, "analyzing", 1)
        body = deterministic_report(self.store.observations(investigation_id))
        validate_report(body)
        self.store.publish_report(investigation_id, body, completed=True)

    async def signal(self, workflow_id: str, signal_name: str, payload: dict) -> None:
        if signal_name == "cancel":
            investigation_id = workflow_id.split("/", 1)[-1]
            self.store.transition(investigation_id, "canceled", 10_000)


class TemporalWorkflowBackend:
    def __init__(self, client, task_queue: str) -> None:
        self.client = client
        self.task_queue = task_queue

    async def start(self, workflow_id: str, investigation_id: str) -> None:
        from temporalio.client import WorkflowAlreadyStartedError
        from game_test_agent.workflows import InvestigationWorkflow
        try:
            await self.client.start_workflow(
                InvestigationWorkflow.run, investigation_id, id=workflow_id, task_queue=self.task_queue,
            )
        except WorkflowAlreadyStartedError:
            return

    async def signal(self, workflow_id: str, signal_name: str, payload: dict) -> None:
        await self.client.get_workflow_handle(workflow_id).signal(signal_name, payload)


class Dispatcher:
    def __init__(self, store: AgentStore, backend: WorkflowBackend) -> None:
        self.store = store
        self.backend = backend

    async def dispatch_once(self) -> bool:
        start = self.store.pending_start()
        if start:
            try:
                await self.backend.start(start["workflow_id"], start["investigation_id"])
                self.store.mark_start(start["id"], started=True)
            except Exception as exc:
                self.store.mark_start(start["id"], started=False, error=str(exc))
                raise
            return True
        command = self.store.pending_command()
        if command:
            investigation = self.store.get(command["investigation_id"])
            try:
                await self.backend.signal(investigation["workflow_id"], command["kind"], {
                    "command_id": command["command_id"], **command["payload"],
                })
                self.store.mark_command(command["id"], sent=True)
            except Exception as exc:
                self.store.mark_command(command["id"], sent=False, error=str(exc))
                raise
            return True
        return False

    async def drain(self) -> None:
        while await self.dispatch_once():
            await asyncio.sleep(0)
