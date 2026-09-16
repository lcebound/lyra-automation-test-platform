from __future__ import annotations

from pathlib import Path

from app.services.execution_drivers.base import (
    AutomationRunRequest,
    AutomationSuiteSpec,
    GauntletCommandSpec,
    TargetProfileSpec,
    UnrealGauntletDriver,
)


class NativeGauntletDriver(UnrealGauntletDriver):
    id = "gauntlet.native"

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
            f"-Tests={suite.default_run_test}",
            "-TargetNumOfCycledMatches=1",
            f"-ClientArgs={self.quote(client_args)}",
        )
        if target.kind == "windows_server":
            command.add("-server", f"-ServerArgs={self.quote(server_args)}")
        if payload.performance_tool == "csv_profiler":
            command.add(f"-ClientExecCmds={self.quote(self.csv_profiler_exec_cmds(upload_dir, run_id))}")
