"""Validated worker ingestion; only the platform API accesses health tables."""
from __future__ import annotations

from datetime import datetime, timezone
import hmac
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.services.device_health import DeviceHealthStore, utcnow

Serial = Annotated[str, Field(min_length=1, max_length=255)]
ShortText = Annotated[str, Field(max_length=300)]


class MonitorSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: Serial
    instance_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    node_instance: str = Field(default="", max_length=64)


class HealthObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["healthy", "recovering", "suspect", "unresponsive", "disconnected", "unauthorized", "booting", "unknown"]
    checked_at: datetime
    reason: str = Field(default="", max_length=1000)
    connection: str = Field(default="", max_length=32)
    checks: dict[ShortText, ShortText] = Field(default_factory=dict, max_length=10)
    focus: str = Field(default="", max_length=500)
    boot_id: str = Field(default="", max_length=100)
    consecutive_failures: int = Field(default=0, ge=0)
    consecutive_successes: int = Field(default=0, ge=0)
    last_success_at: datetime | None = None
    reboot_detected: bool = False


class MonitorReport(MonitorSession):
    sequence: int = Field(gt=0, le=2_000_000_000)
    samples: dict[Serial, HealthObservation] = Field(default_factory=dict, max_length=512)


def create_device_health_router(registry, *, worker_token, require_token=True):
    router = APIRouter(prefix="/api/internal/device-monitor", tags=["internal"])
    store = DeviceHealthStore(registry.database)

    def authorize(request, token):
        if require_token and not worker_token:
            raise HTTPException(503, "LYRA_WORKER_TOKEN is not configured")
        if worker_token and not hmac.compare_digest(token, worker_token):
            raise HTTPException(401, "Unauthorized device monitor")
        node = registry.get(request.node_id)
        if not node or node["status"] not in {"ready", "draining"} or node["expires_at"] < utcnow().isoformat():
            raise HTTPException(409, "Execution node is not active")
        expected = node["capabilities"].get("agent_instance", "")
        if expected and not hmac.compare_digest(expected, request.node_instance):
            raise HTTPException(403, "Device monitor belongs to another node instance")

    def state(request):
        with registry.database.connect() as conn:
            row = conn.execute("SELECT instance_id, sequence FROM device_monitor_nodes WHERE node_id=?", (request.node_id,)).fetchone()
        if not row or row["instance_id"] != request.instance_id:
            raise HTTPException(409, "Device monitor instance was replaced")
        return dict(instance_id=row["instance_id"], sequence=row["sequence"], device_ids=store.owned_devices(request.node_id))

    @router.post("/begin", include_in_schema=False)
    def begin(request: MonitorSession, token: str = Header(default="", alias="X-Lyra-Worker-Token")):
        authorize(request, token)
        store.begin(request.node_id, request.instance_id)
        return state(request)

    @router.post("/state", include_in_schema=False)
    def current(request: MonitorSession, token: str = Header(default="", alias="X-Lyra-Worker-Token")):
        authorize(request, token)
        return state(request)

    @router.post("/report", include_in_schema=False)
    def report(request: MonitorReport, token: str = Header(default="", alias="X-Lyra-Worker-Token")):
        authorize(request, token)
        current_state = state(request)
        if not set(request.samples).issubset(current_state["device_ids"]):
            raise HTTPException(403, "A device is not owned by this node")
        samples = {}
        now = utcnow()
        for serial, observation in request.samples.items():
            sample = observation.model_dump(mode="json")
            checked = observation.checked_at
            age = (now - checked.astimezone(timezone.utc)).total_seconds() if checked.tzinfo else float("inf")
            if age > 20 or age < -5:
                # A delayed old green observation must never become fresh merely
                # because the platform received it after a reconnect.
                sample.update(status="unknown", reason="检查时间已过期或设备节点时钟偏差过大")
            samples[serial] = sample
        accepted = store.publish(request.node_id, request.instance_id, request.sequence, samples)
        if not accepted:
            # Duplicate/reordered delivery is acknowledged without renewing TTL.
            return dict(accepted=False, **state(request))
        return dict(accepted=True, **state(request))

    @router.post("/stop", include_in_schema=False)
    def stop(request: MonitorSession, token: str = Header(default="", alias="X-Lyra-Worker-Token")):
        authorize(request, token)
        state(request)
        store.stop(request.node_id, request.instance_id)
        return dict(stopped=True)

    return router
