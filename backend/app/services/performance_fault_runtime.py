from __future__ import annotations

from app.services.device_access import subprocess
import re
import socket
import time
from dataclasses import dataclass
from pathlib import Path

from app.config import UnrealProjectConfig
from app.runtime_network import configured_replay_bridge_port, replay_bridge_ws_url
from app.services.adb import AdbService
from app.services.execution_queue import ExecutionContext
from app.services.replay_bridge import ReplayBridgeHub


@dataclass
class PerformanceFaultRuntimeHandle:
    target_platform: str
    device_id: str
    owned: bool
    process: subprocess.Popen | None = None
    server_process: subprocess.Popen | None = None
    server_device_id: str = ""


class PerformanceFaultTargetRuntime:
    """Prepare and own the game process needed by a performance-fault job."""

    def __init__(self, config: UnrealProjectConfig, adb: AdbService, bridge: ReplayBridgeHub) -> None:
        self.config = config
        self.adb = adb
        self.bridge = bridge
        self.backend_port = configured_replay_bridge_port()
        self.replay_bridge_ws_url = replay_bridge_ws_url()

    def prepare(
        self,
        target_platform: str,
        device_id: str,
        artifact_dir: Path,
        context: ExecutionContext,
        scenario: dict | None = None,
    ) -> PerformanceFaultRuntimeHandle:
        if self._is_connected(device_id):
            return PerformanceFaultRuntimeHandle(target_platform, device_id, owned=False)
        if target_platform in {"windows", "windows_client"}:
            return self._prepare_windows(device_id, artifact_dir, context, scenario)
        if target_platform == "android":
            return self._prepare_android(device_id, artifact_dir, context, scenario)
        raise ValueError(f"Unsupported performance fault target: {target_platform}")

    def stop(self, handle: PerformanceFaultRuntimeHandle) -> None:
        if not handle.owned:
            return
        if handle.process is not None:
            if handle.process.poll() is None:
                handle.process.terminate()
                try:
                    handle.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    handle.process.kill()
                    handle.process.wait(timeout=3)
        if handle.server_process is not None and handle.server_process.poll() is None:
            handle.server_process.terminate()
            try:
                handle.server_process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                handle.server_process.kill()
                handle.server_process.wait(timeout=3)
        if handle.target_platform == "android":
            self.adb.reset_app_command_line_to_default_menu(
                handle.device_id, self.config.package_name, self.config.name
            )
            self.adb.force_stop_app(handle.device_id, self.config.package_name)

    def _prepare_windows(
        self,
        device_id: str,
        artifact_dir: Path,
        context: ExecutionContext,
        scenario: dict | None,
    ) -> PerformanceFaultRuntimeHandle:
        executable = self.config.windows_client_exe
        if not executable.is_file():
            raise FileNotFoundError(f"Windows Lyra client not found: {executable}")
        log_path = artifact_dir / "runtime-windows.log"
        map_name = str((scenario or {}).get("map_name") or self.config.default_map)
        server_process: subprocess.Popen | None = None
        server_device_id = ""
        launch_target = map_name
        if scenario:
            server_device_id = f"perf-server-{device_id}"
            server_log_path = artifact_dir / "runtime-windows-server.log"
            environment = scenario.get("test_environment") or {}
            server_args = [
                str(self.config.windows_server_exe),
                f"{map_name}?NumBots={max(0, int(environment.get('bot_count', 0)))}",
                "-port=7777",
                "-log",
                "-stdout",
                "-FullStdOutLogOutput",
                f"-abslog={server_log_path.resolve()}",
                f"-FixedSeed={int(environment.get('seed', 1001))}",
                f"-ReplayBridgeDeviceId={server_device_id}",
                f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                "-HttpNoProxy=127.0.0.1,localhost",
            ]
            with server_log_path.open("wb") as server_log_stream:
                server_process = subprocess.Popen(
                    server_args,
                    cwd=str(self.config.project_root),
                    stdout=server_log_stream,
                    stderr=subprocess.STDOUT,
                )
            try:
                self._wait_connected(server_device_id, 60, context, server_process)
            except Exception:
                server_process.terminate()
                raise
            launch_target = "127.0.0.1:7777"
        args = [
            str(executable),
            launch_target,
            "-log",
            "-stdout",
            "-FullStdOutLogOutput",
            f"-abslog={log_path.resolve()}",
            f"-ReplayBridgeDeviceId={device_id}",
            f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
            "-HttpNoProxy=127.0.0.1,localhost",
            "-ExecCmds=t.MaxFPS 60",
        ]
        with log_path.open("wb") as log_stream:
            process = subprocess.Popen(
                args,
                cwd=str(self.config.project_root),
                stdout=log_stream,
                stderr=subprocess.STDOUT,
            )
        handle = PerformanceFaultRuntimeHandle(
            "windows_client", device_id, owned=True, process=process,
            server_process=server_process, server_device_id=server_device_id,
        )
        try:
            self._wait_connected(device_id, 60, context, process)
            return handle
        except Exception as exc:
            self.stop(handle)
            tail = self._log_tail(log_path)
            raise RuntimeError(f"Windows Lyra client failed to connect ReplayBridge: {exc}; log_tail={tail}") from exc

    def _prepare_android(
        self, device_id: str, artifact_dir: Path, context: ExecutionContext, scenario: dict | None
    ) -> PerformanceFaultRuntimeHandle:
        devices = {item.id: item for item in self.adb.list_devices()}
        device = devices.get(device_id)
        if device is None or device.state != "device":
            state = device.state if device else "not_found"
            raise RuntimeError(f"Android device {device_id} is not ready: {state}")
        if not self.adb.is_package_installed(device_id, self.config.package_name):
            raise RuntimeError(f"Android package is not installed: {self.config.package_name}")
        map_name = str((scenario or {}).get("map_name") or self.config.default_map)
        launch_target = map_name
        server_process: subprocess.Popen | None = None
        server_device_id = ""
        if scenario:
            environment = scenario.get("test_environment") or {}
            server_device_id = f"perf-server-{device_id}"
            server_log_path = artifact_dir / "runtime-android-server.log"
            server_args = [
                str(self.config.windows_server_exe),
                f"{map_name}?NumBots={max(0, int(environment.get('bot_count', 0)))}",
                "-port=7777", "-log", "-stdout", "-FullStdOutLogOutput",
                f"-abslog={server_log_path.resolve()}",
                f"-FixedSeed={int(environment.get('seed', 1001))}",
                f"-ReplayBridgeDeviceId={server_device_id}",
                f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                "-HttpNoProxy=127.0.0.1,localhost",
            ]
            with server_log_path.open("wb") as server_log_stream:
                server_process = subprocess.Popen(
                    server_args, cwd=str(self.config.project_root),
                    stdout=server_log_stream, stderr=subprocess.STDOUT,
                )
            try:
                self._wait_connected(server_device_id, 60, context, server_process)
                launch_target = f"{self._android_server_address(device_id)}:7777"
            except Exception:
                if server_process.poll() is None:
                    server_process.terminate()
                raise
        self.adb.reverse_tcp(device_id, self.backend_port, self.backend_port)
        self.adb.launch_app_stably(
            device_id,
            self.config.package_name,
            launch_args=[
                launch_target,
                "-log",
                f"-ReplayBridgeDeviceId={device_id}",
                f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                "-HttpNoProxy=127.0.0.1,localhost",
                '-ExecCmds="t.MaxFPS 60"',
            ],
            project_name=self.config.name,
            timeout_seconds=60,
        )
        handle = PerformanceFaultRuntimeHandle(
            "android", device_id, owned=True,
            server_process=server_process, server_device_id=server_device_id,
        )
        try:
            self._wait_connected(device_id, 90, context)
            return handle
        except Exception:
            self.stop(handle)
            raise

    def _android_server_address(self, device_id: str) -> str:
        """Pick the Windows address on the same routed network as the Android device."""
        try:
            route = subprocess.check_output(
                [self.adb.adb_path, "-s", device_id, "shell", "ip", "route"],
                text=True, timeout=5, errors="replace",
            )
            match = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", route)
            if match:
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    probe.connect((match.group(1), 9))
                    return str(probe.getsockname()[0])
                finally:
                    probe.close()
        except (OSError, subprocess.SubprocessError):
            pass
        candidates = socket.gethostbyname_ex(socket.gethostname())[2]
        address = next((item for item in candidates if not item.startswith("127.")), "127.0.0.1")
        if address == "127.0.0.1":
            raise RuntimeError("No Windows LAN address is available for the Android Lyra client")
        return address

    def _wait_connected(
        self,
        device_id: str,
        timeout_seconds: float,
        context: ExecutionContext,
        process: subprocess.Popen | None = None,
    ) -> None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            context.raise_if_cancelled()
            if process is not None and process.poll() is not None:
                raise RuntimeError(f"game process exited with code {process.returncode}")
            if self._is_connected(device_id):
                return
            time.sleep(0.2)
        raise RuntimeError(f"ReplayBridge did not connect for device={device_id} within {timeout_seconds:g}s")

    def _is_connected(self, device_id: str) -> bool:
        return any(item["device_id"] == device_id for item in self.bridge.connected_devices())

    @staticmethod
    def _log_tail(path: Path, max_chars: int = 2000) -> str:
        if not path.is_file():
            return "log_not_created"
        text = path.read_text(encoding="utf-8", errors="replace")
        return text[-max_chars:].replace("\n", " | ")
