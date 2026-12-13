"""Run one interactive Windows recorder independently of API instances."""
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI

from app.config import get_unreal_project_config
from app.runtime_network import replay_bridge_control_plane_url, replay_bridge_gateway_url
from app.services.adb import AdbService
from app.services.input_recording import InputRecordingService
from app.services.device_access import device_mutex
from app.services.recording_control import create_recording_control_router
from app.services.replay_bridge_rpc import RemoteReplayBridgeHub


def create_app():
    worker_token = os.getenv("LYRA_WORKER_TOKEN", "").strip()
    production = os.getenv("LYRA_MODE", "production").strip().lower() == "production"
    if production and (not worker_token or not replay_bridge_gateway_url()):
        raise RuntimeError("Recording gateway requires worker token and a dedicated Replay Bridge gateway")
    artifact_root = Path(os.getenv("LYRA_ARTIFACT_ROOT", "").strip() or Path(__file__).resolve().parents[2] / "data").expanduser().resolve()
    service = InputRecordingService(AdbService(), config=get_unreal_project_config(),
        recording_dir=artifact_root / "recordings", evidence_root=artifact_root / "replay_runs",
        replay_bridge_hub=RemoteReplayBridgeHub(replay_bridge_control_plane_url(), worker_token))

    @asynccontextmanager
    async def lifespan(_app):
        # Input capture belongs to one interactive host, even if a second
        # gateway was accidentally configured with a different artifact path.
        with device_mutex("recording-control-owner", timeout=1):
            try:
                yield
            finally:
                service.shutdown()

    app = FastAPI(title="Recording Control Gateway", lifespan=lifespan)
    app.state.recording_service = service
    app.include_router(create_recording_control_router(service, worker_token=worker_token, require_token=production))

    @app.get("/api/health")
    def health():
        return {"status": "ok", "service": "recording_gateway"}

    return app
