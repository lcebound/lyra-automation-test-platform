from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from app.config import UnrealProjectConfig
from app.services.performance import PerformanceCollector


class AutomationSuiteSpec(Protocol):
    id: str
    default_run_test: str


class TargetProfileSpec(Protocol):
    id: str
    kind: str
    platform: str
    configuration: str
    build_path: Path


class AutomationRunRequest(Protocol):
    device_id: str
    run_test: str | None
    map_name: str | None
    performance_tool: str
    extra_args: list[str]
    client_count: int | None
    server_address: str | None
    profile_seconds: int | None
    profile_server: bool | None
    client_random_walk: bool | None
    random_walk_change_seconds: float | None
    build_path: str | None
    editor_experiment: object | None


class AutomationRunResult(Protocol):
    report_path: str


@dataclass(frozen=True)
class CommandBuildResult:
    command: str
    report_path: Path
    trace_store_path: Path
    trace_file_path: Path
    remote_trace_file_path: str = ""


@dataclass(frozen=True)
class ExecutionVerdict:
    passed: bool
    messages: tuple[str, ...] = ()


@dataclass
class GauntletCommandSpec:
    args: list[str] = field(default_factory=list)

    def add(self, *args: str | None) -> None:
        self.args.extend(arg for arg in args if arg)

    def extend(self, args: list[str]) -> None:
        self.args.extend(arg for arg in args if arg)

    def render(self) -> str:
        return " ".join(self.args)


class ExecutionDriver(ABC):
    """Framework adapter used by the shared Worker execution runtime."""

    id: str
    supported_target_kinds: frozenset[str]
    validates_run_filter = False

    def validate(
        self,
        suite: AutomationSuiteSpec,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
    ) -> None:
        if target.kind not in self.supported_target_kinds:
            supported = ", ".join(sorted(self.supported_target_kinds))
            raise ValueError(
                f"Execution driver {self.id} does not support target kind {target.kind}; "
                f"supported target kinds: {supported}"
            )

    @abstractmethod
    def build_command(
        self,
        suite: AutomationSuiteSpec,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
        run_id: str,
    ) -> CommandBuildResult:
        raise NotImplementedError

    @abstractmethod
    def evaluate_result(self, run: AutomationRunResult, return_code: int) -> ExecutionVerdict:
        raise NotImplementedError


class UnrealGauntletDriver(ExecutionDriver, ABC):
    supported_target_kinds = frozenset({"android", "windows_client", "windows_server"})
    requires_automation_report = False

    def __init__(self, config: UnrealProjectConfig, performance: PerformanceCollector) -> None:
        self.config = config
        self.performance = performance

    def build_command(
        self,
        suite: AutomationSuiteSpec,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
        run_id: str,
    ) -> CommandBuildResult:
        self.validate(suite, target, payload)
        report_path = self.report_root / target.id / suite.id / run_id
        report_export_path = report_path / "TestReport"
        upload_dir = report_path / "Performance"
        temp_dir = self.gauntlet_temp_dir(target)
        editor_asset_registry_cache = (
            self.config.project_root / "Saved" / "AutomationPlatformCache" / "SharedEditorAssetRegistry"
        )
        upload_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)
        if target.kind in {"windows_client", "windows_server"}:
            editor_asset_registry_cache.mkdir(parents=True, exist_ok=True)

        trace_store_path = report_path / "Trace"
        trace_file_path = trace_store_path / f"{run_id}.utrace"
        trace_channels = self.performance.unreal_trace_channels(include_gpu=target.kind != "android")
        trace_args = ""
        if target.kind != "android" and payload.performance_tool == "unreal_insights":
            # Do not enable Unreal Trace on the process command line. The CQTest
            # controller starts and stops a file trace from the automation test
            # start/end callbacks so startup, map loading, discovery and teardown
            # frames cannot leak into the performance window.
            if "+" in (payload.run_test or ""):
                trace_args = (
                    f"-AutomationPlatformTraceDirectory={trace_store_path} "
                    f"-AutomationPlatformTraceChannels={trace_channels}"
                )
            else:
                trace_args = (
                    f"-AutomationPlatformTraceFile={trace_file_path} "
                    f"-AutomationPlatformTraceChannels={trace_channels}"
                )

        if target.kind == "android":
            # This Lyra Android build crashes during startup when Unreal trace capture is enabled.
            client_args = "-log -norhithread -ClearVulkanBinaryProgramCache -r.Vulkan.PipelineCacheLoad=0"
        elif target.kind == "windows_server":
            client_args = "-log"
        else:
            client_args = f"-log -nosteam {trace_args}".strip()

        command = GauntletCommandSpec(
            [
                self.quote(self.run_uat),
                f"-ScriptsForProject={self.quote(self.config.uproject_path)}",
                "RunUnreal",
                f"-project={self.quote(self.config.uproject_path)}",
                f"-platform={target.platform}",
                f"-configuration={target.configuration}",
                "-target=Lyra",
                f"-CustomModuleRoles={self.custom_module_roles(target)}",
                f"-build={self.quote(self.build_reference_for_payload(target, payload))}",
                f"-ReportExportPath={self.quote(report_export_path)}",
                f"-uploaddir={self.quote(upload_dir)}",
                f"-LogDir={self.quote(report_path / 'Logs')}",
                f"-TempDir={self.quote(temp_dir)}",
                f"-Map={self.quote(self.gauntlet_map(payload.map_name or self.config.default_map))}",
                f"-MaxDuration={self.gauntlet_max_duration(target)}",
                "-IgnoreEnsures=true",
                "-NoP4",
                "-Unattended",
                "-Log",
            ]
        )
        if target.kind == "android":
            command.add(f"-Devices=Android:{payload.device_id}")

        self.add_driver_arguments(
            command=command,
            suite=suite,
            target=target,
            payload=payload,
            run_id=run_id,
            upload_dir=upload_dir,
            editor_asset_registry_cache=editor_asset_registry_cache,
            client_args=client_args,
            server_args=trace_args,
        )
        command.extend(payload.extra_args)
        return CommandBuildResult(
            command=command.render(),
            report_path=report_path,
            trace_store_path=trace_store_path,
            trace_file_path=trace_file_path,
        )

    @abstractmethod
    def add_driver_arguments(
        self,
        *,
        command: GauntletCommandSpec,
        suite: AutomationSuiteSpec,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
        run_id: str,
        upload_dir: Path,
        editor_asset_registry_cache: Path,
        client_args: str,
        server_args: str,
    ) -> None:
        raise NotImplementedError

    def evaluate_result(self, run: AutomationRunResult, return_code: int) -> ExecutionVerdict:
        if return_code != 0:
            return ExecutionVerdict(
                passed=False,
                messages=(f"Gauntlet returned non-zero exit code {return_code}; the run cannot pass.",),
            )
        if self.requires_automation_report and not self.has_successful_automation_report(run):
            return ExecutionVerdict(
                passed=False,
                messages=(
                    "The execution driver requires a complete successful Unreal Automation "
                    "TestReport, but none was found.",
                ),
            )
        return ExecutionVerdict(passed=True)

    @staticmethod
    def has_successful_automation_report(run: AutomationRunResult) -> bool:
        report_file = Path(run.report_path) / "TestReport" / "index.json"
        if not report_file.exists():
            return False
        try:
            report = json.loads(report_file.read_text(encoding="utf-8-sig", errors="replace"))
        except (json.JSONDecodeError, OSError):
            return False
        return (
            int(report.get("succeeded") or 0) > 0
            and int(report.get("failed") or 0) == 0
            and int(report.get("inProcess") or 0) == 0
            and int(report.get("notRun") or 0) == 0
        )

    @property
    def run_uat(self) -> Path:
        return self.config.engine_root / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"

    @property
    def report_root(self) -> Path:
        return self.config.project_root / "Saved" / "AutomationPlatformReports"

    def gauntlet_temp_dir(self, target: TargetProfileSpec) -> Path:
        return self.config.project_root / "Saved" / "AutomationPlatformCache" / target.id

    @staticmethod
    def gauntlet_max_duration(target: TargetProfileSpec) -> int:
        if target.kind == "windows_server":
            return 1200
        if target.kind == "windows_client":
            return 900
        return 600

    def build_reference(self, target: TargetProfileSpec) -> str | Path:
        if target.kind == "windows_client":
            return self.config.project_root / "Saved" / "StagedBuilds" / "WindowsClient"
        return "staged" if target.kind in {"android", "windows_server"} else target.build_path

    def build_reference_for_payload(
        self,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
    ) -> str | Path:
        if not payload.build_path:
            return self.build_reference(target)
        build_path = Path(payload.build_path)
        if target.kind == "android" and build_path.suffix.lower() == ".apk":
            return self.build_reference(target)
        return build_path.resolve()

    @staticmethod
    def custom_module_roles(target: TargetProfileSpec) -> str:
        if target.kind == "windows_client":
            return "LyraGame:Client+LyraClient:Client"
        if target.kind == "windows_server":
            return "LyraServer:Server+LyraGame:Client+LyraClient:Client"
        return "LyraClient:Client"

    @staticmethod
    def gauntlet_map(map_name: str) -> str:
        text = map_name.strip()
        normalized = text.replace("\\", "/")
        if normalized.endswith(".umap") and "/Plugins/GameFeatures/" in normalized and "/Content/" in normalized:
            plugin_part = normalized.split("/Plugins/GameFeatures/", 1)[1]
            plugin_name, content_part = plugin_part.split("/Content/", 1)
            text = f"/{plugin_name}/{content_part.removesuffix('.umap')}"
        elif normalized.endswith(".umap") and "/Content/" in normalized:
            text = "/" + normalized.split("/Content/", 1)[1].removesuffix(".umap")
        return text.replace("\\", "/")

    @staticmethod
    def csv_profiler_exec_cmds(upload_dir: Path, run_id: str) -> str:
        csv_file_stem = f"{run_id}-CsvProfile.csv"
        return f"csv.CompressionMode 0, CsvProfile STARTFILE={csv_file_stem}, CsvProfile START"

    @staticmethod
    def quote(value: str | Path) -> str:
        text = str(value)
        return f'"{text}"' if " " in text or ":" in text or "\\" in text else text
