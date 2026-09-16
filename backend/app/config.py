from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class UnrealProjectConfig:
    name: str
    engine_root: Path
    project_root: Path
    uproject_path: Path
    package_name: str
    default_map: str
    android_apk: Path
    windows_client_exe: Path
    windows_server_exe: Path


def get_unreal_project_config() -> UnrealProjectConfig:
    project_root = Path(
        os.getenv("LYRA_PROJECT_ROOT", r"E:\unreal\Project\LyraStarterGame")
    )
    engine_root = Path(
        os.getenv("UNREAL_ENGINE_ROOT", r"E:\unreal\UnrealEngine-release")
    )
    package_name = os.getenv("LYRA_ANDROID_PACKAGE", "com.YourCompany.LyraStarterGame")

    return UnrealProjectConfig(
        name="LyraStarterGame",
        engine_root=engine_root,
        project_root=project_root,
        uproject_path=project_root / "LyraStarterGame.uproject",
        package_name=package_name,
        default_map="/ShooterMaps/Maps/L_Expanse",
        android_apk=project_root / "Binaries" / "Android" / "LyraClient-arm64.apk",
        windows_client_exe=project_root / "WindowsClient" / "LyraClient.exe",
        windows_server_exe=project_root / "WindowsServer" / "LyraServer.exe",
    )
