"""Lazy, job-scoped dependencies. No API imports, catalog seeding or recovery."""
from __future__ import annotations

import os
from functools import cached_property
from pathlib import Path


class WorkerServices:
    HANDLERS = {
        "basic_run": ("runner", "execute_job"),
        "automation_run": ("automation", "execute_automation_job"),
        "buildgraph_run": ("automation", "execute_buildgraph_job"),
        "test_case_run": ("catalog", "execute_case_job"),
        "test_run_batch": ("batches", "execute_job"),
        "ci_pipeline": ("ci", "execute_pipeline_job"),
        "integration_submit": ("integrations", "execute_delegated_submit"),
        "agent_generation": ("agent_jobs", "execute"),
        "agent_execution": ("agent_jobs", "execute"),
        "test_design_generation": ("design", "execute_queue_job"),
        "chaos_run": ("chaos", "execute_job"),
        "performance_fault_run": ("faults", "execute_job"),
        "load_test_run": ("load", "execute_job"),
        "visual_inspection": ("visual", "execute_job"),
    }

    def __init__(self, database, queue, adb):
        self.database, self.queue, self.adb = database, queue, adb
        configured = os.getenv("LYRA_ARTIFACT_ROOT", "").strip()
        self.root = (Path(configured).expanduser().resolve() if configured
                     else Path(__file__).resolve().parents[3] / "data")

    def handler(self, kind):
        try:
            service, method = self.HANDLERS[kind]
        except KeyError:
            raise ValueError(f"Unsupported execution kind: {kind}") from None
        return getattr(getattr(self, service), method)

    @cached_property
    def config(self):
        from app.config import get_unreal_project_config
        return get_unreal_project_config()

    @cached_property
    def report_root(self):
        return (self.root / "automation_reports" if os.getenv("LYRA_ARTIFACT_ROOT", "").strip()
                else self.config.project_root / "Saved" / "AutomationPlatformReports")

    @cached_property
    def events(self):
        from app.services.integrations.store import IntegrationEventStore
        return IntegrationEventStore(self.database)

    @cached_property
    def runner(self):
        from app.services.runner import TestRunner
        service = TestRunner(self.adb, database=self.database, job_queue=self.queue, restore_runs=False)
        service.store.terminal_result_sink = self.events
        return service

    @cached_property
    def automation(self):
        from app.services.automation import AutomationService
        service = AutomationService(self.config, adb_service=self.adb, database=self.database,
            job_queue=self.queue, report_root=self.report_root, restore_runs=False)
        service.store.terminal_result_sink = self.events
        return service

    @cached_property
    def bridge(self):
        from app.runtime_network import replay_bridge_control_plane_url
        from app.services.replay_bridge_rpc import RemoteReplayBridgeHub
        return RemoteReplayBridgeHub(replay_bridge_control_plane_url(), os.getenv("LYRA_WORKER_TOKEN", ""))

    @cached_property
    def recording(self):
        from app.services.input_recording import InputRecordingService
        # Playback belongs to the supervised device worker, under its device fence.
        return InputRecordingService(self.adb, self.config, recording_dir=self.root / "recordings",
            evidence_root=self.root / "replay_runs", replay_bridge_hub=self.bridge)

    @cached_property
    def artifacts(self):
        from app.services.artifact_storage import ArtifactStorage
        return ArtifactStorage(self.root, additional_roots=[self.report_root,
            self.config.project_root / "UnrealTrace" / "Store"])

    @cached_property
    def visual(self):
        from app.services.visual_inspection.service import VisualInspectionService
        return VisualInspectionService(self.database, self.artifacts, self.queue)

    @cached_property
    def catalog(self):
        from app.services.catalog import TestCatalogService
        from app.services.execution_nodes import ExecutionNodeRegistry
        return TestCatalogService(self.adb, database=self.database, job_queue=self.queue,
            recording_service=self.recording, automation_service=self.automation,
            node_registry=ExecutionNodeRegistry(self.database), artifact_root=self.root,
            visual_inspection_service=self.visual, terminal_result_sink=self.events,
            initialize_catalog=False)

    @cached_property
    def batches(self):
        from app.services.run_batches import TestRunBatchService
        return TestRunBatchService(catalog_service=self.catalog, database=self.database, job_queue=self.queue)

    @cached_property
    def ci(self):
        from app.services.ci import CiPipelineService
        return CiPipelineService(self.catalog, job_queue=self.queue, artifact_root=self.root / "runs",
            visual_inspection_service=self.visual, terminal_result_sink=self.events, initialize_plans=False)

    @cached_property
    def integrations(self):
        from app.services.integrations.run_facade import IntegrationRunFacade
        return IntegrationRunFacade(self.database, self.catalog, self.queue,
            provider_id=os.getenv("AGENT_PLATFORM_ID", "platform-local").strip() or "platform-local",
            automation=self.automation, ci=self.ci)

    @cached_property
    def agent(self):
        from app.services.agent.orchestrator import AgentOrchestrator
        return AgentOrchestrator(catalog_service=self.catalog, database=self.database,
            job_queue=self.queue, restore_records=False)

    @cached_property
    def agent_jobs(self):
        return self.agent.generation_jobs

    @cached_property
    def design(self):
        from app.services.test_design.orchestrator import TestDesignOrchestrator
        return TestDesignOrchestrator(database=self.database, agent_orchestrator=self.agent, job_queue=self.queue)

    @cached_property
    def chaos(self):
        from app.services.chaos_execution import ChaosActionExecutor, ChaosAssertionEvaluator
        from app.services.chaos_recording_adapter import ChaosRecordingAdapter
        from app.services.chaos_run_service import ChaosRunService
        from app.services.chaos_topology_runtime import ChaosTopologyRuntime
        from app.services.network_chaos_injector import NetworkChaosInjector
        recording = ChaosRecordingAdapter(self.root / "recordings")
        return ChaosRunService(self.database, self.queue,
            ChaosTopologyRuntime(self.config, self.adb, self.bridge), self.root / "chaos_runs",
            network_injector=NetworkChaosInjector(self.bridge),
            action_executor=ChaosActionExecutor(self.bridge, recording),
            assertion_evaluator=ChaosAssertionEvaluator(self.bridge), recording_adapter=recording,
            recover_on_start=False)

    @cached_property
    def faults(self):
        from app.services.performance_fault_service import PerformanceFaultService
        from app.services.performance_fault_runtime import PerformanceFaultTargetRuntime
        from app.services.performance_ingest import PerformanceIngestStore
        return PerformanceFaultService(self.database, self.queue, self.bridge,
            PerformanceIngestStore(self.database), self.root / "performance_fault_runs",
            runtime=PerformanceFaultTargetRuntime(self.config, self.adb, self.bridge))

    @cached_property
    def load(self):
        from app.runtime_network import replay_bridge_ws_url
        from app.services.load_testing.service import LoadTestingService
        from app.services.load_testing.server_metrics import HttpJsonServerMetricsProvider
        return LoadTestingService(self.database, self.queue, self.root / "load_runs",
            default_client_executable=self.config.windows_client_exe,
            default_server_executable=self.config.windows_server_exe, replay_bridge_hub=self.bridge,
            bridge_ws_url=replay_bridge_ws_url(), server_metrics_provider=HttpJsonServerMetricsProvider.from_environment())
