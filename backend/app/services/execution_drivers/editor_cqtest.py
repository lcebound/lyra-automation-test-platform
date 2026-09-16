from __future__ import annotations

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


class EditorCqTestDriver(ExecutionDriver):
    """Run EditorContext CQTests without launching a Lyra game map or client."""

    id = "unreal.editor_cqtest"
    supported_target_kinds = frozenset({"windows_client"})
    validates_run_filter = True

    def __init__(self, config: UnrealProjectConfig) -> None:
        self.config = config

    def validate(
        self,
        suite: AutomationSuiteSpec,
        target: TargetProfileSpec,
        payload: AutomationRunRequest,
    ) -> None:
        super().validate(suite, target, payload)
        if payload.map_name:
            raise ValueError("MinimalWorld Editor CQTest does not accept a game map")
        if payload.performance_tool != "none":
            raise ValueError("MinimalWorld Editor CQTest does not support performance capture")
        if payload.client_count or payload.server_address:
            raise ValueError("MinimalWorld Editor CQTest does not launch clients, servers, or bots")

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
        log_path = report_path / "Logs" / "EditorOutput.log"
        trace_store_path = report_path / "Trace"
        report_export_path.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        trace_store_path.mkdir(parents=True, exist_ok=True)
        run_test = payload.run_test or suite.default_run_test
        editor = self.config.engine_root / "Engine" / "Binaries" / "Win64" / "UnrealEditor-Cmd.exe"
        command = " ".join(
            [
                UnrealGauntletDriver.quote(editor),
                UnrealGauntletDriver.quote(self.config.uproject_path),
                "-NullRHI",
                "-NoSound",
                "-NoSplash",
                "-NoP4",
                "-Unattended",
                "-UTF8Output",
                f"-ReportExportPath={UnrealGauntletDriver.quote(report_export_path)}",
                f"-ReportOutputPath={UnrealGauntletDriver.quote(report_export_path)}",
                f"-Log={UnrealGauntletDriver.quote(log_path)}",
                f"-ExecCmds={UnrealGauntletDriver.quote(f'Automation RunTests {run_test}; Quit')}",
                f"-TestExit={UnrealGauntletDriver.quote('Automation Test Queue Empty')}",
                *payload.extra_args,
            ]
        )
        return CommandBuildResult(
            command=command,
            report_path=report_path,
            trace_store_path=trace_store_path,
            trace_file_path=trace_store_path / f"{run_id}.utrace",
        )

    def evaluate_result(self, run, return_code: int) -> ExecutionVerdict:
        if return_code != 0:
            return ExecutionVerdict(False, (f"UnrealEditor-Cmd returned exit code {return_code}.",))
        if not UnrealGauntletDriver.has_successful_automation_report(run):
            return ExecutionVerdict(
                False,
                ("MinimalWorld CQTest did not produce a complete successful Automation report.",),
            )
        return ExecutionVerdict(True)
