"""Single-owner recording control; replay execution stays in its local worker."""
from __future__ import annotations

from contextlib import contextmanager
import hmac
import json
import os
import threading
import urllib.error
import urllib.request
from urllib.parse import urlparse
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.services.input_recording import (
    RecordingStartCreate, RecordingStopCreate, RecordingTimelineUpdate, RecordingRecompileCreate,
)


class RecordingControlRequest(BaseModel):
    operation: Literal["start", "stop", "status", "get_recording", "delete_recording", "update_timeline", "recompile", "list_profiles"]
    recording_id: str | None = Field(default=None, min_length=1, max_length=255)
    payload: dict = Field(default_factory=dict)


class RecordingController:
    def __init__(self, service):
        self.service = service
        self._guard = threading.Lock()
        self._start_guard = threading.Lock()
        self._locks = {}

    @contextmanager
    def _recording_lock(self, recording_id):
        with self._guard:
            lock, count = self._locks.get(recording_id, (threading.Lock(), 0))
            self._locks[recording_id] = (lock, count + 1)
        try:
            with lock:
                yield
        finally:
            with self._guard:
                current, count = self._locks[recording_id]
                if count == 1:
                    del self._locks[recording_id]
                else:
                    self._locks[recording_id] = (current, count - 1)

    def execute(self, request):
        operation, recording_id = request.operation, request.recording_id
        if operation == "status":
            return self.service.status()
        if operation == "list_profiles":
            return self.service.list_profiles()
        if operation == "start":
            with self._start_guard:
                if any(item.get("status") == "recording" for item in self.service.status()):
                    raise ValueError("This recording host already has an active recording")
                return self.service.start(RecordingStartCreate.model_validate(request.payload))
        if not recording_id:
            raise ValueError("recording_id is required")
        # Validate identifiers before touching files or constructing paths.
        self.service.recording_path(recording_id)
        with self._recording_lock(recording_id):
            if operation == "stop":
                return self.service.stop(recording_id, RecordingStopCreate.model_validate(request.payload))
            if operation == "update_timeline":
                return self.service.update_timeline(recording_id, RecordingTimelineUpdate.model_validate(request.payload))
            if operation == "recompile":
                return self.service.recompile(recording_id, RecordingRecompileCreate.model_validate(request.payload))
            if operation == "get_recording":
                return self.service.get_recording(recording_id)
            if operation == "delete_recording":
                return self.service.delete_recording(recording_id)
        raise ValueError("Unsupported recording control operation")


def create_recording_control_router(service, *, worker_token, require_token=True):
    if require_token and not worker_token:
        raise RuntimeError("Recording control requires LYRA_WORKER_TOKEN")
    router = APIRouter(prefix="/api/internal/recording")
    controller = RecordingController(service)

    @router.post("/rpc", include_in_schema=False)
    def rpc(request: RecordingControlRequest, supplied: str = Header(default="", alias="X-Lyra-Worker-Token")):
        if worker_token and not hmac.compare_digest(supplied, worker_token):
            raise HTTPException(status_code=401, detail="Unauthorized recording controller")
        try:
            return {"result": controller.execute(request)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Recording not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router


def recording_gateway_url():
    configured = os.getenv("LYRA_RECORDING_GATEWAY_URL", "").strip().rstrip("/")
    if not configured:
        return ""
    parsed = urlparse(configured)
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise ValueError("Recording gateway must be an absolute http(s) URL without credentials, query or fragment")
    return configured


class RemoteRecordingControl:
    def __init__(self, local_service, url, worker_token, *, opener=urllib.request.urlopen):
        self.local_service, self.url, self.worker_token = local_service, url.rstrip("/"), worker_token
        self._opener = opener

    def _rpc(self, operation, recording_id=None, payload=None):
        request = urllib.request.Request(self.url + "/api/internal/recording/rpc",
            data=json.dumps(dict(operation=operation, recording_id=recording_id,
                payload=payload.model_dump(mode="json") if payload is not None else {})).encode(),
            headers={"Content-Type": "application/json", "X-Lyra-Worker-Token": self.worker_token}, method="POST")
        try:
            with self._opener(request, timeout=180 if operation in {"start", "stop"} else 15) as response:
                body = response.read(16 * 1024 * 1024 + 1)
            if len(body) > 16 * 1024 * 1024:
                raise ValueError("Recording gateway response is too large")
            result = json.loads(body)
            if not isinstance(result, dict) or "result" not in result:
                raise ValueError("Invalid recording gateway response")
            return result["result"]
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise KeyError(recording_id) from exc
            if exc.code == 409:
                try:
                    detail = json.loads(exc.read(65536)).get("detail", "Recording control conflict")
                except (ValueError, AttributeError):
                    detail = "Recording control conflict"
                raise ValueError(str(detail)) from exc
            raise RuntimeError(f"Recording control returned HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise RuntimeError("Recording control is unavailable or returned an invalid response") from exc

    def start(self, payload):
        return self._rpc("start", payload=payload)

    def stop(self, session_id, payload):
        return self._rpc("stop", session_id, payload)

    def status(self):
        return self._rpc("status")

    def get_recording(self, recording_id):
        return self._rpc("get_recording", recording_id)

    def delete_recording(self, recording_id):
        return self._rpc("delete_recording", recording_id)

    def update_timeline(self, recording_id, payload):
        return self._rpc("update_timeline", recording_id, payload)

    def recompile(self, recording_id, payload):
        return self._rpc("recompile", recording_id, payload)

    def list_profiles(self):
        return self._rpc("list_profiles")

    def __getattr__(self, name):
        # replay_android / replay_windows / preflight stay in the device-bound
        # worker and keep that worker's gateway/token/resource checks.
        return getattr(self.local_service, name)


def recording_control_for_process(local_service):
    url = recording_gateway_url()
    role = os.getenv("LYRA_PROCESS_ROLE", "api").strip().lower()
    if not url or role != "api":
        return local_service
    return RemoteRecordingControl(local_service, url, os.getenv("LYRA_WORKER_TOKEN", ""))
