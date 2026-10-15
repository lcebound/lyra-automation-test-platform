from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


LoadExecutor = Literal["simulated", "unreal_headless"]
LoadBehaviorMode = Literal[
    "movement",
    "scripted_combat",
    "autonomous_combat",
    "mixed",
    "custom",
]


class LoadTarget(BaseModel):
    server_address: str = Field(min_length=1, max_length=512)
    map_name: str = Field(default="", max_length=1024)


class BotAction(BaseModel):
    action: Literal[
        "connect",
        "wait_ready",
        "random_move",
        "fire_burst",
        "autonomous_combat",
        "wait_respawn",
        "wait",
    ]
    duration_seconds: float = Field(default=0, ge=0, le=3600)
    repeat: int = Field(default=1, ge=1, le=10000)
    timeout_seconds: float = Field(default=30, gt=0, le=3600)
    parameters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_parameters(self) -> "BotAction":
        if self.action != "autonomous_combat":
            return self
        limits = {
            "preferred_combat_distance": (100.0, 10000.0),
            "maximum_fire_distance": (100.0, 50000.0),
            "aim_tolerance_degrees": (0.1, 90.0),
            "fire_interval_seconds": (0.05, 10.0),
            "fire_hold_seconds": (0.01, 2.0),
            "target_refresh_seconds": (0.05, 10.0),
            "target_stickiness_seconds": (0.0, 30.0),
            "strafe_change_seconds": (0.1, 30.0),
            "damage_observation_seconds": (0.1, 30.0),
        }
        unknown = set(self.parameters) - set(limits)
        if unknown:
            raise ValueError(
                "Unsupported autonomous_combat parameters: "
                + ", ".join(sorted(unknown))
            )
        values: dict[str, float] = {}
        for name, value in self.parameters.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"autonomous_combat parameter {name} must be numeric")
            minimum, maximum = limits[name]
            numeric = float(value)
            if not minimum <= numeric <= maximum:
                raise ValueError(
                    f"autonomous_combat parameter {name} must be between "
                    f"{minimum:g} and {maximum:g}"
                )
            values[name] = numeric
        preferred = values.get("preferred_combat_distance", 1400.0)
        maximum_fire = values.get("maximum_fire_distance", 5000.0)
        if preferred > maximum_fire:
            raise ValueError(
                "preferred_combat_distance cannot exceed maximum_fire_distance"
            )
        return self


class BotActor(BaseModel):
    name: str = Field(default="gameplay_player", min_length=1, max_length=255)
    weight: int = Field(default=100, ge=1, le=100)
    behavior: list[BotAction] = Field(
        default_factory=lambda: [BotAction(action="connect")], min_length=1
    )


class LoadPhase(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    target_users: int = Field(ge=0, le=100000)
    duration_seconds: int = Field(ge=1, le=86400)
    start_users: int | None = Field(default=None, ge=0, le=100000)


class LoadSlo(BaseModel):
    connect_success_rate: float = Field(default=0.99, ge=0, le=1)
    action_success_rate: float = Field(default=0.995, ge=0, le=1)
    p95_latency_ms: float | None = Field(default=30000, gt=0)
    p99_latency_ms: float | None = Field(default=30000, gt=0)
    minimum_target_achievement_rate: float = Field(default=0.95, gt=0, le=1)
    minimum_action_rate_per_active_user_second: float = Field(default=0.05, ge=0, le=1000)


class LoadSafety(BaseModel):
    maximum_users: int = Field(default=100, ge=1, le=100000)
    abort_error_rate: float = Field(default=0.10, gt=0, le=1)
    abort_consecutive_windows: int = Field(default=3, ge=1, le=100)
    reserve_factor: float = Field(default=0.70, gt=0, le=1)
    minimum_capacity_hold_seconds: float = Field(default=30.0, ge=1, le=86400)
    sample_interval_seconds: float = Field(default=1.0, ge=0.1, le=60)
    bot_start_interval_seconds: float = Field(default=0.1, ge=0, le=60)


class BotRuntimeConfig(BaseModel):
    executable: str = Field(default="", max_length=1024)
    launch_args: list[str] = Field(default_factory=list, max_length=100)
    working_directory: str = Field(default="", max_length=1024)
    startup_grace_seconds: float = Field(default=1.0, ge=0, le=300)


class LoadRoomTopology(BaseModel):
    """Describes game rooms; phase user counts always mean network BotClients."""

    room_count: int = Field(default=1, ge=1, le=32)
    max_players_per_room: int = Field(default=16, ge=1, le=256)
    native_bots_per_room: int = Field(default=0, ge=0, le=255)
    launch_local_servers: bool = False
    server_host: str = Field(default="127.0.0.1", min_length=1, max_length=255)
    base_port: int = Field(default=7777, ge=1024, le=65535)
    server_executable: str = Field(default="", max_length=1024)
    server_launch_args: list[str] = Field(default_factory=list, max_length=100)
    startup_grace_seconds: float = Field(default=3.0, ge=0, le=300)
    startup_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    random_seed: int = Field(default=1001, ge=0, le=2147483647)

    @model_validator(mode="after")
    def validate_topology(self) -> "LoadRoomTopology":
        if any(character.isspace() or ord(character) < 32 for character in self.server_host):
            raise ValueError("server_host cannot contain whitespace or control characters")
        if self.base_port + self.room_count - 1 > 65535:
            raise ValueError("Room port range exceeds 65535")
        if self.random_seed + self.room_count - 1 > 2147483647:
            raise ValueError("Per-room random seed range exceeds 2147483647")
        if self.room_count > 1 and not self.launch_local_servers:
            raise ValueError("Multiple rooms require launch_local_servers=true")
        if self.native_bots_per_room > 0 and not self.launch_local_servers:
            raise ValueError("Native Lyra bots require platform-managed local servers")
        return self

    @property
    def headless_capacity_per_room(self) -> int:
        # Unreal AGameSession::AtCapacity uses GameMode->GetNumPlayers(), which
        # excludes AIController-based Lyra bots. MaxPlayers is a network-player cap.
        return self.max_players_per_room

    @property
    def total_headless_capacity(self) -> int:
        return self.room_count * self.headless_capacity_per_room

    @property
    def total_game_actors_per_room(self) -> int:
        return self.max_players_per_room + self.native_bots_per_room


class LoadScenarioDefinition(BaseModel):
    name: str = Field(min_length=1, max_length=512)
    description: str = Field(default="", max_length=4000)
    executor: LoadExecutor = "simulated"
    behavior_mode: LoadBehaviorMode = "custom"
    target: LoadTarget
    actors: list[BotActor] = Field(default_factory=lambda: [BotActor()])
    phases: list[LoadPhase] = Field(min_length=1, max_length=100)
    slo: LoadSlo = Field(default_factory=LoadSlo)
    safety: LoadSafety = Field(default_factory=LoadSafety)
    runtime: BotRuntimeConfig = Field(default_factory=BotRuntimeConfig)
    topology: LoadRoomTopology = Field(default_factory=LoadRoomTopology)
    tags: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_topology(cls, value: Any) -> Any:
        if not isinstance(value, dict) or "topology" in value:
            return value
        migrated = dict(value)
        phases = migrated.get("phases") or []
        peak = max(
            (
                max(
                    int(phase.get("target_users") or 0),
                    int(phase.get("start_users") or 0),
                )
                for phase in phases
                if isinstance(phase, dict)
            ),
            default=0,
        )
        migrated["topology"] = {"max_players_per_room": max(16, peak)}
        return migrated

    @model_validator(mode="after")
    def validate_scenario(self) -> "LoadScenarioDefinition":
        names = [phase.name for phase in self.phases]
        if len(names) != len(set(names)):
            raise ValueError("Load phase names must be unique")
        peak = max(
            max(phase.target_users, phase.start_users or 0)
            for phase in self.phases
        )
        if peak > self.safety.maximum_users:
            raise ValueError(
                f"Peak users {peak} exceeds safety.maximum_users {self.safety.maximum_users}"
            )
        if peak > self.topology.total_headless_capacity:
            raise ValueError(
                f"Peak Headless BotClients {peak} exceed topology capacity "
                f"{self.topology.total_headless_capacity} "
                f"({self.topology.room_count} rooms x "
                f"{self.topology.headless_capacity_per_room} network-player slots)"
            )
        if self.executor == "unreal_headless" and not self.target.server_address.strip():
            raise ValueError("unreal_headless requires target.server_address")
        if sum(actor.weight for actor in self.actors) != 100:
            raise ValueError("Bot actor weights must add up to 100")
        scripted_combat_flags = [
            any(action.action == "fire_burst" for action in actor.behavior)
            for actor in self.actors
        ]
        autonomous_combat_flags = [
            any(action.action == "autonomous_combat" for action in actor.behavior)
            for actor in self.actors
        ]
        combat_flags = [
            scripted or autonomous
            for scripted, autonomous in zip(
                scripted_combat_flags, autonomous_combat_flags, strict=True
            )
        ]
        if self.behavior_mode == "movement" and any(combat_flags):
            raise ValueError(
                "movement behavior_mode cannot contain fire_burst or autonomous_combat actions"
            )
        if self.behavior_mode == "scripted_combat" and (
            not all(scripted_combat_flags) or any(autonomous_combat_flags)
        ):
            raise ValueError("scripted_combat actors must contain fire_burst actions")
        if self.behavior_mode == "autonomous_combat" and not all(
            autonomous_combat_flags
        ):
            raise ValueError(
                "autonomous_combat actors must contain autonomous_combat actions"
            )
        if self.behavior_mode == "mixed" and (
            not any(combat_flags) or all(combat_flags)
        ):
            raise ValueError("mixed behavior_mode requires both movement-only and combat actors")
        for actor in self.actors:
            estimated_actions = sum(
                action.repeat * 3
                if action.action == "fire_burst"
                else action.repeat
                if action.action == "random_move"
                else 0
                for action in actor.behavior
            )
            if estimated_actions > 5000:
                raise ValueError(f"Bot actor {actor.name} expands to too many actions per cycle")
        return self


class LoadScenarioCreate(BaseModel):
    definition: LoadScenarioDefinition


class LoadRunCreate(BaseModel):
    scenario_id: str = Field(min_length=1, max_length=255)
    priority: int = Field(default=50, ge=0, le=100)
    execute: bool = True
    dispatch_mode: Literal["local", "remote_auto"] = "local"
    purpose: Literal["capacity", "connectivity", "behavior_validation"] = "capacity"


class LoadNodeRegister(BaseModel):
    node_id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    host: str = Field(min_length=1, max_length=512)
    agent_version: str = Field(default="0.1.0", min_length=1, max_length=128)
    max_bots: int = Field(ge=1, le=100000)
    capabilities: list[LoadExecutor] = Field(default_factory=lambda: ["simulated"])
    metadata: dict[str, Any] = Field(default_factory=dict)


class LoadNodeHeartbeat(BaseModel):
    status: Literal["ready", "busy", "draining"] = "ready"
    active_bots: int = Field(default=0, ge=0)
    cpu_percent: float | None = Field(default=None, ge=0, le=100)
    memory_mb: float | None = Field(default=None, ge=0)


class LoadMetricBatch(BaseModel):
    assignment_token: str = Field(min_length=1, max_length=64)
    sequence_number: int = Field(ge=0)
    phase_name: str = Field(min_length=1, max_length=255)
    window_started_at: str = Field(min_length=1, max_length=64)
    window_seconds: float = Field(gt=0, le=300)
    target_users: int = Field(ge=0)
    active_users: int = Field(ge=0)
    started_users: int = Field(default=0, ge=0)
    stopped_users: int = Field(default=0, ge=0)
    success_count: int = Field(default=0, ge=0)
    failure_count: int = Field(default=0, ge=0)
    latency_histogram: dict[str, Any] = Field(default_factory=dict)
    node_metrics: dict[str, Any] = Field(default_factory=dict)
    server_metrics: dict[str, Any] = Field(default_factory=dict)


class LoadShardComplete(BaseModel):
    assignment_token: str = Field(min_length=1, max_length=64)
    status: Literal["completed", "failed", "canceled"]
    result: dict[str, Any] = Field(default_factory=dict)
    error: str = Field(default="", max_length=8000)


class LoadShardStart(BaseModel):
    assignment_token: str = Field(min_length=1, max_length=64)
