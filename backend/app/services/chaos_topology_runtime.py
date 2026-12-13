from __future__ import annotations

import json
import re
import socket
from app.services.device_access import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.config import UnrealProjectConfig
from app.runtime_network import configured_replay_bridge_port, replay_bridge_ws_url
from app.services.adb import AdbService
from app.services.chaos import ChaosPlan, ChaosRole
from app.services.execution_queue import ExecutionContext
from app.services.replay_bridge import ReplayBridgeHub
from app.services.udp_fault_gateway import UdpFaultGateway


class GamePortReservation:
    """Hold an OS port until immediately before the dedicated server starts."""

    _lock = threading.Lock()
    _reserved_ports: set[int] = set()

    def __init__(self, listener: socket.socket, port: int) -> None:
        self.listener = listener
        self.port = port
        self._released = False
        self._handed_off = False

    @classmethod
    def create(cls) -> "GamePortReservation":
        with cls._lock:
            for _ in range(20):
                listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
                    listener.bind(("0.0.0.0", 0))
                    port = int(listener.getsockname()[1])
                    if port in cls._reserved_ports:
                        listener.close()
                        continue
                    cls._reserved_ports.add(port)
                    return cls(listener, port)
                except Exception:
                    listener.close()
                    raise
        raise RuntimeError("Unable to reserve a game server port")

    def handoff(self) -> None:
        if self._released or self._handed_off:
            return
        self.listener.close()
        self._handed_off = True

    def release(self) -> None:
        if self._released:
            return
        if not self._handed_off:
            self.listener.close()
        with self._lock:
            self._reserved_ports.discard(self.port)
        self._released = True


@dataclass
class ChaosRuntimeNode:
    role_id: str
    kind: str
    bridge_device_id: str
    process: subprocess.Popen | None = None
    android_device_id: str = ""
    log_path: Path | None = None
    ready: bool = False


@dataclass
class ChaosTopologyHandle:
    run_id: str
    game_port: int
    nodes: dict[str, ChaosRuntimeNode] = field(default_factory=dict)
    gateways: dict[str, UdpFaultGateway] = field(default_factory=dict)
    port_reservation: GamePortReservation | None = None
    stopped: bool = False


class ChaosTopologyRuntime:
    """Own one dedicated server and all clients declared by a compiled chaos plan."""

    def __init__(
        self,
        config: UnrealProjectConfig,
        adb: AdbService,
        bridge: ReplayBridgeHub,
        *,
        process_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
        port_reserver: Callable[[], GamePortReservation] = GamePortReservation.create,
        gateway_factory: Callable[[str, int], UdpFaultGateway] = UdpFaultGateway,
        android_server_address: Callable[[str], str] | None = None,
    ) -> None:
        self.config = config
        self.adb = adb
        self.bridge = bridge
        self.process_factory = process_factory
        self.port_reserver = port_reserver
        self.gateway_factory = gateway_factory
        self.android_server_address = android_server_address or self._android_server_address
        self.backend_port = configured_replay_bridge_port()
        self.bridge_ws_url = replay_bridge_ws_url()

    def prepare(
        self,
        plan: ChaosPlan,
        run_id: str,
        artifact_dir: Path,
        context: ExecutionContext,
        *,
        ready_timeout_seconds: float = 90,
    ) -> ChaosTopologyHandle:
        safe_run_id = self._safe_id(run_id)
        if not safe_run_id:
            raise ValueError("Chaos topology run_id must contain at least one safe character")
        artifact_dir.mkdir(parents=True, exist_ok=True)
        self._preflight(plan)
        reservation = self.port_reserver()
        handle = ChaosTopologyHandle(
            run_id=run_id,
            game_port=reservation.port,
            port_reservation=reservation,
        )
        try:
            context.raise_if_cancelled()
            server_role = next(
                role for role in plan.topology.roles if role.kind == "dedicated_server"
            )
            server_node = self._start_server(
                server_role,
                plan,
                safe_run_id,
                artifact_dir,
                handle,
            )
            handle.nodes[server_role.role_id] = server_node
            self._write_manifest(plan, handle, artifact_dir)
            self._wait_ready(server_node, ready_timeout_seconds, context)

            for link in plan.topology.links:
                gateway = self.gateway_factory("127.0.0.1", handle.game_port)
                gateway.start()
                handle.gateways[link.link_id] = gateway

            for role in plan.topology.roles:
                if role.kind == "dedicated_server":
                    continue
                context.raise_if_cancelled()
                if role.kind == "windows_client":
                    node = self._start_windows_client(
                        role,
                        safe_run_id,
                        artifact_dir,
                        self._gateway_port_for_role(plan, handle, role.role_id),
                    )
                elif role.kind == "android_client":
                    node = self._start_android_client(
                        role,
                        safe_run_id,
                        self._gateway_port_for_role(plan, handle, role.role_id),
                    )
                else:  # The schema is closed, but keep the runtime defensive.
                    raise ValueError(f"Unsupported chaos role kind: {role.kind}")
                handle.nodes[role.role_id] = node
                self._write_manifest(plan, handle, artifact_dir)

            for role in plan.topology.roles:
                if role.kind != "dedicated_server":
                    self._wait_ready(
                        handle.nodes[role.role_id],
                        ready_timeout_seconds,
                        context,
                        require_network_faults=True,
                    )
            self._write_manifest(plan, handle, artifact_dir)
            return handle
        except Exception as exc:
            try:
                self.stop(handle)
            except Exception as cleanup_exc:
                failure = RuntimeError(f"{exc}; topology cleanup failed: {cleanup_exc}")
                failure.cleanup_errors = [str(cleanup_exc)]
                raise failure from exc
            raise
        finally:
            reservation.release()

    def stop(self, handle: ChaosTopologyHandle) -> None:
        if handle.stopped:
            return
        errors = []
        def attempt(label, operation):
            try:
                operation()
            except Exception as exc:
                errors.append(f"{label}: {type(exc).__name__}: {exc}")
        clients = [
            node for node in handle.nodes.values() if node.kind != "dedicated_server"
        ]
        servers = [
            node for node in handle.nodes.values() if node.kind == "dedicated_server"
        ]
        for node in clients:
            if node.android_device_id:
                attempt(f"{node.role_id} command line", lambda: self.adb.reset_app_command_line_to_default_menu(
                        node.android_device_id,
                        self.config.package_name,
                        self.config.name,
                    ))
                attempt(f"{node.role_id} force stop", lambda: self.adb.force_stop_app(
                        node.android_device_id, self.config.package_name
                    ))
            attempt(f"{node.role_id} process", lambda: self._terminate(node.process))
        for gateway in handle.gateways.values():
            attempt("gateway", gateway.stop)
        for node in servers:
            attempt(f"{node.role_id} process", lambda: self._terminate(node.process))
        if handle.port_reservation is not None:
            attempt("port reservation", handle.port_reservation.release)
        handle.stopped = not errors
        if errors:
            raise RuntimeError("; ".join(errors))

    def _preflight(self, plan: ChaosPlan) -> None:
        report = self.preflight(plan)
        failed = [item for item in report["checks"] if item["status"] == "failed"]
        if not failed:
            return
        first = failed[0]
        if first["kind"] == "build":
            raise FileNotFoundError(first["detail"])
        raise RuntimeError(first["detail"])

    def preflight(self, plan: ChaosPlan) -> dict:
        """Inspect runtime prerequisites without launching or changing a device."""
        checks: list[dict] = []

        def add(check_id: str, kind: str, passed: bool, detail: str) -> None:
            checks.append({
                "id": check_id,
                "kind": kind,
                "status": "passed" if passed else "failed",
                "detail": detail,
            })

        server_role = next(
            role for role in plan.topology.roles if role.kind == "dedicated_server"
        )
        server_exe = self._role_executable(server_role, self.config.windows_server_exe)
        add(
            "dedicated_server_build",
            "build",
            server_exe.is_file(),
            f"Windows dedicated server {'found' if server_exe.is_file() else 'not found'}: {server_exe}",
        )

        android_roles = [role for role in plan.topology.roles if role.kind == "android_client"]
        android_devices = {}
        android_discovery_error = ""
        if android_roles:
            try:
                android_devices = {item.id: item for item in self.adb.list_devices()}
            except Exception as exc:
                android_discovery_error = f"ADB device discovery failed: {type(exc).__name__}: {exc}"
        for role in plan.topology.roles:
            if role.kind == "windows_client":
                executable = self._role_executable(role, self.config.windows_client_exe)
                add(
                    f"{role.role_id}_build",
                    "build",
                    executable.is_file(),
                    f"Windows client {'found' if executable.is_file() else 'not found'} for {role.role_id}: {executable}",
                )
            elif role.kind == "android_client":
                device = android_devices.get(role.device_id or "")
                state = device.state if device else "not_found"
                ready = not android_discovery_error and device is not None and state == "device"
                add(
                    f"{role.role_id}_device",
                    "device",
                    ready,
                    android_discovery_error or f"Android device {role.device_id} for {role.role_id} is {'ready' if ready else f'not ready: {state}'}",
                )
                package_installed = False
                package_detail = "device is not ready"
                if ready:
                    try:
                        package_installed = self.adb.is_package_installed(
                            role.device_id or "", self.config.package_name
                        )
                        package_detail = (
                            f"Android package {'is installed' if package_installed else 'is not installed'} "
                            f"for {role.role_id}: {self.config.package_name}"
                        )
                    except Exception as exc:
                        package_detail = f"Android package check failed: {type(exc).__name__}: {exc}"
                add(f"{role.role_id}_package", "package", package_installed, package_detail)
        return {
            "ready": all(item["status"] == "passed" for item in checks),
            "checks": checks,
        }

    def _start_server(
        self,
        role: ChaosRole,
        plan: ChaosPlan,
        safe_run_id: str,
        artifact_dir: Path,
        handle: ChaosTopologyHandle,
    ) -> ChaosRuntimeNode:
        bridge_id = self._bridge_id(safe_run_id, role.role_id)
        log_path = artifact_dir / f"runtime-{role.role_id}.log"
        executable = self._role_executable(role, self.config.windows_server_exe)
        args = [
            str(executable),
            f"{plan.map_name}?NumBots={plan.environment.bot_count}",
            f"-port={handle.game_port}",
            "-log",
            "-stdout",
            "-FullStdOutLogOutput",
            f"-abslog={log_path.resolve()}",
            f"-ReplayBridgeDeviceId={bridge_id}",
            f"-LyraTestAgentOrchestratorWs={self.bridge_ws_url}",
            "-HttpNoProxy=127.0.0.1,localhost",
            f"-FixedSeed={plan.environment.seed}",
            *role.launch_args,
        ]
        if handle.port_reservation is not None:
            handle.port_reservation.handoff()
        process = self._spawn(args, log_path)
        return ChaosRuntimeNode(
            role_id=role.role_id,
            kind=role.kind,
            bridge_device_id=bridge_id,
            process=process,
            log_path=log_path,
        )

    def _start_windows_client(
        self,
        role: ChaosRole,
        safe_run_id: str,
        artifact_dir: Path,
        game_port: int,
    ) -> ChaosRuntimeNode:
        bridge_id = self._bridge_id(safe_run_id, role.role_id)
        log_path = artifact_dir / f"runtime-{role.role_id}.log"
        executable = self._role_executable(role, self.config.windows_client_exe)
        args = [
            str(executable),
            f"127.0.0.1:{game_port}",
            "-log",
            "-stdout",
            "-FullStdOutLogOutput",
            f"-abslog={log_path.resolve()}",
            f"-ReplayBridgeDeviceId={bridge_id}",
            f"-LyraTestAgentOrchestratorWs={self.bridge_ws_url}",
            "-HttpNoProxy=127.0.0.1,localhost",
            "-ExecCmds=p.NetShowCorrections 1",
            *role.launch_args,
        ]
        process = self._spawn(args, log_path)
        return ChaosRuntimeNode(
            role_id=role.role_id,
            kind=role.kind,
            bridge_device_id=bridge_id,
            process=process,
            log_path=log_path,
        )

    def _start_android_client(
        self,
        role: ChaosRole,
        safe_run_id: str,
        game_port: int,
    ) -> ChaosRuntimeNode:
        assert role.device_id is not None
        bridge_id = self._bridge_id(safe_run_id, role.role_id)
        server_address = self.android_server_address(role.device_id)
        self.adb.reverse_tcp(role.device_id, self.backend_port, self.backend_port)
        self.adb.launch_app_stably(
            role.device_id,
            self.config.package_name,
            launch_args=[
                f"{server_address}:{game_port}",
                "-log",
                f"-ReplayBridgeDeviceId={bridge_id}",
                f"-LyraTestAgentOrchestratorWs={self.bridge_ws_url}",
                "-HttpNoProxy=127.0.0.1,localhost",
                "-ExecCmds=p.NetShowCorrections 1",
                *role.launch_args,
            ],
            project_name=self.config.name,
            timeout_seconds=60,
        )
        return ChaosRuntimeNode(
            role_id=role.role_id,
            kind=role.kind,
            bridge_device_id=bridge_id,
            android_device_id=role.device_id,
        )

    def _wait_ready(
        self,
        node: ChaosRuntimeNode,
        timeout_seconds: float,
        context: ExecutionContext,
        *,
        require_network_faults: bool = False,
    ) -> None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            context.raise_if_cancelled()
            if node.process is not None and node.process.poll() is not None:
                tail = self._log_tail(node.log_path)
                raise RuntimeError(
                    f"Chaos role {node.role_id} exited with code {node.process.returncode}; "
                    f"log_tail={tail}"
                )
            connected = {
                item["device_id"] for item in self.bridge.connected_devices()
            }
            if node.bridge_device_id in connected:
                if require_network_faults:
                    try:
                        state = self.bridge.query_network_fault(
                            node.bridge_device_id,
                            timeout_seconds=min(5.0, max(0.5, deadline - time.monotonic())),
                        )
                    except Exception as exc:
                        raise RuntimeError(
                            f"Chaos role {node.role_id} connected ReplayBridge but does not "
                            "support the network chaos protocol. Rebuild and restage the "
                            f"client. Detail: {type(exc).__name__}: {exc}"
                        ) from exc
                    capabilities = state.get("capabilities") or {}
                    missing = [
                        name
                        for name in ("latency", "jitter", "packet_loss", "disconnect")
                        if capabilities.get(name) is not True
                    ]
                    if missing:
                        raise RuntimeError(
                            f"Chaos role {node.role_id} has network chaos disabled for: "
                            f"{', '.join(missing)}"
                        )
                node.ready = True
                return
            time.sleep(0.1)
        raise RuntimeError(
            f"Chaos role {node.role_id} did not connect ReplayBridge within "
            f"{timeout_seconds:g}s"
        )

    def _spawn(self, args: list[str], log_path: Path) -> subprocess.Popen:
        with log_path.open("wb") as log_stream:
            return self.process_factory(
                args,
                cwd=str(self.config.project_root),
                stdout=log_stream,
                stderr=subprocess.STDOUT,
            )

    @staticmethod
    def _gateway_port_for_role(
        plan: ChaosPlan,
        handle: ChaosTopologyHandle,
        role_id: str,
    ) -> int:
        link = next(
            (candidate for candidate in plan.topology.links if candidate.source_role_id == role_id),
            None,
        )
        if link is None or link.link_id not in handle.gateways:
            raise RuntimeError(f"Chaos role has no UDP gateway: {role_id}")
        return handle.gateways[link.link_id].listen_port

    def _role_executable(self, role: ChaosRole, fallback: Path) -> Path:
        if role.build_path:
            return Path(role.build_path)
        # Unreal staged builds expose a tiny bootstrap executable at the root.
        # It launches the real binary and exits, which makes Popen unable to
        # terminate the game at cleanup time. Launch the staged binary directly
        # so the runtime owns the actual client/server process.
        staged_binary = (
            fallback.parent
            / self.config.name
            / "Binaries"
            / "Win64"
            / fallback.name
        )
        return staged_binary if staged_binary.is_file() else fallback

    @staticmethod
    def _bridge_id(safe_run_id: str, role_id: str) -> str:
        return f"chaos-{safe_run_id}-{role_id}"[:255]

    @staticmethod
    def _safe_id(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-")[:128]

    @staticmethod
    def _terminate(process: subprocess.Popen | None) -> None:
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)

    @staticmethod
    def _log_tail(path: Path | None, max_chars: int = 2000) -> str:
        if path is None or not path.is_file():
            return "log_not_created"
        return path.read_text(encoding="utf-8", errors="replace")[-max_chars:].replace(
            "\n", " | "
        )

    @staticmethod
    def _write_manifest(
        plan: ChaosPlan, handle: ChaosTopologyHandle, artifact_dir: Path
    ) -> None:
        payload = {
            "schema_version": 1,
            "run_id": handle.run_id,
            "plan_digest": plan.digest,
            "game_port": handle.game_port,
            "gateways": [
                {
                    "link_id": link_id,
                    "listen_port": gateway.listen_port,
                    "server_port": handle.game_port,
                }
                for link_id, gateway in sorted(handle.gateways.items())
            ],
            "nodes": [
                {
                    "role_id": node.role_id,
                    "kind": node.kind,
                    "bridge_device_id": node.bridge_device_id,
                    "android_device_id": node.android_device_id or None,
                    "ready": node.ready,
                    "process_id": getattr(node.process, "pid", None),
                    "log_path": str(node.log_path) if node.log_path else None,
                }
                for node in sorted(handle.nodes.values(), key=lambda item: item.role_id)
            ],
        }
        (artifact_dir / "topology_runtime.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _android_server_address(self, device_id: str) -> str:
        try:
            route = subprocess.check_output(
                [self.adb.adb_path, "-s", device_id, "shell", "ip", "route"],
                text=True,
                timeout=5,
                errors="replace",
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
            raise RuntimeError(
                "No Windows LAN address is available for the Android chaos client"
            )
        return address
