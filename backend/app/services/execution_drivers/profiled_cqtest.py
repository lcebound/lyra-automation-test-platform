from __future__ import annotations

from pathlib import Path

from app.services.execution_drivers.base import (
    AutomationRunRequest,
    AutomationSuiteSpec,
    GauntletCommandSpec,
    TargetProfileSpec,
    UnrealGauntletDriver,
)


class ProfiledCqTestDriver(UnrealGauntletDriver):
    id = "unreal.cqtest_profiled"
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
        run_test = payload.run_test or "Project"
        is_random_walk_server_perf = "B_Test_AgentGeneratedMultiClientRandomWalk_ServerPerfWindow" in run_test
        profile_seconds = payload.profile_seconds
        if profile_seconds is None and is_random_walk_server_perf:
            profile_seconds = 45

        command.add(
            f"-Tests={suite.default_run_test}",
            f"-RunTest={self.quote(run_test)}",
            f"-PerformanceTool={payload.performance_tool}",
            f"-CsvProfileName={self.quote(f'{run_id}-CsvProfile.csv')}",
        )
        if target.kind in {"windows_client", "windows_server"}:
            command.add(
                "-AutomationHostAddress=127.0.0.1",
                f"-EditorAssetRegistryCacheRoot={self.quote(editor_asset_registry_cache)}",
            )
        if profile_seconds is not None:
            command.add(f"-ProfileSeconds={profile_seconds}")
        command.add("-TargetNumOfCycledMatches=1", f"-ClientArgs={self.quote(client_args)}")

        if target.kind != "windows_server":
            return
        client_count = payload.client_count if payload.client_count is not None else 2
        server_address = payload.server_address or "127.0.0.1"
        profile_server = payload.profile_server
        client_random_walk = payload.client_random_walk
        random_walk_change_seconds = payload.random_walk_change_seconds
        if is_random_walk_server_perf:
            client_count = payload.client_count if payload.client_count is not None else 4
            profile_server = True if profile_server is None else profile_server
            client_random_walk = True if client_random_walk is None else client_random_walk
            if random_walk_change_seconds is None:
                random_walk_change_seconds = 8
        command.add(
            "-server",
            "-WithServer=true",
            f"-ClientCount={client_count}",
            f"-ServerAddress={server_address}",
        )
        if profile_server:
            command.add("-ProfileServer=true")
        if client_random_walk:
            command.add("-ClientRandomWalk=true")
        if random_walk_change_seconds is not None:
            command.add(f"-RandomWalkChangeSeconds={random_walk_change_seconds:g}")
        command.add(f"-ServerArgs={self.quote(server_args)}")
