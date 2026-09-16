from __future__ import annotations

import os
import hmac
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse

from game_test_agent.contracts import InvestigationCreate, InvestigationInput, ReopenRequest
from game_test_agent.storage import AgentStore


def create_app(store: AgentStore | None = None) -> FastAPI:
    supplied_store = store is not None
    store = store or AgentStore(os.getenv("AGENT_DATABASE_URL", "sqlite:///game-test-agent.db"))
    if supplied_store:
        store.create_schema()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        store.create_schema()
        yield

    app = FastAPI(title="Game Test Agent", version="1.0.0", lifespan=lifespan)
    app.state.store = store

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        expected = os.getenv("AGENT_API_TOKEN", "").strip()
        if expected and request.url.path.startswith("/v1/"):
            supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(supplied, expected):
                from fastapi.responses import JSONResponse
                return JSONResponse({"detail": "Invalid Agent service token"}, status_code=401)
        return await call_next(request)

    def permitted_project(project_id: str) -> None:
        configured = {item.strip() for item in os.getenv("AGENT_PROJECT_IDS", "default").split(",") if item.strip()}
        if "*" not in configured and project_id not in configured:
            raise HTTPException(status_code=403, detail="Project is not enabled for Agent investigations")

    def scoped(investigation_id: str, x_tenant_id: str = Header(default="default"), x_project_id: str = Header(default="default")):
        try:
            permitted_project(x_project_id)
        except HTTPException as exc:
            raise HTTPException(status_code=404, detail="Investigation not found") from exc
        value = store.get(investigation_id)
        if not value or value["tenant_id"] != x_tenant_id or value["project_id"] != x_project_id:
            raise HTTPException(status_code=404, detail="Investigation not found")
        return value

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        lines = ["# TYPE game_test_agent_records gauge"]
        for group, counts in store.metrics().items():
            for state, count in counts.items():
                lines.append(f'game_test_agent_records{{kind="{group}",status="{state}"}} {count}')
        return "\n".join(lines) + "\n"

    @app.post("/v1/investigations", status_code=status.HTTP_202_ACCEPTED)
    def create(request: InvestigationCreate, idempotency_key: str = Header(alias="Idempotency-Key")) -> dict:
        permitted_project(request.project_id)
        try:
            return store.create(request, idempotency_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/investigations/{investigation_id}")
    def get(investigation=Depends(scoped)) -> dict:
        return {
            **investigation,
            "budget_summary": store.budget_summary(investigation["id"]),
            "plans": store.ledger("investigation_plans", investigation["id"]),
            "facts": store.ledger("facts", investigation["id"]),
            "hypotheses": store.ledger("hypotheses", investigation["id"]),
            "evidence": store.ledger("evidence_records", investigation["id"]),
        }

    @app.post("/v1/investigations/{investigation_id}/inputs", status_code=202)
    def add_input(request: InvestigationInput, investigation=Depends(scoped)) -> dict:
        try:
            return store.command(investigation["id"], "input", request.model_dump(), request.expected_revision)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/v1/investigations/{investigation_id}/cancel", status_code=202)
    def cancel(investigation=Depends(scoped)) -> dict:
        return store.command(investigation["id"], "cancel", {}, None)

    @app.get("/v1/investigations/{investigation_id}/events")
    def events(cursor: int = Query(default=0, ge=0), investigation=Depends(scoped)) -> dict:
        values = store.events(investigation["id"], cursor)
        return {"items": values, "next_cursor": values[-1]["seq"] if values else cursor}

    @app.get("/v1/investigations/{investigation_id}/reports/{revision}")
    def report(revision: int, investigation=Depends(scoped)) -> dict:
        value = store.report(investigation["id"], revision)
        if not value:
            raise HTTPException(status_code=404, detail="Report not found")
        return value

    @app.post("/v1/investigations/{investigation_id}/reopen", status_code=202)
    def reopen(request: ReopenRequest, investigation=Depends(scoped), idempotency_key: str = Header(alias="Idempotency-Key")) -> dict:
        create_request = InvestigationCreate(
            tenant_id=investigation["tenant_id"], project_id=investigation["project_id"],
            goal=request.goal or investigation["goal"], scope=investigation["scope"], budget=request.budget,
        )
        return store.create(create_request, idempotency_key, supersedes_id=investigation["id"])

    @app.get("/v1/capabilities")
    def capabilities(
        x_tenant_id: str = Header(default="default"),
        x_project_id: str = Header(default="default"),
    ) -> dict:
        permitted_project(x_project_id)
        snapshots = store.capability_snapshots(x_tenant_id, x_project_id)
        return {
            "items": snapshots,
            "writes_enabled": any(
                item.get("body", {}).get("capabilities") for item in snapshots
            ),
            "reason": None if snapshots else "No provider capability snapshot has been discovered yet",
        }

    return app


app = create_app()


def run() -> None:
    import uvicorn
    uvicorn.run("game_test_agent.api.main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8090")))
