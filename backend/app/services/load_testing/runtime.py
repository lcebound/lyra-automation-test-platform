from __future__ import annotations

import os
import json
import random
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.services.load_testing.schemas import LoadScenarioDefinition
from app.services.load_testing.node_resources import NodeResourceSampler
from app.services.load_testing.preflight import STATE_FIELDS, joined_game, native_bot_started, run_single_bot_probe
from app.services.replay_bridge import ReplayBridgeHub, ReplayBridgeSequenceCompiler


@dataclass
class BotProcess:
    bot_id: str
    started_at: float
    started_wall_at: float = 0.0
    process: subprocess.Popen[str] | None = None
    log_handle: Any = None
    startup_latency_ms: float = 0.0
    counted_started: bool = False
    stopped: bool = False
    bridge_device_id: str = ""
    replay_sent_at: float = 0.0
    behavior_started: bool = False
    bridge_connected: bool = False
    server_joined: bool = False
    waiting_respawn_at: float | None = None
    completed_behavior_steps: int = 0
    bridge_failure: str = ""
    behavior_driver: str = "replay"
    seen_action_indices: set[int] = field(default_factory=set)
    semantic_event_counts: dict[str, int] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return not self.stopped and (self.process is None or self.process.poll() is None)


@dataclass
class RuntimeSample:
    target_users: int
    active_users: int
    started_users: int
    stopped_users: int
    success_count: int
    failure_count: int
    latencies_ms: list[float] = field(default_factory=list)
    node_metrics: dict[str, Any] = field(default_factory=dict)


class LocalLoadNodeRuntime:
    """Runs BotClients on the platform host for the first load-testing implementation."""

    def __init__(
        self,
        artifact_dir: Path,
        definition: LoadScenarioDefinition,
        *,
        default_client_executable: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        spawn: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
        bridge: ReplayBridgeHub | None = None,
        bridge_ws_url: str = "",
        resource_sampler: NodeResourceSampler | None = None,
        bot_id_offset: int = 0,
        bridge_device_prefix: str = "",
    ) -> None:
        self.artifact_dir = artifact_dir
        self.definition = definition
        self.default_client_executable = default_client_executable
        self.clock = clock
        self.spawn = spawn
        self.bridge = bridge
        self.bridge_ws_url = bridge_ws_url
        self.bridge_device_prefix = bridge_device_prefix or f"load-{artifact_dir.name}"
        self.resource_sampler = resource_sampler or NodeResourceSampler()
        self.sequence_compiler = ReplayBridgeSequenceCompiler()
        self.bots: list[BotProcess] = []
        self._next_id = max(0, bot_id_offset) + 1
        self._failed_since_sample = 0
        self._failure_details_since_sample: list[dict[str, Any]] = []
        self._stopped_since_sample = 0
        self._successful_actions_since_sample = 0
        self._semantic_events_since_sample: dict[str, int] = {}

    @property
    def execution_source(self) -> str:
        return "simulated" if self.definition.executor == "simulated" else "real"

    def set_target(self, target_users: int) -> None:
        target = max(0, min(target_users, self.definition.safety.maximum_users))
        self._reap_failed()
        active = [bot for bot in self.bots if bot.active]
        while len(active) < target:
            bot = self._start_bot()
            self.bots.append(bot)
            active.append(bot)
            interval = self.definition.safety.bot_start_interval_seconds
            if interval > 0 and len(active) < target:
                time.sleep(interval)
        while len(active) > target:
            bot = active.pop()
            self._stop_bot(bot)

    def preflight(self, cancel_check: Callable[[], None], sleep: Callable[[float], None] = time.sleep, before_disconnect: Callable[[], None] | None = None) -> dict[str, Any]:
        return run_single_bot_probe(self, cancel_check, sleep, before_disconnect)

    def sample(self, target_users: int) -> RuntimeSample:
        self._reap_failed()
        running = [bot for bot in self.bots if bot.active]
        if self.definition.executor == "unreal_headless":
            for bot in list(running):
                self._advance_bridge(bot)
            running = [bot for bot in self.bots if bot.active]
            active = [bot for bot in running if bot.behavior_started]
        else:
            active = running
        started = 0
        latencies: list[float] = []
        now = self.clock()
        grace = self.definition.runtime.startup_grace_seconds
        for bot in active:
            ready = (
                bot.behavior_started if self.definition.executor == "unreal_headless"
                else now - bot.started_at >= grace
            )
            if not bot.counted_started and ready:
                bot.counted_started = True
                if self.definition.executor != "unreal_headless":
                    bot.startup_latency_ms = max(0.0, (now - bot.started_at) * 1000)
                latencies.append(bot.startup_latency_ms)
                started += 1
        success = len(active)
        if self.definition.executor == "unreal_headless":
            success = self._successful_actions_since_sample
            self._successful_actions_since_sample = 0
        failures = self._failed_since_sample
        self._failed_since_sample = 0
        failure_details = self._failure_details_since_sample
        self._failure_details_since_sample = []
        stopped = self._stopped_since_sample
        self._stopped_since_sample = 0
        semantic_events = self._semantic_events_since_sample
        self._semantic_events_since_sample = {}
        return RuntimeSample(
            target_users=target_users,
            active_users=len(active),
            started_users=started,
            stopped_users=stopped,
            success_count=success,
            failure_count=failures,
            latencies_ms=latencies,
            node_metrics={
                **self.resource_sampler.sample(),
                "pid": os.getpid(),
                "bot_process_count": len(running),
                "bridge_connected_bot_count": sum(1 for bot in running if bot.bridge_connected),
                "server_joined_bot_count": sum(1 for bot in running if bot.server_joined),
                # Retain the legacy metric name, now with actual game-join semantics.
                "connected_bot_count": sum(1 for bot in running if bot.server_joined),
                "behavior_bot_count": sum(1 for bot in running if bot.behavior_started),
                "autonomous_behavior_bot_count": sum(
                    1
                    for bot in running
                    if bot.behavior_started and bot.behavior_driver == "autonomous_combat"
                ),
                "behavior_step_count": sum(bot.completed_behavior_steps + len(bot.seen_action_indices) for bot in self.bots),
                "waiting_respawn_bot_count": sum(1 for bot in running if bot.waiting_respawn_at is not None),
                "bot_failure_count": failures,
                "bot_failure_details": failure_details,
                "autonomous_fire_input_count": semantic_events.get(
                    "load_bot_fire_input", 0
                ),
                "confirmed_shot_count": semantic_events.get("load_bot_shot_fired", 0),
                "target_damage_observed_count": semantic_events.get(
                    "load_bot_target_damage_observed", 0
                ),
                "target_elimination_observed_count": semantic_events.get(
                    "load_bot_target_elimination_observed", 0
                ),
                "confirmed_respawn_count": semantic_events.get("load_bot_respawned", 0),
            },
        )

    def stop_all(self) -> None:
        for bot in reversed(self.bots):
            if bot.active:
                self._stop_bot(bot)

    def _start_bot(self) -> BotProcess:
        bot_id = f"bot-{self._next_id:05d}"
        bridge_device_id = f"{self.bridge_device_prefix[:230]}-{bot_id}"[:255]
        self._next_id += 1
        started_at = self.clock()
        started_wall_at = time.time()
        if self.definition.executor == "simulated":
            return BotProcess(bot_id=bot_id, started_at=started_at, started_wall_at=started_wall_at, bridge_device_id=bridge_device_id)

        configured = self.definition.runtime.executable.strip()
        executable = Path(configured) if configured else self.default_client_executable
        if executable is None or not executable.is_file():
            raise RuntimeError(f"Windows BotClient executable does not exist: {executable or configured}")
        executable = self._resolve_staged_executable(executable)
        log_path = self.artifact_dir / "bots" / f"{bot_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_handle = log_path.open("w", encoding="utf-8")
        args = [
            str(executable),
            self.definition.target.server_address,
            "-nullrhi",
            "-nosound",
            "-unattended",
            "-NoSplash",
            "-stdout",
            "-FullStdOutLogOutput",
            f"-abslog={log_path.resolve()}",
            "-LoadBotMode=true",
            f"-LoadBotId={bot_id}",
            f"-LoadBotScenario={(self.artifact_dir / 'scenario.snapshot.json').resolve()}",
            *self.definition.runtime.launch_args,
        ]
        if self.bridge is not None and self.bridge_ws_url:
            args.extend(
                [
                    f"-ReplayBridgeDeviceId={bridge_device_id}",
                    f"-LyraTestAgentOrchestratorWs={self.bridge_ws_url}",
                    "-HttpNoProxy=127.0.0.1,localhost",
                ]
            )
        cwd = self.definition.runtime.working_directory.strip() or str(executable.parent)
        try:
            process = self.spawn(
                args,
                cwd=cwd,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception:
            log_handle.close()
            raise
        return BotProcess(
            bot_id=bot_id,
            started_at=started_at,
            started_wall_at=started_wall_at,
            process=process,
            log_handle=log_handle,
            bridge_device_id=bridge_device_id,
        )

    def _stop_bot(self, bot: BotProcess, *, count_as_stopped: bool = True) -> None:
        was_active = bot.active
        if bot.process is not None and bot.process.poll() is None:
            bot.process.terminate()
            try:
                bot.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bot.process.kill()
                bot.process.wait(timeout=5)
        bot.stopped = True
        if was_active and count_as_stopped:
            self._stopped_since_sample += 1
        if bot.log_handle is not None and not bot.log_handle.closed:
            bot.log_handle.close()

    def _reap_failed(self) -> None:
        for bot in self.bots:
            if bot.stopped:
                continue
            if bot.process is None or bot.process.poll() is None:
                continue
            if bot.log_handle is not None and not bot.log_handle.closed:
                bot.log_handle.close()
            if not getattr(bot, "_failure_counted", False):
                setattr(bot, "_failure_counted", True)
                self._failed_since_sample += 1
                self._failure_details_since_sample.append({
                    "bot_id": bot.bot_id, "detail": f"BotClient process exited with code {bot.process.poll()}",
                })

    def _advance_bridge(self, bot: BotProcess) -> None:
        ready_since = bot.waiting_respawn_at if bot.waiting_respawn_at is not None else bot.started_at
        if self.bridge is None or not self.bridge_ws_url or bot.bridge_failure:
            if self.clock() - ready_since > self._connect_timeout_seconds():
                self._fail_bot(bot, "ReplayBridge is unavailable for BotClient behavior evidence")
            return
        if bot.replay_sent_at <= 0:
            try:
                self.bridge.wait_connected(bot.bridge_device_id, 0.02)
                bot.bridge_connected = True
                state = self.bridge.query_state(bot.bridge_device_id, STATE_FIELDS[:4], timeout_seconds=0.5)
                if not joined_game(state, self.definition.target.map_name):
                    if self.clock() - ready_since > self._connect_timeout_seconds():
                        self._fail_bot(bot, "BotClient connected to platform Bridge but did not join the game server before timeout")
                    return
                bot.server_joined = True
                self.bridge.clear_events(bot.bridge_device_id)
                sent_at = time.time()
                actor = self._actor_for_bot(bot.bot_id)
                autonomous = next(
                    (action for action in actor.behavior if action.action == "autonomous_combat"),
                    None,
                )
                if autonomous is not None:
                    bot.behavior_driver = "autonomous_combat"
                    options = {
                        "random_seed": self.definition.topology.random_seed
                        + int(bot.bot_id.rsplit("-", 1)[-1]) * 7919,
                        "ready_timeout_seconds": self._connect_timeout_seconds(),
                        **autonomous.parameters,
                    }
                    self.bridge.send(
                        bot.bridge_device_id,
                        {"action": "start_load_bot", "options": options},
                        timeout_seconds=2,
                    )
                else:
                    sequence = self._behavior_sequence(bot.bot_id)
                    self.bridge.send(
                        bot.bridge_device_id,
                        {
                            "action": "start_replay",
                            "options": {
                                "sequence_json": json.dumps(
                                    sequence,
                                    ensure_ascii=False,
                                    separators=(",", ":"),
                                )
                            },
                        },
                        timeout_seconds=2,
                    )
                bot.replay_sent_at = sent_at
            except RuntimeError:
                if self.clock() - ready_since > self._connect_timeout_seconds():
                    self._fail_bot(bot, "BotClient did not become ready on ReplayBridge/game server before timeout")
            return
        try:
            events = self.bridge.events_since(bot.bridge_device_id, bot.replay_sent_at)
        except RuntimeError:
            self._fail_bot(bot, "BotClient ReplayBridge disconnected")
            return
        failed_events = [event for event in events if event.get("event") in {"replay_failed", "load_bot_failed"}]
        if failed_events:
            last_failure = failed_events[-1]
            if last_failure.get("event") == "replay_failed" and str(last_failure.get("detail") or "") == "player targets became unavailable":
                # Match transitions and respawns replace a Pawn without losing
                # the network client. Re-arm replay on that same client.
                bot.waiting_respawn_at = self.clock()
                bot.behavior_started = False
                bot.server_joined = False
                bot.replay_sent_at = 0
                bot.completed_behavior_steps += len(bot.seen_action_indices)
                bot.seen_action_indices.clear()
                return
            self._fail_bot(bot, f"BotClient behavior failed: {failed_events[-1].get('detail') or failed_events[-1].get('event')}")
            return
        elif not bot.behavior_started and any(
            event.get("event") in {"replay_started", "load_bot_started"} for event in events
        ):
            bot.behavior_started = True
            bot.waiting_respawn_at = None
            started_event = next(
                event for event in events
                if event.get("event") in {"replay_started", "load_bot_started"}
            )
            if bot.behavior_driver == "autonomous_combat" and not native_bot_started(started_event):
                self._fail_bot(bot, "BotClient is using the legacy combat driver; rebuild with the native Lyra tree adapter")
                bot.behavior_started = False
                return
            received_at = started_event.get("received_at")
            if not isinstance(received_at, (int, float)):
                received_at = time.time()
            bot.startup_latency_ms = max(0.0, (float(received_at) - bot.started_wall_at) * 1000)
        if not bot.behavior_started and self.clock() - ready_since > self._connect_timeout_seconds():
            self._fail_bot(bot, "BotClient joined but did not start behavior before timeout")
            return
        for event in events:
            event_name = str(event.get("event") or "")
            if event_name not in {
                "replay_step",
                "load_bot_action",
                "load_bot_fire_input",
                "load_bot_movement",
                "load_bot_reload_input",
                "load_bot_shot_fired",
                "load_bot_target_damage_observed",
                "load_bot_target_elimination_observed",
                "load_bot_respawned",
            }:
                continue
            try:
                action_index = int(event.get("action_index"))
            except (TypeError, ValueError):
                continue
            if action_index in bot.seen_action_indices:
                continue
            bot.seen_action_indices.add(action_index)
            bot.semantic_event_counts[event_name] = (
                bot.semantic_event_counts.get(event_name, 0) + 1
            )
            self._semantic_events_since_sample[event_name] = (
                self._semantic_events_since_sample.get(event_name, 0) + 1
            )
            if event_name in {
                "replay_step",
                "load_bot_action",
                "load_bot_fire_input",
                "load_bot_movement",
                "load_bot_reload_input",
            }:
                self._successful_actions_since_sample += 1

    def _fail_bot(self, bot: BotProcess, detail: str) -> None:
        bot.bridge_failure = detail
        self._failed_since_sample += 1
        self._failure_details_since_sample.append({"bot_id": bot.bot_id, "detail": detail})
        setattr(bot, "_failure_counted", True)
        self._stop_bot(bot, count_as_stopped=False)

    def _behavior_sequence(self, bot_id: str) -> dict[str, Any]:
        actor = self._actor_for_bot(bot_id)
        actions: list[dict[str, Any]] = []
        numeric_bot_id = int(bot_id.rsplit("-", 1)[-1])
        rng = random.Random(self.definition.topology.random_seed + numeric_bot_id * 7919)
        at_ms = (numeric_bot_id * 137) % 500
        cycle_start = at_ms
        for action in actor.behavior:
            if action.action in {"connect", "wait_ready"}:
                continue
            if action.action == "random_move":
                for _ in range(action.repeat):
                    base_duration_ms = max(100, int(action.duration_seconds * 1000) or 1000)
                    duration_ms = max(100, round(base_duration_ms * rng.uniform(0.75, 1.25)))
                    actions.append(
                        {
                            "at_ms": at_ms,
                            "type": "move",
                            "vector": [round(rng.uniform(-0.8, 0.8), 3), round(rng.uniform(0.35, 1.0), 3)],
                            "duration_ms": duration_ms,
                            "camera_relative": True,
                        }
                    )
                    at_ms += duration_ms
            elif action.action == "fire_burst":
                for _ in range(action.repeat):
                    actions.append(
                        {
                            "at_ms": at_ms,
                            "type": "look",
                            "vector": [round(rng.uniform(-8.0, 8.0), 3), round(rng.uniform(-3.0, 3.0), 3)],
                            "duration_ms": 16,
                            "units": "degrees",
                        }
                    )
                    at_ms += rng.randint(30, 90)
                    actions.append({"at_ms": at_ms, "type": "button", "name": "fire", "state": "press"})
                    hold_ms = rng.randint(60, 140)
                    actions.append({"at_ms": at_ms + hold_ms, "type": "button", "name": "fire", "state": "release"})
                    at_ms += hold_ms + rng.randint(90, 220)
            else:
                at_ms += max(100, int(action.duration_seconds * 1000) or 1000) * action.repeat
        if not actions:
            actions.append(
                {
                    "at_ms": at_ms,
                    "type": "move",
                    "vector": [0.0, 0.25],
                    "duration_ms": 1000,
                    "camera_relative": True,
                }
            )
            at_ms += 1000
        base_cycle = [dict(item) for item in actions]
        cycle_ms = max(1000, at_ms - cycle_start)
        total_ms = min(3_600_000, sum(phase.duration_seconds for phase in self.definition.phases) * 1000)
        offset = cycle_ms
        while cycle_start + offset < total_ms and len(actions) + len(base_cycle) <= 10000:
            actions.extend([{**item, "at_ms": int(item["at_ms"]) + offset} for item in base_cycle])
            offset += cycle_ms
        sequence, _warnings = self.sequence_compiler.compile(
            {"id": bot_id, "source_platform": "windows", "map_name": self.definition.target.map_name, "actions": actions}
        )
        return sequence

    def _actor_for_bot(self, bot_id: str):
        ordinal = max(1, int(bot_id.rsplit("-", 1)[-1]))
        actors = self.definition.actors
        scores = [0 for _ in actors]
        tie_start = self.definition.topology.random_seed % len(actors)
        schedule: list[int] = []
        for _ in range(100):
            scores = [score + actor.weight for score, actor in zip(scores, actors, strict=True)]
            chosen = max(
                range(len(actors)),
                key=lambda index: (
                    scores[index],
                    -(index - tie_start) % len(actors),
                ),
            )
            schedule.append(chosen)
            scores[chosen] -= 100
        return actors[schedule[(ordinal - 1) % len(schedule)]]

    def _connect_timeout_seconds(self) -> float:
        values = [action.timeout_seconds for actor in self.definition.actors for action in actor.behavior if action.action == "connect"]
        return max(values, default=30.0)

    @staticmethod
    def _resolve_staged_executable(executable: Path) -> Path:
        candidates = list(executable.parent.glob(f"*/Binaries/Win64/{executable.name}"))
        return candidates[0] if candidates else executable
