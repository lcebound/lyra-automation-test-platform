from __future__ import annotations

from pathlib import Path

from app.services.execution_drivers.base import (
    AutomationRunRequest,
    AutomationSuiteSpec,
    GauntletCommandSpec,
    TargetProfileSpec,
    UnrealGauntletDriver,
)


class TargetAutomationDriver(UnrealGauntletDriver):
    id = "unreal.target_automation"
    validates_run_filter = True
    requires_automation_report = True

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
        command.add(
            "-Tests=UE.TargetAutomation",
            f"-RunTest={self.quote(payload.run_test or suite.default_run_test)}",
            f"-ClientArgs={self.quote(client_args)}",
        )
        if target.kind == "windows_server":
            command.add("-server", f"-ServerArgs={self.quote(server_args)}")
        if payload.performance_tool == "csv_profiler":
            command.add(f"-ClientExecCmds={self.quote(self.csv_profiler_exec_cmds(upload_dir, run_id))}")
