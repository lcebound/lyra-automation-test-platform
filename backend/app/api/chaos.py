from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field
from typing import Literal


class CleanupAcknowledgement(BaseModel):
    environment_verified: Literal[True]
    note: str = Field(min_length=5, max_length=2000, pattern=r"\S")


class ChaosRunComparison(BaseModel):
    run_ids: list[str] = Field(min_length=2, max_length=20)

from app.services.chaos import (
    ChaosCaseConfig,
    ChaosCaseGenerateRequest,
    compile_chaos_plan,
    generate_chaos_case,
    get_chaos_assertion_template_catalog,
    get_chaos_fault_catalog,
)
from app.services.chaos_run_service import (
    ChaosCampaignCreate,
    ChaosExperimentCopy,
    ChaosExperimentCreate,
    ChaosExperimentRunCreate,
    ChaosExperimentVersionCreate,
    ChaosPreflightRequest,
    ChaosRunCreate,
    ChaosRunService,
)


def create_chaos_router(service: ChaosRunService | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/chaos", tags=["chaos"])

    @router.get("/fault-catalog")
    def fault_catalog():
        return get_chaos_fault_catalog()

    @router.get("/assertion-templates")
    def assertion_templates():
        return get_chaos_assertion_template_catalog()

    @router.post("/plans/preview")
    def preview_plan(payload: ChaosCaseConfig):
        plan = compile_chaos_plan(payload)
        return {"valid": True, "plan": plan.model_dump(mode="json")}

    @router.post("/cases/generate")
    def generate_case(payload: ChaosCaseGenerateRequest):
        try:
            if service is not None:
                case, plan, recording = service.generate_case(payload)
            else:
                case = generate_chaos_case(payload)
                plan = compile_chaos_plan(case)
                recording = None
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "case": case.model_dump(mode="json"),
            "plan": plan.model_dump(mode="json"),
            "recording": recording,
        }

    if service is not None:
        @router.post("/preflight")
        def preflight(payload: ChaosPreflightRequest):
            try:
                return service.preflight(payload)
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @router.post("/experiments", status_code=201)
        def create_experiment(payload: ChaosExperimentCreate):
            try:
                return service.create_experiment(payload)
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @router.get("/experiments")
        def list_experiments(
            limit: int = Query(default=50, ge=1, le=100),
            query: str = Query(default="", max_length=200),
            tag: str = Query(default="", max_length=64),
            owner: str = Query(default="", max_length=255),
        ):
            return service.list_experiments(limit, query, tag, owner)

        @router.get("/experiments/{experiment_id}")
        def get_experiment(experiment_id: str, version: int | None = Query(default=None, ge=1)):
            result = service.get_experiment(experiment_id, version)
            if result is None:
                raise HTTPException(status_code=404, detail="Chaos experiment not found")
            return result

        @router.get("/experiments/{experiment_id}/versions")
        def list_experiment_versions(experiment_id: str):
            try:
                return service.list_experiment_versions(experiment_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos experiment not found") from exc

        @router.post("/experiments/{experiment_id}/versions", status_code=201)
        def create_experiment_version(experiment_id: str, payload: ChaosExperimentVersionCreate):
            try:
                return service.create_experiment_version(experiment_id, payload)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos experiment not found") from exc
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @router.post("/experiments/{experiment_id}/copy", status_code=201)
        def copy_experiment(experiment_id: str, payload: ChaosExperimentCopy):
            try:
                return service.copy_experiment(experiment_id, payload)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos experiment not found") from exc

        @router.post("/experiments/{experiment_id}/runs", status_code=202)
        def create_experiment_run(experiment_id: str, payload: ChaosExperimentRunCreate):
            try:
                return service.create_experiment_run(experiment_id, payload)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos experiment not found") from exc

        @router.get("/recordings/{recording_id}/timeline")
        def recording_timeline(recording_id: str):
            try:
                return service.recording_timeline(recording_id)
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @router.post("/runs", status_code=202)
        def create_run(payload: ChaosRunCreate):
            return service.create_run(payload)

        @router.post("/campaigns", status_code=202)
        def create_campaign(payload: ChaosCampaignCreate):
            try:
                return service.create_campaign(payload)
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @router.get("/campaigns/{campaign_id}")
        def campaign_report(campaign_id: str):
            try:
                return service.campaign_report(campaign_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos campaign not found") from exc

        @router.get("/runs")
        def list_runs(
            limit: int = Query(default=50, ge=1, le=100),
            status: str = Query(default="", max_length=64),
            experiment_id: str = Query(default="", max_length=255),
            campaign_id: str = Query(default="", max_length=255),
            variant_name: str = Query(default="", max_length=255),
        ):
            return service.list_runs(limit, status, experiment_id, campaign_id, variant_name)

        @router.post("/runs/compare")
        def compare_runs(payload: ChaosRunComparison):
            try:
                return service.compare_runs(payload.run_ids)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=f"Chaos run not found: {exc.args[0]}") from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @router.get("/recovery-records")
        def recovery_records(state: str = Query(default="", max_length=64)):
            return service.list_recovery_records(state)

        @router.get("/runs/{run_id}")
        def get_run(run_id: str):
            run = service.get_run(run_id)
            if run is None:
                raise HTTPException(status_code=404, detail="Chaos run not found")
            return run

        @router.get("/runs/{run_id}/junit")
        def junit_report(run_id: str):
            try:
                content = service.junit_xml(run_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos run not found") from exc
            return Response(content=content, media_type="application/xml", headers={
                "Content-Disposition": f'attachment; filename="chaos-{run_id}.xml"'
            })

        @router.post("/runs/{run_id}/cancel")
        def cancel_run(run_id: str):
            run = service.request_cancel(run_id)
            if run is None:
                raise HTTPException(status_code=404, detail="Chaos run not found")
            return run

        @router.get("/runs/{run_id}/observations")
        def observations(run_id: str, offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=500)):
            try:
                return service.observations(run_id, offset, limit)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos run not found") from exc

        @router.post("/runs/{run_id}/acknowledge-cleanup")
        def acknowledge_cleanup(run_id: str, payload: CleanupAcknowledgement):
            try:
                return service.acknowledge_cleanup(run_id, payload.note)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Chaos run not found") from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router
