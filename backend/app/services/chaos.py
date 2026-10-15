from __future__ import annotations

import hashlib
import json
import random
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.services.fault_workload import FaultWorkload, validate_workload


RoleKind = Literal["dedicated_server", "android_client", "windows_client"]
NetworkFaultType = Literal[
    "latency",
    "jitter",
    "packet_loss",
    "bandwidth_limit",
    "disconnect",
]
LinkDirection = Literal["source_to_target", "target_to_source", "bidirectional"]
AssertionPhase = Literal["steady_state", "during_fault", "recovery", "cooldown"]

CHAOS_FAULT_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "key": "network",
        "label": "网络链路",
        "types": ["latency", "jitter", "packet_loss", "disconnect", "bandwidth_limit"],
    },
    {
        "key": "resource",
        "label": "资源压力",
        "types": [
            "game_thread_cpu", "render_thread_cpu", "gpu", "memory_retention",
            "memory_churn", "memory_bandwidth", "disk_io",
        ],
    },
    {
        "key": "ue_internal",
        "label": "UE 内部",
        "types": [
            "game_thread_hitch", "world_time_dilation", "forced_gc",
            "synchronous_asset_load",
        ],
    },
)


CHAOS_FAULT_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "type": "latency", "label": "固定延迟", "category": "network",
        "provider": "UE NetDriver", "field": "latency_ms", "strength_label": "延迟",
        "unit": "ms", "default": 150, "minimum": 1, "maximum": 5000,
        "max_duration_seconds": 120,
        "directions": ["bidirectional", "source_to_target", "target_to_source"],
        "evidence": ["injector_receipt", "authority_pair", "recovery_state"],
    },
    {
        "type": "jitter", "label": "网络抖动", "category": "network",
        "provider": "UE NetDriver", "field": "jitter_ms", "strength_label": "抖动范围",
        "unit": "ms", "default": 80, "minimum": 1, "maximum": 2000,
        "max_duration_seconds": 120,
        "directions": ["bidirectional", "source_to_target", "target_to_source"],
        "evidence": ["injector_receipt", "authority_pair", "recovery_state"],
    },
    {
        "type": "packet_loss", "label": "随机丢包", "category": "network",
        "provider": "UE NetDriver", "field": "packet_loss_percent", "strength_label": "丢包率",
        "unit": "%", "default": 10, "minimum": 1, "maximum": 95,
        "max_duration_seconds": 120,
        "directions": ["bidirectional", "source_to_target", "target_to_source"],
        "evidence": ["injector_receipt", "authority_pair", "recovery_state"],
    },
    {
        "type": "disconnect", "label": "网络黑洞", "category": "network",
        "provider": "UE NetDriver", "field": None, "strength_label": "", "unit": "",
        "default": None, "minimum": None, "maximum": None, "max_duration_seconds": 120,
        "directions": ["bidirectional", "source_to_target", "target_to_source"],
        "evidence": ["injector_receipt", "authority_pair", "recovery_state"],
    },
    {
        "type": "bandwidth_limit", "label": "带宽限制", "category": "network",
        "provider": "UDP Fault Gateway", "field": "bandwidth_kbps",
        "strength_label": "带宽上限", "unit": "Kbps", "default": 256,
        "minimum": 8, "maximum": 10_000_000, "max_duration_seconds": 120,
        "directions": ["bidirectional", "source_to_target", "target_to_source"],
        "evidence": ["gateway_bytes", "gateway_packets", "gateway_delay", "authority_pair"],
    },
    {
        "type": "game_thread_cpu", "label": "Game Thread CPU", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "每帧忙等",
        "unit": "ms", "default": 8, "minimum": 0.001, "maximum": 20,
        "max_duration_seconds": 30, "patterns": ["sustained", "burst", "ramp"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "agent_stopped_event", "restored"],
    },
    {
        "type": "render_thread_cpu", "label": "Render Thread CPU", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "每帧忙等",
        "unit": "ms", "default": 5, "minimum": 0.001, "maximum": 10,
        "max_duration_seconds": 30, "patterns": ["sustained", "burst", "ramp"],
        "supported_role_kinds": ["windows_client", "android_client"],
        "evidence": ["agent_started_event", "agent_stopped_event", "restored"],
    },
    {
        "type": "gpu", "label": "GPU 渲染压力", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "屏幕百分比",
        "unit": "%", "default": 150, "minimum": 0.001, "maximum": 200,
        "max_duration_seconds": 30, "patterns": ["sustained", "ramp"],
        "supported_role_kinds": ["windows_client", "android_client"],
        "evidence": ["agent_started_event", "agent_stopped_event", "restored"],
    },
    {
        "type": "memory_retention", "label": "内存驻留", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "驻留内存",
        "unit": "MB", "default": 64, "minimum": 0.001, "maximum": 128,
        "max_duration_seconds": 30,
        "patterns": ["sustained", "step", "growth", "recover", "ramp"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "agent_stopped_event", "restored"],
    },
    {
        "type": "memory_churn", "label": "内存分配/释放抖动", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "每帧分配量",
        "unit": "MB/frame", "default": 8, "minimum": 0.001, "maximum": 32,
        "max_duration_seconds": 30, "patterns": ["sustained", "burst"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "processed_bytes", "operation_count", "restored"],
    },
    {
        "type": "memory_bandwidth", "label": "内存读写带宽", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "逻辑读写预算",
        "unit": "MiB/s", "default": 256, "minimum": 0.001, "maximum": 4096,
        "max_duration_seconds": 30, "patterns": ["sustained", "burst", "ramp"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "workload_evidence", "restored"],
    },
    {
        "type": "disk_io", "label": "同步磁盘 I/O", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "每秒读写量",
        "unit": "MB/s", "default": 4, "minimum": 0.001, "maximum": 16,
        "max_duration_seconds": 30, "patterns": ["sustained", "burst", "ramp"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "processed_bytes", "operation_count", "restored"],
    },
    {
        "type": "synchronous_asset_load", "label": "同步资源冷加载", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "执行次数",
        "unit": "次", "default": 1, "minimum": 0.001, "maximum": 1,
        "max_duration_seconds": 30, "patterns": ["sustained"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "requires_asset": True,
        "must_be_first": True,
        "evidence": ["agent_started_event", "agent_stopped_event", "restored"],
    },
    {
        "type": "forced_gc", "label": "UE 强制垃圾回收", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "执行次数",
        "unit": "次", "default": 1, "minimum": 1, "maximum": 5,
        "max_duration_seconds": 30, "patterns": ["sustained"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "operation_count", "restored"],
    },
    {
        "type": "game_thread_hitch", "label": "Game Thread 瞬时卡顿", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "单次卡顿",
        "unit": "ms", "default": 120, "minimum": 1, "maximum": 500,
        "max_duration_seconds": 30, "patterns": ["sustained", "burst"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "operation_count", "restored"],
    },
    {
        "type": "world_time_dilation", "label": "世界时间缩放", "category": "ue",
        "provider": "LyraTestAgent", "field": "intensity", "strength_label": "时间倍率",
        "unit": "x", "default": 0.25, "minimum": 0.05, "maximum": 1,
        "step": 0.05, "max_duration_seconds": 30, "patterns": ["sustained"],
        "supported_role_kinds": ["windows_client", "android_client", "dedicated_server"],
        "evidence": ["agent_started_event", "agent_stopped_event", "restored"],
    },
)

CHAOS_FAULT_BY_TYPE = {item["type"]: item for item in CHAOS_FAULT_CATALOG}
NETWORK_CHAOS_TYPES = frozenset(
    item["type"] for item in CHAOS_FAULT_CATALOG if item["category"] == "network"
)
PERFORMANCE_CHAOS_TYPES = frozenset(
    item["type"] for item in CHAOS_FAULT_CATALOG if item["category"] == "ue"
)
CHAOS_FAULT_GROUP_BY_TYPE = {
    fault_type: group["key"]
    for group in CHAOS_FAULT_GROUPS
    for fault_type in group["types"]
}


def get_chaos_fault_catalog() -> dict[str, Any]:
    """Return the UI/validator contract for every supported chaos-chain node."""
    return {
        "schema_version": 1,
        "runtime_verification": {
            "mode": "per_role_handshake",
            "timing": "immediately_before_injection",
            "source": "LyraTestAgent",
        },
        "groups": [dict(group) for group in CHAOS_FAULT_GROUPS],
        "fault_types": [
            {**item, "group": CHAOS_FAULT_GROUP_BY_TYPE[item["type"]]}
            for item in CHAOS_FAULT_CATALOG
        ],
        "unsupported_scenarios": [
            {"type": "os_network_switch", "label": "Wi-Fi/蜂窝网络切换", "reason": "需要 Android Agent 提供系统网络控制与恢复回执"},
            {"type": "app_background_foreground", "label": "应用切后台/恢复", "reason": "需要 Android Agent 增加生命周期动作与业务就绪握手"},
            {"type": "process_kill_reentry", "label": "进程终止后重进", "reason": "需要登录态恢复协议和可验证的重新拉起动作"},
            {"type": "server_restart", "label": "专服重启/异常踢线", "reason": "需要服务端会话恢复与实体去重观测接口"},
            {"type": "storage_pressure", "label": "存储不足", "reason": "需要设备侧配额、清理和安全余量控制能力"},
        ],
    }


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChaosRole(StrictModel):
    role_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    kind: RoleKind
    device_id: str | None = Field(default=None, min_length=1, max_length=255)
    build_path: str | None = Field(default=None, min_length=1, max_length=2048)
    launch_args: list[str] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_device_assignment(self) -> "ChaosRole":
        if self.kind == "android_client" and not self.device_id:
            raise ValueError(f"android client role {self.role_id} requires device_id")
        return self


class ChaosLink(StrictModel):
    link_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    source_role_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    target_role_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    transport: Literal["game_udp"] = "game_udp"

    @model_validator(mode="after")
    def validate_endpoints(self) -> "ChaosLink":
        if self.source_role_id == self.target_role_id:
            raise ValueError(f"link {self.link_id} must connect two different roles")
        return self


class ChaosTopology(StrictModel):
    roles: list[ChaosRole] = Field(min_length=2, max_length=65)
    links: list[ChaosLink] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_topology(self) -> "ChaosTopology":
        role_ids = [role.role_id for role in self.roles]
        if len(role_ids) != len(set(role_ids)):
            raise ValueError("topology role_id values must be unique")
        link_ids = [link.link_id for link in self.links]
        if len(link_ids) != len(set(link_ids)):
            raise ValueError("topology link_id values must be unique")

        role_by_id = {role.role_id: role for role in self.roles}
        servers = [role for role in self.roles if role.kind == "dedicated_server"]
        if len(servers) != 1:
            raise ValueError("MVP chaos topology requires exactly one dedicated_server role")
        server_id = servers[0].role_id

        for link in self.links:
            missing = {
                endpoint
                for endpoint in (link.source_role_id, link.target_role_id)
                if endpoint not in role_by_id
            }
            if missing:
                raise ValueError(
                    f"link {link.link_id} references unknown role(s): {', '.join(sorted(missing))}"
                )
            if link.target_role_id != server_id or role_by_id[link.source_role_id].kind == "dedicated_server":
                raise ValueError(
                    f"MVP link {link.link_id} must be directed from one client to {server_id}"
                )

        for role in self.roles:
            if role.kind == "dedicated_server":
                continue
            connected_to_server = any(
                {link.source_role_id, link.target_role_id} == {role.role_id, server_id}
                for link in self.links
            )
            if not connected_to_server:
                raise ValueError(
                    f"client role {role.role_id} requires an explicit game link to {server_id}"
                )
        return self


class ChaosAction(StrictModel):
    action_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    role_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    at_seconds: float = Field(ge=0, le=3600)
    action: str = Field(min_length=1, max_length=255)
    parameters: dict[str, Any] = Field(default_factory=dict)


class ChaosEnvironment(StrictModel):
    seed: int = Field(default=1001, ge=0, le=2**31 - 1)
    bot_count: int = Field(default=0, ge=0, le=128)
    team_id: int = Field(default=1, ge=0, le=255)
    refill_ammo: bool = True
    required_game_phase: str = Field(
        default="ShooterGame.GamePhase.Playing", min_length=1, max_length=255
    )
    initial_pose: dict[str, Any] = Field(default_factory=dict)


class NetworkFaultParameters(StrictModel):
    latency_ms: float | None = Field(default=None, gt=0, le=5000)
    jitter_ms: float | None = Field(default=None, gt=0, le=2000)
    packet_loss_percent: float | None = Field(default=None, gt=0, le=95)
    bandwidth_kbps: int | None = Field(default=None, ge=8, le=10_000_000)


class NetworkFault(StrictModel):
    fault_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    type: NetworkFaultType
    link_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    direction: LinkDirection = "bidirectional"
    start_seconds: float = Field(ge=0, le=3600)
    start_jitter_seconds: float = Field(default=0, ge=0, le=30)
    duration_seconds: float = Field(gt=0, le=300)
    parameters: NetworkFaultParameters = Field(default_factory=NetworkFaultParameters)

    @model_validator(mode="after")
    def validate_parameters(self) -> "NetworkFault":
        required_parameter = {
            "latency": "latency_ms",
            "jitter": "jitter_ms",
            "packet_loss": "packet_loss_percent",
            "bandwidth_limit": "bandwidth_kbps",
        }.get(self.type)
        values = self.parameters.model_dump(exclude_none=True)
        if required_parameter and required_parameter not in values:
            raise ValueError(f"{self.type} fault requires parameters.{required_parameter}")
        if self.type == "disconnect" and values:
            raise ValueError("disconnect fault does not accept network shaping parameters")
        return self


class ChaosAssertion(StrictModel):
    assertion_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    phase: AssertionPhase
    observer_role_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    subject_role_id: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$"
    )
    fault_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    metric: str = Field(min_length=1, max_length=255)
    operator: Literal[
        "equals",
        "not_equals",
        "less_than",
        "less_than_or_equal",
        "greater_than",
        "greater_than_or_equal",
        "contains",
        "not_contains",
    ]
    expected: Any
    within_seconds: float | None = Field(default=None, gt=0, le=300)
    stable_for_seconds: float = Field(default=0, ge=0, le=300)

    @model_validator(mode="after")
    def validate_recovery_deadline(self) -> "ChaosAssertion":
        if self.stable_for_seconds and (
            self.phase != "recovery" or self.within_seconds is None
            or self.stable_for_seconds > self.within_seconds
        ):
            raise ValueError("stable_for_seconds requires a recovery deadline at least as long")
        if self.phase == "recovery" and self.within_seconds is None:
            raise ValueError("recovery assertion requires within_seconds")
        if self.phase != "recovery" and self.within_seconds is not None:
            raise ValueError("within_seconds is only valid for recovery assertions")
        if self.phase == "steady_state" and self.fault_id is not None:
            raise ValueError("steady_state assertion cannot reference a fault_id")
        if self.phase == "cooldown" and self.fault_id is not None:
            raise ValueError("cooldown assertion cannot reference a fault_id")
        return self


class ChaosCaseConfig(StrictModel):
    schema_version: Literal[1] = 1
    case_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=2048)
    map_name: str = Field(min_length=1, max_length=1024)
    seed: int = Field(default=0, ge=0, le=2**63 - 1)
    warmup_seconds: float = Field(default=5, ge=1, le=300)
    cooldown_seconds: float = Field(default=5, ge=1, le=300)
    environment: ChaosEnvironment = Field(default_factory=ChaosEnvironment)
    topology: ChaosTopology
    actions: list[ChaosAction] = Field(default_factory=list, max_length=256)
    faults: list[NetworkFault] = Field(default_factory=list, max_length=64)
    assertions: list[ChaosAssertion] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def validate_references_and_contract(self) -> "ChaosCaseConfig":
        role_ids = {role.role_id for role in self.topology.roles}
        link_ids = {link.link_id for link in self.topology.links}

        self._require_unique("action_id", [item.action_id for item in self.actions])
        self._require_unique("fault_id", [item.fault_id for item in self.faults])
        self._require_unique("assertion_id", [item.assertion_id for item in self.assertions])

        for action in self.actions:
            if action.role_id not in role_ids:
                raise ValueError(
                    f"action {action.action_id} references unknown role {action.role_id}"
                )
        for fault in self.faults:
            if fault.link_id not in link_ids:
                raise ValueError(f"fault {fault.fault_id} references unknown link {fault.link_id}")
            earliest_start = fault.start_seconds - fault.start_jitter_seconds
            if earliest_start < self.warmup_seconds:
                raise ValueError(
                    f"fault {fault.fault_id} may start before warmup completes; "
                    "increase start_seconds or reduce start_jitter_seconds"
                )
        # Different providers can overlap (for example UE NetDriver loss plus the
        # UDP gateway bandwidth cap).  A provider still owns one active profile
        # per link, so overlapping windows are rejected only within that lane.
        latest_end_by_lane: dict[tuple[str, str], float] = {}
        for fault in sorted(self.faults, key=lambda item: (item.start_seconds, item.fault_id)):
            lane = (
                fault.link_id,
                "udp_gateway" if fault.type == "bandwidth_limit" else "ue_netdriver",
            )
            earliest_start = fault.start_seconds - fault.start_jitter_seconds
            if earliest_start < latest_end_by_lane.get(lane, 0.0):
                raise ValueError(
                    "non-overlapping fault windows are required within one provider lane; "
                    f"fault {fault.fault_id} overlaps another fault in provider lane "
                    f"{lane[1]} on {fault.link_id}"
                )
            latest_end_by_lane[lane] = (
                fault.start_seconds + fault.start_jitter_seconds + fault.duration_seconds
            )
        known_fault_ids = {item.fault_id for item in self.faults}
        known_fault_ids.update(
            str((action.parameters.get("fault") or {}).get("id") or "")
            for action in self.actions
            if action.action == "start_performance_fault"
            and isinstance(action.parameters.get("fault"), dict)
        )
        known_fault_ids.discard("")
        for assertion in self.assertions:
            referenced_roles = {assertion.observer_role_id}
            if assertion.subject_role_id:
                referenced_roles.add(assertion.subject_role_id)
            unknown = referenced_roles - role_ids
            if unknown:
                raise ValueError(
                    f"assertion {assertion.assertion_id} references unknown role(s): "
                    f"{', '.join(sorted(unknown))}"
                )
            if assertion.fault_id and assertion.fault_id not in known_fault_ids:
                raise ValueError(
                    f"assertion {assertion.assertion_id} references unknown fault "
                    f"{assertion.fault_id}"
                )

        if not any(item.phase in {"steady_state", "during_fault"} for item in self.assertions):
            raise ValueError("chaos case requires a steady_state or during_fault assertion")
        if self.faults and not any(item.phase == "recovery" for item in self.assertions):
            raise ValueError("chaos case requires at least one recovery assertion")
        return self

    @staticmethod
    def _require_unique(field: str, values: list[str]) -> None:
        if len(values) != len(set(values)):
            raise ValueError(f"{field} values must be unique")


class PlannedNetworkFault(StrictModel):
    fault_id: str
    type: NetworkFaultType
    link_id: str
    direction: LinkDirection
    planned_start_seconds: float
    duration_seconds: float
    parameters: NetworkFaultParameters


class ChaosPlan(StrictModel):
    schema_version: Literal[1] = 1
    case_id: str
    name: str
    map_name: str
    seed: int
    warmup_seconds: float
    cooldown_seconds: float
    environment: ChaosEnvironment
    total_duration_seconds: float
    topology: ChaosTopology
    actions: list[ChaosAction]
    faults: list[PlannedNetworkFault]
    assertions: list[ChaosAssertion]
    digest: str


def compile_chaos_plan(config: ChaosCaseConfig) -> ChaosPlan:
    """Compile a canonical, reproducible plan without launching any runtime resources."""
    rng = random.Random(config.seed)
    planned_faults: list[PlannedNetworkFault] = []
    for fault in sorted(config.faults, key=lambda item: item.fault_id):
        jitter = (
            rng.uniform(-fault.start_jitter_seconds, fault.start_jitter_seconds)
            if fault.start_jitter_seconds
            else 0.0
        )
        planned_faults.append(
            PlannedNetworkFault(
                fault_id=fault.fault_id,
                type=fault.type,
                link_id=fault.link_id,
                direction=fault.direction,
                planned_start_seconds=round(fault.start_seconds + jitter, 6),
                duration_seconds=fault.duration_seconds,
                parameters=fault.parameters,
            )
        )

    topology = ChaosTopology(
        roles=sorted(config.topology.roles, key=lambda item: item.role_id),
        links=sorted(config.topology.links, key=lambda item: item.link_id),
    )
    actions = sorted(config.actions, key=lambda item: (item.at_seconds, item.action_id))
    assertions = sorted(config.assertions, key=lambda item: item.assertion_id)
    latest_fault_end = max(
        (item.planned_start_seconds + item.duration_seconds for item in planned_faults),
        default=0,
    )
    recovery_window = max(
        (
            assertion.within_seconds or 0
            for assertion in assertions
            if assertion.phase == "recovery"
        ),
        default=0,
    )
    latest_action = max((action.at_seconds for action in actions), default=0)
    total_duration = round(
        max(latest_action, latest_fault_end + recovery_window) + config.cooldown_seconds,
        6,
    )
    canonical = {
        "schema_version": 1,
        "case_id": config.case_id,
        "name": config.name,
        "map_name": config.map_name,
        "seed": config.seed,
        "warmup_seconds": config.warmup_seconds,
        "cooldown_seconds": config.cooldown_seconds,
        "environment": config.environment.model_dump(mode="json"),
        "total_duration_seconds": total_duration,
        "topology": topology.model_dump(mode="json"),
        "actions": [item.model_dump(mode="json") for item in actions],
        "faults": [item.model_dump(mode="json") for item in planned_faults],
        "assertions": [item.model_dump(mode="json") for item in assertions],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    return ChaosPlan(**canonical, digest=digest)


ChaosTemplateScenario = Literal[
    "latency_resilience",
    "packet_loss_resilience",
    "disconnect_recovery",
]
ChaosTemplateTopology = Literal["windows", "android", "dual_client"]
ChaosBusinessProfile = Literal["basic", "movement", "combat", "reconnect", "resource"]


def get_chaos_assertion_template_catalog() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "profiles": [
            {"id": "basic", "label": "基础可用性", "metrics": ["player.ready", "player.alive"]},
            {"id": "movement", "label": "移动连续性", "metrics": ["player.ready", "player.alive", "player.possessed", "client_server.position_error_2d"]},
            {"id": "combat", "label": "战斗连续性", "metrics": ["player.ready", "player.alive", "player.weapon_equipped"]},
            {"id": "reconnect", "label": "断连恢复", "metrics": ["player.ready", "player.alive", "player.possessed"]},
            {"id": "resource", "label": "资源扰动", "metrics": ["player.ready", "player.alive", "diagnostics.critical_log_count"]},
        ],
    }


class ChaosFaultChainStep(StrictModel):
    type: Literal[
        "latency",
        "jitter",
        "packet_loss",
        "disconnect",
        "bandwidth_limit",
        "game_thread_cpu",
        "render_thread_cpu",
        "gpu",
        "memory_retention",
        "memory_churn",
        "memory_bandwidth",
        "disk_io",
        "synchronous_asset_load",
        "forced_gc",
        "game_thread_hitch",
        "world_time_dilation",
    ]
    target_role_id: str = Field(
        default="windows_client", pattern=r"^[a-z][a-z0-9_-]{0,63}$"
    )
    direction: LinkDirection = "bidirectional"
    duration_seconds: float = Field(default=5, gt=0, le=120)
    recovery_seconds: float = Field(default=10, gt=0, le=300)
    latency_ms: float | None = Field(default=None, gt=0, le=5000)
    jitter_ms: float | None = Field(default=None, gt=0, le=2000)
    packet_loss_percent: float | None = Field(default=None, gt=0, le=95)
    bandwidth_kbps: int | None = Field(default=None, ge=8, le=10_000_000)
    max_position_error_2d: float = Field(default=150, gt=0, le=10000)
    intensity: float | None = Field(default=None, gt=0)
    pattern: Literal[
        "sustained", "burst", "ramp", "step", "growth", "recover"
    ] = "sustained"
    asset_path: str = Field(default="", max_length=1024)
    workload: FaultWorkload | None = None
    workload_version: Literal[1, 2, 3] = 1
    stop_timeout_seconds: float = Field(default=5, ge=0.05, le=30)

    @model_validator(mode="after")
    def validate_strength(self) -> "ChaosFaultChainStep":
        required = {
            "latency": self.latency_ms,
            "jitter": self.jitter_ms,
            "packet_loss": self.packet_loss_percent,
            "bandwidth_limit": self.bandwidth_kbps,
        }.get(self.type, True)
        if required is None:
            raise ValueError(f"fault chain step {self.type} requires its strength value")
        definition = CHAOS_FAULT_BY_TYPE[self.type]
        if self.workload is not None or self.type == "memory_bandwidth":
            self.workload_version = max(2, self.workload_version)
            if self.workload is None:
                self.workload = FaultWorkload()
        elif self.workload_version >= 2:
            self.workload = FaultWorkload()
        if self.workload is not None:
            self.workload_version = max(self.workload_version, self.workload.required_version)
            if self.workload.phase_duration is not None and "duration_seconds" not in self.model_fields_set:
                self.duration_seconds = self.workload.phase_duration
        validate_workload(self.type, self.duration_seconds, self.pattern,
                          self.intensity if self.intensity is not None else definition.get("default"), self.workload)
        if self.type in PERFORMANCE_CHAOS_TYPES:
            if self.duration_seconds < 0.25:
                raise ValueError("UE performance fault duration must be at least 0.25 seconds")
            if self.duration_seconds > definition["max_duration_seconds"]:
                raise ValueError(
                    "UE performance fault duration cannot exceed "
                    f"{definition['max_duration_seconds']} seconds"
                )
            if self.intensity is not None and self.intensity > definition["maximum"]:
                raise ValueError(
                    f"{self.type} intensity exceeds safety limit {definition['maximum']}"
                )
            if self.pattern not in definition["patterns"]:
                raise ValueError(f"{self.type} does not support pattern {self.pattern}")
            if definition.get("requires_asset") and not self.asset_path.strip():
                raise ValueError("synchronous_asset_load requires an explicit asset_path")
        return self


class ChaosFaultExperiment(StrictModel):
    """One action anchor with a bundle of faults that start together."""

    anchor_action_index: int = Field(default=0, ge=0, le=100_000)
    boundary: Literal["before"] = "before"
    faults: list[ChaosFaultChainStep] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def validate_parallel_bundle(self) -> "ChaosFaultExperiment":
        cold_load = [fault for fault in self.faults if fault.type == "synchronous_asset_load"]
        if cold_load and self.anchor_action_index != 0:
            raise ValueError(
                "synchronous_asset_load is a cold-start precondition and must anchor before action 0"
            )
        netdriver = [
            fault for fault in self.faults
            if fault.type in NETWORK_CHAOS_TYPES and fault.type != "bandwidth_limit"
        ]
        if len(netdriver) > 1:
            raise ValueError(
                "one parallel window can contain one UE NetDriver fault plus one bandwidth limit; "
                "combine latency/jitter/loss as one network profile in a later iteration"
            )
        active_roles: set[str] = set()
        for fault in self.faults:
            if fault.type not in PERFORMANCE_CHAOS_TYPES:
                continue
            if fault.target_role_id in active_roles:
                raise ValueError(
                    f"one role can run only one sustained UE fault per window: {fault.target_role_id}"
                )
            active_roles.add(fault.target_role_id)
        return self


class ChaosCaseGenerateRequest(StrictModel):
    scenario: ChaosTemplateScenario = "packet_loss_resilience"
    topology: ChaosTemplateTopology = "windows"
    case_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    name: str | None = Field(default=None, min_length=1, max_length=255)
    map_name: str = Field(default="/ShooterMaps/Maps/L_Expanse", min_length=1, max_length=1024)
    android_device_id: str = Field(default="android-001", min_length=1, max_length=255)
    seed: int = Field(default=42, ge=0, le=2**63 - 1)
    business_profile: ChaosBusinessProfile = "basic"
    fault_duration_seconds: float = Field(default=10, gt=0, le=120)
    latency_ms: float = Field(default=150, gt=0, le=5000)
    packet_loss_percent: float = Field(default=10, gt=0, le=95)
    recovery_seconds: float = Field(default=15, gt=0, le=300)
    recording_id: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9._-]+$", max_length=128
    )
    fault_chain: list[ChaosFaultChainStep] = Field(default_factory=list, max_length=12)
    fault_experiment: ChaosFaultExperiment | None = None

    @model_validator(mode="after")
    def validate_fault_order(self) -> "ChaosCaseGenerateRequest":
        if self.fault_chain and self.fault_experiment is not None:
            raise ValueError("use either legacy fault_chain or fault_experiment, not both")
        for index, step in enumerate(self.fault_chain):
            if CHAOS_FAULT_BY_TYPE[step.type].get("must_be_first") and index != 0:
                raise ValueError(f"{step.type} must be the first fault-chain node")
        return self


def generate_chaos_case(
    request: ChaosCaseGenerateRequest,
    recording: dict[str, Any] | None = None,
) -> ChaosCaseConfig:
    """Generate a deterministic, editable client/server network chaos case."""
    scenario_type = {
        "latency_resilience": "latency",
        "packet_loss_resilience": "packet_loss",
        "disconnect_recovery": "disconnect",
    }[request.scenario]
    roles: list[dict[str, Any]] = [{"role_id": "server", "kind": "dedicated_server"}]
    clients: list[tuple[str, str, str | None]] = []
    if request.topology in {"android", "dual_client"}:
        clients.append(("android_client", "android_client", request.android_device_id))
    if request.topology in {"windows", "dual_client"}:
        clients.append(("windows_client", "windows_client", None))
    for role_id, kind, device_id in clients:
        role: dict[str, Any] = {"role_id": role_id, "kind": kind}
        if device_id:
            role["device_id"] = device_id
        roles.append(role)

    links = []
    faults = []
    assertions = []
    actions = []
    replay_description = (recording or {}).get("chaos_description") or {}
    environment = replay_description.get("environment") or {}
    warmup_seconds = 5.0
    movement = replay_description.get("movement") or {}
    if request.recording_id and int(movement.get("action_count") or 0) <= 0:
        raise ValueError("recording-backed chaos requires at least one movement action")
    replay_activity_offset = max(1.0, float(movement.get("start_seconds") or 0.0))
    replay_duration = float(replay_description.get("duration_seconds") or 0.0)
    experiment = request.fault_experiment
    chain_steps = (experiment.faults if experiment is not None else request.fault_chain) or [
        ChaosFaultChainStep(
            type=scenario_type,
            duration_seconds=request.fault_duration_seconds,
            recovery_seconds=request.recovery_seconds,
            latency_ms=request.latency_ms if scenario_type == "latency" else None,
            packet_loss_percent=(
                request.packet_loss_percent if scenario_type == "packet_loss" else None
            ),
        )
    ]
    role_by_id = {role["role_id"]: role for role in roles}
    client_role_ids = [role_id for role_id, _kind, _device_id in clients]
    steady_metrics = {
        "basic": [],
        "movement": [("player.possessed", "equals", True)],
        "combat": [("player.weapon_equipped", "equals", True)],
        "reconnect": [("player.possessed", "equals", True)],
        "resource": [("diagnostics.critical_log_count", "equals", 0)],
    }[request.business_profile]
    for role_id in client_role_ids:
        links.append(
            {
                "link_id": f"{role_id}_server",
                "source_role_id": role_id,
                "target_role_id": "server",
            }
        )
        assertions.append(
            {
                "assertion_id": f"{role_id}_ready_before_fault",
                "phase": "steady_state",
                "observer_role_id": role_id,
                "metric": "player.ready",
                "operator": "equals",
                "expected": True,
            }
        )
        for metric_index, (metric, operator, expected) in enumerate(steady_metrics, start=1):
            assertions.append(
                {
                    "assertion_id": f"{role_id}_{request.business_profile}_steady_{metric_index}",
                    "phase": "steady_state",
                    "observer_role_id": role_id,
                    "metric": metric,
                    "operator": operator,
                    "expected": expected,
                }
            )

    if experiment is not None and request.recording_id:
        action_times = replay_description.get("action_times_seconds") or []
        if experiment.anchor_action_index >= len(action_times):
            raise ValueError(
                f"anchor action index {experiment.anchor_action_index} is outside the recording"
            )
        replay_activity_offset = float(action_times[experiment.anchor_action_index])
    elif experiment is not None and experiment.anchor_action_index != 0:
        raise ValueError("an action anchor requires recording_id")
    start_seconds = warmup_seconds + (replay_activity_offset if request.recording_id else 0.0)
    movement_evidence_roles: set[str] = set()
    explicit_chain = bool(request.fault_chain) or experiment is not None
    if request.recording_id and experiment is not None:
        for replay_role_id in client_role_ids:
            actions.append(
                {
                    "action_id": f"replay_{replay_role_id}",
                    "role_id": replay_role_id,
                    "at_seconds": warmup_seconds,
                    "action": "start_replay",
                    "parameters": {
                        "recording_id": request.recording_id,
                        "wait_for_completion": False,
                        "anchor_action_index": experiment.anchor_action_index,
                        "anchor_boundary": experiment.boundary,
                    },
                }
            )
            actions.append(
                {
                    "action_id": f"resume_{replay_role_id}",
                    "role_id": replay_role_id,
                    "at_seconds": start_seconds,
                    "action": "resume_replay",
                    "parameters": {
                        "anchor_action_index": experiment.anchor_action_index,
                    },
                }
            )
    for step_index, step in enumerate(chain_steps, start=1):
        if step.type in NETWORK_CHAOS_TYPES:
            target_role_ids = client_role_ids
        else:
            if step.target_role_id not in role_by_id:
                raise ValueError(
                    f"fault chain target role does not exist: {step.target_role_id}"
                )
            target_kind = role_by_id[step.target_role_id]["kind"]
            supported_role_kinds = CHAOS_FAULT_BY_TYPE[step.type]["supported_role_kinds"]
            if target_kind not in supported_role_kinds:
                raise ValueError(f"{step.type} is not available on a {target_kind}")
            target_role_ids = [step.target_role_id]

        for target_role_id in target_role_ids:
            suffix = f"_{step_index:02d}" if explicit_chain else ""
            fault_id = f"{target_role_id}_{step.type}{suffix}"
            replay_role_id = (
                target_role_id if target_role_id in client_role_ids else client_role_ids[0]
            )
            if request.recording_id and experiment is None:
                actions.append(
                    {
                        "action_id": f"replay_{replay_role_id}{suffix}",
                        "role_id": replay_role_id,
                        "at_seconds": start_seconds - replay_activity_offset,
                        "action": "start_replay",
                        "parameters": {
                            "recording_id": request.recording_id,
                            "wait_for_completion": False,
                        },
                    }
                )

            during_capture = start_seconds + min(1.0, step.duration_seconds / 2)
            capture_parameters: dict[str, Any] = {
                "fields": ["world", "player", "diagnostics"]
            }
            initial_location = (environment.get("initial_pose") or {}).get("location")
            if (
                request.recording_id
                and initial_location
                and replay_role_id not in movement_evidence_roles
            ):
                capture_parameters.update(
                    {
                        "minimum_displacement_from": initial_location,
                        "minimum_displacement_2d": 25.0,
                        "fault_id": fault_id,
                        "within_seconds": min(
                            2.0,
                            max(
                                0.25,
                                step.duration_seconds
                                - min(1.0, step.duration_seconds / 2)
                                - 0.25,
                            ),
                        ),
                    }
                )
                movement_evidence_roles.add(replay_role_id)
            actions.append(
                {
                    "action_id": f"capture_{replay_role_id}_during{suffix}",
                    "role_id": replay_role_id,
                    "at_seconds": during_capture,
                    "action": "query_state",
                    "parameters": capture_parameters,
                }
            )

            if step.type in NETWORK_CHAOS_TYPES:
                parameters: dict[str, Any] = {}
                if step.type == "latency":
                    parameters["latency_ms"] = step.latency_ms
                elif step.type == "jitter":
                    parameters["jitter_ms"] = step.jitter_ms
                elif step.type == "packet_loss":
                    parameters["packet_loss_percent"] = step.packet_loss_percent
                elif step.type == "bandwidth_limit":
                    parameters["bandwidth_kbps"] = step.bandwidth_kbps
                faults.append(
                    {
                        "fault_id": fault_id,
                        "type": step.type,
                        "link_id": f"{target_role_id}_server",
                        "direction": step.direction,
                        "start_seconds": start_seconds,
                        "duration_seconds": step.duration_seconds,
                        "parameters": parameters,
                    }
                )
            else:
                workload_payload = step.workload.model_dump() if step.workload else None
                if step.workload and "seed" not in step.workload.model_fields_set:
                    workload_payload["seed"] = (request.seed + step_index - 1) % (2**31)
                actions.extend(
                    [
                        {
                            "action_id": f"start_{target_role_id}_{step.type}{suffix}",
                            "role_id": target_role_id,
                            "at_seconds": start_seconds,
                            "action": "start_performance_fault",
                            "parameters": {
                                "fault": {
                                    "id": fault_id,
                                    "type": step.type,
                                    "duration_seconds": step.duration_seconds,
                                    "intensity": step.intensity
                                    if step.intensity is not None
                                    else CHAOS_FAULT_BY_TYPE[step.type]["default"],
                                    "asset_path": step.asset_path,
                                    "pattern": step.pattern,
                                    "workload_version": step.workload_version,
                                    "stop_timeout_seconds": step.stop_timeout_seconds,
                                    "workload": workload_payload,
                                }
                            },
                        },
                        {
                            "action_id": f"stop_{target_role_id}_{step.type}{suffix}",
                            "role_id": target_role_id,
                            "at_seconds": start_seconds + step.duration_seconds,
                            "action": "stop_performance_fault",
                            "parameters": {"fault_id": fault_id},
                        },
                    ]
                )

            recovery_stability = min(2.0, step.recovery_seconds)
            assertions.extend(
                [
                    {
                        "assertion_id": f"{target_role_id}_alive_during{suffix}",
                        "phase": "during_fault",
                        "fault_id": fault_id,
                        "observer_role_id": replay_role_id,
                        "metric": "player.alive",
                        "operator": "equals",
                        "expected": True,
                    },
                    {
                        "assertion_id": f"{target_role_id}_ready_after{suffix}",
                        "phase": "recovery",
                        "fault_id": fault_id,
                        "observer_role_id": replay_role_id,
                        "metric": "player.ready",
                        "operator": "equals",
                        "expected": True,
                        "within_seconds": step.recovery_seconds,
                        "stable_for_seconds": recovery_stability,
                    },
                ]
            )
            profile_metric = {
                "movement": ("player.possessed", "equals", True),
                "combat": ("player.weapon_equipped", "equals", True),
                "reconnect": ("player.possessed", "equals", True),
                "resource": ("diagnostics.critical_log_count", "equals", 0),
            }.get(request.business_profile)
            if profile_metric is not None:
                metric, operator, expected = profile_metric
                assertions.extend(
                    [
                        {
                            "assertion_id": f"{target_role_id}_{request.business_profile}_during{suffix}",
                            "phase": "during_fault",
                            "fault_id": fault_id,
                            "observer_role_id": replay_role_id,
                            "metric": metric,
                            "operator": operator,
                            "expected": expected,
                        },
                        {
                            "assertion_id": f"{target_role_id}_{request.business_profile}_after{suffix}",
                            "phase": "recovery",
                            "fault_id": fault_id,
                            "observer_role_id": replay_role_id,
                            "metric": metric,
                            "operator": operator,
                            "expected": expected,
                            "within_seconds": step.recovery_seconds,
                            "stable_for_seconds": recovery_stability,
                        },
                    ]
                )

            if request.recording_id:
                recovery_capture_seconds = (
                    start_seconds
                    + step.duration_seconds
                    + max(0.5, step.recovery_seconds - 0.5)
                )
                if replay_duration > 0:
                    replay_end_seconds = (
                        start_seconds - replay_activity_offset + replay_duration
                    )
                    recovery_capture_seconds = max(
                        recovery_capture_seconds, replay_end_seconds + 0.5
                    )
                actions.extend(
                    [
                        {
                            "action_id": f"authority_{replay_role_id}_during{suffix}",
                            "role_id": "server",
                            "at_seconds": during_capture,
                            "action": "query_authority_pair",
                            "parameters": {
                                "client_role_id": replay_role_id,
                                "phase": "during_fault",
                                "fault_id": fault_id,
                                "max_sample_skew_ms": 100,
                            },
                        },
                        {
                            "action_id": f"authority_{replay_role_id}_recovery{suffix}",
                            "role_id": "server",
                            "at_seconds": recovery_capture_seconds,
                            "action": "query_authority_pair",
                            "parameters": {
                                "client_role_id": replay_role_id,
                                "phase": "recovery",
                                "fault_id": fault_id,
                                "max_position_error_2d": step.max_position_error_2d,
                                "max_sample_skew_ms": 100,
                            },
                        },
                    ]
                )

            if experiment is None:
                next_start = start_seconds + step.duration_seconds + step.recovery_seconds + 1
                if request.recording_id and replay_duration > 0:
                    next_start = max(next_start, start_seconds + replay_duration + 1)
                start_seconds = next_start

    generated_id = request.case_id or f"{request.topology}_{request.scenario}"
    generated_name = request.name or generated_id.replace("_", " ").title()
    return ChaosCaseConfig.model_validate(
        {
            "schema_version": 1,
            "case_id": generated_id,
            "name": generated_name,
            "description": "Generated deterministic client/server network chaos case.",
            "map_name": replay_description.get("map_name") or request.map_name,
            "seed": request.seed,
            "warmup_seconds": warmup_seconds,
            "cooldown_seconds": 5,
            "environment": environment,
            "topology": {"roles": roles, "links": links},
            "actions": actions,
            "faults": faults,
            "assertions": assertions,
        }
    )
