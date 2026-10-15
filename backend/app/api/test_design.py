from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query
from typing import Any

from LyraTestAgent.tools.llm_client import LlmClientError, LlmConfigurationError, LlmHttpError, probe_llm_config

from app.services.test_design.orchestrator import TestDesignOrchestrator
from app.services.test_design.schemas import (
    AutomationTaskCreate,
    CaseBatchReview,
    ConfirmationSubmit,
    TestDesignCaseUpdate,
    TestDesignJobCreate,
)


def create_test_design_router(service: TestDesignOrchestrator) -> APIRouter:
    router = APIRouter(prefix="/api/test-design", tags=["test-design"])

    @router.post("/llm/preflight")
    def preflight_llm(payload: dict[str, Any] = Body(...)):
        try:
            return probe_llm_config(payload)
        except LlmConfigurationError as exc:
            raise HTTPException(status_code=400, detail=f"配置错误：{exc}") from exc
        except LlmHttpError as exc:
            category = "authentication" if exc.status in {401, 403} else "model_or_parameters" if exc.status == 400 else "provider"
            raise HTTPException(status_code=400, detail=f"{category}：{exc}") from exc
        except LlmClientError as exc:
            raise HTTPException(status_code=400, detail=f"连接或响应错误：{exc}") from exc

    @router.post("/jobs", status_code=202)
    def create_job(payload: TestDesignJobCreate):
        try:
            return service.create_job(payload)
        except (ValueError, LlmConfigurationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/jobs")
    def list_jobs(limit: int = Query(default=50, ge=1, le=100)):
        return service.list_jobs(limit)

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str):
        result = service.get_job(job_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Test design job not found")
        return result

    @router.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        result = service.cancel(job_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Test design job not found")
        return result

    @router.post("/jobs/{job_id}/retry-partial", status_code=202)
    def retry_partial(job_id: str, payload: dict[str, Any] = Body(...)):
        try:
            return service.retry_partial(job_id, dict(payload.get("llm") or {}))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Test design job not found") from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/jobs/{job_id}/confirmations")
    def get_confirmations(job_id: str):
        result = service.get_job(job_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Test design job not found")
        questions = result.get("result", {}).get("requirement_review", {}).get("questions", [])
        return [item for item in questions if isinstance(item, dict) and item.get("blocking", False)]

    @router.post("/jobs/{job_id}/confirmations", status_code=202)
    def submit_confirmations(job_id: str, payload: ConfirmationSubmit):
        try:
            return service.submit_confirmations(job_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Test design job not found") from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/jobs/{job_id}/blocks")
    def get_blocks(job_id: str):
        return _job_resource(service.blocks, job_id)

    @router.get("/jobs/{job_id}/units")
    def get_units(job_id: str):
        return _job_resource(service.units, job_id)

    @router.get("/jobs/{job_id}/cases")
    def get_cases(job_id: str):
        return _job_resource(service.cases, job_id)

    @router.get("/jobs/{job_id}/coverage")
    def get_coverage(job_id: str):
        return _job_resource(service.coverage, job_id)

    @router.patch("/cases/{case_id}")
    def update_case(case_id: str, payload: TestDesignCaseUpdate):
        try:
            return service.update_case(case_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Test design case not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/cases/batch-review")
    def batch_review(payload: CaseBatchReview):
        try:
            return service.batch_review(payload.case_ids, payload.decision, payload.comment)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Test design case not found: {exc.args[0]}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/cases/{case_id}/route")
    def route_case(case_id: str):
        try:
            return service.route_case(case_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Test design case not found") from exc

    @router.post("/cases/{case_id}/create-automation-task", status_code=201)
    def create_automation_task(case_id: str, payload: AutomationTaskCreate):
        try:
            return service.create_automation_task(case_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Test design case not found") from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router


def _job_resource(call, job_id: str):
    try:
        return call(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Test design job not found") from exc
