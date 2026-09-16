from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.run_batches import TestRunBatchCreate, TestRunBatchService


def create_run_batch_router(service: TestRunBatchService) -> APIRouter:
    router = APIRouter(prefix="/api/test-run-batches", tags=["test-run-batches"])

    @router.post("/preview")
    def preview_run_batch(payload: TestRunBatchCreate):
        try:
            return service.preview(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("", status_code=201)
    def create_run_batch(payload: TestRunBatchCreate):
        try:
            return service.create(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("")
    def list_run_batches(
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
    ):
        return service.list(page=page, page_size=page_size)

    @router.get("/{batch_id}")
    def get_run_batch(batch_id: str):
        batch = service.get(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="Test run batch not found")
        return batch

    @router.post("/{batch_id}/cancel")
    def cancel_run_batch(batch_id: str):
        batch = service.request_cancel(batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="Test run batch not found")
        return batch

    return router
