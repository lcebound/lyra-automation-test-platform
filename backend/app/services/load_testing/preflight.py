from __future__ import annotations

import json
import math
import time
from typing import Any, Callable
from app.services.execution_queue import ExecutionCancelled


class LoadPreflightError(RuntimeError):
    def __init__(self, message: str, evidence: dict[str, Any]) -> None:
        super().__init__(message)
        self.evidence = evidence


STATE_FIELDS = [
    "world.map_name", "world.begun_play", "player.ready",
    "player.has_authority", "player.position", "player.player_id",
    "player.weapon", "player.weapon_equipped", "player.ammo_available", "player.ammo",
]

NATIVE_BOT_MARKER = "native_tree=/ShooterCore/Bot/BT/BT_Lyra_Shooter_Bot"


def native_bot_started(event: dict[str, Any]) -> bool:
    return event.get("event") == "load_bot_started" and NATIVE_BOT_MARKER in str(event.get("detail") or "")


def joined_game(state: dict[str, Any], expected_map: str) -> bool:
    world, player = state.get("world") or {}, state.get("player") or {}
    actual = str(world.get("map_name") or "").rsplit("/", 1)[-1]
    expected = expected_map.strip().rsplit("/", 1)[-1]
    return (
        bool(actual) and "frontend" not in actual.lower()
        and (not expected or actual == expected)
        and world.get("begun_play") is True
        and player.get("ready") is True
        # A replicated, locally controlled pawn with no authority is evidence
        # of a network client, rather than a standalone/front-end world.
        and player.get("has_authority") is False
    )


def valid_server_metrics(metrics: dict[str, Any]) -> bool:
    def numeric(key: str) -> bool:
        value = metrics.get(key)
        return (
            isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0
        )

    resources = any(numeric(key) for key in (
        "cpu_percent", "game_thread_ms", "tick_ms", "memory_mb",
    ))
    outcomes = numeric("action_attempt_count") and numeric("action_success_count")
    return (
        resources and outcomes
        and metrics["action_success_count"] <= metrics["action_attempt_count"]
        and float(metrics["action_attempt_count"]).is_integer()
        and float(metrics["action_success_count"]).is_integer()
    )


def run_single_bot_probe(
    runtime: Any,
    cancel_check: Callable[[], None],
    sleep: Callable[[float], None] = time.sleep,
    before_disconnect: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Verify actual joining and gameplay using one disposable client, outside load windows."""
    result: dict[str, Any] = {
        "server_address": runtime.definition.target.server_address,
        "status": "running", "checks": [],
    }
    bot = None
    stage = "bridge_connection"
    last_state: dict[str, Any] = {}

    def passed(name: str, **evidence: Any) -> None:
        result["checks"].append({"name": name, "status": "passed", **evidence})

    def fail(detail: str) -> None:
        result["status"] = "failed"
        result["checks"].append({"name": stage, "status": "failed", "detail": detail})
        result["last_state"] = last_state
        raise LoadPreflightError(detail, {"probes": [result]})

    def ensure_alive() -> None:
        cancel_check()
        if not bot.active:
            fail("单 Bot 在预检期间退出，请检查 Bot 日志。")

    def query() -> dict[str, Any]:
        return runtime.bridge.query_state(bot.bridge_device_id, STATE_FIELDS, timeout_seconds=0.5)

    try:
        cancel_check()
        if runtime.bridge is None or not runtime.bridge_ws_url:
            fail("单 Bot 预检需要 ReplayBridge。")
        bot = runtime._start_bot()
        result["bot_id"] = bot.bot_id
        deadline = runtime.clock() + runtime._connect_timeout_seconds()
        last_error = ""
        while runtime.clock() < deadline:
            ensure_alive()
            try:
                runtime.bridge.wait_connected(bot.bridge_device_id, 0.1)
                if stage == "bridge_connection":
                    passed(stage)
                    stage = "server_join"
                last_state = query()
                if joined_game(last_state, runtime.definition.target.map_name):
                    passed(stage, map_name=last_state["world"]["map_name"])
                    break
            except RuntimeError as exc:
                last_error = str(exc)
            sleep(0.1)
        else:
            fail(
                f"单 Bot 未在 {runtime._connect_timeout_seconds():g} 秒内成功入服；"
                "请确认 Dedicated Server 已启动、UDP 地址/端口和地图正确。"
                + (f" Bridge: {last_error}" if last_error else "")
            )

        combat = any(
            action.action in {"fire_burst", "autonomous_combat"}
            for actor in runtime.definition.actors for action in actor.behavior
        )
        stage = "weapon_ready"
        if combat:
            deadline = runtime.clock() + 10
            while runtime.clock() < deadline:
                ensure_alive()
                player = last_state.get("player") or {}
                if player.get("weapon_equipped") and player.get("ammo_available") and player.get("ammo", 0) > 0:
                    passed(stage, weapon=player.get("weapon"), ammo=player["ammo"])
                    break
                sleep(0.1)
                try:
                    last_state = query()
                except RuntimeError:
                    continue
            else:
                fail("单 Bot 已入服，但没有可验证的武器或弹药，无法验证真实开火。")

        baseline = last_state
        actions = [{"at_ms": 0, "type": "move", "vector": [0, 1], "duration_ms": 1000, "camera_relative": True}]
        if combat:
            for at_ms in (1500, 2100, 2700):
                actions.extend([
                    {"at_ms": at_ms, "type": "button", "name": "fire", "state": "press"},
                    {"at_ms": at_ms + 200, "type": "button", "name": "fire", "state": "release"},
                ])
        stage = "behavior_start"
        sequence, _ = runtime.sequence_compiler.compile({
            "id": f"preflight-{bot.bot_id}", "source_platform": "windows",
            "map_name": runtime.definition.target.map_name, "actions": actions,
        })
        runtime.bridge.clear_events(bot.bridge_device_id)
        sent_at = time.time()
        runtime.bridge.send(bot.bridge_device_id, {
            "action": "start_replay", "options": {"sequence_json": json.dumps(sequence)},
        }, timeout_seconds=2)
        deadline = runtime.clock() + 10
        moved = fired = started = False
        reported: set[str] = set()
        displacement = 0.0
        while runtime.clock() < deadline:
            ensure_alive()
            try:
                events = runtime.bridge.events_since(bot.bridge_device_id, sent_at)
                failures = [event for event in events if event.get("event") in {"replay_failed", "load_bot_failed"}]
                if failures:
                    fail(f"单 Bot 行为失败：{failures[-1].get('detail') or failures[-1].get('event')}")
                started = started or any(event.get("event") == "replay_started" for event in events)
                last_state = query()
            except LoadPreflightError:
                raise
            except RuntimeError:
                sleep(0.1)
                continue
            player, initial = last_state.get("player") or {}, baseline.get("player") or {}
            if not joined_game(last_state, runtime.definition.target.map_name):
                fail("单 Bot 在行为验证期间失去入服就绪状态。")
            if player.get("player_id") != initial.get("player_id"):
                fail("单 Bot 在行为验证期间玩家发生切换。")
            position, origin = player.get("position") or {}, initial.get("position") or {}
            if all(isinstance(point.get(axis), (int, float)) for point in (position, origin) for axis in ("x", "y")):
                displacement = max(displacement, math.hypot(position["x"] - origin["x"], position["y"] - origin["y"]))
                moved = moved or displacement >= 2.0
            fired = fired or (
                combat and player.get("ammo_available") is True
                and player.get("weapon") == initial.get("weapon")
                and isinstance(player.get("ammo"), (int, float))
                and player["ammo"] < initial["ammo"]
            )
            for name, observed, evidence in (
                ("behavior_start", started, {}),
                ("movement", started and moved, {"displacement_cm": round(displacement, 2)}),
                ("fire", started and fired, {"ammo_before": initial.get("ammo"), "ammo_after": player.get("ammo")}),
            ):
                if observed and name not in reported:
                    passed(name, **evidence)
                    reported.add(name)
            if started and moved and (fired or not combat):
                if not combat:
                    result["checks"].append({"name": "fire", "status": "skipped", "detail": "场景仅包含移动行为。"})
                if before_disconnect is not None:
                    stage = "native_bots"
                    try:
                        before_disconnect()
                    except ExecutionCancelled:
                        raise
                    except RuntimeError as exc:
                        fail(f"服务器原生 AI 校验失败：{exc}")
                    passed(stage, detail="原生 AI 数量已由服务器验证。")
                autonomous = next((
                    action for actor in runtime.definition.actors for action in actor.behavior
                    if action.action == "autonomous_combat"
                ), None)
                if autonomous is not None:
                    stage = "autonomous_behavior_start"
                    runtime.bridge.clear_events(bot.bridge_device_id)
                    sent_at = time.time()
                    runtime.bridge.send(bot.bridge_device_id, {
                        "action": "start_load_bot", "options": {
                            "ready_timeout_seconds": 5,
                            "random_seed": runtime.definition.topology.random_seed,
                            **autonomous.parameters,
                        },
                    }, timeout_seconds=2)
                    deadline = runtime.clock() + 5
                    while runtime.clock() < deadline:
                        ensure_alive()
                        events = runtime.bridge.events_since(bot.bridge_device_id, sent_at)
                        failure = next((event for event in events if event.get("event") == "load_bot_failed"), None)
                        if failure:
                            fail(f"单 Bot 自主战斗启动失败：{failure.get('detail') or failure.get('event')}")
                        if any(event.get("event") == "load_bot_started" and not native_bot_started(event) for event in events):
                            fail("客户端仍使用旧自主战斗驱动，请安装原生行为树适配器并重新构建 BotClient。")
                        if any(native_bot_started(event) for event in events):
                            passed(stage)
                            break
                        sleep(0.1)
                    else:
                        fail("单 Bot 未确认自主战斗启动；请检查客户端插件是否支持 start_load_bot。")
                # Exit the network world before terminating the process. Killing
                # a client directly can leave a ghost player occupying a server
                # slot until Unreal's connection timeout, contaminating the ramp.
                stage = "probe_cleanup"
                runtime.bridge.send(bot.bridge_device_id, {
                    "action": "travel", "map": "/Game/System/FrontEnd/Maps/L_LyraFrontEnd",
                    "wait_seconds": 0.25,
                }, timeout_seconds=2)
                deadline = runtime.clock() + 5
                while runtime.clock() < deadline:
                    ensure_alive()
                    try:
                        last_state = query()
                    except RuntimeError:
                        sleep(0.1)
                        continue
                    if "frontend" in str((last_state.get("world") or {}).get("map_name") or "").lower():
                        passed(stage, detail="预检 Bot 已离开联网世界，随后回收进程。")
                        break
                    sleep(0.1)
                else:
                    fail("预检 Bot 未确认离开联网世界，暂停加压以避免残留玩家占用服务器名额。")
                result["status"] = "passed"
                return {"probes": [result]}
            stage = "behavior_start" if not started else "movement" if not moved else "fire"
            sleep(0.1)
        fail("单 Bot 行为预检超时：未观察到回放开始、实际位移或开火后的弹药减少。")
    finally:
        if bot is not None:
            runtime._stop_bot(bot, count_as_stopped=False)
