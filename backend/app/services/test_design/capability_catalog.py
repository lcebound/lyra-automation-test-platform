"""Runner capability IDs shared by design prompts, validation and routing.

These describe runner categories, not verified project APIs. Unknown required
IDs are generation errors; genuinely unavailable capabilities belong in the
explicit missing_capabilities list and must block execution.
"""
from __future__ import annotations


CAPABILITIES = {
    "state_oracle": "观察真实状态并执行断言",
    "component_fixture": "初始化世界、对象或组件夹具",
    "gameplay_tag": "GameplayTag 操作与观测",
    "health": "生命状态观测",
    "damage": "伤害路径调用",
    "weapon": "武器行为与状态",
    "inventory": "物品与背包行为",
    "input_action": "发送实际输入或调用动作 API",
    "test_lifecycle": "测试初始化、清理与隔离",
    "movement": "移动行为与实际运动状态",
    "camera": "镜头操作",
    "interaction": "交互动作",
    "checkpoint": "过程 checkpoint 与事件顺序",
    "state_query": "查询运行时状态",
    "packaged_build": "打包构建运行",
    "multi_client": "多客户端拓扑",
    "dedicated_server": "专用服务器拓扑",
    "long_running": "长时间运行",
    "csv_profiler": "CSV Profiler 采集",
    "trace": "性能 Trace 采集",
    "fps": "帧率采集",
    "frame_time": "帧时间采集",
    "memory": "内存采集",
}

RUNNER_CAPABILITIES = {
    "cqtest": frozenset({"state_oracle", "component_fixture", "gameplay_tag", "health", "damage",
                         "weapon", "inventory", "input_action", "test_lifecycle", "movement", "checkpoint"}),
    "replay_bridge": frozenset({"input_action", "movement", "camera", "interaction", "checkpoint", "state_query"}),
    "gauntlet": frozenset({"packaged_build", "multi_client", "dedicated_server", "long_running"}),
    "performance": frozenset({"csv_profiler", "trace", "fps", "frame_time", "memory"}),
}

# Explicit compatibility aliases for older persisted designs. The writer schema
# exposes canonical IDs only; arbitrary identifiers are never substring-matched.
LEGACY_ALIASES = {
    "weapon_fire": frozenset({"weapon", "input_action"}),
    "ammo_state_observation": frozenset({"weapon", "state_oracle"}),
    "damage_application": frozenset({"damage"}),
    "health_monitoring": frozenset({"health", "state_oracle"}),
}


def model_catalog() -> dict:
    return {"version": 1, "capabilities": CAPABILITIES,
            "runners": {runner: sorted(ids) for runner, ids in RUNNER_CAPABILITIES.items()},
            "readiness": "runner_candidate_only; project API bindings still require verification"}
