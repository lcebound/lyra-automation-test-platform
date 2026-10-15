"""Run a real, isolated one-Bot check without changing the platform database."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from app.config import get_unreal_project_config
from app.database import Database
from app.services.execution_queue import ExecutionContext, PersistentExecutionQueue
from app.services.load_testing.environment import local_udp_port_state
from app.services.load_testing.schemas import LoadRunCreate, LoadScenarioCreate, LoadScenarioDefinition
from app.services.load_testing.service import LoadTestingService
from app.services.replay_bridge import ReplayBridgeHub


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge-port", type=int, default=18108)
    parser.add_argument("--server-port", type=int, default=7777)
    parser.add_argument("--behavior", choices=["movement", "autonomous_combat"], default="movement")
    parser.add_argument("--purpose", choices=["connectivity", "behavior_validation"], default="connectivity")
    args = parser.parse_args()
    if local_udp_port_state(f"127.0.0.1:{args.server_port}") != "free":
        raise RuntimeError("Diagnostic server port is occupied; refusing to disturb an existing server")
    config = get_unreal_project_config()
    artifact_root = ROOT / "data" / "load_diagnostics" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    artifact_root.mkdir(parents=True, exist_ok=True)
    database = Database.for_sqlite(artifact_root / "diagnostic.db")
    queue = PersistentExecutionQueue(database)
    hub = ReplayBridgeHub()
    bridge_app = FastAPI()

    @bridge_app.websocket("/api/replay-bridge/ws")
    async def bridge(websocket: WebSocket, device_id: str):
        connection = await hub.attach(device_id, websocket)
        try:
            while True:
                hub.ingest(connection, await websocket.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            hub.detach(connection)

    server = uvicorn.Server(uvicorn.Config(bridge_app, host="127.0.0.1", port=args.bridge_port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="connectivity-bridge", daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("Diagnostic ReplayBridge did not start; verify the bridge port")
        service = LoadTestingService(
            database, queue, artifact_root / "runs",
            default_client_executable=config.windows_client_exe,
            default_server_executable=config.windows_server_exe,
            replay_bridge_hub=hub,
            bridge_ws_url=f"ws://127.0.0.1:{args.bridge_port}/api/replay-bridge/ws",
        )
        definition = LoadScenarioDefinition.model_validate({
            "name": "本机单 Bot 连接诊断", "executor": "unreal_headless",
            "behavior_mode": args.behavior,
            "target": {"server_address": f"127.0.0.1:{args.server_port}", "map_name": config.default_map},
            "actors": [{"weight": 100, "behavior": [
                {"action": "connect", "timeout_seconds": 60},
                {"action": "random_move", "duration_seconds": 1} if args.behavior == "movement" else {"action": "autonomous_combat"},
            ]}],
            "phases": [{"name": "诊断占位", "target_users": 1, "duration_seconds": 1}] if args.purpose == "connectivity" else [
                {"name": "预热", "target_users": 1, "duration_seconds": 20},
                {"name": "加压到 2 人", "target_users": 2, "duration_seconds": 20},
                {"name": "保持 2 人", "target_users": 2, "duration_seconds": 30},
                {"name": "加压到 4 人", "target_users": 4, "duration_seconds": 25},
                {"name": "保持 4 人", "target_users": 4, "duration_seconds": 30},
                {"name": "降载结束", "target_users": 0, "duration_seconds": 8},
            ],
            "safety": {"maximum_users": 4, "bot_start_interval_seconds": 0.1},
            "topology": {"launch_local_servers": True, "room_count": 1,
                         "base_port": args.server_port, "native_bots_per_room": 0},
        })
        scenario = service.create_scenario(LoadScenarioCreate(definition=definition))
        run = service.create_run(LoadRunCreate(scenario_id=scenario["id"], purpose=args.purpose))
        job = queue.claim("diagnostic-worker", {"load_test_run"})
        error = ""
        try:
            report = service.execute_job(job["payload"], ExecutionContext(queue, job["id"], "diagnostic-worker"))
            queue.complete(job["id"], "diagnostic-worker", result=report, fencing_token=job["fencing_token"])
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            queue.fail(job["id"], "diagnostic-worker", error, fencing_token=job["fencing_token"])
        result = service.get_run(run["id"])
        print(json.dumps({
            "run_id": run["id"], "status": result["status"],
            "connection_verified": bool(result["summary"].get("connection_verified")),
            "behavior_verified": result["summary"].get("behavior_verified"),
            "report_path": str(Path(run["artifact_dir"]) / "capacity-report.json"),
            "preflight": result["summary"].get("preflight"), "error": error,
        }, ensure_ascii=False, indent=2))
        return 0 if result["summary"].get("passed") else 1
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        database.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
