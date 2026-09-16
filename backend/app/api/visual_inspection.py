from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.visual_inspection import (
    BaselineCreate,
    BaselineFromInspectionCreate,
    BaselineReview,
    InspectionCreate,
    InspectionReview,
    VisualInspectionService,
)


def create_visual_inspection_router(service: VisualInspectionService) -> APIRouter:
    router = APIRouter(prefix="/api/visual", tags=["visual-inspection"])

    @router.post("/inspections", status_code=202)
    def submit_inspection(payload: InspectionCreate, background: bool = Query(default=True)):
        try:
            return service.submit(payload, background=background)
        except (ValueError, FileNotFoundError, IsADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/inspections")
    def list_inspections(
        run_id: str = "", visual_status: str = "", page: int = Query(default=1, ge=1),
        page_size: int = Query(default=50, ge=1, le=100),
    ):
        return service.list(run_id=run_id, status=visual_status, page=page, page_size=page_size)

    @router.get("/inspections/{inspection_id}")
    def get_inspection(inspection_id: str):
        result = service.get(inspection_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Visual inspection not found")
        return result

    @router.post("/inspections/{inspection_id}/review")
    def review_inspection(inspection_id: str, payload: InspectionReview):
        result = service.review(inspection_id, payload)
        if result is None:
            raise HTTPException(status_code=404, detail="Visual inspection not found")
        return result

    @router.post("/inspections/{inspection_id}/baseline-candidates", status_code=201)
    def create_baseline_from_inspection(inspection_id: str, payload: BaselineFromInspectionCreate):
        try:
            result = service.create_baseline_from_inspection(inspection_id, payload)
        except (ValueError, FileNotFoundError, IsADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=404, detail="Visual inspection not found")
        return result

    @router.get("/runs/{run_id}/summary")
    def run_visual_summary(run_id: str):
        return service.run_summary(run_id)

    @router.post("/baselines", status_code=201)
    def create_baseline(payload: BaselineCreate):
        try:
            return service.create_baseline(payload)
        except (ValueError, FileNotFoundError, IsADirectoryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/baselines")
    def list_baselines(
        case_id: str = "", checkpoint_id: str = "", status: str = "",
        page: int = Query(default=1, ge=1), page_size: int = Query(default=50, ge=1, le=100),
    ):
        return service.list_baselines(case_id=case_id, checkpoint_id=checkpoint_id, status=status,
                                      page=page, page_size=page_size)

    @router.get("/baselines/{baseline_id}")
    def get_baseline(baseline_id: str):
        result = service.get_baseline(baseline_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Visual baseline not found")
        return result

    @router.post("/baselines/{baseline_id}/approve")
    def approve_baseline(baseline_id: str, payload: BaselineReview):
        result = service.approve_baseline(baseline_id, payload)
        if result is None:
            raise HTTPException(status_code=404, detail="Visual baseline not found")
        return result

    @router.post("/baselines/{baseline_id}/retire")
    def retire_baseline(baseline_id: str, payload: BaselineReview):
        result = service.retire_baseline(baseline_id, payload)
        if result is None:
            raise HTTPException(status_code=404, detail="Visual baseline not found")
        return result

    return router
