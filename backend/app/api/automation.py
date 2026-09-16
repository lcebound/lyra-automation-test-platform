from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.services.automation import (
    AutomationMatrixRunCreate,
    AutomationRunCreate,
    AutomationService,
    BuildGraphRunCreate,
    EditorMatrixRunCreate,
)


def create_automation_router(service: AutomationService) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["automation"])

    @router.get("/automation/suites")
    def list_suites():
        return service.list_suites()

    @router.get("/automation/targets")
    def list_targets():
        return service.list_targets()

    @router.post("/automation/runs")
    def create_run(payload: AutomationRunCreate):
        try:
            return service.create_run(payload)
        except KeyError:
            raise HTTPException(status_code=404, detail="Automation suite not found")

    @router.post("/automation/matrix-runs")
    def create_matrix_runs(payload: AutomationMatrixRunCreate):
        try:
            return service.create_matrix_runs(payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Automation target or suite not found: {exc}")

    @router.post("/automation/editor-matrix-runs")
    def create_editor_matrix_runs(payload: EditorMatrixRunCreate):
        try:
            return service.create_editor_matrix_runs(payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Editor automation target or suite not found: {exc}")

    @router.get("/automation/runs")
    def list_runs():
        return service.list_runs()

    @router.get("/automation/runs/{run_id}")
    def get_run(run_id: str):
        run = service.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Automation run not found")
        return run

    @router.get("/automation/validate-filter")
    def validate_filter(run_test: str, map_name: str | None = None):
        return service.validate_run_filter(run_test, map_name)

    @router.post("/buildgraph/runs")
    def create_buildgraph_run(payload: BuildGraphRunCreate):
        try:
            return service.create_buildgraph_run(payload)
        except KeyError:
            raise HTTPException(status_code=404, detail="Automation target not found")

    @router.get("/buildgraph/runs")
    def list_buildgraph_runs():
        return service.list_buildgraph_runs()

    return router
