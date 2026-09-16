from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response

from app.security import supplied_api_token
from app.services.integrations.auth import (
    IntegrationAuth,
    IntegrationAuthError,
    IntegrationPrincipal,
)
from app.services.integrations.capabilities import IntegrationCapabilities
from app.services.integrations.evidence import IntegrationEvidenceService
from app.services.integrations.run_facade import IntegrationError, IntegrationRunFacade
from app.services.integrations.schemas import RunComparisonRequest, RunSubmit
from app.services.integrations.report_consumer import InvestigationReportStore


def create_integration_router(
    auth: IntegrationAuth,
    capabilities: IntegrationCapabilities,
    runs: IntegrationRunFacade,
    evidence: IntegrationEvidenceService,
    reports: InvestigationReportStore,
) -> APIRouter:
    router = APIRouter(prefix="/api/integrations/v1", tags=["game-test-integration"])

    def authorize(request: Request, scope: str) -> IntegrationPrincipal:
        token = supplied_api_token(
            request.headers.get("x-lyra-token", ""),
            request.headers.get("authorization", ""),
        )
        principal = auth.authenticate(token)
        if scope not in principal.scopes:
            raise IntegrationError(
                "PERMISSION_DENIED",
                f"The service identity lacks required scope: {scope}",
                status_code=403,
            )
        return principal

    def project_access(principal: IntegrationPrincipal, project_id: str) -> None:
        if not principal.permits_project(project_id):
            raise IntegrationError(
                "PERMISSION_DENIED", "The service identity cannot access this project", status_code=403
            )

    @router.get("/capabilities")
    def list_capabilities(request: Request, project_id: str = Query(min_length=1, max_length=128)):
        principal = authorize(request, "tests:read")
        project_access(principal, project_id)
        return capabilities.list_capabilities(project_id)

    @router.get("/tests")
    def search_tests(
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
        query: str = Query(default="", max_length=512),
        target_kind: str | None = Query(default=None),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=50, ge=1, le=100),
    ):
        principal = authorize(request, "tests:read")
        project_access(principal, project_id)
        return capabilities.search_tests(
            query=query, target_kind=target_kind, page=page, page_size=page_size
        )

    @router.get("/targets")
    def list_targets(request: Request, project_id: str = Query(min_length=1, max_length=128)):
        principal = authorize(request, "tests:read")
        project_access(principal, project_id)
        return capabilities.list_targets()

    @router.post("/runs", status_code=202)
    def submit_run(request: Request, payload: RunSubmit):
        principal = authorize(request, "runs:submit")
        return runs.submit(payload, principal)

    @router.get("/runs/by-action/{action_id}")
    def find_run_by_action(
        action_id: str,
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
    ):
        principal = authorize(request, "runs:read")
        return runs.find_by_action(action_id, project_id, principal)

    @router.get("/runs/{external_run_id}")
    def get_run(
        external_run_id: str,
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
    ):
        principal = authorize(request, "runs:read")
        return runs.get(external_run_id, project_id, principal)

    @router.post("/runs/{external_run_id}/cancel")
    def cancel_run(
        external_run_id: str,
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
    ):
        principal = authorize(request, "runs:cancel:own")
        return runs.cancel(external_run_id, project_id, principal)

    @router.get("/runs/{external_run_id}/evidence")
    def list_evidence(
        external_run_id: str,
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
    ):
        principal = authorize(request, "evidence:read")
        return evidence.list(external_run_id, project_id, principal)

    @router.get("/artifacts/{artifact_id}/content")
    def read_evidence(
        artifact_id: str,
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=1024 * 1024, ge=1, le=4 * 1024 * 1024),
    ):
        principal = authorize(request, "evidence:read")
        content, metadata = evidence.read(
            artifact_id, project_id, principal, offset=offset, limit=limit
        )
        return Response(
            content=content,
            media_type=metadata["mime_type"],
            headers={
                "ETag": f'"sha256:{metadata["sha256"]}"',
                "X-Artifact-Size": str(metadata["size_bytes"]),
                "X-Content-Offset": str(metadata["offset"]),
                "X-Returned-Bytes": str(metadata["returned_bytes"]),
            },
        )

    @router.post("/comparisons")
    def compare_runs(request: Request, payload: RunComparisonRequest):
        principal = authorize(request, "runs:read")
        return runs.compare(payload, principal)

    @router.get("/investigations")
    def list_investigations(
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
        limit: int = Query(default=50, ge=1, le=100),
    ):
        principal = authorize(request, "runs:read")
        project_access(principal, project_id)
        return {"items": reports.list(project_id, limit=limit)}

    @router.get("/investigations/{investigation_id}")
    def get_investigation(
        investigation_id: str,
        request: Request,
        project_id: str = Query(min_length=1, max_length=128),
    ):
        principal = authorize(request, "runs:read")
        project_access(principal, project_id)
        value = reports.get(investigation_id, project_id)
        if value is None:
            raise IntegrationError("NOT_FOUND", "Investigation was not found", status_code=404)
        return value

    return router


def integration_exception_response(_request: Request, exc: IntegrationError) -> Response:
    from fastapi.responses import JSONResponse

    return JSONResponse(exc.payload(), status_code=exc.status_code)


def integration_auth_exception_response(_request: Request, exc: IntegrationAuthError) -> Response:
    from fastapi.responses import JSONResponse

    return JSONResponse(
        {
            "error": {
                "code": exc.code,
                "message": str(exc),
                "retryable": False,
                "retry_after_ms": None,
                "action_id": None,
                "side_effect_status": "none",
                "run_ref": None,
            }
        },
        status_code=exc.status_code,
    )
