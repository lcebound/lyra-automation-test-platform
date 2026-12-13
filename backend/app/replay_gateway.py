"""Single-owner Replay Bridge service. No database or API application factory."""
import os

from fastapi import FastAPI
from app.services.replay_bridge import ReplayBridgeHub
from app.services.replay_bridge_gateway import create_gateway_socket_router
from app.services.replay_bridge_rpc import create_replay_bridge_rpc_router


def create_app():
    hub = ReplayBridgeHub()
    production = os.getenv("LYRA_MODE", "production").lower() == "production"
    worker_token = os.getenv("LYRA_WORKER_TOKEN", "").strip()
    client_token = os.getenv("LYRA_REPLAY_BRIDGE_CLIENT_TOKEN", "").strip()
    if production and (not worker_token or not client_token):
        raise RuntimeError("Replay gateway requires worker and bridge-client tokens in production")
    app = FastAPI(title="Replay Bridge Gateway")
    app.state.bridge = hub
    app.include_router(create_replay_bridge_rpc_router(hub, worker_token=worker_token, require_token=production))
    app.include_router(create_gateway_socket_router(hub, (client_token, os.getenv("LYRA_API_TOKEN", ""), os.getenv("LYRA_ADMIN_TOKEN", ""))))

    @app.get("/api/health")
    def health():
        return {"status": "ok", "service": "replay_gateway"}

    return app
