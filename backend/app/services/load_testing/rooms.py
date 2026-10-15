from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.services.load_testing.runtime import LocalLoadNodeRuntime, RuntimeSample
from app.services.load_testing.schemas import LoadScenarioDefinition
from app.services.load_testing.preflight import LoadPreflightError


@dataclass
class ManagedRoom:
    room_id: str
    address: str
    port: int
    native_bots: int
    max_players: int
    process: subprocess.Popen[str]
    log_path: Path
    log_handle: Any
    bridge_device_id: str = ""
    readiness_evidence: str = "process_alive"
    actual_native_bots: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "address": self.address,
            "port": self.port,
            "native_bots": self.native_bots,
            "actual_native_bots": self.actual_native_bots,
            "max_players": self.max_players,
            "headless_capacity": self.max_players,
            "maximum_game_actors": self.max_players + self.native_bots,
            "pid": getattr(self.process, "pid", None),
            "bridge_device_id": self.bridge_device_id,
            "readiness_evidence": self.readiness_evidence,
        }


class LocalRoomServerManager:
    """Starts one local Lyra dedicated-server process for each configured room."""

    def __init__(
        self,
        artifact_dir: Path,
        definition: LoadScenarioDefinition,
        *,
        default_server_executable: Path | None = None,
        spawn: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
        sleep: Callable[[float], None] = time.sleep,
        bridge: Any = None,
        bridge_ws_url: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.artifact_dir = artifact_dir
        self.definition = definition
        self.default_server_executable = default_server_executable
        self.spawn = spawn
        self.sleep = sleep
        self.bridge = bridge
        self.bridge_ws_url = bridge_ws_url
        self.clock = clock
        self.rooms: list[ManagedRoom] = []

    def start_all(self, cancel_check: Callable[[], None] | None = None) -> list[ManagedRoom]:
        topology = self.definition.topology
        configured = topology.server_executable.strip()
        executable = Path(configured) if configured else self.default_server_executable
        if executable is None or not executable.is_file():
            raise RuntimeError(f"Windows dedicated-server executable does not exist: {executable or configured}")
        executable = LocalLoadNodeRuntime._resolve_staged_executable(executable)
        map_name = self.definition.target.map_name.strip()
        if not map_name:
            raise RuntimeError("A map_name is required when launching local rooms")

        try:
            for index in range(topology.room_count):
                if cancel_check is not None:
                    cancel_check()
                room_id = f"room-{index + 1:03d}"
                port = topology.base_port + index
                room_dir = self.artifact_dir / "rooms" / room_id
                room_dir.mkdir(parents=True, exist_ok=True)
                log_path = room_dir / "server.log"
                log_handle = log_path.open("w", encoding="utf-8")
                bridge_device_id = f"load-{self.artifact_dir.name}-{room_id}-server"[:255]
                travel_url = (
                    f"{map_name}?NumBots={topology.native_bots_per_room}"
                    f"?MaxPlayers={topology.max_players_per_room}"
                )
                args = [
                    str(executable),
                    travel_url,
                    f"-port={port}",
                    "-nullrhi",
                    "-nosound",
                    "-unattended",
                    "-stdout",
                    "-FullStdOutLogOutput",
                    f"-abslog={log_path.resolve()}",
                    f"-FixedSeed={topology.random_seed + index}",
                ]
                if self.bridge is not None and self.bridge_ws_url:
                    args.extend(
                        [
                            f"-ReplayBridgeDeviceId={bridge_device_id}",
                            f"-LyraTestAgentOrchestratorWs={self.bridge_ws_url}",
                            "-HttpNoProxy=127.0.0.1,localhost",
                        ]
                    )
                args.extend(topology.server_launch_args)
                try:
                    process = self.spawn(
                        args,
                        cwd=str(executable.parent),
                        stdout=log_handle,
                        stderr=subprocess.STDOUT,
                        text=True,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                except Exception:
                    log_handle.close()
                    raise
                room = ManagedRoom(
                    room_id=room_id,
                    address=f"{topology.server_host}:{port}",
                    port=port,
                    native_bots=topology.native_bots_per_room,
                    max_players=topology.max_players_per_room,
                    process=process,
                    log_path=log_path,
                    log_handle=log_handle,
                    bridge_device_id=bridge_device_id,
                )
                self.rooms.append(room)
                self.sleep(topology.startup_grace_seconds)
                if cancel_check is not None:
                    cancel_check()
                exit_code = process.poll()
                if exit_code is not None:
                    raise RuntimeError(
                        f"{room_id} dedicated server exited during startup with code {exit_code}; "
                        f"see {log_path}"
                    )
                if self.bridge is not None and self.bridge_ws_url:
                    self._wait_bridge_ready(room, topology.startup_timeout_seconds, cancel_check)
                    self._wait_world_ready(room, topology.startup_timeout_seconds, cancel_check)
            return list(self.rooms)
        except Exception:
            self.stop_all()
            raise

    def stop_all(self) -> None:
        errors: list[str] = []
        for room in reversed(self.rooms):
            try:
                if room.process.poll() is None:
                    room.process.terminate()
                    try:
                        room.process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        room.process.kill()
                        room.process.wait(timeout=5)
            except Exception as exc:
                errors.append(f"{room.room_id}: {type(exc).__name__}: {exc}")
            finally:
                if not room.log_handle.closed:
                    room.log_handle.close()
        if errors:
            raise RuntimeError("Failed to stop local rooms: " + "; ".join(errors))

    def describe(self) -> list[dict[str, Any]]:
        return [room.as_dict() for room in self.rooms]

    def _wait_bridge_ready(
        self,
        room: ManagedRoom,
        timeout_seconds: float,
        cancel_check: Callable[[], None] | None,
    ) -> None:
        deadline = self.clock() + timeout_seconds
        while self.clock() < deadline:
            if cancel_check is not None:
                cancel_check()
            exit_code = room.process.poll()
            if exit_code is not None:
                raise RuntimeError(
                    f"{room.room_id} dedicated server exited before ReplayBridge readiness "
                    f"with code {exit_code}; see {room.log_path}"
                )
            try:
                self.bridge.wait_connected(room.bridge_device_id, 0.25)
                room.readiness_evidence = "replay_bridge_connected"
                return
            except RuntimeError:
                self.sleep(0.1)
        raise RuntimeError(
            f"{room.room_id} dedicated server did not connect ReplayBridge within "
            f"{timeout_seconds:g}s; see {room.log_path}"
        )

    def _wait_world_ready(self, room: ManagedRoom, timeout_seconds: float, cancel_check: Callable[[], None] | None) -> None:
        deadline = self.clock() + timeout_seconds
        expected_map = self.definition.target.map_name.rsplit("/", 1)[-1]
        while self.clock() < deadline:
            if cancel_check:
                cancel_check()
            if room.process.poll() is not None:
                raise RuntimeError(f"{room.room_id} server exited before its world became ready; see {room.log_path}")
            try:
                state = self.bridge.query_state(room.bridge_device_id, ["world.map_name", "world.begun_play"], timeout_seconds=0.5)
                world = state.get("world") or {}
                if world.get("begun_play") is True and str(world.get("map_name") or "").rsplit("/", 1)[-1] == expected_map:
                    room.readiness_evidence = "replay_bridge_world_ready"
                    return
            except RuntimeError:
                pass
            self.sleep(0.1)
        raise RuntimeError(f"{room.room_id} server world did not become ready; see {room.log_path}")

    def verify_native_bots(self, index: int, cancel_check: Callable[[], None] | None = None) -> None:
        # prepare_test requires a human controller. Invoke it while the probe
        # client is in-game, rather than blocking server startup on that client.
        if cancel_check:
            cancel_check()
        room = self.rooms[index]
        prepare = getattr(self.bridge, "prepare_test_environment", None)
        if not callable(prepare):
            return
        event = prepare(
            room.bridge_device_id,
            {
                "seed": self.definition.topology.random_seed,
                "bot_count": room.native_bots,
                "refill_ammo": False,
            },
            timeout_seconds=self.definition.topology.startup_timeout_seconds,
        )
        actual = event.get("bot_count")
        if actual is None:
            match = re.search(r"\bbots=(\d+)\b", str(event.get("detail") or ""))
            if match:
                actual = int(match.group(1))
        if actual is None:
            raise RuntimeError(
                f"{room.room_id} ReplayBridge test_ready did not report actual native bot count"
            )
        room.actual_native_bots = max(0, int(actual))
        if room.actual_native_bots != room.native_bots:
            raise RuntimeError(
                f"{room.room_id} native bot count mismatch: requested {room.native_bots}, "
                f"actual {room.actual_native_bots}"
            )
        room.readiness_evidence = "replay_bridge_test_ready"


class MultiRoomLoadNodeRuntime:
    """Balances a global Headless BotClient target across independent rooms."""

    def __init__(
        self,
        artifact_dir: Path,
        definition: LoadScenarioDefinition,
        room_addresses: list[str],
        *,
        default_client_executable: Path | None = None,
        bridge: Any = None,
        bridge_ws_url: str = "",
        child_factory: Callable[[Path, LoadScenarioDefinition, int], LocalLoadNodeRuntime]
        | None = None,
        room_verifier: Callable[[int], None] | None = None,
    ) -> None:
        if len(room_addresses) != definition.topology.room_count:
            raise ValueError("room_addresses must match topology.room_count")
        self.definition = definition
        self.room_verifier = room_verifier
        self.capacity_per_room = definition.topology.headless_capacity_per_room
        self.children: list[LocalLoadNodeRuntime] = []
        offset = 0
        for index, address in enumerate(room_addresses):
            room_dir = artifact_dir / "rooms" / f"room-{index + 1:03d}" / "clients"
            room_dir.mkdir(parents=True, exist_ok=True)
            child_definition = definition.model_copy(deep=True)
            child_definition.target.server_address = address
            child_definition.safety.maximum_users = self.capacity_per_room
            (room_dir / "scenario.snapshot.json").write_text(
                json.dumps(child_definition.model_dump(mode="json"), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            child = (
                child_factory(room_dir, child_definition, offset)
                if child_factory
                else LocalLoadNodeRuntime(
                    room_dir,
                    child_definition,
                    default_client_executable=default_client_executable,
                    bridge=bridge,
                    bridge_ws_url=bridge_ws_url,
                    bot_id_offset=offset,
                    bridge_device_prefix=f"load-{artifact_dir.name}-room-{index + 1:03d}",
                )
            )
            self.children.append(child)
            offset += self.capacity_per_room

    @property
    def execution_source(self) -> str:
        return "simulated" if self.definition.executor == "simulated" else "real"

    def distribute(self, target_users: int) -> list[int]:
        target = max(0, min(target_users, self.definition.topology.total_headless_capacity))
        base, remainder = divmod(target, len(self.children))
        distribution = [base + (1 if index < remainder else 0) for index in range(len(self.children))]
        if any(value > self.capacity_per_room for value in distribution):
            raise RuntimeError("Headless BotClient target exceeds a room's available player slots")
        return distribution

    def preflight(self, cancel_check: Callable[[], None], sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
        probes: list[dict[str, Any]] = []
        for index, child in enumerate(self.children, start=1):
            try:
                result = child.preflight(cancel_check, sleep, before_disconnect=lambda: self.room_verifier(index - 1)) if self.room_verifier else child.preflight(cancel_check, sleep)
            except LoadPreflightError as exc:
                for probe in exc.evidence.get("probes", []):
                    probe["room_id"] = f"room-{index:03d}"
                exc.evidence["probes"] = probes + exc.evidence.get("probes", [])
                raise
            for probe in result.get("probes", []):
                probe["room_id"] = f"room-{index:03d}"
                probes.append(probe)
        return {"probes": probes}

    def set_target(self, target_users: int) -> None:
        for child, desired in zip(self.children, self.distribute(target_users), strict=True):
            child.set_target(desired)

    def sample(self, target_users: int) -> RuntimeSample:
        samples = [
            child.sample(desired)
            for child, desired in zip(self.children, self.distribute(target_users), strict=True)
        ]
        return RuntimeSample(
            target_users=sum(sample.target_users for sample in samples),
            active_users=sum(sample.active_users for sample in samples),
            started_users=sum(sample.started_users for sample in samples),
            stopped_users=sum(sample.stopped_users for sample in samples),
            success_count=sum(sample.success_count for sample in samples),
            failure_count=sum(sample.failure_count for sample in samples),
            latencies_ms=[latency for sample in samples for latency in sample.latencies_ms],
            node_metrics={
                "room_count": len(samples),
                "waiting_respawn_bot_count": sum(int(sample.node_metrics.get("waiting_respawn_bot_count") or 0) for sample in samples),
                "bot_failure_details": [
                    {**failure, "room_id": f"room-{index:03d}"}
                    for index, sample in enumerate(samples, start=1)
                    for failure in sample.node_metrics.get("bot_failure_details", [])
                ],
                "bot_process_count": sum(
                    int(sample.node_metrics.get("bot_process_count") or 0) for sample in samples
                ),
                "connected_bot_count": sum(
                    int(sample.node_metrics.get("connected_bot_count") or 0) for sample in samples
                ),
                "bridge_connected_bot_count": sum(
                    int(sample.node_metrics.get("bridge_connected_bot_count") or 0) for sample in samples
                ),
                "server_joined_bot_count": sum(
                    int(sample.node_metrics.get("server_joined_bot_count") or 0) for sample in samples
                ),
                "behavior_bot_count": sum(
                    int(sample.node_metrics.get("behavior_bot_count") or 0) for sample in samples
                ),
                "autonomous_behavior_bot_count": sum(
                    int(sample.node_metrics.get("autonomous_behavior_bot_count") or 0)
                    for sample in samples
                ),
                "behavior_step_count": sum(
                    int(sample.node_metrics.get("behavior_step_count") or 0) for sample in samples
                ),
                "autonomous_fire_input_count": sum(
                    int(sample.node_metrics.get("autonomous_fire_input_count") or 0)
                    for sample in samples
                ),
                "confirmed_shot_count": sum(
                    int(sample.node_metrics.get("confirmed_shot_count") or 0)
                    for sample in samples
                ),
                "target_damage_observed_count": sum(
                    int(sample.node_metrics.get("target_damage_observed_count") or 0)
                    for sample in samples
                ),
                "target_elimination_observed_count": sum(
                    int(sample.node_metrics.get("target_elimination_observed_count") or 0)
                    for sample in samples
                ),
                "confirmed_respawn_count": sum(
                    int(sample.node_metrics.get("confirmed_respawn_count") or 0)
                    for sample in samples
                ),
            },
        )

    def stop_all(self) -> None:
        errors: list[str] = []
        for index, child in reversed(list(enumerate(self.children, start=1))):
            try:
                child.stop_all()
            except Exception as exc:
                errors.append(f"room-{index:03d}: {type(exc).__name__}: {exc}")
        if errors:
            raise RuntimeError("Failed to stop room BotClients: " + "; ".join(errors))
