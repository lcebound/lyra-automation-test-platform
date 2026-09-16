from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.adb import AdbService
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.unreal import UnrealProjectService


class DeviceSchedulingUpdate(BaseModel):
    schedulable: bool | None = None
    health_status: Literal["healthy", "degraded", "quarantined", "maintenance"] | None = None
    labels: dict[str, Any] | None = None


class ExecutionNodeStatusUpdate(BaseModel):
    status: Literal["ready", "draining", "offline"]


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
        device = node_registry.update_device_scheduling(
            device_id,
            schedulable=payload.schedulable,
            health_status=payload.health_status,
            labels=payload.labels,
        )
        if device is None:
            raise HTTPException(status_code=404, detail="Execution device not found")
        return device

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
