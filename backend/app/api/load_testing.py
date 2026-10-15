from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.load_testing.schemas import (
    LoadMetricBatch,
    LoadNodeHeartbeat,
    LoadNodeRegister,
    LoadRunCreate,
    LoadScenarioCreate,
    LoadScenarioDefinition,
    LoadShardComplete,
    LoadShardStart,
)
from app.services.load_testing.service import LoadTestingService


def create_load_testing_router(service: LoadTestingService) -> APIRouter:
    router = APIRouter(prefix="/api/load-testing", tags=["load-testing"])

    @router.post("/environment")
    def environment_status(payload: LoadScenarioDefinition):
        try:
            return service.environment_status(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/scenarios/validate")
    def validate_scenario(payload: LoadScenarioDefinition):
        try:
            return service.validate_scenario(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/scenarios", status_code=201)
    def create_scenario(payload: LoadScenarioCreate):
        try:
            return service.create_scenario(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/scenarios")
    def list_scenarios(limit: int = Query(default=100, ge=1, le=200)):
        return service.list_scenarios(limit)

    @router.get("/scenarios/{scenario_id}")
    def get_scenario(scenario_id: str):
        scenario = service.get_scenario(scenario_id)
        if scenario is None:
            raise HTTPException(status_code=404, detail="Load scenario not found")
        return scenario

    @router.get("/runs/preview/{scenario_id}")
    def preview_run(scenario_id: str):
        try:
            return service.preview_run(scenario_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/runs", status_code=202)
    def create_run(payload: LoadRunCreate):
        try:
            return service.create_run(payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/runs")
    def list_runs(limit: int = Query(default=50, ge=1, le=200)):
        return service.list_runs(limit)

    @router.get("/runs/{run_id}")
    def get_run(run_id: str):
        run = service.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Load test run not found")
        return run

    @router.post("/runs/{run_id}/cancel")
    def cancel_run(run_id: str):
        run = service.request_cancel(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Load test run not found")
        return run

    @router.get("/runs/{run_id}/metrics")
    def run_metrics(run_id: str, limit: int = Query(default=1000, ge=1, le=5000)):
        if service.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="Load test run not found")
        return service.metric_windows(run_id, limit)

    @router.get("/runs/{run_id}/report")
    def run_report(run_id: str):
        run = service.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Load test run not found")
        if not run.get("summary") and run["status"] in {"failed", "canceled"}:
            return {
                "official": False, "passed": False, "error": run.get("error") or "",
                "message": "历史执行已结束，未保存容量报告；请查看错误和已有指标。",
            }
        return run.get("summary") or {
            "official": False,
            "message": "Capacity report is not available until execution finishes.",
        }

    return router


def create_load_node_router(service: LoadTestingService) -> APIRouter:
    router = APIRouter(prefix="/api/load-nodes", tags=["load-nodes"])

    @router.post("/register")
    def register_node(payload: LoadNodeRegister):
        try:
            return service.register_node(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("")
    def list_nodes():
        return service.list_nodes()

    @router.post("/{node_id}/heartbeat")
    def heartbeat_node(node_id: str, payload: LoadNodeHeartbeat):
        try:
            node = service.heartbeat_node(node_id, payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if node is None:
            raise HTTPException(status_code=404, detail="Load node not found")
        return node

    @router.get("/{node_id}/assignments")
    def assignments(node_id: str):
        if service.get_node(node_id) is None:
            raise HTTPException(status_code=404, detail="Load node not found")
        return service.list_node_assignments(node_id)

    @router.post("/runs/{run_id}/shards/{shard_id}/metrics", status_code=202)
    def ingest_metrics(run_id: str, shard_id: str, payload: LoadMetricBatch):
        try:
            return service.ingest_metric(run_id, shard_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/runs/{run_id}/shards/{shard_id}/start")
    def start_shard(run_id: str, shard_id: str, payload: LoadShardStart):
        try:
            return service.start_shard(run_id, shard_id, payload.assignment_token)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/runs/{run_id}/shards/{shard_id}/complete")
    def complete_shard(run_id: str, shard_id: str, payload: LoadShardComplete):
        try:
            return service.complete_shard(run_id, shard_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router
