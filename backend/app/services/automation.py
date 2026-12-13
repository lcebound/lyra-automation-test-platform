from __future__ import annotations

import json
import os
import signal
from app.services.device_access import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from statistics import median
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.config import UnrealProjectConfig
from app.database import Database
from app.services.adb import AdbService
from app.services.execution_queue import ExecutionCancelled, ExecutionContext, PersistentExecutionQueue
from app.services.execution_drivers import create_default_driver_registry
from app.services.execution_drivers.registry import ExecutionDriverRegistry
from app.services.performance import PerformanceCollector
from app.services.runtime_store import RuntimeStore

AutomationKind = Literal["gauntlet", "automation_driver"]
AutomationStatus = Literal["dry_run", "queued", "running", "passed", "failed", "canceled"]
BuildGraphStatus = Literal["dry_run", "queued", "running", "passed", "failed", "canceled"]
TargetKind = Literal["android", "windows_client", "windows_server", "windows_editor"]
PerformanceTool = Literal["csv_profiler", "unreal_insights", "none"]
EditorRhi = Literal["dx11", "dx12"]
EditorScalability = Literal["low", "medium", "high", "epic", "cinematic"]
EditorDataLayerState = Literal["unloaded", "loaded", "activated"]

DEFAULT_DRIVER_BY_SUITE = {
    "gauntlet_boot": "gauntlet.native",
    "gauntlet_csv_profiler": "gauntlet.native",
    "automation_driver_target": "unreal.target_automation",
    "automation_platform_cqtest": "unreal.cqtest_profiled",
    "automation_platform_minimal_cqtest": "unreal.editor_cqtest",
    "automation_platform_editor_pie": "unreal.editor_pie_profiled",
}


def _validate_command_args(values: list[str]) -> list[str]:
    forbidden = {"&", "|", "<", ">", "^", "`", '"', "%", "!", "\r", "\n"}
    for value in values:
        if any(character in value for character in forbidden):
            raise ValueError("extra_args contains a forbidden shell metacharacter")
    return values


def _validate_command_value(value: str | None) -> str | None:
    if value is not None:
        _validate_command_args([value])
    return value


class AutomationRunCreate(BaseModel):
    suite_id: str
    target_id: str = "android_device"
    device_id: str = "demo-device-001"
    execute: bool = False
    run_test: str | None = None
    map_name: str | None = None
    performance_tool: PerformanceTool = "csv_profiler"
    extra_args: list[str] = Field(default_factory=list)
    client_count: int | None = None
    server_address: str | None = None
    profile_seconds: int | None = None
    profile_server: bool | None = None
    client_random_walk: bool | None = None
    random_walk_change_seconds: float | None = None
    build_path: str | None = None
    editor_experiment: "EditorExperimentConfig | None" = None

    _safe_extra_args = field_validator("extra_args")(_validate_command_args)
    _safe_command_values = field_validator(
        "run_test", "map_name", "device_id", "server_address", "build_path"
    )(_validate_command_value)


class AutomationMatrixRunCreate(BaseModel):
    suite_id: str
    target_ids: list[str] = Field(default_factory=lambda: ["android_device"])
    device_ids: list[str] = Field(default_factory=lambda: ["demo-device-001"])
    execute: bool = False
    run_tests: list[str] = Field(default_factory=list)
    map_names: list[str] = Field(default_factory=list)
    performance_tool: PerformanceTool = "csv_profiler"
    extra_args: list[str] = Field(default_factory=list)

    _safe_extra_args = field_validator("extra_args")(_validate_command_args)
    _safe_run_tests = field_validator("run_tests", "map_names", "device_ids")(_validate_command_args)


class EditorDataLayerOverride(BaseModel):
    name: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9_.:/-]+$")
    state: EditorDataLayerState = "activated"


class EditorDataLayerSet(BaseModel):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    layers: list[EditorDataLayerOverride] = Field(default_factory=list)


class EditorExperimentConfig(BaseModel):
    matrix_id: str = ""
    variant_id: str = ""
    control_variant_id: str = ""
    rhi: EditorRhi = "dx12"
    scalability: EditorScalability = "epic"
    data_layer_set: str = Field(default="baseline", min_length=1, max_length=128)
    data_layers: list[EditorDataLayerOverride] = Field(default_factory=list)
    resolution_x: int = Field(default=1920, ge=320, le=7680)
    resolution_y: int = Field(default=1080, ge=240, le=4320)
    screen_percentage: int = Field(default=100, ge=25, le=200)
    warmup_seconds: int = Field(default=15, ge=0, le=300)
    sample_seconds: int = Field(default=45, ge=1, le=900)
    repeat_index: int = Field(default=1, ge=1, le=20)


class EditorMatrixRunCreate(BaseModel):
    execute: bool = False
    run_test: str = "Lyra.Editor.Performance.Profile"
    map_name: str | None = None
    performance_tool: Literal["csv_profiler", "unreal_insights"] = "csv_profiler"
    rhis: list[EditorRhi] = Field(default_factory=lambda: ["dx12"])
    scalability_levels: list[EditorScalability] = Field(default_factory=lambda: ["epic"])
    data_layer_sets: list[EditorDataLayerSet] = Field(
        default_factory=lambda: [EditorDataLayerSet(name="baseline")]
    )
    resolution_x: int = Field(default=1920, ge=320, le=7680)
    resolution_y: int = Field(default=1080, ge=240, le=4320)
    screen_percentage: int = Field(default=100, ge=25, le=200)
    warmup_seconds: int = Field(default=15, ge=0, le=300)
    sample_seconds: int = Field(default=45, ge=1, le=900)
    repeat_count: int = Field(default=3, ge=1, le=20)

    _safe_command_values = field_validator("run_test", "map_name")(_validate_command_value)


AutomationRunCreate.model_rebuild()


class BuildGraphRunCreate(BaseModel):
    target_id: str = "windows_client"
    device_id: str = "demo-device-001"
    execute: bool = False
    run_test: str = "Project"
    map_name: str | None = None
    configuration: str | None = None
    build: bool = True
    cook: bool = True
    run_tests: bool = True
    extra_args: list[str] = Field(default_factory=list)

    _safe_extra_args = field_validator("extra_args")(_validate_command_args)
    _safe_command_values = field_validator("run_test", "map_name", "device_id")(_validate_command_value)


@dataclass(frozen=True)
class AutomationSuite:
    id: str
    name: str
    kind: AutomationKind
    driver_id: str
    description: str
    default_run_test: str
    command_note: str


@dataclass(frozen=True)
class TargetProfile:
    id: str
    name: str
    kind: TargetKind
    platform: str
    configuration: str
    build_path: Path
    device: str
    description: str


@dataclass
class AutomationRun:
    id: str
    suite_id: str
    suite_name: str
    kind: AutomationKind
    target_id: str
    target_name: str
    device_id: str
    report_path: str
    command: str
    status: AutomationStatus
    created_at: str
    finished_at: str | None = None
    exit_code: int | None = None
    output_tail: list[str] = field(default_factory=list)
    trace_store_path: str = ""
    trace_file_path: str = ""
    remote_trace_file_path: str = ""
    trace_files: list[str] = field(default_factory=list)
    performance_tool: str = "csv_profiler"
    upload_dir: str = ""
    validation: dict = field(default_factory=dict)
    execution_source: str = "real"
    driver_id: str = ""
    editor_experiment: dict = field(default_factory=dict)
    performance_summary: dict = field(default_factory=dict)


@dataclass
class BuildGraphRun:
    id: str
    target_id: str
    target_name: str
    device_id: str
    script_path: str
    command: str
    status: BuildGraphStatus
    created_at: str
    finished_at: str | None = None
    exit_code: int | None = None
    output_tail: list[str] = field(default_factory=list)
    options: dict = field(default_factory=dict)
    execution_source: str = "real"


class AutomationService:
    def __init__(
        self,
        config: UnrealProjectConfig,
        adb_service: AdbService | None = None,
        db_path: Path | None = None,
        database: Database | None = None,
        job_queue: PersistentExecutionQueue | None = None,
        execution_drivers: ExecutionDriverRegistry | None = None,
        report_root: Path | None = None,
        restore_runs: bool = True,
    ) -> None:
        self.config = config
        self.adb_service = adb_service
        self.performance = PerformanceCollector()
        self.execution_drivers = execution_drivers or create_default_driver_registry(config, self.performance)
        self.job_queue = job_queue
        self.report_root = report_root
        self._lock = threading.RLock()
        self.store = RuntimeStore(database or db_path) if (database or db_path) else None
        restored_runs = self.store.load("automation_run") if self.store and restore_runs else []
        restored_builds = self.store.load("buildgraph_run") if self.store and restore_runs else []
        recover_interrupted = job_queue is None
        self.runs = {
            run.id: run
            for run in (
                self._restore_automation(item, recover_interrupted=recover_interrupted)
                for item in restored_runs
            )
        }
        self.buildgraph_runs = {
            run.id: run
            for run in (
                self._restore_buildgraph(item, recover_interrupted=recover_interrupted)
                for item in restored_builds
            )
        }
        self.targets = {
            "android_device": TargetProfile(
                id="android_device",
                name="Android Device",
                kind="android",
                platform="Android",
                configuration="Development",
                build_path=config.android_apk,
                device="Android",
                description="Android real device through adb and Gauntlet device handling.",
            ),
            "windows_client": TargetProfile(
                id="windows_client",
                name="Windows Client",
                kind="windows_client",
                platform="Win64",
                configuration="Development",
                build_path=config.windows_client_exe,
                device="Win64",
                description="Local Windows Lyra client executable.",
            ),
            "windows_server": TargetProfile(
                id="windows_server",
                name="Windows Server",
                kind="windows_server",
                platform="Win64",
                configuration="Development",
                build_path=config.windows_server_exe,
                device="Win64",
                description="Local Windows Lyra dedicated server executable.",
            ),
            "windows_editor": TargetProfile(
                id="windows_editor",
                name="Windows Editor PIE",
                kind="windows_editor",
                platform="Win64",
                configuration="Development",
                build_path=(
                    config.engine_root / "Engine" / "Binaries" / "Win64" / "UnrealEditor.exe"
                ),
                device="Win64Editor",
                description="Local Unreal Editor PIE with a real RHI and controlled render profile.",
            ),
        }
        self.suites = {
            "gauntlet_boot": AutomationSuite(
                id="gauntlet_boot",
                name="Lyra Gauntlet BootTest",
                kind="gauntlet",
                driver_id="gauntlet.native",
                description=(
                    "Runs Lyra's existing Gauntlet node LyraTest.BootTest. "
                    "Use this as the first reliable smoke test for install, launch, and boot health."
                ),
                default_run_test="LyraTest.BootTest",
                command_note="RunUAT RunUnreal with -test=LyraTest.BootTest.",
            ),
            "automation_driver_target": AutomationSuite(
                id="automation_driver_target",
                name="Automation Driver Target Test",
                kind="automation_driver",
                driver_id="unreal.target_automation",
                description=(
                    "Runs Unreal target automation through Gauntlet's UE.TargetAutomation node. "
                    "Use run_test to point at CQTest, Automation Driver, or Automation Spec filters."
                ),
                default_run_test="Project",
                command_note="RunUAT RunUnreal with -test=UE.TargetAutomation and -RunTest=<filter>.",
            ),
            "automation_platform_cqtest": AutomationSuite(
                id="automation_platform_cqtest",
                name="Automation Platform TargetAutomation With Profiler",
                kind="gauntlet",
                driver_id="unreal.cqtest_profiled",
                description=(
                    "Runs CQTest through UE.TargetAutomation's editor/client flow with a profiler controller "
                    "attached to the client."
                ),
                default_run_test="AutomationPlatform.TargetAutomationWithProfiler",
                command_note=(
                    "RunUAT RunUnreal with -test=AutomationPlatform.TargetAutomationWithProfiler, "
                    "-RunTest=<filter>, and profiler parameters."
                ),
            ),
            "automation_platform_minimal_cqtest": AutomationSuite(
                id="automation_platform_minimal_cqtest",
                name="MinimalWorld Editor CQTest",
                kind="automation_driver",
                driver_id="unreal.editor_cqtest",
                description=(
                    "Runs EditorContext CQTests directly in UnrealEditor-Cmd with NullRHI and no game map, "
                    "client, server, bot, or performance profiler."
                ),
                default_run_test="Lyra.Basic.MinimalWorld",
                command_note="UnrealEditor-Cmd -NullRHI -NoSound -ExecCmds=Automation RunTests <filter>; Quit.",
            ),
            "automation_platform_editor_pie": AutomationSuite(
                id="automation_platform_editor_pie",
                name="Editor PIE Render Performance",
                kind="automation_driver",
                driver_id="unreal.editor_pie_profiled",
                description=(
                    "Loads a map in Unreal Editor, starts PIE with a real RHI, applies a controlled "
                    "scalability/Data Layer profile, warms up, and captures CSV or Insights data."
                ),
                default_run_test="Lyra.Editor.Performance.Profile",
                command_note=(
                    "Each DX11/DX12 variant starts a fresh UnrealEditor process and consumes an "
                    "immutable EditorExperimentProfile.json."
                ),
            ),
            "gauntlet_csv_profiler": AutomationSuite(
                id="gauntlet_csv_profiler",
                name="Automation Platform CSV Profiler",
                kind="gauntlet",
                driver_id="gauntlet.native",
                description=(
                    "Runs the fixed AutomationPlatformPerformanceTest Gauntlet test. "
                    "It uses one shared in-game Gauntlet controller to warm up, capture CSV Profiler data, and end the test."
                ),
                default_run_test="AutomationPlatformPerformanceTest",
                command_note="RunUAT RunUnreal with -test=AutomationPlatformPerformanceTest, -uploaddir, and CSV Profiler commands.",
            ),
        }

    def list_suites(self) -> list[dict]:
        return [asdict(suite) for suite in self.suites.values()]

    def list_targets(self) -> list[dict]:
        targets = []
        for target in self.targets.values():
            data = asdict(target)
            data["build_path"] = str(target.build_path)
            data["build_exists"] = target.build_path.exists()
            targets.append(data)
        return targets

    def create_run(
        self,
        payload: AutomationRunCreate,
        background: bool = True,
        context: ExecutionContext | None = None,
        run_id: str | None = None,
    ) -> dict:
        suite = self.suites.get(payload.suite_id)
        if not suite:
            raise KeyError(payload.suite_id)
        target = self.targets.get(payload.target_id)
        if not target:
            raise KeyError(payload.target_id)
        driver = self.execution_drivers.get(suite.driver_id)
        driver.validate(suite, target, payload)

        run_id = run_id or str(uuid.uuid4())
        with self._lock:
            existing = self.runs.get(run_id)
            if existing is not None:
                return self._serialize(existing)
        display_device_id = self._device_id_for_target(target, payload.device_id)
        command, report_path, trace_store_path, trace_file_path, remote_trace_file_path = self._build_command(
            suite,
            target,
            payload,
            run_id,
        )
        run = AutomationRun(
            id=run_id,
            suite_id=suite.id,
            suite_name=suite.name,
            kind=suite.kind,
            target_id=target.id,
            target_name=target.name,
            device_id=display_device_id,
            report_path=str(report_path),
            command=command,
            status=(
                "queued"
                if payload.execute and background and self.job_queue
                else "running" if payload.execute else "dry_run"
            ),
            created_at=datetime.now(timezone.utc).isoformat(),
            trace_store_path=str(trace_store_path),
            trace_file_path=str(trace_file_path),
            remote_trace_file_path=remote_trace_file_path,
            performance_tool=payload.performance_tool,
            upload_dir=str(report_path / "Performance"),
            execution_source="simulated" if display_device_id.startswith("demo-") or not payload.execute else "real",
            driver_id=suite.driver_id,
            editor_experiment=(
                payload.editor_experiment.model_dump() if payload.editor_experiment else {}
            ),
        )
        if driver.validates_run_filter:
            run.validation = self.validate_run_filter(payload.run_test or suite.default_run_test, payload.map_name)
        with self._lock:
            self.runs[run.id] = run
            self._persist_automation(run)

        staging_issue = self._staged_controller_issue(suite, target)
        if payload.execute and staging_issue:
            run.status = "failed"
            run.exit_code = -2
            run.finished_at = datetime.now(timezone.utc).isoformat()
            run.output_tail = [
                "AutomationPlatform.TargetAutomationWithProfiler was not started because the staged build is stale.",
                staging_issue,
                "Rebuild and stage the target so the profiler Gauntlet controller is included in the packaged build.",
            ]
            self._persist_automation(run)
            return self._serialize(run)

        if payload.execute and background and self.job_queue:
            self.job_queue.enqueue(
                "automation_run",
                {"run": self._serialize(run)},
                job_key=f"automation-run:{run.id}",
                target_platform=target.kind,
                target_id=run.device_id,
            )
        elif payload.execute and background:
            threading.Thread(target=self._execute, args=(run,), daemon=True).start()
        elif payload.execute:
            self._execute(run, context)
        else:
            run.finished_at = datetime.now(timezone.utc).isoformat()
            run.output_tail = [
                "Dry run only. Command was generated but not executed.",
                "Set execute=true after confirming target build, device, and Unreal automation filters.",
            ]

        self._persist_automation(run)

        return self._serialize(run)

    def list_runs(self) -> list[dict]:
        self._refresh()
        with self._lock:
            runs = [self._serialize(run) for run in self.runs.values()]
        self._attach_editor_comparisons(runs)
        return runs

    def get_run(self, run_id: str) -> dict | None:
        return next((run for run in self.list_runs() if run["id"] == run_id), None)

    def create_matrix_runs(self, payload: AutomationMatrixRunCreate) -> dict:
        target_ids = payload.target_ids or ["android_device"]
        run_tests = payload.run_tests or [None]
        map_names = payload.map_names or [None]
        device_ids = payload.device_ids or ["demo-device-001"]
        runs = []
        for target_id in target_ids:
            target = self.targets.get(target_id)
            if not target:
                raise KeyError(target_id)
            selected_device_ids = device_ids if target.kind == "android" else [self._device_id_for_target(target, "")]
            for device_id in selected_device_ids:
                for run_test in run_tests:
                    for map_name in map_names:
                        runs.append(
                            self.create_run(
                                AutomationRunCreate(
                                    suite_id=payload.suite_id,
                                    target_id=target_id,
                                    device_id=device_id,
                                    execute=payload.execute,
                                    run_test=run_test,
                                    map_name=map_name,
                                    performance_tool=payload.performance_tool,
                                    extra_args=payload.extra_args,
                                )
                            )
                        )
        return {
            "count": len(runs),
            "matrix": {
                "suite_id": payload.suite_id,
                "target_ids": target_ids,
                "device_ids": device_ids,
                "run_tests": run_tests,
                "map_names": map_names,
            },
            "runs": runs,
        }

    def create_editor_matrix_runs(self, payload: EditorMatrixRunCreate) -> dict:
        map_name = payload.map_name or self.config.default_map
        data_layer_sets = payload.data_layer_sets or [EditorDataLayerSet(name="baseline")]
        matrix_id = str(uuid.uuid4())
        control_variant_id = ""
        runs: list[dict] = []
        for rhi in payload.rhis:
            for scalability in payload.scalability_levels:
                for layer_set in data_layer_sets:
                    variant_id = (
                        f"{rhi}-{scalability}-{layer_set.name}-"
                        f"{payload.resolution_x}x{payload.resolution_y}-sp{payload.screen_percentage}"
                    )
                    if not control_variant_id:
                        control_variant_id = variant_id
                    for repeat_index in range(1, payload.repeat_count + 1):
                        experiment = EditorExperimentConfig(
                            matrix_id=matrix_id,
                            variant_id=variant_id,
                            control_variant_id=control_variant_id,
                            rhi=rhi,
                            scalability=scalability,
                            data_layer_set=layer_set.name,
                            data_layers=layer_set.layers,
                            resolution_x=payload.resolution_x,
                            resolution_y=payload.resolution_y,
                            screen_percentage=payload.screen_percentage,
                            warmup_seconds=payload.warmup_seconds,
                            sample_seconds=payload.sample_seconds,
                            repeat_index=repeat_index,
                        )
                        runs.append(
                            self.create_run(
                                AutomationRunCreate(
                                    suite_id="automation_platform_editor_pie",
                                    target_id="windows_editor",
                                    device_id="local-windows-editor",
                                    execute=payload.execute,
                                    run_test=payload.run_test,
                                    map_name=map_name,
                                    performance_tool=payload.performance_tool,
                                    editor_experiment=experiment,
                                )
                            )
                        )
        return {
            "count": len(runs),
            "matrix_id": matrix_id,
            "matrix": {
                "suite_id": "automation_platform_editor_pie",
                "target_id": "windows_editor",
                "map_name": map_name,
                "rhis": payload.rhis,
                "scalability_levels": payload.scalability_levels,
                "data_layer_sets": [item.model_dump() for item in data_layer_sets],
                "repeat_count": payload.repeat_count,
            },
            "runs": runs,
        }

    @staticmethod
    def _attach_editor_comparisons(runs: list[dict]) -> None:
        metric_names = (
            "avg_fps",
            "avg_frame_time_ms",
            "p95_frame_time_ms",
            "p99_frame_time_ms",
            "one_percent_low_fps",
            "avg_game_thread_time_ms",
            "avg_render_thread_time_ms",
            "avg_gpu_time_ms",
            "memory_peak_mb",
            "hitch_count",
        )
        grouped: dict[str, dict[str, list[dict]]] = {}
        for run in runs:
            experiment = run.get("editor_experiment") or {}
            matrix_id = str(experiment.get("matrix_id") or "")
            variant_id = str(experiment.get("variant_id") or "")
            if matrix_id and variant_id:
                grouped.setdefault(matrix_id, {}).setdefault(variant_id, []).append(run)

        for variants in grouped.values():
            aggregates: dict[str, dict] = {}
            for variant_id, variant_runs in variants.items():
                metrics: dict[str, float] = {}
                for metric_name in metric_names:
                    values = [
                        float((run.get("performance_summary") or {}).get(metric_name))
                        for run in variant_runs
                        if isinstance((run.get("performance_summary") or {}).get(metric_name), (int, float))
                    ]
                    if values:
                        metrics[metric_name] = round(median(values), 4)
                aggregates[variant_id] = {
                    "sample_runs": len(
                        [run for run in variant_runs if run.get("status") == "passed"]
                    ),
                    "metrics": metrics,
                }

            for variant_id, variant_runs in variants.items():
                for run in variant_runs:
                    experiment = run.get("editor_experiment") or {}
                    control_id = str(experiment.get("control_variant_id") or "")
                    current = aggregates.get(variant_id, {})
                    control = aggregates.get(control_id, {})
                    delta: dict[str, float] = {}
                    for metric_name, current_value in current.get("metrics", {}).items():
                        control_value = control.get("metrics", {}).get(metric_name)
                        if isinstance(control_value, (int, float)) and control_value != 0:
                            delta[metric_name] = round(
                                ((current_value - control_value) / control_value) * 100.0,
                                2,
                            )
                    run["editor_comparison"] = {
                        "variant_id": variant_id,
                        "control_variant_id": control_id,
                        "is_control": variant_id == control_id,
                        "sample_runs": current.get("sample_runs", 0),
                        "median_metrics": current.get("metrics", {}),
                        "delta_percent": delta,
                    }

    def validate_run_filter(self, run_test: str, map_name: str | None = None) -> dict:
        text = run_test.strip()
        if not text:
            return {
                "run_test": run_test,
                "status": "invalid",
                "matched": False,
                "matches": [],
                "message": "RunTest filter is empty.",
                "list_command": self._automation_list_command(map_name),
            }

        matches = self._find_filter_matches(text)
        matched = bool(matches)
        return {
            "run_test": text,
            "status": "matched" if matched else "unknown",
            "matched": matched,
            "matches": matches[:50],
            "message": (
                "Filter text was found in Unreal source or generated artifacts."
                if matched
                else "Filter was not found statically. Run the list command after the project is built to confirm packaged availability."
            ),
            "list_command": self._automation_list_command(map_name),
        }

    def create_buildgraph_run(self, payload: BuildGraphRunCreate, background: bool = True) -> dict:
        target = self.targets.get(payload.target_id)
        if not target:
            raise KeyError(payload.target_id)

        run_id = str(uuid.uuid4())
        script_path = self._write_buildgraph_script(run_id, target, payload)
        command = self._buildgraph_command(script_path, target, payload, run_id)
        run = BuildGraphRun(
            id=run_id,
            target_id=target.id,
            target_name=target.name,
            device_id=self._device_id_for_target(target, payload.device_id),
            script_path=str(script_path),
            command=command,
            status=(
                "queued"
                if payload.execute and background and self.job_queue
                else "running" if payload.execute else "dry_run"
            ),
            created_at=datetime.now(timezone.utc).isoformat(),
            options={
                "run_test": payload.run_test,
                "map_name": payload.map_name or self.config.default_map,
                "configuration": payload.configuration or target.configuration,
                "build": payload.build,
                "cook": payload.cook,
                "run_tests": payload.run_tests,
            },
            execution_source="simulated" if not payload.execute or payload.device_id.startswith("demo-") else "real",
        )
        with self._lock:
            self.buildgraph_runs[run.id] = run
            self._persist_buildgraph(run)
        if payload.execute and background and self.job_queue:
            self.job_queue.enqueue(
                "buildgraph_run",
                {"run": asdict(run)},
                job_key=f"buildgraph-run:{run.id}",
                target_platform=target.kind,
                target_id=run.device_id,
            )
        elif payload.execute and background:
            threading.Thread(target=self._execute_buildgraph, args=(run,), daemon=True).start()
        elif payload.execute:
            self._execute_buildgraph(run)
        else:
            run.finished_at = datetime.now(timezone.utc).isoformat()
            run.output_tail = [
                "Dry run only. BuildGraph XML and command were generated but not executed.",
                "Set execute=true after checking the target build graph options.",
            ]
        self._persist_buildgraph(run)
        return asdict(run)

    def list_buildgraph_runs(self) -> list[dict]:
        self._refresh()
        with self._lock:
            return [asdict(run) for run in self.buildgraph_runs.values()]

    def summary(self) -> dict:
        self._refresh()
        with self._lock:
            snapshot = list(self.runs.values())
        total = len(snapshot)
        passed = sum(1 for run in snapshot if run.status == "passed")
        failed = sum(1 for run in snapshot if run.status == "failed")
        running = sum(1 for run in snapshot if run.status == "running")
        queued = sum(1 for run in snapshot if run.status == "queued")
        canceled = sum(1 for run in snapshot if run.status == "canceled")
        return {
            "total": total,
            "passed": passed,
            "failed": failed,
            "running": running,
            "queued": queued,
            "canceled": canceled,
            "pass_rate": round((passed / total) * 100, 2) if total else 0,
            "official_total": sum(1 for run in snapshot if run.execution_source == "real"),
            "simulated_total": sum(1 for run in snapshot if run.execution_source == "simulated"),
        }

    def run_target_automation(
        self,
        target_platform: str,
        device_id: str,
        run_test: str,
        map_name: str | None = None,
        extra_args: list[str] | None = None,
        performance_tool: PerformanceTool = "csv_profiler",
        client_count: int | None = None,
        server_address: str | None = None,
        profile_seconds: int | None = None,
        profile_server: bool | None = None,
        client_random_walk: bool | None = None,
        random_walk_change_seconds: float | None = None,
        build_path: str | None = None,
        context: ExecutionContext | None = None,
        suite_id: str = "automation_platform_cqtest",
    ) -> dict:
        payload = AutomationRunCreate(
            suite_id=suite_id,
            target_id=self._target_id_for_platform(target_platform),
            device_id=device_id,
            execute=True,
            run_test=run_test,
            map_name=map_name,
            performance_tool=performance_tool,
            extra_args=extra_args or [],
            client_count=client_count,
            server_address=server_address,
            profile_seconds=profile_seconds,
            profile_server=profile_server,
            client_random_walk=client_random_walk,
            random_walk_change_seconds=random_walk_change_seconds,
            build_path=build_path,
        )
        return self.create_run(payload, background=False, context=context)

    def execute_automation_job(self, payload: dict, context: ExecutionContext) -> dict:
        run = self._restore_automation(payload["run"], recover_interrupted=False)
        with self._lock:
            self.runs[run.id] = run
        self._execute(run, context)
        if run.status != "passed":
            raise RuntimeError(f"Automation run failed: {run.id}")
        return {"run_id": run.id, "status": run.status, "exit_code": run.exit_code}

    def execute_buildgraph_job(self, payload: dict, context: ExecutionContext) -> dict:
        run = self._restore_buildgraph(payload["run"], recover_interrupted=False)
        with self._lock:
            self.buildgraph_runs[run.id] = run
        self._execute_buildgraph(run, context)
        if run.status != "passed":
            raise RuntimeError(f"BuildGraph run failed: {run.id}")
        return {"run_id": run.id, "status": run.status, "exit_code": run.exit_code}

    def mark_automation_canceled(self, run_id: str) -> None:
        with self._lock:
            run = self.runs.get(run_id)
            if not run or run.status not in {"queued", "running"}:
                return
            run.status = "canceled"
            run.exit_code = -3
            run.finished_at = datetime.now(timezone.utc).isoformat()
            run.output_tail.append("Automation run was canceled before execution completed.")
            self._persist_automation(run)

    def mark_buildgraph_canceled(self, run_id: str) -> None:
        with self._lock:
            run = self.buildgraph_runs.get(run_id)
            if not run or run.status not in {"queued", "running"}:
                return
            run.status = "canceled"
            run.exit_code = -3
            run.finished_at = datetime.now(timezone.utc).isoformat()
            run.output_tail.append("BuildGraph run was canceled before execution completed.")
            self._persist_buildgraph(run)

    def _build_command(
        self,
        suite: AutomationSuite,
        target: TargetProfile,
        payload: AutomationRunCreate,
        run_id: str,
    ) -> tuple[str, Path, Path, Path, str]:
        built = self.execution_drivers.get(suite.driver_id).build_command(suite, target, payload, run_id)
        return (
            built.command,
            built.report_path,
            built.trace_store_path,
            built.trace_file_path,
            built.remote_trace_file_path,
        )

    def _execute(
        self,
        run: AutomationRun,
        context: ExecutionContext | None = None,
    ) -> None:
        run.status = "running"
        self._persist_automation(run)
        trace_start_detail = f"tracefile target: {run.trace_file_path}"
        try:
            if context:
                context.raise_if_cancelled()
            trace_store = Path(run.trace_store_path)
            trace_store.mkdir(parents=True, exist_ok=True)
            if run.remote_trace_file_path and self.adb_service and self.adb_service.adb_path:
                subprocess.run(
                    [
                        self.adb_service.adb_path,
                        "-s",
                        run.device_id,
                        "shell",
                        "rm",
                        "-f",
                        run.remote_trace_file_path,
                    ],
                    text=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    check=False,
                )
            completed = self._run_command(
                run.command,
                timeout_seconds=60 * 30,
                context=context,
            )
            run.exit_code = completed.returncode
            run.output_tail = (completed.stdout or "").splitlines()[-80:]
            run.output_tail.append(f"Insights trace setup: {trace_start_detail}")
            driver = self.execution_drivers.get(self._driver_id_for_run(run))
            verdict = driver.evaluate_result(run, completed.returncode)
            run.status = "passed" if verdict.passed else "failed"
            run.output_tail.extend(verdict.messages)
            if run.status == "failed":
                run.output_tail.extend(self._gauntlet_failure_diagnostics(run))
        except subprocess.TimeoutExpired as exc:
            run.exit_code = -1
            output = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
            run.output_tail = (output or "").splitlines()[-80:]
            run.output_tail.append(f"Automation operation timed out after {exc.timeout} seconds.")
            run.status = "failed"
            run.output_tail.extend(self._gauntlet_failure_diagnostics(run))
        except ExecutionCancelled:
            run.status = "canceled"
            run.exit_code = -3
            run.output_tail.append("Automation run was canceled.")
            raise
        except Exception as exc:
            run.status = "failed"
            run.exit_code = -2
            run.output_tail.append(f"Automation command could not complete: {type(exc).__name__}: {exc}")
        finally:
            collectors = []
            if run.performance_tool == "unreal_insights":
                collectors.append(("Insights trace", self._collect_trace_file))
            if run.performance_tool == "csv_profiler":
                collectors.append(("CSV Profiler", self._collect_csv_profiler_files))
            for label, collector in collectors:
                try:
                    collector(run)
                except Exception as exc:
                    run.output_tail.append(f"{label} artifact collection failed: {type(exc).__name__}: {exc}")
            try:
                self._summarize_automation_performance(run)
            except Exception as exc:
                run.output_tail.append(
                    f"Performance summary failed: {type(exc).__name__}: {exc}"
                )
            if run.performance_tool == "unreal_insights":
                if run.trace_files:
                    run.output_tail.append(f"Insights trace files: {', '.join(run.trace_files)}")
                else:
                    run.output_tail.append(f"Insights trace file not found: {run.trace_file_path}")
            run.finished_at = datetime.now(timezone.utc).isoformat()
            self._persist_automation(run)

    @staticmethod
    def _gauntlet_failure_diagnostics(run: AutomationRun) -> list[str]:
        report_root = Path(run.report_path)
        editor_logs = list((report_root / "Logs").rglob("EditorOutput.log"))
        if not editor_logs:
            return []
        try:
            editor_log = editor_logs[0].read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        output = "\n".join(run.output_tail).lower()
        if "engine initialization failed" not in output and "timedout" not in output and "timed out" not in output:
            return []
        if "engine is initialized" in editor_log.lower():
            return []
        last_line = next((line.strip() for line in reversed(editor_log.splitlines()) if line.strip()), "")
        return [
            "Failure classification: editor_initialization_timeout (the CQTest did not start).",
            f"Editor did not reach the engine-ready marker. Last editor log: {last_line[:500]}",
        ]

    def _execute_buildgraph(
        self,
        run: BuildGraphRun,
        context: ExecutionContext | None = None,
    ) -> None:
        run.status = "running"
        self._persist_buildgraph(run)
        try:
            if context:
                context.raise_if_cancelled()
            completed = self._run_command(
                run.command,
                timeout_seconds=60 * 45,
                context=context,
            )
            run.exit_code = completed.returncode
            run.output_tail = (completed.stdout or "").splitlines()[-100:]
            run.status = "passed" if completed.returncode == 0 else "failed"
        except subprocess.TimeoutExpired as exc:
            run.exit_code = -1
            output = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
            run.output_tail = (output or "").splitlines()[-100:]
            run.output_tail.append("BuildGraph command timed out after 45 minutes.")
            run.status = "failed"
        except ExecutionCancelled:
            run.status = "canceled"
            run.exit_code = -3
            run.output_tail.append("BuildGraph run was canceled.")
            raise
        except Exception as exc:
            run.exit_code = -2
            run.output_tail.append(f"BuildGraph command could not complete: {type(exc).__name__}: {exc}")
            run.status = "failed"
        finally:
            run.finished_at = datetime.now(timezone.utc).isoformat()
            self._persist_buildgraph(run)

    def _run_command(
        self,
        command: str,
        *,
        timeout_seconds: int,
        context: ExecutionContext | None,
    ) -> subprocess.CompletedProcess[str]:
        popen_options = {
            "cwd": self.config.project_root,
            "shell": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            popen_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_options["start_new_session"] = True
        process = subprocess.Popen(command, **popen_options)
        deadline = time.monotonic() + timeout_seconds
        partial_output = ""
        try:
            while True:
                if context:
                    context.raise_if_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout_seconds, output=partial_output)
                try:
                    output, _ = process.communicate(timeout=min(1.0, remaining))
                    return subprocess.CompletedProcess(command, process.returncode, output, None)
                except subprocess.TimeoutExpired as exc:
                    if exc.output:
                        partial_output = (
                            exc.output.decode(errors="replace")
                            if isinstance(exc.output, bytes)
                            else exc.output
                        )
                    continue
        except BaseException:
            if process.poll() is None:
                self._terminate_process_tree(process)
            raise

    @staticmethod
    def _terminate_process_tree(process: subprocess.Popen) -> None:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=15,
                )
            except (OSError, subprocess.TimeoutExpired):
                process.terminate()
        else:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            except ProcessLookupError:
                return
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()

    def _persist_automation(self, run: AutomationRun) -> None:
        if self.store:
            with self._lock:
                self.store.save("automation_run", run.id, self._serialize(run))

    def _persist_buildgraph(self, run: BuildGraphRun) -> None:
        if self.store:
            with self._lock:
                self.store.save("buildgraph_run", run.id, asdict(run))

    @staticmethod
    def _restore_automation(data: dict, recover_interrupted: bool = True) -> AutomationRun:
        restored = dict(data)
        restored["output_tail"] = list(data.get("output_tail", []))
        restored.setdefault("driver_id", DEFAULT_DRIVER_BY_SUITE.get(restored.get("suite_id", ""), ""))
        restored.setdefault("editor_experiment", {})
        restored.setdefault("performance_summary", {})
        if recover_interrupted and restored.get("status") in {"queued", "running"}:
            restored["status"] = "failed"
            restored["finished_at"] = datetime.now(timezone.utc).isoformat()
            restored["output_tail"].append("Backend restarted before completion")
        return AutomationRun(**restored)

    @staticmethod
    def _driver_id_for_run(run: AutomationRun) -> str:
        driver_id = run.driver_id or DEFAULT_DRIVER_BY_SUITE.get(run.suite_id, "")
        if not driver_id:
            raise KeyError(f"No execution driver is configured for suite: {run.suite_id}")
        return driver_id

    @staticmethod
    def _restore_buildgraph(data: dict, recover_interrupted: bool = True) -> BuildGraphRun:
        restored = dict(data)
        restored["output_tail"] = list(data.get("output_tail", []))
        if recover_interrupted and restored.get("status") in {"queued", "running"}:
            restored["status"] = "failed"
            restored["finished_at"] = datetime.now(timezone.utc).isoformat()
            restored["output_tail"].append("Backend restarted before completion")
        return BuildGraphRun(**restored)

    def _refresh(self) -> None:
        if not self.store:
            return
        recover_interrupted = self.job_queue is None
        restored_runs = self.store.load("automation_run")
        restored_builds = self.store.load("buildgraph_run")
        with self._lock:
            for item in restored_runs:
                run = self._restore_automation(item, recover_interrupted=recover_interrupted)
                self.runs[run.id] = run
            for item in restored_builds:
                run = self._restore_buildgraph(item, recover_interrupted=recover_interrupted)
                self.buildgraph_runs[run.id] = run

    def _collect_trace_file(self, run: AutomationRun) -> None:
        trace_file = Path(run.trace_file_path)
        if run.remote_trace_file_path and self.adb_service and self.adb_service.adb_path:
            trace_file.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    self.adb_service.adb_path,
                    "-s",
                    run.device_id,
                    "pull",
                    run.remote_trace_file_path,
                    str(trace_file),
                ],
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=False,
            )
            subprocess.run(
                [
                    self.adb_service.adb_path,
                    "-s",
                    run.device_id,
                    "shell",
                    "rm",
                    "-f",
                    run.remote_trace_file_path,
                ],
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
        trace_store = Path(run.trace_store_path)
        trace_files = sorted(
            (path for path in trace_store.rglob("*.utrace") if path.is_file()),
            key=lambda path: path.name,
        ) if trace_store.exists() else []
        if trace_file.exists() and trace_file not in trace_files:
            trace_files.insert(0, trace_file)
        run.trace_files = [str(path) for path in trace_files]

    def _collect_csv_profiler_files(self, run: AutomationRun) -> None:
        if run.performance_tool != "csv_profiler":
            return
        upload_dir = Path(run.upload_dir)
        upload_dir.mkdir(parents=True, exist_ok=True)
        target = self.targets.get(run.target_id)
        if not target:
            return
        search_roots = [Path(run.report_path), self._gauntlet_temp_dir(target)]
        matches = [
            path
            for root in search_roots
            if root.exists()
            for path in root.rglob("*")
            if path.is_file()
            and run.id in path.name
            and (
                path.suffix.lower() in {".csv", ".gz"}
                or "profiling" in str(path.parent).lower()
            )
        ]
        for source in matches:
            destination_name = source.name if source.suffix else f"{source.name}.csv"
            destination = upload_dir / destination_name
            if source.resolve() != destination.resolve():
                destination.write_bytes(source.read_bytes())
        if matches:
            copied = [
                str(upload_dir / (path.name if path.suffix else f"{path.name}.csv"))
                for path in matches
            ]
            run.output_tail.append(f"CSV Profiler files: {', '.join(copied)}")

    def _summarize_automation_performance(self, run: AutomationRun) -> None:
        summary: dict = {
            "tool": run.performance_tool,
            "experiment": run.editor_experiment,
        }
        if run.performance_tool == "csv_profiler":
            csv_files = self.performance.find_csv_profiler_files(Path(run.upload_dir))
            if csv_files:
                summary.update(self.performance.metrics_from_csv_profiler(csv_files[0]))
                summary["csv_file"] = str(csv_files[0])
            else:
                summary["unavailable_reason"] = "CSV Profiler artifact was not found."
        elif run.performance_tool == "unreal_insights":
            summary["trace_files"] = list(run.trace_files)
            if not run.trace_files:
                summary["unavailable_reason"] = "Unreal Insights trace was not found."
        result_manifest = Path(run.report_path) / "EditorExperimentResult.json"
        if result_manifest.exists():
            try:
                result = json.loads(result_manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                result = {}
            if isinstance(result, dict):
                summary["editor_result"] = result
        run.performance_summary = summary

    def _write_buildgraph_script(
        self,
        run_id: str,
        target: TargetProfile,
        payload: BuildGraphRunCreate,
    ) -> Path:
        graph_dir = self.config.project_root / "Saved" / "AutomationPlatformBuildGraph" / run_id
        graph_dir.mkdir(parents=True, exist_ok=True)
        script_path = graph_dir / "RunAutomation.xml"
        platform = escape(target.platform)
        configuration = escape(payload.configuration or target.configuration)
        project_file = escape(str(self.config.uproject_path))
        build_target = escape(self._buildgraph_target_name(target))
        report_path = escape(str(self._report_root / target.id / "buildgraph" / run_id / "TestReport"))
        map_name = escape(payload.map_name or self.config.default_map)
        run_test = escape(payload.run_test)
        device_arg = (
            f'<Property Name="DeviceArg" Value="-Devices=Android:{escape(payload.device_id)}" />'
            if target.kind == "android"
            else '<Property Name="DeviceArg" Value="" />'
        )
        build_node = (
            """
			<Node Name="Compile Target" Produces="#BuildProducts">
				<Compile Target="$(TargetName)" Platform="$(Platform)" Configuration="$(Configuration)" Project="$(ProjectFile)" Tag="#BuildProducts"/>
			</Node>"""
            if payload.build
            else """
			<Node Name="Compile Target" Produces="#BuildProducts">
				<Log Message="Build step disabled by platform request."/>
			</Node>"""
        )
        cook_node = (
            """
			<Node Name="Cook And Stage" Requires="#BuildProducts">
				<Command Name="BuildCookRun" Arguments="-project=&quot;$(ProjectFile)&quot; -platform=$(Platform) -clientconfig=$(Configuration) -cook -stage -pak -NoP4 -unattended"/>
			</Node>"""
            if payload.cook
            else """
			<Node Name="Cook And Stage" Requires="#BuildProducts">
				<Log Message="Cook/stage step disabled by platform request."/>
			</Node>"""
        )
        test_node = (
            """
			<Node Name="Run Target Automation" Requires="Cook And Stage">
				<Command Name="RunUnreal" Arguments="-project=&quot;$(ProjectFile)&quot; -platform=$(Platform) -configuration=$(Configuration) -build=staged -Tests=UE.TargetAutomation -RunTest=&quot;$(RunTest)&quot; -Map=&quot;$(MapName)&quot; -ReportExportPath=&quot;$(ReportExportPath)&quot; $(DeviceArg) -NoP4 -Unattended -Log"/>
			</Node>"""
            if payload.run_tests
            else """
			<Node Name="Run Target Automation" Requires="Cook And Stage">
				<Log Message="Run tests step disabled by platform request."/>
			</Node>"""
        )
        extra = " ".join(escape(arg) for arg in payload.extra_args)
        xml = f"""<?xml version="1.0" ?>
<BuildGraph xmlns="http://www.epicgames.com/BuildGraph"
			xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
	<Option Name="ProjectFile" DefaultValue="{project_file}" Description="The .uproject file."/>
	<Option Name="TargetName" DefaultValue="{build_target}" Description="The Unreal target to compile."/>
	<Option Name="Platform" DefaultValue="{platform}" Description="Target platform."/>
	<Option Name="Configuration" DefaultValue="{configuration}" Description="Build configuration."/>
	<Option Name="RunTest" DefaultValue="{run_test}" Description="Automation RunTest filter."/>
	<Option Name="MapName" DefaultValue="{map_name}" Description="Map passed to Gauntlet."/>
	<Option Name="ReportExportPath" DefaultValue="{report_path}" Description="Automation report output."/>
	<Option Name="ExtraArgs" DefaultValue="{extra}" Description="Reserved platform arguments."/>

	<Agent Name="Automation Platform Agent" Type="Win64">
		<Property Name="ProjectFile" Value="$(ProjectFile)" />
		<Property Name="TargetName" Value="$(TargetName)" />
		<Property Name="Platform" Value="$(Platform)" />
		<Property Name="Configuration" Value="$(Configuration)" />
		<Property Name="RunTest" Value="$(RunTest)" />
		<Property Name="MapName" Value="$(MapName)" />
		<Property Name="ReportExportPath" Value="$(ReportExportPath)" />
		{device_arg}
{build_node}
{cook_node}
{test_node}
	</Agent>

	<Aggregate Name="Full Automation" Requires="Run Target Automation" />
</BuildGraph>
"""
        script_path.write_text(xml, encoding="utf-8")
        return script_path

    def _buildgraph_command(
        self,
        script_path: Path,
        target: TargetProfile,
        payload: BuildGraphRunCreate,
        run_id: str,
    ) -> str:
        report_path = self._report_root / target.id / "buildgraph" / run_id / "TestReport"
        args = [
            self._quote(self._run_uat),
            "BuildGraph",
            f"-Script={self._quote(script_path)}",
            '-Target="Full Automation"',
            f"-set:ProjectFile={self._quote(self.config.uproject_path)}",
            f"-set:TargetName={self._buildgraph_target_name(target)}",
            f"-set:Platform={target.platform}",
            f"-set:Configuration={payload.configuration or target.configuration}",
            f"-set:RunTest={self._quote(payload.run_test)}",
            f"-set:MapName={self._quote(payload.map_name or self.config.default_map)}",
            f"-set:ReportExportPath={self._quote(report_path)}",
            "-NoP4",
            "-Unattended",
        ]
        args.extend(payload.extra_args)
        return " ".join(args)

    def _automation_list_command(self, map_name: str | None = None) -> str:
        exec_cmds = "Automation List; Quit"
        map_arg = self._gauntlet_map(map_name or self.config.default_map)
        return " ".join(
            [
                self._quote(self.config.engine_root / "Engine" / "Binaries" / "Win64" / "UnrealEditor-Cmd.exe"),
                self._quote(self.config.uproject_path),
                self._quote(map_arg),
                "-NullRHI",
                "-NoSound",
                "-Unattended",
                "-Log",
                f"-ExecCmds={self._quote(exec_cmds)}",
            ]
        )

    def _find_filter_matches(self, run_test: str) -> list[dict[str, str | int]]:
        roots = [
            self.config.project_root / "Source",
            self.config.project_root / "Plugins",
            Path(__file__).resolve().parents[3] / "artifacts" / "agent_unreal_implementations",
        ]
        suffixes = {".cpp", ".h", ".cs", ".ini", ".json", ".md"}
        needle = run_test.lower()
        matches: list[dict[str, str | int]] = []
        for root in roots:
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if not path.is_file() or path.suffix.lower() not in suffixes:
                    continue
                try:
                    for line_number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if needle in line.lower():
                            matches.append(
                                {
                                    "path": str(path),
                                    "line": line_number,
                                    "text": line.strip()[:240],
                                }
                            )
                            break
                except OSError:
                    continue
        return matches

    @staticmethod
    def _buildgraph_target_name(target: TargetProfile) -> str:
        if target.kind == "windows_server":
            return "LyraServer"
        if target.kind == "android":
            return "LyraClient"
        return "LyraGame"

    @property
    def _run_uat(self) -> Path:
        return self.config.engine_root / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"

    @property
    def _report_root(self) -> Path:
        return self.report_root or self.config.project_root / "Saved" / "AutomationPlatformReports"

    def _gauntlet_temp_dir(self, target: TargetProfile) -> Path:
        return self.config.project_root / "Saved" / "AutomationPlatformCache" / target.id

    def _staged_controller_issue(self, suite: AutomationSuite, target: TargetProfile) -> str:
        if suite.id != "automation_platform_cqtest":
            return ""
        controller_source = (
            self.config.project_root
            / "Source"
            / "LyraGame"
            / "Tests"
            / "LyraTestControllerAutomationPlatformCQTestWithProfiler.cpp"
        )
        if not controller_source.exists():
            return f"Controller source is missing: {controller_source}"

        staged_binary = self._staged_binary_for_target(target)
        if staged_binary is None:
            return ""
        if not staged_binary.exists():
            return f"Staged build binary was not found: {staged_binary}"
        if staged_binary.stat().st_mtime < controller_source.stat().st_mtime:
            return (
                f"Staged build is older than the controller source. "
                f"staged={staged_binary} ({datetime.fromtimestamp(staged_binary.stat().st_mtime).isoformat()}), "
                f"controller={controller_source} ({datetime.fromtimestamp(controller_source.stat().st_mtime).isoformat()})"
            )
        return ""

    def _staged_binary_for_target(self, target: TargetProfile) -> Path | None:
        if target.kind == "windows_client":
            return self.config.project_root / "Saved" / "StagedBuilds" / "Windows" / "LyraStarterGame" / "Binaries" / "Win64" / "LyraGame.exe"
        if target.kind == "windows_server":
            return self.config.project_root / "Saved" / "StagedBuilds" / "WindowsServer" / "LyraStarterGame" / "Binaries" / "Win64" / "LyraServer.exe"
        if target.kind == "android":
            return self.config.android_apk
        return None

    @staticmethod
    def _gauntlet_map(map_name: str) -> str:
        text = map_name.strip()
        normalized = text.replace("\\", "/")
        if normalized.endswith(".umap") and "/Plugins/GameFeatures/" in normalized and "/Content/" in normalized:
            plugin_part = normalized.split("/Plugins/GameFeatures/", 1)[1]
            plugin_name, content_part = plugin_part.split("/Content/", 1)
            text = f"/{plugin_name}/{content_part.removesuffix('.umap')}"
        elif normalized.endswith(".umap") and "/Content/" in normalized:
            text = normalized.split("/Content/", 1)[1]
            text = "/" + text.removesuffix(".umap")
        return text.replace("\\", "/")

    @staticmethod
    def _quote(value: str | Path) -> str:
        text = str(value)
        return f'"{text}"' if " " in text or ":" in text or "\\" in text else text

    @staticmethod
    def _target_id_for_platform(target_platform: str) -> str:
        if target_platform == "android":
            return "android_device"
        if target_platform == "windows_server":
            return "windows_server"
        if target_platform in {"windows_editor", "editor"}:
            return "windows_editor"
        return "windows_client"

    @staticmethod
    def _device_id_for_target(target: TargetProfile, device_id: str) -> str:
        if target.kind == "android":
            return device_id
        if target.kind == "windows_server":
            return "local-windows-server"
        if target.kind == "windows_editor":
            return "local-windows-editor"
        return "local-windows-client"

    @staticmethod
    def _serialize(run: AutomationRun) -> dict:
        return asdict(run)
