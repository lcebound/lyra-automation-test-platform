from __future__ import annotations

import json
from pathlib import Path

from app.config import UnrealProjectConfig
from app.services.execution_drivers.base import (
    AutomationRunRequest,
    AutomationSuiteSpec,
    CommandBuildResult,
    ExecutionDriver,
    ExecutionVerdict,
    TargetProfileSpec,
    UnrealGauntletDriver,
)
from app.services.performance import PerformanceCollector


class EditorPieProfiledDriver(ExecutionDriver):
    """Run the dedicated non-NullRHI Editor PIE performance automation test."""

    id = "unreal.editor_pie_profiled"
    supported_target_kinds = frozenset({"windows_editor"})
    validates_run_filter = True

    def __init__(self, config: UnrealProjectConfig, performance: PerformanceCollector) -> None:
        self.config = config
        self.performance = performance

    def validate(
        self,
        suite: AutomationSuiteSpec,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
    ) -> None:
        super().validate(suite, target, payload)
        if payload.editor_experiment is None:
            raise ValueError("Editor PIE performance runs require editor_experiment")
        if not payload.map_name:
            raise ValueError("Editor PIE performance runs require a game map")
        if payload.performance_tool not in {"csv_profiler", "unreal_insights"}:
            raise ValueError("Editor PIE performance runs require CSV Profiler or Unreal Insights")
        if payload.client_count or payload.server_address:
            raise ValueError("Editor PIE performance runs do not launch external clients or servers")

    def build_command(
        self,
        suite: AutomationSuiteSpec,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
        run_id: str,
    ) -> CommandBuildResult:
        self.validate(suite, target, payload)
        report_path = (
            self.config.project_root
            / "Saved"
            / "AutomationPlatformReports"
            / target.id
            / suite.id
            / run_id
        )
        report_export_path = report_path / "TestReport"
        upload_dir = report_path / "Performance"
        log_path = report_path / "Logs" / "EditorOutput.log"
        trace_store_path = report_path / "Trace"
        trace_file_path = trace_store_path / f"{run_id}.utrace"
        for directory in (report_export_path, upload_dir, log_path.parent, trace_store_path):
            directory.mkdir(parents=True, exist_ok=True)

        experiment = payload.editor_experiment
        profile = experiment.model_dump() if hasattr(experiment, "model_dump") else dict(experiment)
        profile.update(
            {
                "run_id": run_id,
                "map_name": payload.map_name,
                "performance_tool": payload.performance_tool,
                "output_dir": str(upload_dir),
                "csv_filename": f"{run_id}-EditorPIE.csv",
                "result_manifest": str(report_path / "EditorExperimentResult.json"),
            }
        )
        profile_path = report_path / "EditorExperimentProfile.json"
        profile_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

        run_test = payload.run_test or suite.default_run_test
        editor = self.config.engine_root / "Engine" / "Binaries" / "Win64" / "UnrealEditor.exe"
        rhi = str(profile["rhi"]).lower()
        command_parts = [
            UnrealGauntletDriver.quote(editor),
            UnrealGauntletDriver.quote(self.config.uproject_path),
            f"-{rhi}",
            "-NoSplash",
            "-NoP4",
            "-Unattended",
            "-UTF8Output",
            "-stdout",
            "-FullStdOutLogOutput",
            "-windowed",
            f"-ResX={profile['resolution_x']}",
            f"-ResY={profile['resolution_y']}",
            "-ForceRes",
            "-NoVSync",
            f"-LyraEditorPerfProfile={UnrealGauntletDriver.quote(profile_path)}",
            f"-ReportExportPath={UnrealGauntletDriver.quote(report_export_path)}",
            f"-abslog={UnrealGauntletDriver.quote(log_path)}",
            f"-ExecCmds={UnrealGauntletDriver.quote(f'Automation RunTests {run_test}; Quit')}",
            f"-TestExit={UnrealGauntletDriver.quote('Automation Test Queue Empty')}",
        ]
        if payload.performance_tool == "unreal_insights":
            command_parts.extend(
                [
                    f"-trace={self.performance.unreal_trace_channels(include_gpu=True)}",
                    f"-tracefile={UnrealGauntletDriver.quote(trace_file_path)}",
                    "-tracefiletrunc",
                ]
            )
        command_parts.extend(payload.extra_args)
        return CommandBuildResult(
            command=" ".join(command_parts),
            report_path=report_path,
            trace_store_path=trace_store_path,
            trace_file_path=trace_file_path,
        )

    def evaluate_result(self, run, return_code: int) -> ExecutionVerdict:
        if return_code != 0:
            return ExecutionVerdict(False, (f"UnrealEditor returned exit code {return_code}.",))
        if not UnrealGauntletDriver.has_successful_automation_report(run):
            return ExecutionVerdict(
                False,
                ("Editor PIE profile did not produce a complete successful Automation report.",),
            )
        manifest = Path(run.report_path) / "EditorExperimentResult.json"
        if not manifest.exists():
            return ExecutionVerdict(False, ("Editor PIE profile result manifest was not produced.",))
        return ExecutionVerdict(True)
