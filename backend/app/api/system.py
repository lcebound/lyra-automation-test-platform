from __future__ import annotations

from typing import Any, Literal
import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.services.adb import AdbService
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.unreal import UnrealProjectService
from app.services.central_scheduler import CentralScheduler
from app.services.execution_queue import PersistentExecutionQueue


class DeviceSchedulingUpdate(BaseModel):
    schedulable: bool | None = None
    health_status: Literal["healthy", "degraded", "quarantined", "maintenance"] | None = None
    labels: dict[str, Any] | None = None


class ExecutionNodeStatusUpdate(BaseModel):
    status: Literal["ready", "draining", "offline"]


class DeviceOwnershipTransfer(BaseModel):
    destination_node_id: str


class EnvironmentCleanupConfirmation(BaseModel):
    node_id: str
    evidence: str = Field(min_length=10, max_length=4000)


def create_system_router(
    adb_service: AdbService,
    unreal_service: UnrealProjectService,
    node_registry: ExecutionNodeRegistry | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["system"])

    @router.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/devices")
    def list_devices():
        if node_registry is not None:
            registered = node_registry.list_devices()
            if registered:
                return registered
        return adb_service.list_devices()

    @router.get("/execution/nodes")
    def list_execution_nodes():
        return node_registry.list_nodes() if node_registry is not None else []

    @router.get("/devices/events")
    async def device_events(request: Request):
        if node_registry is None:
            raise HTTPException(status_code=503, detail="Device registry is unavailable")

        async def snapshots():
            previous = None
            while not await request.is_disconnected():
                devices = await run_in_threadpool(node_registry.list_devices)
                payload = json.dumps(devices, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if payload != previous:
                    yield f"event: devices\ndata: {payload}\n\n"
                    previous = payload
                else:
                    yield ": keepalive\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(snapshots(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @router.patch("/execution/nodes/{node_id}")
    def update_execution_node(node_id: str, payload: ExecutionNodeStatusUpdate):
        if node_registry is None:
            raise HTTPException(status_code=503, detail="Execution node registry is unavailable")
        try:
            node = node_registry.update_node_status(node_id, payload.status)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if node is None:
            raise HTTPException(status_code=404, detail="Execution node not found")
        return node

    @router.patch("/execution/devices/{device_id}")
    def update_device_scheduling(device_id: str, payload: DeviceSchedulingUpdate):
        if node_registry is None:
            raise HTTPException(status_code=503, detail="Execution node registry is unavailable")
        try:
            device = node_registry.update_device_scheduling(
                device_id,
                schedulable=payload.schedulable,
                health_status=payload.health_status,
                labels=payload.labels,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if device is None:
            raise HTTPException(status_code=404, detail="Execution device not found")
        return device

    @router.post("/execution/devices/{device_id}/transfer")
    def transfer_device(device_id: str, payload: DeviceOwnershipTransfer):
        if node_registry is None:
            raise HTTPException(status_code=503, detail="Execution node registry is unavailable")
        try:
            return node_registry.request_device_transfer(device_id, payload.destination_node_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/execution/devices/{device_id}/transfer")
    def device_transfer_status(device_id: str):
        if node_registry is None:
            raise HTTPException(status_code=503, detail="Execution node registry is unavailable")
        with node_registry.database.connect() as conn:
            row = conn.execute("SELECT * FROM device_ownership_transfers WHERE device_id = ?", (device_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No device transfer exists")
        return dict(row)

    @router.post("/execution/jobs/{job_id}/confirm-environment-cleanup")
    def confirm_environment_cleanup(job_id: str, payload: EnvironmentCleanupConfirmation):
        if node_registry is None:
            raise HTTPException(status_code=503, detail="Execution node registry is unavailable")
        try:
            return CentralScheduler(PersistentExecutionQueue(node_registry.database)).acknowledge_environment_cleanup(job_id, payload.node_id, payload.evidence)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/project")
    def get_project():
        return unreal_service.inspect()

    @router.get("/project/android-build-command")
    def get_android_build_command():
        return unreal_service.android_build_command()

    @router.get("/project/maps")
    def list_project_maps():
        return unreal_service.list_maps()

    return router
