import os
import logging
import re
import socket
import subprocess
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import get_unreal_project_config
from app.services.central_scheduler import CentralScheduler, SchedulerService
from app.services.execution_broker import ExecutionPublisher
from app.services.device_access import DeviceAccessDenied, DeviceGateway, configure_gateway
from app.services.node_runtime import NodeRuntime
from app.api.system import create_system_router
from app.api.device_health import create_device_health_router
from app.api.automation import create_automation_router
from app.api.chaos import create_chaos_router
from app.api.performance_faults import create_performance_fault_router
from app.api.test_design import create_test_design_router
from app.api.run_batches import create_run_batch_router
from app.api.load_testing import create_load_node_router, create_load_testing_router
from app.api.visual_inspection import create_visual_inspection_router
from app.api.integrations import (
    create_integration_router,
    integration_auth_exception_response,
    integration_exception_response,
)
from app.security import matches_any_api_token, record_audit_event, supplied_api_token
from app.database import Database, database_health
from app.services.adb import AdbService
from app.services.agent.orchestrator import AgentOrchestrator
from app.services.agent.schemas import AgentRegenerateRequest, AgentTaskRequest, PatchApprovalRequest, TestSpecReviewRequest
from app.services.test_design.orchestrator import TestDesignOrchestrator
from app.services.automation import AutomationService
from app.services.artifact_storage import ArtifactStorage
from app.services.catalog import (
    TestCatalogService,
    TestCaseCreate,
    TestCaseExecutionConfigUpdate,
    TestCaseMatrixRunCreate,
    TestCaseRunCreate,
    TestCaseUpdate,
)
from app.services.chaos_run_service import ChaosRunService
from app.services.chaos_execution import ChaosActionExecutor, ChaosAssertionEvaluator
from app.services.chaos_recording_adapter import ChaosRecordingAdapter
from app.services.chaos_topology_runtime import ChaosTopologyRuntime
from app.services.ci import CiPipelineCreate, CiPipelineService, CiTestPlanUpsert
from app.services.input_recording import (
    InputRecordingService,
    RecordingPreflightCreate,
    RecordingRecompileCreate,
    RecordingStartCreate,
    RecordingStopCreate,
    RecordingTimelineUpdate,
)
from app.services.network_chaos_injector import NetworkChaosInjector
from app.services.recording_control import recording_control_for_process
from app.services.observability import platform_readiness, prometheus_metrics
from app.services.telemetry import (
    configure_structured_logging,
    job_id_var,
    request_id_var,
    runtime_metrics,
    trace_id_var,
)
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue
from app.services.execution_nodes import (
    ExecutionMaintenanceMonitor,
    ExecutionNodeMonitor,
    ExecutionNodeRegistry,
)
from app.services.runner import RunCreate, TestRunner
from app.services.run_batches import TestRunBatchService
from app.services.replay_bridge import ReplayBridgeHub
from app.services.replay_bridge_rpc import (
    create_replay_bridge_rpc_router,
    replay_bridge_for_process,
)
from app.services.performance_ingest import PerfBatch, PerformanceIngestStore
from app.services.performance_delivery import (
    PerformanceSpool, SpoolPublisher, broker_url as performance_broker_url,
    enabled as performance_delivery_enabled, spool_path,
)
from app.services.performance_mq import PerformanceConsumer
from app.services.performance_process import consumer_process_service
from app.services.performance_fault_service import PerformanceFaultService
from app.services.performance_fault_runtime import PerformanceFaultTargetRuntime
from app.services.unreal import UnrealProjectService
from app.services.visual_inspection import VisualInspectionService
from app.services.load_testing.service import LoadTestingService
from app.services.load_testing.server_metrics import HttpJsonServerMetricsProvider
from app.services.integrations import (
    IntegrationAuth,
    IntegrationCapabilities,
    IntegrationError,
    IntegrationEventStore,
    IntegrationEvidenceService,
    IntegrationRunFacade,
    InvestigationReportStore,
    AgentServiceClient,
    AgentServiceUnavailable,
)
from app.services.integrations.auth import IntegrationAuthError
from app.runtime_network import replay_bridge_control_plane_url, replay_bridge_ws_url, replay_bridge_gateway_url
from app.services.replay_bridge_gateway import proxy_socket, serve_socket, install_bridge_log_redaction


@asynccontextmanager
async def lifespan(_app: FastAPI):
    started = []
    try:
        services = [(performance_publisher, "start"), (performance_consumer, "start"),
                    (embedded_node_runtime, "start"), (embedded_scheduler_service, "start"),
                    (embedded_maintenance_monitor, "start"), (embedded_node_monitor, "start")]
        services.extend((worker, "start_background") for worker in embedded_workers)
        for service, method in services:
            if service is not None:
                getattr(service, method)()
                started.append(service)
        yield
    finally:
        errors = []
        for service in reversed(started):
            try:
                service.stop()
            except Exception as exc:
                errors.append(exc)
                logging.getLogger(__name__).exception("Application service failed to stop")
        if errors:
            raise errors[0]


app = FastAPI(
    title="Unreal Game Test Platform",
    version="0.2.0",
    lifespan=lifespan,
)
frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
app.mount("/ui", StaticFiles(directory=frontend_dir, html=True), name="frontend")


@app.get("/", include_in_schema=False)
def frontend_redirect():
    return RedirectResponse(url="/ui/")

api_token = os.getenv("LYRA_API_TOKEN", "").strip()
admin_token = os.getenv("LYRA_ADMIN_TOKEN", "").strip()
load_node_token = os.getenv("LYRA_LOAD_NODE_TOKEN", "").strip()
worker_token = os.getenv("LYRA_WORKER_TOKEN", "").strip()
replay_bridge_client_token = os.getenv("LYRA_REPLAY_BRIDGE_CLIENT_TOKEN", "").strip()
process_role = os.getenv("LYRA_PROCESS_ROLE", "api").strip().lower() or "api"
production_mode = os.getenv("LYRA_MODE", "production").strip().lower() == "production"
configure_structured_logging()
install_bridge_log_redaction()
request_logger = logging.getLogger("lyra.http")
_CORRELATION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def configured_audit_log_path() -> Path:
    explicit = os.getenv("LYRA_AUDIT_LOG_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    shared_root = os.getenv("LYRA_ARTIFACT_ROOT", "").strip()
    if shared_root:
        return Path(shared_root).expanduser().resolve() / "audit" / "audit.jsonl"
    return Path(__file__).resolve().parents[2] / "data" / "audit.jsonl"


allowed_origins = [
    value.strip()
    for value in os.getenv(
        "LYRA_ALLOWED_ORIGINS",
        "http://127.0.0.1:18080,http://localhost:18080,null",
    ).split(",")
    if value.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def require_api_token(request: Request, call_next):
    if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
        # Browser preflight has no credentials; CORS validates its origin/headers.
        return await call_next(request)
    public_path = request.url.path in {
        "/",
        "/api/health",
        "/api/ready",
        "/docs",
        "/openapi.json",
    } or request.url.path.startswith("/ui/")
    if request.url.path.startswith(("/api/internal/replay-bridge/", "/api/internal/device-monitor/")):
        response = await call_next(request)
        if (request.method not in {"GET", "HEAD", "OPTIONS"} and response.status_code < 400
                and request.url.path not in {"/api/internal/device-monitor/report", "/api/internal/device-monitor/state"}):
            await run_in_threadpool(record_audit_event,
                platform_database,
                configured_audit_log_path(),
                {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "client": request.client.host if request.client else "unknown",
                    "role": "execution_worker",
                },
            )
        return response
    if request.url.path.startswith("/api/load-nodes") and load_node_token:
        supplied = supplied_api_token(
            request.headers.get("x-lyra-token", ""), request.headers.get("authorization", "")
        )
        if not matches_any_api_token((load_node_token,), supplied):
            return Response(content='{"detail":"Unauthorized load node"}', status_code=401, media_type="application/json")
        response = await call_next(request)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            await run_in_threadpool(record_audit_event,
                platform_database,
                configured_audit_log_path(),
                {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "client": request.client.host if request.client else "unknown",
                    "role": "load_node",
                },
            )
        return response
    if request.url.path.startswith("/api/integrations/v1/"):
        response = await call_next(request)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            await run_in_threadpool(record_audit_event,
                platform_database,
                configured_audit_log_path(),
                {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "client": request.client.host if request.client else "unknown",
                    "role": "game_test_integration",
                },
            )
        return response
    if (not api_token and not admin_token) or public_path:
        return await call_next(request)
    supplied = supplied_api_token(
        request.headers.get("x-lyra-token", ""), request.headers.get("authorization", "")
    )
    is_mutation = request.method not in {"GET", "HEAD", "OPTIONS"}
    required_tokens = (admin_token,) if is_mutation and admin_token else (api_token, admin_token)
    if not matches_any_api_token(required_tokens, supplied):
        return Response(content='{"detail":"Unauthorized"}', status_code=401, media_type="application/json")
    response = await call_next(request)
    if is_mutation:
        await run_in_threadpool(record_audit_event,
            platform_database,
            configured_audit_log_path(),
            {
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "client": request.client.host if request.client else "unknown",
                "role": "admin" if admin_token and matches_any_api_token((admin_token,), supplied) else "operator",
            },
        )
    return response


@app.middleware("http")
async def observe_http_request(request: Request, call_next):
    supplied_request_id = request.headers.get("x-request-id", "").strip()
    request_id = supplied_request_id if _CORRELATION_ID.fullmatch(supplied_request_id) else uuid.uuid4().hex
    supplied_job_id = request.headers.get("x-job-id", "").strip()
    job_id = supplied_job_id if _CORRELATION_ID.fullmatch(supplied_job_id) else ""
    traceparent = request.headers.get("traceparent", "").strip().lower()
    trace_id = traceparent.split("-")[1] if re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}", traceparent) else ""
    request_token = request_id_var.set(request_id)
    job_token = job_id_var.set(job_id)
    trace_token = trace_id_var.set(trace_id)
    started = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        if trace_id:
            response.headers["X-Trace-ID"] = trace_id
        return response
    finally:
        duration = time.perf_counter() - started
        route = request.scope.get("route")
        route_path = getattr(route, "path", None) or "unmatched"
        runtime_metrics.increment(
            "lyra_http_requests_total",
            method=request.method,
            route=route_path,
            status=str(status_code),
        )
        runtime_metrics.observe(
            "lyra_http_request_duration_seconds",
            duration,
            method=request.method,
            route=route_path,
        )
        request_logger.info(
            "http_request",
            extra={
                "structured_fields": {
                    "method": request.method,
                    "route": route_path,
                    "status_code": status_code,
                    "duration_ms": round(duration * 1000, 3),
                    "client": request.client.host if request.client else "unknown",
                }
            },
        )
        trace_id_var.reset(trace_token)
        job_id_var.reset(job_token)
        request_id_var.reset(request_token)

adb_service = AdbService()
repository_root = Path(__file__).resolve().parents[2]
platform_db_path = repository_root / "data" / "platform.db"
configured_database_url = os.getenv("DATABASE_URL", "").strip()
if not configured_database_url:
    raise RuntimeError(
        "DATABASE_URL is required. Start the platform with start_backend.ps1 so MySQL is started and checked first."
    )
platform_database = Database(platform_db_path, configured_database_url)
platform_database.initialize_schema()
performance_ingest_store = PerformanceIngestStore(platform_database)
performance_spool = performance_publisher = performance_consumer = None
if process_role == "api" and performance_delivery_enabled():
    performance_spool = PerformanceSpool(spool_path("api:" + socket.gethostname()))
    performance_publisher = SpoolPublisher(performance_spool, performance_broker_url())
    performance_consumer_mode = os.getenv("LYRA_PERFORMANCE_CONSUMER", "process").strip().lower()
    if performance_consumer_mode == "embedded":
        performance_consumer = PerformanceConsumer(performance_ingest_store, performance_broker_url())
    elif performance_consumer_mode == "process":
        performance_consumer = consumer_process_service(performance_spool.path.parent / "logs")
    elif performance_consumer_mode != "external":
        raise ValueError("LYRA_PERFORMANCE_CONSUMER must be process, external or embedded")
execution_queue = PersistentExecutionQueue(platform_database,
    enqueue_mode="scheduler" if os.getenv("LYRA_EXECUTION_DISPATCH", "poll").strip().lower() == "central" else "poll")
execution_node_registry = ExecutionNodeRegistry(platform_database)
execution_node_id = ExecutionNodeRegistry.default_node_id()
execution_dispatch_mode = os.getenv("LYRA_EXECUTION_DISPATCH", "poll").strip().lower()
if execution_dispatch_mode not in {"poll", "central"}:
    raise RuntimeError("LYRA_EXECUTION_DISPATCH must be central or poll")
if execution_dispatch_mode == "central":
    configure_gateway(DeviceGateway(execution_queue, execution_node_id, adb_service.adb_path))
test_runner = TestRunner(
    adb_service=adb_service,
    database=platform_database,
    job_queue=execution_queue,
)
unreal_config = get_unreal_project_config()
unreal_service = UnrealProjectService(config=unreal_config)
configured_artifact_root = os.getenv("LYRA_ARTIFACT_ROOT", "").strip()
artifact_root = (
    Path(configured_artifact_root).expanduser().resolve()
    if configured_artifact_root
    else (repository_root / "data").resolve()
)
automation_report_root = (
    artifact_root / "automation_reports"
    if configured_artifact_root
    else unreal_config.project_root / "Saved" / "AutomationPlatformReports"
)
artifact_storage = ArtifactStorage(
    artifact_root,
    additional_roots=[automation_report_root, unreal_config.project_root / "UnrealTrace" / "Store"],
)
visual_inspection_service = VisualInspectionService(platform_database, artifact_storage, execution_queue)
automation_service = AutomationService(
    config=unreal_config,
    adb_service=adb_service,
    database=platform_database,
    job_queue=execution_queue,
    report_root=automation_report_root,
)
replay_bridge_gateway = ReplayBridgeHub()
replay_bridge_hub = replay_bridge_for_process(
    replay_bridge_gateway,
    process_role=process_role,
    worker_mode=os.getenv("LYRA_WORKER_MODE", "embedded"),
    control_plane_url=replay_bridge_control_plane_url(),
    worker_token=worker_token,
    gateway_url=replay_bridge_gateway_url(),
)
if replay_bridge_gateway_url():
    replay_bridge_gateway = replay_bridge_hub
recording_root = artifact_root / "recordings"
chaos_recording_adapter = ChaosRecordingAdapter(recording_root)
chaos_topology_runtime = ChaosTopologyRuntime(unreal_config, adb_service, replay_bridge_hub)
network_chaos_injector = NetworkChaosInjector(replay_bridge_hub)
chaos_action_executor = ChaosActionExecutor(replay_bridge_hub, chaos_recording_adapter)
chaos_assertion_evaluator = ChaosAssertionEvaluator(replay_bridge_hub)
chaos_run_service = ChaosRunService(
    database=platform_database,
    queue=execution_queue,
    runtime=chaos_topology_runtime,
    artifact_root=artifact_root / "chaos_runs",
    network_injector=network_chaos_injector,
    action_executor=chaos_action_executor,
    assertion_evaluator=chaos_assertion_evaluator,
    recording_adapter=chaos_recording_adapter,
)
performance_fault_runtime = PerformanceFaultTargetRuntime(unreal_config, adb_service, replay_bridge_hub)
performance_fault_service = PerformanceFaultService(
    database=platform_database,
    queue=execution_queue,
    bridge=replay_bridge_hub,
    ingest=performance_ingest_store,
    artifact_root=artifact_root / "performance_fault_runs",
    runtime=performance_fault_runtime,
)
load_testing_service = LoadTestingService(
    database=platform_database,
    queue=execution_queue,
    artifact_root=artifact_root / "load_runs",
    default_client_executable=unreal_config.windows_client_exe,
    default_server_executable=unreal_config.windows_server_exe,
    replay_bridge_hub=replay_bridge_hub,
    bridge_ws_url=replay_bridge_ws_url(),
    server_metrics_provider=HttpJsonServerMetricsProvider.from_environment(),
)
input_recording_service = InputRecordingService(
    adb_service=adb_service,
    config=unreal_config,
    recording_dir=artifact_root / "recordings",
    evidence_root=artifact_root / "replay_runs",
    replay_bridge_hub=replay_bridge_hub,
)
input_recording_service = recording_control_for_process(input_recording_service)
test_catalog_service = TestCatalogService(
    adb_service=adb_service,
    recording_service=input_recording_service,
    automation_service=automation_service,
    database=platform_database,
    job_queue=execution_queue,
    node_registry=execution_node_registry,
    artifact_root=artifact_root,
    visual_inspection_service=visual_inspection_service,
)
integration_event_store = IntegrationEventStore(platform_database)
test_catalog_service.terminal_result_sink = integration_event_store
if test_runner.store is not None:
    test_runner.store.terminal_result_sink = integration_event_store
if automation_service.store is not None:
    automation_service.store.terminal_result_sink = integration_event_store
test_run_batch_service = TestRunBatchService(
    catalog_service=test_catalog_service,
    database=platform_database,
    job_queue=execution_queue,
)
integration_auth = IntegrationAuth()
integration_capabilities = IntegrationCapabilities(
    test_catalog_service,
    automation_service,
    execution_node_registry,
    provider_id=os.getenv("AGENT_PLATFORM_ID", "platform-local").strip() or "platform-local",
)
integration_runs = IntegrationRunFacade(
    platform_database,
    test_catalog_service,
    execution_queue,
    provider_id=os.getenv("AGENT_PLATFORM_ID", "platform-local").strip() or "platform-local",
)
integration_evidence = IntegrationEvidenceService(
    platform_database,
    test_catalog_service,
    artifact_storage,
)
integration_reports = InvestigationReportStore(platform_database)
agent_service = AgentServiceClient()
ci_pipeline_service = CiPipelineService(
    test_catalog_service,
    job_queue=execution_queue,
    artifact_root=artifact_root / "runs",
    visual_inspection_service=visual_inspection_service,
    terminal_result_sink=integration_event_store,
)
integration_runs.bind_delegates(automation=automation_service, ci=ci_pipeline_service)
integration_capabilities.bind_ci(ci_pipeline_service)
integration_evidence.bind_delegates(automation=automation_service, ci=ci_pipeline_service)
for saved_recording in input_recording_service.status():
    if saved_recording.get("status") != "saved" or not saved_recording.get("path"):
        continue
    recorded_case_id = input_recording_service.case_id(saved_recording["id"])
    if test_catalog_service.get_case(recorded_case_id) is None:
        test_catalog_service.create_recorded_case(
            saved_recording["name"],
            saved_recording["path"],
            saved_recording["map_name"],
            saved_recording.get("description", ""),
        )
agent_orchestrator = AgentOrchestrator(
    config=unreal_config,
    unreal_service=unreal_service,
    catalog_service=test_catalog_service,
    automation_service=automation_service,
    database=platform_database,
    job_queue=execution_queue,
)
test_design_orchestrator = TestDesignOrchestrator(
    database=platform_database,
    agent_orchestrator=agent_orchestrator,
    job_queue=execution_queue,
)


def create_execution_worker(
    worker_id: str | None = None,
    *,
    node_id: str | None = None,
    worker_role: str = "all",
) -> ExecutionWorker:
    worker = ExecutionWorker(
        execution_queue,
        worker_id=worker_id,
        node_id=node_id or execution_node_id,
    )
    coordinator_handlers = {
        "test_run_batch": test_run_batch_service.execute_job,
        "ci_pipeline": ci_pipeline_service.execute_pipeline_job,
        "integration_submit": integration_runs.execute_delegated_submit,
        "test_design_generation": test_design_orchestrator.execute_queue_job,
        "agent_generation": agent_orchestrator.generation_jobs.execute,
    }
    executor_handlers = {
        "agent_execution": agent_orchestrator.generation_jobs.execute,
        "basic_run": test_runner.execute_job,
        "automation_run": automation_service.execute_automation_job,
        "buildgraph_run": automation_service.execute_buildgraph_job,
        "test_case_run": test_catalog_service.execute_case_job,
        "chaos_run": chaos_run_service.execute_job,
        "performance_fault_run": performance_fault_service.execute_job,
        "load_test_run": load_testing_service.execute_job,
        "visual_inspection": visual_inspection_service.execute_job,
    }
    if worker_role not in {"all", "coordinator", "executor"}:
        raise ValueError(f"Unknown execution worker role: {worker_role}")
    handlers = {
        **(coordinator_handlers if worker_role in {"all", "coordinator"} else {}),
        **(executor_handlers if worker_role in {"all", "executor"} else {}),
    }
    for kind, handler in handlers.items():
        worker.register(kind, handler)
    return worker


embedded_workers: list[ExecutionWorker] = []
embedded_node_runtime: NodeRuntime | None = None
embedded_scheduler_service: SchedulerService | None = None
embedded_node_monitor: ExecutionNodeMonitor | None = None
embedded_maintenance_monitor: ExecutionMaintenanceMonitor | None = None
if os.getenv("LYRA_WORKER_MODE", "embedded").strip().lower() == "embedded" and execution_dispatch_mode == "poll":
    worker_count = max(1, min(int(os.getenv("LYRA_EMBEDDED_WORKERS", "2")), 64))
    if worker_count == 1:
        embedded_workers = [create_execution_worker(worker_role="all")]
    else:
        coordinator_count = max(
            1,
            min(int(os.getenv("LYRA_COORDINATOR_WORKERS", "1")), worker_count - 1),
        )
        embedded_workers = [
            create_execution_worker(worker_role="coordinator")
            for _ in range(coordinator_count)
        ] + [
            create_execution_worker(worker_role="executor")
            for _ in range(worker_count - coordinator_count)
        ]
    embedded_node_monitor = ExecutionNodeMonitor(
        execution_node_registry,
        adb_service,
        node_id=execution_node_id,
        max_concurrency=worker_count,
        artifact_root=artifact_root,
    )
    embedded_maintenance_monitor = ExecutionMaintenanceMonitor(
        execution_queue.recover_expired,
        [
            execution_queue.reconcile_assignments,
            ci_pipeline_service.reconcile_execution_jobs,
            load_testing_service.reconcile_execution_jobs,
        ],
    )


def execution_broker_url():
    value = os.getenv("LYRA_EXECUTION_BROKER_URL", "").strip() or os.getenv("AGENT_BROKER_URL", "").strip()
    if not value:
        raise RuntimeError("Central dispatch requires LYRA_EXECUTION_BROKER_URL (or AGENT_BROKER_URL)")
    return value


def create_node_runtime(worker_count=None):
    count = worker_count or max(1, min(int(os.getenv("LYRA_EMBEDDED_WORKERS", "2")), 1024))
    return NodeRuntime(execution_queue, execution_node_registry, adb_service, node_id=execution_node_id,
        broker_url=execution_broker_url(), artifact_root=artifact_root, worker_count=count,
        execution_kinds=create_execution_worker(worker_role="executor")._handlers,
        coordinator_kinds=create_execution_worker(worker_role="coordinator")._handlers,
        coordinator_slots=max(1, min(int(os.getenv("LYRA_COORDINATOR_WORKERS", "1")), count - 1)))


def create_scheduler_service():
    return SchedulerService(CentralScheduler(execution_queue), ExecutionPublisher(execution_broker_url()),
        reconcilers=(ci_pipeline_service.reconcile_execution_jobs, load_testing_service.reconcile_execution_jobs))


if os.getenv("LYRA_WORKER_MODE", "embedded").strip().lower() == "embedded" and execution_dispatch_mode == "central":
    embedded_node_runtime = create_node_runtime()
    embedded_scheduler_service = create_scheduler_service()


@app.exception_handler(DeviceAccessDenied)
async def device_access_denied(_request: Request, exc: DeviceAccessDenied):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


app.include_router(create_system_router(adb_service, unreal_service, execution_node_registry))
app.include_router(create_device_health_router(execution_node_registry, worker_token=worker_token, require_token=production_mode))
app.include_router(
    create_replay_bridge_rpc_router(
        replay_bridge_gateway,
        worker_token=worker_token,
        require_token=production_mode,
    )
)
app.include_router(create_automation_router(automation_service))
app.include_router(create_chaos_router(chaos_run_service))
app.include_router(create_performance_fault_router(performance_fault_service))
app.include_router(create_test_design_router(test_design_orchestrator))
app.include_router(create_run_batch_router(test_run_batch_service))
app.include_router(create_load_testing_router(load_testing_service))
app.include_router(create_load_node_router(load_testing_service))
app.include_router(create_visual_inspection_router(visual_inspection_service))
app.include_router(
    create_integration_router(
        integration_auth,
        integration_capabilities,
        integration_runs,
        integration_evidence,
        integration_reports,
    )
)
app.add_exception_handler(IntegrationError, integration_exception_response)
app.add_exception_handler(IntegrationAuthError, integration_auth_exception_response)


class AgentInvestigationCreateRequest(BaseModel):
    project_id: str = Field(default="default", min_length=1, max_length=128)
    goal: str = Field(min_length=1, max_length=4000)
    scope: dict = Field(default_factory=dict)
    budget: dict[str, int] = Field(default_factory=dict)


class AgentInvestigationInputRequest(BaseModel):
    project_id: str = Field(default="default", min_length=1, max_length=128)
    expected_revision: int = Field(ge=1)
    kind: str = Field(default="context", pattern="^(context|decision|evidence)$")
    content: str = Field(min_length=1, max_length=16000)


class AgentInvestigationOperationRequest(BaseModel):
    project_id: str = Field(default="default", min_length=1, max_length=128)
    goal: str | None = Field(default=None, max_length=4000)
    budget: dict[str, int] = Field(default_factory=dict)


def _agent_call(operation):
    try:
        return operation()
    except AgentServiceUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/agent-investigations", status_code=202)
def create_agent_investigation(request: AgentInvestigationCreateRequest):
    return _agent_call(lambda: agent_service.create(
        project_id=request.project_id, goal=request.goal, scope=request.scope, budget=request.budget,
    ))


@app.get("/api/agent-connection")
def get_agent_connection():
    return agent_service.connection_status()


@app.post("/api/agent-investigations/{investigation_id}/inputs", status_code=202)
def add_agent_investigation_input(investigation_id: str, request: AgentInvestigationInputRequest):
    return _agent_call(lambda: agent_service.input(
        investigation_id, project_id=request.project_id, expected_revision=request.expected_revision,
        kind=request.kind, content=request.content,
    ))


@app.post("/api/agent-investigations/{investigation_id}/cancel", status_code=202)
def cancel_agent_investigation(investigation_id: str, request: AgentInvestigationOperationRequest):
    return _agent_call(lambda: agent_service.cancel(investigation_id, project_id=request.project_id))


@app.post("/api/agent-investigations/{investigation_id}/reopen", status_code=202)
def reopen_agent_investigation(investigation_id: str, request: AgentInvestigationOperationRequest):
    return _agent_call(lambda: agent_service.reopen(
        investigation_id, project_id=request.project_id, goal=request.goal, budget=request.budget,
    ))


@app.get("/api/agent-investigations")
def list_agent_investigations(
    project_id: str = Query(default="default", min_length=1, max_length=128),
    limit: int = Query(default=50, ge=1, le=100),
):
    """Read-only projection for the operator UI; normal platform auth applies."""
    return {"items": integration_reports.list(project_id, limit=limit)}


@app.get("/api/agent-investigations/{investigation_id}")
def get_agent_investigation(
    investigation_id: str,
    project_id: str = Query(default="default", min_length=1, max_length=128),
):
    value = integration_reports.get(investigation_id, project_id)
    if value is None:
        raise HTTPException(status_code=404, detail="Agent investigation not found")
    return value


@app.post("/api/perf/batch", status_code=202)
def ingest_performance_batch(payload: PerfBatch):
    if performance_spool is not None:
        try:
            return performance_spool.accept_batch(payload)
        except BufferError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
    return performance_ingest_store.ingest(payload)


@app.get("/api/perf/delivery")
def performance_delivery_status():
    return {
        "transport": "mq" if performance_spool is not None else "direct",
        "api_spool": performance_spool.status() if performance_spool else None,
        "publisher_error": performance_publisher.last_error if performance_publisher else None,
        "publisher": performance_publisher.status() if performance_publisher else None,
        "consumer": performance_consumer.status() if performance_consumer else None,
    }


@app.get("/api/perf/sessions/{session_id}/delivery")
def worker_performance_delivery_status(session_id: str):
    return performance_ingest_store.worker_delivery_status(session_id)


@app.get("/api/perf/sessions/{session_id}/worker-batches")
def recent_worker_performance_batches(session_id: str, limit: int = Query(default=20, ge=1, le=100),
                                      cursor: str | None = Query(default=None, max_length=2048),
                                      received_after: str | None = Query(default=None, max_length=64),
                                      received_before: str | None = Query(default=None, max_length=64)):
    try:
        return performance_ingest_store.worker_batches_page(session_id, limit=limit, cursor=cursor,
            received_after=received_after, received_before=received_before)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/perf/sessions/{session_id}/archives")
def worker_performance_archives(session_id: str):
    return {"session_id": session_id, "archives": performance_ingest_store.worker_archives(session_id)}


@app.get("/api/database/health")
def get_database_health():
    return database_health(test_catalog_service.performance_baselines.engine)


@app.get("/api/ready")
def get_platform_readiness():
    production = os.getenv("LYRA_MODE", "production").strip().lower() == "production"
    configured = os.getenv("LYRA_REQUIRE_EXECUTION_NODE", "").strip().lower()
    require_node = configured in {"1", "true", "yes", "on"} if configured else production
    payload, status_code = platform_readiness(
        platform_database,
        execution_node_registry,
        artifact_storage,
        require_execution_node=require_node,
    )
    return JSONResponse(payload, status_code=status_code)


@app.get("/metrics", response_class=PlainTextResponse)
def get_prometheus_metrics():
    return PlainTextResponse(
        prometheus_metrics(
            execution_queue,
            execution_node_registry,
            artifact_storage,
            platform_database,
        ),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/api/execution/jobs")
def list_execution_jobs(
    status: str | None = None,
    kind: str | None = None,
    target_platform: str | None = None,
    assigned_node_id: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    return execution_queue.list(
        status=status,
        kind=kind,
        target_platform=target_platform,
        assigned_node_id=assigned_node_id,
        page=page,
        page_size=page_size,
    )


@app.get("/api/execution/summary")
def get_execution_summary():
    return execution_queue.stats()


@app.get("/api/execution/jobs/{job_id}")
def get_execution_job(job_id: str):
    job = execution_queue.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Execution job not found")
    return job


@app.post("/api/execution/jobs/{job_id}/cancel")
def cancel_execution_job(job_id: str):
    job = execution_queue.request_cancel(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Execution job not found")
    domain_payload = job.get("payload") or {}
    if job["kind"] == "basic_run":
        test_runner.mark_canceled(domain_payload.get("run", {}).get("id", ""))
    elif job["kind"] == "automation_run":
        automation_service.mark_automation_canceled(domain_payload.get("run", {}).get("id", ""))
    elif job["kind"] == "buildgraph_run":
        automation_service.mark_buildgraph_canceled(domain_payload.get("run", {}).get("id", ""))
    elif job["kind"] == "test_case_run":
        test_catalog_service.mark_run_canceled(domain_payload.get("run_id", ""))
    elif job["kind"] == "test_run_batch":
        test_run_batch_service.request_cancel(domain_payload.get("batch_id", ""))
    elif job["kind"] == "ci_pipeline":
        ci_pipeline_service.request_cancel(domain_payload.get("pipeline_id", ""))
    elif job["kind"] == "load_test_run":
        load_testing_service.request_cancel(domain_payload.get("run_id", ""))
    elif job["kind"] == "test_design_generation" and job.get("cancel_requested"):
        test_design_orchestrator.cancel(domain_payload.get("design_job_id", ""))
    elif job["kind"] in {"agent_generation", "agent_execution"} and job.get("cancel_requested"):
        task_id = domain_payload.get("task_id", "")
        task = agent_orchestrator.get_task_response(task_id)
        if task and task.task.result.get("pending_operation", {}).get("operation_id") == domain_payload.get("operation_id"):
            agent_orchestrator.cancel_task(task_id)
    return execution_queue.get(job_id)


@app.get("/api/execution/resources")
def list_execution_resource_leases():
    return execution_queue.list_resource_leases()


@app.websocket("/api/replay-bridge/ws")
async def replay_bridge_websocket(websocket: WebSocket, device_id: str):
    if api_token or admin_token or replay_bridge_client_token:
        supplied = websocket.headers.get("x-lyra-token", "") or websocket.query_params.get("token", "")
        if not matches_any_api_token((api_token, admin_token, replay_bridge_client_token), supplied):
            await websocket.close(code=1008, reason="Unauthorized")
            return
    if replay_bridge_gateway_url():
        await proxy_socket(websocket, device_id, replay_bridge_gateway_url())
    else:
        await serve_socket(replay_bridge_gateway, websocket, device_id)


@app.get("/api/replay-bridge/devices")
def replay_bridge_devices():
    return replay_bridge_gateway.connected_devices()


class TraceOpenRequest(BaseModel):
    path: str


class ArtifactOpenRequest(BaseModel):
    path: str


class ArtifactRetentionRequest(BaseModel):
    older_than_days: int = Field(default=30, ge=1, le=3650)
    namespaces: list[str] = Field(
        default_factory=lambda: [
            "runs",
            "recordings",
            "replay_runs",
            "failure_evidence",
            "chaos_runs",
            "performance_fault_runs",
            "load_runs",
        ]
    )
    dry_run: bool = True
    max_items: int = Field(default=1000, ge=1, le=5000)


class ExecutionJobAssignmentRequest(BaseModel):
    node_id: str = Field(min_length=1, max_length=255)


@app.post("/api/execution/jobs/{job_id}/assign")
def assign_execution_job(job_id: str, payload: ExecutionJobAssignmentRequest):
    try:
        job = execution_queue.assign_node(job_id, payload.node_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if job is None:
        raise HTTPException(status_code=404, detail="Execution job not found")
    return job


@app.get("/api/test-case-categories")
def list_test_case_categories():
    return test_catalog_service.list_categories()


@app.get("/api/test-cases")
def list_test_cases(
    category_id: str | None = None,
    framework: str | None = None,
    status: str | None = None,
    target_platform: str | None = None,
    q: str | None = None,
):
    return test_catalog_service.list_cases(
        category_id=category_id,
        framework=framework,
        status=status,
        target_platform=target_platform,
        query=q,
    )


@app.post("/api/test-cases", status_code=201)
def create_test_case(payload: TestCaseCreate):
    try:
        return test_catalog_service.create_case(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/test-cases/{case_id}")
def get_test_case(case_id: str):
    test_case = test_catalog_service.get_case(case_id)
    if test_case is None:
        raise HTTPException(status_code=404, detail="Test case not found")
    return test_case


@app.delete("/api/test-cases/{case_id}")
def delete_test_case(case_id: str):
    try:
        deleted = test_catalog_service.delete_case(case_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Test case not found")
    return {"deleted": True, "id": case_id}


@app.patch("/api/test-cases/{case_id}")
def update_test_case(case_id: str, payload: TestCaseUpdate):
    try:
        test_case = test_catalog_service.update_case(case_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if test_case is None:
        raise HTTPException(status_code=404, detail="Test case not found")
    return test_case


@app.put("/api/test-cases/{case_id}")
def replace_test_case(case_id: str, payload: TestCaseCreate):
    if payload.id != case_id:
        raise HTTPException(status_code=400, detail="Path id and payload id must match")
    try:
        return test_catalog_service.create_case(payload, replace=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/test-cases/{case_id}/execution-configs")
def list_test_case_execution_configs(case_id: str):
    configs = test_catalog_service.list_execution_configs(case_id)
    if configs is None:
        raise HTTPException(status_code=404, detail="Test case not found")
    return configs


@app.patch("/api/test-cases/{case_id}/execution-configs/{target_platform}")
def update_test_case_execution_config(
    case_id: str,
    target_platform: str,
    payload: TestCaseExecutionConfigUpdate,
):
    try:
        config = test_catalog_service.update_execution_config(case_id, target_platform, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if config is None:
        raise HTTPException(status_code=404, detail="Test case not found")
    return config


@app.post("/api/test-cases/{case_id}/runs")
def run_test_case(case_id: str, payload: TestCaseRunCreate):
    try:
        return test_catalog_service.run_case(case_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="Test case not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/test-cases/{case_id}/matrix-runs")
def run_test_case_matrix(case_id: str, payload: TestCaseMatrixRunCreate):
    try:
        return test_catalog_service.run_case_matrix(case_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="Test case not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/test-case-runs")
def list_test_case_runs(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    case_id: str | None = None,
):
    return test_catalog_service.list_runs(page=page, page_size=page_size, case_id=case_id)


@app.get("/api/test-case-runs/junit.xml")
def export_test_case_runs_junit(case_id: str | None = None):
    return Response(
        content=test_catalog_service.junit_report(case_id=case_id),
        media_type="application/xml",
    )


@app.get("/api/test-case-runs/{run_id}")
def get_test_case_run(run_id: str):
    run = test_catalog_service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Test case run not found")
    return run


@app.get("/api/test-case-runs/{run_id}/report")
def get_test_case_run_report(run_id: str):
    report = test_catalog_service.run_report(run_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Test case run not found")
    return report


@app.get("/api/test-case-runs/{run_id}/junit.xml")
def export_test_case_run_junit(run_id: str):
    report = test_catalog_service.junit_report_for_run(run_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Test case run not found")
    return Response(content=report, media_type="application/xml")


@app.delete("/api/test-case-runs/{run_id}")
def delete_test_case_run(run_id: str):
    try:
        deleted = test_catalog_service.delete_run(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Test case run not found")
    return {"deleted": True, "id": run_id}


@app.post("/api/test-case-runs/{run_id}/performance-baseline")
def promote_test_case_run_performance_baseline(run_id: str):
    try:
        return test_catalog_service.promote_performance_baseline(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Test case run not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/performance/diagnoses")
def list_performance_diagnoses(
    limit: int = Query(default=30, ge=1, le=100),
    target_fps: float | None = Query(default=None, ge=1, le=240),
):
    return test_catalog_service.list_performance_diagnoses(limit=limit, target_fps=target_fps)


@app.get("/api/performance/diagnoses/{run_id}")
def get_performance_diagnosis(
    run_id: str,
    target_fps: float | None = Query(default=None, ge=1, le=240),
):
    diagnosis = test_catalog_service.diagnose_performance_run(run_id, target_fps=target_fps)
    if diagnosis is None:
        raise HTTPException(status_code=404, detail="Test case run not found")
    return diagnosis


@app.post("/api/unreal-insights/open")
def open_unreal_insights_trace(payload: TraceOpenRequest):
    try:
        trace_path = (
            artifact_storage.resolve(payload.path, require_file=True)
            if production_mode
            else artifact_storage.resolve(payload.path, require_file=True)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise HTTPException(status_code=404, detail="Trace file not found") from exc
    insights_exe = unreal_config.engine_root / "Engine" / "Binaries" / "Win64" / "UnrealInsights.exe"

    if trace_path.suffix.lower() != ".utrace":
        raise HTTPException(status_code=400, detail="Only .utrace files can be opened")
    artifact_id = artifact_storage.key_for(trace_path)
    download_url = f"/api/artifacts/download?artifact_id={quote(artifact_id)}"
    if production_mode:
        return {
            "opened": False,
            "action": "download",
            "artifact_id": artifact_id,
            "download_url": download_url,
            "application": "UnrealInsights",
        }
    if not insights_exe.exists():
        raise HTTPException(status_code=404, detail="UnrealInsights.exe is not installed on this host")

    subprocess.Popen(
        [str(insights_exe), str(trace_path)],
        cwd=str(insights_exe.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"opened": True, "artifact_id": artifact_id, "application": "UnrealInsights"}


@app.post("/api/artifacts/open")
def open_artifact(payload: ArtifactOpenRequest):
    allowed_suffixes = {".csv", ".html", ".htm", ".json", ".jsonl"}
    try:
        artifact_path = (
            artifact_storage.resolve(payload.path, require_file=True)
            if production_mode
            else artifact_storage.resolve(payload.path, require_file=True)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise HTTPException(status_code=404, detail="Artifact file not found") from exc
    if artifact_path.suffix.lower() not in allowed_suffixes:
        raise HTTPException(status_code=400, detail="Unsupported artifact type")

    artifact_id = artifact_storage.key_for(artifact_path)
    download_url = f"/api/artifacts/download?artifact_id={quote(artifact_id)}"
    if production_mode:
        return {
            "opened": False,
            "action": "preview" if artifact_path.suffix.lower() in {".html", ".htm", ".json"} else "download",
            "artifact_id": artifact_id,
            "download_url": download_url,
        }
    os.startfile(str(artifact_path))
    return {"opened": True, "artifact_id": artifact_id}


@app.get("/api/artifacts/download")
def download_artifact(artifact_id: str = Query(..., min_length=1)):
    try:
        artifact_path = artifact_storage.resolve_key(artifact_id, require_file=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Artifact file not found") from exc
    except IsADirectoryError as exc:
        raise HTTPException(status_code=400, detail="Artifact path is a directory") from exc
    descriptor = artifact_storage.manifest(artifact_path, include_sha256=True, max_items=1)["items"][0]
    return FileResponse(
        artifact_path,
        filename=artifact_path.name,
        headers={"ETag": f'"sha256:{descriptor["sha256"]}"', "X-Artifact-ID": descriptor["artifact_id"]},
    )


@app.get("/api/artifacts/manifest")
def artifact_manifest(
    artifact_id: str = ".",
    include_sha256: bool = False,
    max_items: int = Query(default=1000, ge=1, le=5000),
):
    try:
        base = artifact_storage.resolve_key(artifact_id)
        return artifact_storage.manifest(
            base,
            include_sha256=include_sha256,
            max_items=max_items,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Artifact path not found") from exc


@app.post("/api/artifacts/retention/cleanup")
def cleanup_artifacts(payload: ArtifactRetentionRequest):
    allowed_namespaces = {
        "runs",
        "recordings",
        "replay_runs",
        "failure_evidence",
        "chaos_runs",
        "performance_fault_runs",
        "load_runs",
        "automation_reports",
    }
    unknown = sorted(set(payload.namespaces) - allowed_namespaces)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported artifact namespaces: {', '.join(unknown)}",
        )
    try:
        return artifact_storage.cleanup(
            older_than_days=payload.older_than_days,
            namespaces=payload.namespaces,
            dry_run=payload.dry_run,
            max_items=payload.max_items,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/recordings")
def start_recording(payload: RecordingStartCreate):
    try:
        return input_recording_service.start(payload)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Start recording failed: {exc}")


@app.get("/api/recordings")
def list_recordings():
    return input_recording_service.status()


@app.get("/api/recording-profiles")
def list_recording_profiles():
    return input_recording_service.list_profiles()


@app.get("/api/recordings/{recording_id}")
def get_recording(recording_id: str):
    try:
        return input_recording_service.get_recording(recording_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Recording not found")


@app.delete("/api/recordings/{recording_id}")
def delete_recording(recording_id: str):
    case_id = input_recording_service.case_id(recording_id)
    recorded_case = test_catalog_service.get_case(case_id)
    try:
        if recorded_case is not None:
            case_deleted = test_catalog_service.delete_case(case_id)
            recording_deleted = case_deleted
        else:
            case_deleted = False
            recording_deleted = input_recording_service.delete_recording(recording_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not recording_deleted and not case_deleted:
        raise HTTPException(status_code=404, detail="Recording not found")
    return {"deleted": True, "id": recording_id}


@app.put("/api/recordings/{recording_id}/timeline")
def update_recording_timeline(recording_id: str, payload: RecordingTimelineUpdate):
    try:
        return input_recording_service.update_timeline(recording_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="Recording not found")


@app.post("/api/recordings/{recording_id}/recompile")
def recompile_recording(recording_id: str, payload: RecordingRecompileCreate):
    try:
        return input_recording_service.recompile(recording_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="Recording not found")


@app.post("/api/recordings/{recording_id}/preflight")
def preflight_recording(recording_id: str, payload: RecordingPreflightCreate):
    try:
        return input_recording_service.preflight(recording_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="Recording not found")


@app.post("/api/recordings/{session_id}/stop")
def stop_recording(session_id: str, payload: RecordingStopCreate):
    try:
        recording = input_recording_service.stop(session_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="Recording session not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    test_case = test_catalog_service.create_recorded_case(
        recording["name"],
        recording["path"],
        recording["map_name"],
        recording["description"],
    )
    recording["test_case"] = test_case
    return recording


@app.post("/api/runs")
def create_run(payload: RunCreate):
    return test_runner.create_run(payload, background=True)


@app.get("/api/runs")
def list_runs():
    return test_runner.list_runs()


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    run = test_runner.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@app.get("/api/reports/summary")
def report_summary():
    summaries = [
        test_runner.summary(),
        test_catalog_service.summary(),
        automation_service.summary(),
    ]
    total = sum(summary["total"] for summary in summaries)
    passed = sum(summary["passed"] for summary in summaries)
    failed = sum(summary["failed"] for summary in summaries)
    running = sum(summary.get("running", 0) for summary in summaries)
    queued = sum(summary.get("queued", 0) for summary in summaries)
    skipped = sum(summary.get("skipped", 0) for summary in summaries)
    canceled = sum(summary.get("canceled", 0) for summary in summaries)
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "running": running,
        "queued": queued,
        "skipped": skipped,
        "canceled": canceled,
        "pass_rate": round((passed / total) * 100, 2) if total else 0,
    }


@app.post("/api/ci/pipelines", status_code=201)
def create_ci_pipeline(payload: CiPipelineCreate):
    try:
        return ci_pipeline_service.create_pipeline(payload, background=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/ci/webhook", status_code=201)
async def create_ci_pipeline_webhook(
    request: Request,
    x_ci_signature: str | None = Header(default=None, alias="X-CI-Signature"),
):
    raw_body = await request.body()
    if not ci_pipeline_service.verify_webhook_signature(raw_body, x_ci_signature):
        raise HTTPException(
            status_code=401,
            detail="Invalid CI webhook signature.",
        )
    try:
        payload = CiPipelineCreate.model_validate_json(raw_body)
        return ci_pipeline_service.create_pipeline(payload, background=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/ci/pipelines")
def list_ci_pipelines(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    return ci_pipeline_service.list_pipelines(page=page, page_size=page_size)


@app.get("/api/ci/summary")
def get_ci_summary():
    return ci_pipeline_service.summary()


@app.get("/api/ci/pipelines/{pipeline_id}")
def get_ci_pipeline(pipeline_id: str):
    pipeline = ci_pipeline_service.get_pipeline(pipeline_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="CI pipeline not found")
    return pipeline


@app.get("/api/ci/pipelines/{pipeline_id}/junit.xml")
def export_ci_pipeline_junit(pipeline_id: str):
    report = ci_pipeline_service.junit_report(pipeline_id)
    if report is None:
        raise HTTPException(status_code=404, detail="CI pipeline not found")
    return Response(content=report, media_type="application/xml")


@app.post("/api/ci/pipelines/{pipeline_id}/cancel")
def cancel_ci_pipeline(pipeline_id: str):
    pipeline = ci_pipeline_service.request_cancel(pipeline_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="CI pipeline not found")
    return pipeline


@app.post("/api/ci/pipelines/{pipeline_id}/retry", status_code=201)
def retry_ci_pipeline(pipeline_id: str):
    try:
        pipeline = ci_pipeline_service.retry_pipeline(pipeline_id, background=True)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if pipeline is None:
        raise HTTPException(status_code=404, detail="CI pipeline not found")
    return pipeline


@app.get("/api/ci/test-plans")
def list_ci_test_plans():
    return ci_pipeline_service.list_test_plans()


@app.put("/api/ci/test-plans/{plan_id}")
def upsert_ci_test_plan(plan_id: str, payload: CiTestPlanUpsert):
    if plan_id != payload.id:
        raise HTTPException(status_code=400, detail="Path plan_id must match payload.id")
    try:
        return ci_pipeline_service.upsert_test_plan(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/ci/test-plans/{plan_id}")
def delete_ci_test_plan(plan_id: str):
    if not ci_pipeline_service.delete_test_plan(plan_id):
        raise HTTPException(status_code=404, detail="CI test plan not found")
    return {"deleted": True, "id": plan_id}


@app.get("/api/ci/device-leases")
def list_ci_device_leases():
    return ci_pipeline_service.list_device_leases()


@app.post("/api/agent/tasks")
def create_agent_task(payload: AgentTaskRequest):
    return agent_orchestrator.run(payload)


@app.post("/api/agent/generate-test-case")
def generate_agent_test_case(payload: AgentTaskRequest):
    request = AgentTaskRequest(
        message=payload.message,
        task_type="test_case_generation",
        target_platforms=payload.target_platforms,
        context=payload.context,
        auto_confirm=payload.auto_confirm,
    )
    return agent_orchestrator.run(request)


@app.post("/api/agent/generate-testspec")
def generate_agent_testspec(payload: AgentTaskRequest):
    request = AgentTaskRequest(
        message=payload.message,
        task_type="test_case_generation",
        target_platforms=payload.target_platforms,
        context=payload.context,
        auto_confirm=False,
    )
    return agent_orchestrator.generate_testspec(request)


@app.post("/api/agent/generate-testspec-async")
def generate_agent_testspec_async(payload: AgentTaskRequest):
    request = AgentTaskRequest(
        message=payload.message,
        task_type="test_case_generation",
        target_platforms=payload.target_platforms,
        context=payload.context,
        auto_confirm=False,
    )
    return agent_orchestrator.start_testspec_generation(request)


@app.post("/api/agent/tasks/{task_id}/approve-testspec", status_code=202)
def approve_agent_testspec(task_id: str, payload: TestSpecReviewRequest):
    try:
        response = agent_orchestrator.generation_jobs.submit(task_id, "approve_testspec", {
            "edited_testspec": payload.testspec, "review_comments": payload.review_comments, "llm_config": payload.llm,
        })
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"确认测试规格失败：{exc}")
    if response is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return response


@app.post("/api/agent/tasks/{task_id}/regenerate-testspec", status_code=202)
def regenerate_agent_testspec(task_id: str, payload: AgentRegenerateRequest):
    try:
        response = agent_orchestrator.generation_jobs.submit(task_id, "regenerate_testspec", {
            "user_feedback": payload.user_feedback, "edited_testspec": payload.testspec, "llm_config": payload.llm,
        })
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"重新生成测试规格失败：{exc}")
    if response is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return response


@app.post("/api/agent/tasks/{task_id}/regenerate-patch", status_code=202)
def regenerate_agent_patch(task_id: str, payload: AgentRegenerateRequest):
    try:
        response = agent_orchestrator.generation_jobs.submit(task_id, "regenerate_patch", {
            "user_feedback": payload.user_feedback, "llm_config": payload.llm,
        })
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"重新生成代码补丁失败：{exc}")
    if response is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return response


@app.post("/api/agent/tasks/{task_id}/approve-patch", status_code=202)
def approve_agent_patch(task_id: str, payload: PatchApprovalRequest):
    try:
        response = agent_orchestrator.generation_jobs.submit(task_id, "approve_patch", {
            "execute_build": payload.execute_build, "execute_test": payload.execute_test,
            "review_comments": payload.review_comments, "llm_config": payload.llm,
        })
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"确认代码补丁失败：{exc}")
    if response is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return response


@app.post("/api/agent/tasks/{task_id}/cancel")
def cancel_agent_task(task_id: str):
    response = agent_orchestrator.cancel_task(task_id)
    if response is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return response


@app.get("/api/agent/tasks")
def list_agent_tasks(limit: int = Query(default=20, ge=1, le=100)):
    return agent_orchestrator.list_tasks(limit=limit)


@app.get("/api/agent/tasks/{task_id}")
def get_agent_task(task_id: str):
    task = agent_orchestrator.get_task_response(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return task


@app.get("/api/agent/tools")
def list_agent_tools():
    return agent_orchestrator.list_tools()


@app.get("/api/agent/case-drafts")
def list_agent_case_drafts(limit: int = Query(default=20, ge=1, le=100)):
    return agent_orchestrator.list_case_drafts(limit=limit)


@app.get("/api/agent/case-drafts/{draft_id}")
def get_agent_case_draft(draft_id: str):
    draft = agent_orchestrator.get_case_draft(draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="生成草稿不存在")
    return draft


@app.post("/api/agent/case-drafts/{draft_id}/promote")
def promote_agent_case_draft(draft_id: str):
    try:
        promoted = agent_orchestrator.promote_case_draft(draft_id)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"确认生成草稿失败：{exc}")
    if promoted is None:
        raise HTTPException(status_code=404, detail="生成草稿不存在")
    if not promoted.get("promoted"):
        raise HTTPException(status_code=400, detail=promoted)
    return promoted
