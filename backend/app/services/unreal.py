from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from app.config import UnrealProjectConfig


class UnrealProjectService:
    def __init__(self, config: UnrealProjectConfig) -> None:
        self.config = config

    def inspect(self) -> dict:
        data = asdict(self.config)
        for key, value in data.items():
            data[key] = str(value)
        data["exists"] = {
            "engine_root": self.config.engine_root.exists(),
            "run_uat": self.run_uat_path.exists(),
            "editor_cmd": self.editor_cmd_path.exists(),
            "project_root": self.config.project_root.exists(),
            "uproject": self.config.uproject_path.exists(),
            "android_apk": self.config.android_apk.exists(),
            "windows_client_exe": self.config.windows_client_exe.exists(),
            "windows_server_exe": self.config.windows_server_exe.exists(),
        }
        return data

    def android_build_command(self) -> dict[str, str]:
        command = (
            f'"{self.run_uat_path}" BuildCookRun '
            f'-project="{self.config.uproject_path}" '
            "-platform=Android "
            "-clientconfig=Development "
            "-build -cook -stage -pak -archive "
            f'-archivedirectory="{self.config.project_root / "Android"}"'
        )
        return {"command": command}

    def list_maps(self) -> list[dict]:
        maps: list[dict] = []
        roots = [
            self.config.project_root / "Content",
            self.config.project_root / "Plugins" / "GameFeatures",
        ]
        for root in roots:
            if not root.exists():
                continue
            for path in root.rglob("*.umap"):
                if any(part in {"Saved", "Intermediate"} for part in path.parts):
                    continue
                asset_path = self._map_asset_path(path)
                if not asset_path:
                    continue
                maps.append(
                    {
                        "name": path.stem,
                        "asset_path": asset_path,
                        "file_path": str(path),
                        "group": self._map_group(path),
                    }
                )
        maps.sort(key=lambda item: (item["group"], item["name"]))
        return maps

    @property
    def run_uat_path(self):
        return self.config.engine_root / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"

    @property
    def editor_cmd_path(self):
        return self.config.engine_root / "Engine" / "Binaries" / "Win64" / "UnrealEditor-Cmd.exe"

    def _map_asset_path(self, path: Path) -> str:
        try:
            relative = path.relative_to(self.config.project_root / "Content").with_suffix("")
            return "/Game/" + relative.as_posix()
        except ValueError:
            pass

        game_features = self.config.project_root / "Plugins" / "GameFeatures"
        try:
            relative = path.relative_to(game_features)
        except ValueError:
            return ""
        parts = relative.parts
        if len(parts) < 3 or parts[1] != "Content":
            return ""
        plugin_name = parts[0]
        asset_relative = Path(*parts[2:]).with_suffix("").as_posix()
        return f"/{plugin_name}/{asset_relative}"

    def _map_group(self, path: Path) -> str:
        try:
            return path.relative_to(self.config.project_root / "Content").parts[0]
        except ValueError:
            pass
        try:
            return path.relative_to(self.config.project_root / "Plugins" / "GameFeatures").parts[0]
        except ValueError:
            return "Other"
