from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.performance_fault_service import PerformanceFaultRunCreate, PerformanceFaultService


def create_performance_fault_router(service: PerformanceFaultService) -> APIRouter:
    router = APIRouter(prefix="/api/performance-faults", tags=["performance-faults"])

    @router.post("/runs", status_code=202)
    def create_run(payload: PerformanceFaultRunCreate):
        try:
            return service.create_run(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/runs")
    def list_runs(limit: int = Query(default=50, ge=1, le=100)):
        return service.list_runs(limit)

    @router.get("/runs/{run_id}")
    def get_run(run_id: str):
        run = service.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Performance fault run not found")
        return run

    return router
