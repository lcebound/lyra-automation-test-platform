from __future__ import annotations

import tempfile
import unittest
import json
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.load_testing import create_load_testing_router
from app.database import Database
from app.services.execution_queue import ExecutionContext, PersistentExecutionQueue
from app.services.load_testing.metrics import LatencyHistogram, aggregate_metric_windows
from app.services.load_testing.capacity import build_capacity_report, evaluate_phase
from app.services.load_testing.diagnosis import diagnose_capacity
from app.services.load_testing.runtime import RuntimeSample
from app.services.load_testing.runtime import LocalLoadNodeRuntime
from app.services.load_testing.rooms import LocalRoomServerManager, MultiRoomLoadNodeRuntime
from app.services.load_testing.server_metrics import HttpJsonServerMetricsProvider
from app.load_node_agent import RemoteLoadNodeAgent
from app.services.load_testing.scenario_compiler import compile_scenario
from app.services.load_testing.schemas import LoadNodeHeartbeat, LoadNodeRegister
from app.services.load_testing.schemas import (
    LoadMetricBatch,
    LoadRunCreate,
    LoadScenarioCreate,
    LoadScenarioDefinition,
    LoadShardComplete,
)
from app.services.load_testing.service import LoadTestingService


def scenario_payload(executor: str = "simulated") -> dict:
    return {
        "name": f"load-{executor}",
        "executor": executor,
        "target": {"server_address": "127.0.0.1:7777", "map_name": "/Game/Test"},
        "actors": [{"name": "player", "behavior": [{"action": "connect"}]}],
        "phases": [
            {"name": "ramp", "target_users": 2, "duration_seconds": 1},
            {"name": "hold", "target_users": 4, "duration_seconds": 1},
            {"name": "cooldown", "target_users": 0, "duration_seconds": 1},
        ],
        "safety": {
            "maximum_users": 4,
            "sample_interval_seconds": 1,
            "bot_start_interval_seconds": 0,
            "reserve_factor": 0.75,
        },
        "runtime": {"startup_grace_seconds": 0},
    }


class FakeRealRuntime:
    execution_source = "real"

    def __init__(self, *_args, **_kwargs):
        self.target = 0
        self.stopped = False

    def set_target(self, target: int) -> None:
        self.target = target

    def sample(self, target: int) -> RuntimeSample:
        return RuntimeSample(
            target_users=target,
            active_users=target,
            started_users=target,
            stopped_users=0,
            success_count=target,
            failure_count=0,
            latencies_ms=[25 for _ in range(target)],
        )

    def stop_all(self) -> None:
        self.stopped = True


class FakeSlowRuntime(FakeRealRuntime):
    def sample(self, target: int) -> RuntimeSample:
        sample = super().sample(target)
        sample.latencies_ms = [5000 for _ in range(target)]
        return sample


class FakeCapacityLimitRuntime(FakeRealRuntime):
    def sample(self, target: int) -> RuntimeSample:
        sample = super().sample(target)
        sample.latencies_ms = [5000 if target >= 4 else 25 for _ in range(target)]
        sample.node_metrics = {"cpu_percent": 45, "memory_percent": 55}
        return sample


class FakeResourceSampler:
    def sample(self):
        return {"cpu_percent": 42.5, "memory_percent": 61.0}


class FakeFailingRuntime(FakeRealRuntime):
    def sample(self, target: int) -> RuntimeSample:
        raise RuntimeError("synthetic BotClient failure")


class FakeRoomRuntime(FakeRealRuntime):
    def __init__(self, *_args, **_kwargs):
        super().__init__()
        self.targets = []

    def set_target(self, target: int) -> None:
        super().set_target(target)
        self.targets.append(target)

    def sample(self, target: int) -> RuntimeSample:
        sample = super().sample(target)
        sample.node_metrics = {
            "bot_process_count": target,
            "connected_bot_count": target,
            "behavior_bot_count": target,
            "behavior_step_count": target * 2,
        }
        return sample


class FakeProcess:
    def __init__(self) -> None:
        self.return_code = None

    def poll(self):
        return self.return_code

    def terminate(self) -> None:
        self.return_code = 0

    def wait(self, timeout=None):
        return self.return_code

    def kill(self) -> None:
        self.return_code = -9


class FakeReplayBridge:
    def __init__(self) -> None:
        self.sent = []

    def wait_connected(self, device_id, timeout):
        return {"device_id": device_id}

    def clear_events(self, device_id):
        return None

    def send(self, device_id, payload, timeout_seconds=10):
        self.sent.append((device_id, payload))

    def events_since(self, device_id, received_at):
        return [
            {"event": "replay_started", "received_at": received_at},
            {"event": "replay_step", "action_index": 0, "received_at": received_at + 0.001},
        ]


class FakePreparedBridge(FakeReplayBridge):
    def __init__(self, actual_bots: int) -> None:
        super().__init__()
        self.actual_bots = actual_bots
        self.prepared = []

    def prepare_test_environment(self, device_id, options, timeout_seconds=90):
        self.prepared.append((device_id, options, timeout_seconds))
        return {"event": "test_ready", "bot_count": self.actual_bots}


class FakeAutonomousReplayBridge(FakeReplayBridge):
    def events_since(self, device_id, received_at):
        return [
            {"event": "load_bot_started", "received_at": received_at},
            {
                "event": "load_bot_fire_input",
                "action_index": 7,
                "detail": "fire_input",
                "received_at": received_at + 0.001,
            },
            {
                "event": "load_bot_shot_fired",
                "action_index": 8,
                "detail": "magazine_ammo=29",
                "received_at": received_at + 0.002,
            },
            {
                "event": "load_bot_target_damage_observed",
                "action_index": 9,
                "detail": "health_before=100 health_after=80",
                "received_at": received_at + 0.003,
            },
            {
                "event": "load_bot_target_elimination_observed",
                "action_index": 10,
                "detail": "target=EnemyPawn",
                "received_at": received_at + 0.004,
            },
        ]


class FakeHttpResponse:
    def __init__(self, payload: bytes, headers: dict | None = None) -> None:
        self.stream = BytesIO(payload)
        self.headers = headers or {}

    def read(self, size: int = -1) -> bytes:
        return self.stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeLoadNodeApi:
    def __init__(self, assignment: dict) -> None:
        self.assignment = assignment
        self.assignment_returned = False
        self.calls = []

    def request(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if path.endswith("/assignments"):
            if self.assignment_returned:
                return []
            self.assignment_returned = True
            return [self.assignment]
        return {"status": "ok"}


class LoadTestingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.database = Database.for_sqlite(root / "platform.db")
        self.queue = PersistentExecutionQueue(self.database)
        self.service = LoadTestingService(
            self.database,
            self.queue,
            root / "load-runs",
            sleep=lambda _seconds: None,
        )

    def tearDown(self) -> None:
        self.database.engine.dispose()
        self.temp.cleanup()

    def create_scenario(self, executor: str = "simulated") -> dict:
        definition = LoadScenarioDefinition.model_validate(scenario_payload(executor))
        return self.service.create_scenario(LoadScenarioCreate(definition=definition))

    def execute(self, scenario: dict) -> dict:
        run = self.service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        job = self.queue.claim("test-worker", {"load_test_run"})
        self.assertIsNotNone(job)
        context = ExecutionContext(self.queue, job["id"], "test-worker")
        result = self.service.execute_job(job["payload"], context)
        self.queue.complete(job["id"], "test-worker", result)
        return self.service.get_run(run["id"])

    def test_scenario_is_versioned_and_compiled(self) -> None:
        first = self.create_scenario()
        second = self.create_scenario()
        self.assertEqual(first["version"], 1)
        self.assertEqual(second["version"], 2)
        preview = self.service.preview_run(first["id"])
        self.assertEqual(preview["peak_users"], 4)
        self.assertEqual(preview["phases"][1]["start_users"], 2)
        self.assertEqual(preview["total_duration_seconds"], 3)

    def test_legacy_scenario_without_topology_migrates_from_peak(self) -> None:
        payload = scenario_payload()
        payload["phases"] = [{"name": "legacy-32", "target_users": 32, "duration_seconds": 1}]
        payload["safety"]["maximum_users"] = 32
        definition = LoadScenarioDefinition.model_validate(payload)
        self.assertEqual(definition.topology.room_count, 1)
        self.assertEqual(definition.topology.max_players_per_room, 32)
        self.assertFalse(definition.topology.launch_local_servers)

    def test_simulated_run_never_becomes_official_capacity(self) -> None:
        run = self.execute(self.create_scenario())
        self.assertEqual(run["status"], "completed")
        self.assertFalse(run["summary"]["official"])
        self.assertIsNone(run["summary"]["safe_capacity"])
        self.assertEqual(len(run["phases"]), 3)
        self.assertEqual(len(self.service.metric_windows(run["id"])), 3)

    def test_real_runtime_produces_capacity_and_recommended_headroom(self) -> None:
        root = Path(self.temp.name)
        service = LoadTestingService(
            self.database,
            self.queue,
            root / "load-runs-real",
            runtime_factory=lambda *_args: FakeRealRuntime(),
            sleep=lambda _seconds: None,
        )
        definition = LoadScenarioDefinition.model_validate(scenario_payload("unreal_headless"))
        scenario = service.create_scenario(LoadScenarioCreate(definition=definition))
        service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        job = self.queue.claim("real-worker", {"load_test_run"})
        context = ExecutionContext(self.queue, job["id"], "real-worker")
        report = service.execute_job(job["payload"], context)
        self.assertTrue(report["official"])
        self.assertEqual(report["safe_capacity"], 4)
        self.assertEqual(report["recommended_capacity"], 3)

    def test_cancel_queued_run_cancels_execution_job(self) -> None:
        scenario = self.create_scenario()
        run = self.service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        canceled = self.service.request_cancel(run["id"])
        self.assertEqual(canceled["status"], "canceled")
        self.assertEqual(self.queue.get(run["job_id"])["status"], "canceled")
        self.assertTrue(all(phase["status"] == "canceled" for phase in canceled["phases"]))

    def test_histograms_merge_without_raw_request_rows(self) -> None:
        first = LatencyHistogram()
        second = LatencyHistogram()
        for value in (10, 20, 50):
            first.observe(value)
        for value in (100, 200):
            second.observe(value)
        metrics = aggregate_metric_windows(
            [
                {
                    "success_count": 3,
                    "failure_count": 0,
                    "active_users": 3,
                    "target_users": 3,
                    "window_seconds": 1,
                    "latency_histogram": first.as_dict(),
                    "node_metrics": {"confirmed_shot_count": 2},
                },
                {
                    "success_count": 2,
                    "failure_count": 0,
                    "active_users": 3,
                    "target_users": 3,
                    "window_seconds": 1,
                    "latency_histogram": second.as_dict(),
                    "node_metrics": {"confirmed_shot_count": 3},
                },
            ]
        )
        self.assertEqual(metrics["success_count"], 5)
        self.assertEqual(metrics["p95_latency_ms"], 200)
        self.assertEqual(metrics["throughput_per_second"], 2.5)
        self.assertEqual(metrics["node_metrics"]["confirmed_shot_count"]["total"], 5)

    def test_diagnosis_ignores_client_resource_cost_and_uses_server_evidence(self) -> None:
        diagnosis = diagnose_capacity(
            [
                {
                    "name": "load-64",
                    "metrics": {
                        "target_achievement_rate": 0.70,
                        "node_metrics": {"cpu_percent": {"maximum": 96}},
                        "server_metrics": {"cpu_percent": {"maximum": 91}},
                    },
                }
            ]
        )
        self.assertEqual(diagnosis["primary"]["type"], "server_cpu")

    def test_topology_rejects_peak_above_available_headless_slots(self) -> None:
        payload = scenario_payload()
        payload["topology"] = {
            "room_count": 2,
            "max_players_per_room": 4,
            "native_bots_per_room": 2,
            "launch_local_servers": True,
        }
        payload["phases"][1]["target_users"] = 9
        payload["safety"]["maximum_users"] = 9
        with self.assertRaisesRegex(ValueError, "topology capacity 8"):
            LoadScenarioDefinition.model_validate(payload)

    def test_native_ai_does_not_consume_unreal_network_player_slots(self) -> None:
        payload = scenario_payload()
        payload["topology"] = {
            "room_count": 1,
            "max_players_per_room": 4,
            "native_bots_per_room": 8,
            "launch_local_servers": True,
        }
        definition = LoadScenarioDefinition.model_validate(payload)
        self.assertEqual(definition.topology.headless_capacity_per_room, 4)
        self.assertEqual(definition.topology.total_game_actors_per_room, 12)

    def test_named_behavior_modes_are_consistent_with_actor_actions(self) -> None:
        movement = scenario_payload()
        movement["behavior_mode"] = "movement"
        movement["actors"][0]["behavior"].append({"action": "fire_burst"})
        with self.assertRaisesRegex(ValueError, "movement.*fire_burst"):
            LoadScenarioDefinition.model_validate(movement)

        mixed = scenario_payload()
        mixed["behavior_mode"] = "mixed"
        with self.assertRaisesRegex(ValueError, "both movement-only and combat"):
            LoadScenarioDefinition.model_validate(mixed)

        autonomous = scenario_payload()
        autonomous["behavior_mode"] = "autonomous_combat"
        autonomous["actors"][0]["behavior"] = [
            {"action": "connect"},
            {"action": "autonomous_combat"},
        ]
        definition = LoadScenarioDefinition.model_validate(autonomous)
        self.assertEqual(definition.behavior_mode, "autonomous_combat")

    def test_autonomous_combat_phase_requires_confirmed_shot_evidence(self) -> None:
        payload = scenario_payload("unreal_headless")
        payload["behavior_mode"] = "autonomous_combat"
        payload["actors"] = [
            {
                "name": "combat",
                "weight": 100,
                "behavior": [{"action": "autonomous_combat"}],
            }
        ]
        definition = LoadScenarioDefinition.model_validate(payload)
        metrics = {
            "target_users": 4,
            "target_achievement_rate": 1.0,
            "behavior_availability_rate": 1.0,
            "action_evidence_count": 4,
            "action_success_rate": 1.0,
            "action_rate_per_active_user_second": 1.0,
            "node_metrics": {
                "autonomous_behavior_bot_count": {"maximum": 4},
                "confirmed_shot_count": {"total": 0},
            },
        }
        failed = evaluate_phase(metrics, definition)
        self.assertFalse(failed["passed"])
        self.assertTrue(any("confirmed shot" in reason for reason in failed["reasons"]))
        metrics["node_metrics"]["confirmed_shot_count"]["total"] = 1
        self.assertTrue(evaluate_phase(metrics, definition)["passed"])

    def test_autonomous_combat_parameters_are_validated(self) -> None:
        payload = scenario_payload("unreal_headless")
        payload["behavior_mode"] = "autonomous_combat"
        payload["actors"] = [
            {
                "name": "combat",
                "weight": 100,
                "behavior": [
                    {
                        "action": "autonomous_combat",
                        "parameters": {
                            "preferred_combat_distance": 1200,
                            "maximum_fire_distance": 5000,
                            "target_stickiness_seconds": 2,
                        },
                    }
                ],
            }
        ]
        LoadScenarioDefinition.model_validate(payload)

        payload["actors"][0]["behavior"][0]["parameters"]["unknown_typo"] = 1
        with self.assertRaises(ValueError):
            LoadScenarioDefinition.model_validate(payload)

        parameters = payload["actors"][0]["behavior"][0]["parameters"]
        parameters.pop("unknown_typo")
        parameters["preferred_combat_distance"] = 6000
        with self.assertRaises(ValueError):
            LoadScenarioDefinition.model_validate(payload)

    def test_multi_room_runtime_balances_global_target_and_aggregates(self) -> None:
        payload = scenario_payload()
        payload["topology"] = {
            "room_count": 3,
            "max_players_per_room": 4,
            "native_bots_per_room": 1,
            "launch_local_servers": True,
        }
        definition = LoadScenarioDefinition.model_validate(payload)
        children = []

        def child_factory(*_args):
            child = FakeRoomRuntime()
            children.append(child)
            return child

        runtime = MultiRoomLoadNodeRuntime(
            Path(self.temp.name) / "multi-room",
            definition,
            ["127.0.0.1:7777", "127.0.0.1:7778", "127.0.0.1:7779"],
            child_factory=child_factory,
        )
        self.assertEqual(runtime.distribute(4), [2, 1, 1])
        runtime.set_target(4)
        self.assertEqual([child.target for child in children], [2, 1, 1])
        sample = runtime.sample(4)
        self.assertEqual(sample.active_users, 4)
        self.assertEqual(sample.node_metrics["room_count"], 3)
        self.assertEqual(sample.node_metrics["behavior_step_count"], 8)

    def test_room_manager_uses_unique_ports_and_native_bot_counts(self) -> None:
        root = Path(self.temp.name)
        server_executable = root / "LyraServer.exe"
        server_executable.write_text("fake", encoding="utf-8")
        payload = scenario_payload()
        payload["topology"] = {
            "room_count": 2,
            "max_players_per_room": 4,
            "native_bots_per_room": 1,
            "launch_local_servers": True,
            "base_port": 8000,
            "server_executable": str(server_executable),
            "startup_grace_seconds": 0,
        }
        definition = LoadScenarioDefinition.model_validate(payload)
        commands = []

        def spawn(args, **_kwargs):
            commands.append(args)
            return FakeProcess()

        manager = LocalRoomServerManager(
            root / "managed-rooms", definition, spawn=spawn, sleep=lambda _seconds: None
        )
        rooms = manager.start_all()
        self.assertEqual([room.address for room in rooms], ["127.0.0.1:8000", "127.0.0.1:8001"])
        self.assertIn("/Game/Test?NumBots=1?MaxPlayers=4", commands[0])
        self.assertIn("-port=8000", commands[0])
        self.assertIn("-port=8001", commands[1])
        manager.stop_all()
        self.assertTrue(all(room.log_handle.closed for room in rooms))

    def test_room_manager_uses_replay_bridge_as_readiness_evidence(self) -> None:
        root = Path(self.temp.name)
        server_executable = root / "ReadyLyraServer.exe"
        server_executable.write_text("fake", encoding="utf-8")
        payload = scenario_payload()
        payload["topology"] = {
            "launch_local_servers": True,
            "server_executable": str(server_executable),
            "startup_grace_seconds": 0,
        }
        definition = LoadScenarioDefinition.model_validate(payload)
        commands = []
        bridge = FakePreparedBridge(actual_bots=0)
        manager = LocalRoomServerManager(
            root / "ready-room",
            definition,
            spawn=lambda args, **_kwargs: commands.append(args) or FakeProcess(),
            sleep=lambda _seconds: None,
            bridge=bridge,
            bridge_ws_url="ws://127.0.0.1:18080/api/replay-bridge/ws",
        )
        rooms = manager.start_all()
        self.assertEqual(rooms[0].readiness_evidence, "replay_bridge_test_ready")
        self.assertEqual(rooms[0].actual_native_bots, 0)
        self.assertTrue(any(arg.startswith("-ReplayBridgeDeviceId=") for arg in commands[0]))
        self.assertIn("-FixedSeed=1001", commands[0])
        manager.stop_all()

    def test_native_bot_count_mismatch_fails_and_cleans_server(self) -> None:
        root = Path(self.temp.name)
        server_executable = root / "BotMismatchServer.exe"
        server_executable.write_text("fake", encoding="utf-8")
        payload = scenario_payload()
        payload["topology"] = {
            "launch_local_servers": True,
            "server_executable": str(server_executable),
            "native_bots_per_room": 3,
            "startup_grace_seconds": 0,
        }
        definition = LoadScenarioDefinition.model_validate(payload)
        process = FakeProcess()
        manager = LocalRoomServerManager(
            root / "bot-mismatch",
            definition,
            spawn=lambda _args, **_kwargs: process,
            sleep=lambda _seconds: None,
            bridge=FakePreparedBridge(actual_bots=2),
            bridge_ws_url="ws://127.0.0.1/bridge",
        )
        with self.assertRaisesRegex(RuntimeError, "requested 3, actual 2"):
            manager.start_all()
        self.assertEqual(process.poll(), 0)
        self.assertTrue(manager.rooms[0].log_handle.closed)

    def test_room_start_failure_cleans_up_already_started_rooms(self) -> None:
        root = Path(self.temp.name)
        server_executable = root / "FailingLyraServer.exe"
        server_executable.write_text("fake", encoding="utf-8")
        payload = scenario_payload()
        payload["topology"] = {
            "room_count": 2,
            "max_players_per_room": 4,
            "native_bots_per_room": 1,
            "launch_local_servers": True,
            "server_executable": str(server_executable),
            "startup_grace_seconds": 0,
        }
        definition = LoadScenarioDefinition.model_validate(payload)
        processes = []

        def spawn(_args, **_kwargs):
            process = FakeProcess()
            if processes:
                process.return_code = 17
            processes.append(process)
            return process

        manager = LocalRoomServerManager(
            root / "failed-rooms", definition, spawn=spawn, sleep=lambda _seconds: None
        )
        with self.assertRaisesRegex(RuntimeError, "room-002.*code 17"):
            manager.start_all()
        self.assertEqual(processes[0].poll(), 0)
        self.assertTrue(all(room.log_handle.closed for room in manager.rooms))

    def test_managed_multi_room_run_cleans_up_and_reports_topology(self) -> None:
        root = Path(self.temp.name)
        server_executable = root / "ManagedLyraServer.exe"
        server_executable.write_text("fake", encoding="utf-8")
        managers = []

        def manager_factory(artifact_dir, definition):
            manager = LocalRoomServerManager(
                artifact_dir,
                definition,
                default_server_executable=server_executable,
                spawn=lambda _args, **_kwargs: FakeProcess(),
                sleep=lambda _seconds: None,
            )
            managers.append(manager)
            return manager

        service = LoadTestingService(
            self.database,
            self.queue,
            root / "managed-run",
            default_server_executable=server_executable,
            room_manager_factory=manager_factory,
            sleep=lambda _seconds: None,
        )
        payload = scenario_payload()
        payload["topology"] = {
            "room_count": 2,
            "max_players_per_room": 4,
            "native_bots_per_room": 1,
            "launch_local_servers": True,
            "startup_grace_seconds": 0,
        }
        definition = LoadScenarioDefinition.model_validate(payload)
        scenario = service.create_scenario(LoadScenarioCreate(definition=definition))
        service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        job = self.queue.claim("managed-worker", {"load_test_run"})
        context = ExecutionContext(self.queue, job["id"], "managed-worker")
        report = service.execute_job(job["payload"], context)
        self.assertEqual(report["topology"]["room_count"], 2)
        self.assertEqual(report["topology"]["native_bot_total"], 2)
        self.assertEqual(report["topology"]["maximum_game_actors_per_room"], 5)
        self.assertEqual(len(report["rooms"]), 2)
        self.assertTrue(all(room.process.poll() is not None for room in managers[0].rooms))
        self.assertTrue(all(room.log_handle.closed for room in managers[0].rooms))

    def test_diagnosis_does_not_blame_generator_for_server_saturation(self) -> None:
        diagnosis = diagnose_capacity(
            [
                {
                    "name": "load-64",
                    "metrics": {
                        "target_achievement_rate": 0.70,
                        "node_metrics": {
                            "cpu_percent": {"maximum": 40},
                            "memory_percent": {"maximum": 50},
                        },
                        "server_metrics": {"cpu_percent": {"maximum": 95}},
                    },
                }
            ]
        )
        self.assertEqual(diagnosis["primary"]["type"], "server_cpu")

    def test_local_runtime_includes_load_node_resource_evidence(self) -> None:
        definition = LoadScenarioDefinition.model_validate(scenario_payload("simulated"))
        runtime = LocalLoadNodeRuntime(
            Path(self.temp.name) / "resource-artifacts",
            definition,
            resource_sampler=FakeResourceSampler(),
        )
        runtime.set_target(1)
        sample = runtime.sample(1)
        self.assertEqual(sample.node_metrics["cpu_percent"], 42.5)
        self.assertEqual(sample.node_metrics["memory_percent"], 61.0)
        runtime.stop_all()

    def test_server_metrics_adapter_filters_payload_and_scopes_request(self) -> None:
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return FakeHttpResponse(
                json.dumps(
                    {
                        "metrics": {
                            "cpu_percent": 91.5,
                            "game_thread_ms": 34,
                            "untrusted_field": 123,
                            "packet_loss_percent": "not-a-number",
                        }
                    }
                ).encode("utf-8")
            )

        provider = HttpJsonServerMetricsProvider(
            "http://metrics.internal/snapshot?cluster=lyra",
            token="secret",
            opener=opener,
        )
        metrics = provider("run 1", "load/64")
        self.assertEqual(metrics, {"cpu_percent": 91.5, "game_thread_ms": 34.0})
        query = parse_qs(urlsplit(requests[0][0].full_url).query)
        self.assertEqual(query["run_id"], ["run 1"])
        self.assertEqual(query["phase"], ["load/64"])
        self.assertEqual(requests[0][0].get_header("Authorization"), "Bearer secret")
        self.assertEqual(requests[0][1], 2.0)
        provider.collect(
            "run 2",
            "load/32",
            room_id="room-002",
            server_address="127.0.0.1:7778",
        )
        room_query = parse_qs(urlsplit(requests[1][0].full_url).query)
        self.assertEqual(room_query["room_id"], ["room-002"])
        self.assertEqual(room_query["server_address"], ["127.0.0.1:7778"])

    def test_multi_room_server_metrics_keep_worst_room_and_details(self) -> None:
        class Provider:
            def collect(self, _run_id, _phase_name, *, room_id, server_address):
                cpu = 40 if room_id == "room-001" else 92
                return {"cpu_percent": cpu, "connections": 4, "address_length": len(server_address)}

        root = Path(self.temp.name)
        service = LoadTestingService(
            self.database,
            self.queue,
            root / "metric-rooms",
            server_metrics_provider=Provider(),
            sleep=lambda _seconds: None,
        )
        metrics = service._server_metrics(
            "run-1",
            "hold",
            [
                {"room_id": "room-001", "address": "127.0.0.1:7777"},
                {"room_id": "room-002", "address": "127.0.0.1:7778"},
            ],
        )
        self.assertEqual(metrics["cpu_percent"], 92)
        self.assertEqual(metrics["rooms_sampled"], 2)
        self.assertEqual(len(metrics["per_room"]), 2)

    def test_aggregated_diagnosis_identifies_worst_room(self) -> None:
        windows = [
            {
                "target_users": 4,
                "active_users": 4,
                "window_seconds": 1,
                "server_metrics": {
                    "cpu_percent": 93,
                    "per_room": [
                        {"room_id": "room-001", "server_address": "127.0.0.1:7777", "metrics": {"cpu_percent": 55}},
                        {"room_id": "room-002", "server_address": "127.0.0.1:7778", "metrics": {"cpu_percent": 93}},
                    ],
                },
            }
        ]
        metrics = aggregate_metric_windows(windows)
        diagnosis = diagnose_capacity([{"name": "hold", "metrics": metrics}])
        self.assertEqual(metrics["server_metrics"]["per_room"][1]["room_id"], "room-002")
        self.assertIn("room-002", diagnosis["primary"]["evidence"][1])

    def test_partial_room_metrics_cannot_produce_high_confidence(self) -> None:
        definition = LoadScenarioDefinition.model_validate(scenario_payload("unreal_headless"))
        phase_results = [
            {
                "name": "hold",
                "target_users": 4,
                "metrics": {
                    "target_users": 4,
                    "max_active_users": 4,
                    "target_achievement_rate": 1,
                    "behavior_availability_rate": 1,
                    "action_evidence_count": 4,
                    "action_success_rate": 1,
                    "server_metrics": {
                        "cpu_percent": {"minimum": 45, "maximum": 45, "average": 45},
                        "rooms_expected": {"minimum": 2, "maximum": 2, "average": 2},
                        "rooms_sampled": {"minimum": 1, "maximum": 1, "average": 1},
                    },
                },
                "evaluation": {"passed": True, "reasons": []},
            }
        ]
        report = build_capacity_report(definition, phase_results, execution_source="real")
        self.assertEqual(report["confidence"], "medium")
        self.assertTrue(any("incomplete" in gap for gap in report["evidence_gaps"]))

    def test_behavior_slo_rejects_connected_bots_with_stalled_actions(self) -> None:
        definition = LoadScenarioDefinition.model_validate(scenario_payload("unreal_headless"))
        evaluation = evaluate_phase(
            {
                "target_users": 4,
                "target_achievement_rate": 1,
                "behavior_availability_rate": 1,
                "action_evidence_count": 1,
                "action_success_rate": 1,
                "action_rate_per_active_user_second": 0.001,
            },
            definition,
        )
        self.assertFalse(evaluation["passed"])
        self.assertTrue(any("confirmed action rate" in reason for reason in evaluation["reasons"]))

    def test_load_node_capacity_and_heartbeat_are_validated(self) -> None:
        with self.assertRaisesRegex(ValueError, "hard limit"):
            self.service.register_node(
                LoadNodeRegister(
                    node_id="oversized",
                    name="Oversized",
                    host="host-a",
                    max_bots=self.service.hard_max_bots + 1,
                )
            )
        node = self.service.register_node(
            LoadNodeRegister(
                node_id="node-a",
                name="Node A",
                host="host-a",
                max_bots=2,
            )
        )
        self.assertTrue(node["online"])
        with self.assertRaisesRegex(ValueError, "active_bots"):
            self.service.heartbeat_node("node-a", LoadNodeHeartbeat(active_bots=3))

    def test_remote_nodes_receive_partitioned_assignments_and_converge_run(self) -> None:
        for node_id in ("remote-a", "remote-b"):
            self.service.register_node(
                LoadNodeRegister(
                    node_id=node_id,
                    name=node_id,
                    host=node_id,
                    max_bots=2,
                    capabilities=["simulated"],
                )
            )
        scenario = self.create_scenario()
        run = self.service.create_run(
            LoadRunCreate(scenario_id=scenario["id"], dispatch_mode="remote_auto")
        )
        handled = False

        def complete_remote_assignments(_seconds: float) -> None:
            nonlocal handled
            if handled:
                return
            handled = True
            for node_id in ("remote-a", "remote-b"):
                assignments = self.service.list_node_assignments(node_id)
                self.assertEqual(len(assignments), 1)
                assignment = assignments[0]
                token = assignment["assignment_token"]
                self.service.start_shard(run["id"], assignment["id"], token)
                sequence = 0
                for phase in assignment["config_snapshot"]["definition"]["phases"]:
                    target = int(phase["target_users"])
                    histogram = LatencyHistogram()
                    if target:
                        histogram.observe(25)
                    self.service.ingest_metric(
                        run["id"],
                        assignment["id"],
                        LoadMetricBatch(
                            assignment_token=token,
                            sequence_number=sequence,
                            phase_name=phase["name"],
                            window_started_at=self.service._now(),
                            window_seconds=1,
                            target_users=target,
                            active_users=target,
                            started_users=target,
                            success_count=target,
                            latency_histogram=histogram.as_dict(),
                        ),
                    )
                    sequence += 1
                self.service.complete_shard(
                    run["id"],
                    assignment["id"],
                    LoadShardComplete(assignment_token=token, status="completed"),
                )

        self.service.sleep = complete_remote_assignments
        job = self.queue.claim("remote-coordinator", {"load_test_run"})
        context = ExecutionContext(self.queue, job["id"], "remote-coordinator")
        report = self.service.execute_job(job["payload"], context)
        self.assertEqual(report["dispatch_mode"], "remote_auto")
        self.assertEqual(set(report["load_nodes"]), {"remote-a", "remote-b"})
        self.assertEqual(report["points"][1]["actual_users"], 4)
        self.assertEqual(report["points"][1]["observed_action_rate_per_second"], 4.0)
        self.assertEqual(self.service.get_run(run["id"])["status"], "completed")

    def test_bundled_remote_agent_executes_simulated_assignment(self) -> None:
        definition = LoadScenarioDefinition.model_validate(scenario_payload("simulated"))
        snapshot = compile_scenario(definition)
        assignment = {
            "id": "shard-1",
            "run_id": "run-1",
            "assignment_token": "token-1",
            "config_snapshot": snapshot,
        }
        api = FakeLoadNodeApi(assignment)
        agent = RemoteLoadNodeAgent(
            api,
            node_id="node-1",
            name="Node 1",
            max_bots=4,
            artifact_root=Path(self.temp.name) / "remote-agent",
            sample_sleep=lambda _seconds: None,
        )
        self.assertTrue(agent.run_once())
        metric_calls = [call for call in api.calls if call[1].endswith("/metrics")]
        self.assertEqual([call[2]["sequence_number"] for call in metric_calls], [0, 1, 2])
        completed = [call for call in api.calls if call[1].endswith("/complete")]
        self.assertEqual(completed[-1][2]["status"], "completed")

    def test_headless_runtime_launches_one_process_per_player_with_safe_flags(self) -> None:
        root = Path(self.temp.name)
        executable = root / "LyraClient.exe"
        executable.touch()
        definition = LoadScenarioDefinition.model_validate(
            {
                **scenario_payload("unreal_headless"),
                "runtime": {
                    "executable": str(executable),
                    "startup_grace_seconds": 0,
                    "launch_args": ["-ResX=320", "-ResY=180"],
                },
            }
        )
        commands = []

        def spawn(args, **_kwargs):
            commands.append(args)
            return FakeProcess()

        runtime = LocalLoadNodeRuntime(root / "artifacts", definition, spawn=spawn)
        runtime.set_target(2)
        self.assertEqual(len(commands), 2)
        self.assertIn("-nullrhi", commands[0])
        self.assertIn("-LoadBotMode=true", commands[0])
        self.assertIn("127.0.0.1:7777", commands[0])
        runtime.stop_all()
        self.assertFalse(any(bot.active for bot in runtime.bots))

    def test_api_creates_scenario_and_dry_run(self) -> None:
        app = FastAPI()
        app.include_router(create_load_testing_router(self.service))
        client = TestClient(app)
        definition = scenario_payload()
        validated = client.post("/api/load-testing/scenarios/validate", json=definition)
        self.assertEqual(validated.status_code, 200)
        created = client.post(
            "/api/load-testing/scenarios", json={"definition": definition}
        )
        self.assertEqual(created.status_code, 201)
        run = client.post(
            "/api/load-testing/runs",
            json={"scenario_id": created.json()["id"], "execute": False},
        )
        self.assertEqual(run.status_code, 202)
        self.assertEqual(run.json()["status"], "planned")

    def test_headless_bot_uses_replay_bridge_to_confirm_player_behavior(self) -> None:
        root = Path(self.temp.name)
        executable = root / "LyraClient.exe"
        executable.touch()
        definition = LoadScenarioDefinition.model_validate(
            {
                **scenario_payload("unreal_headless"),
                "runtime": {"executable": str(executable), "startup_grace_seconds": 0},
            }
        )
        bridge = FakeReplayBridge()
        runtime = LocalLoadNodeRuntime(
            root / "bridge-artifacts",
            definition,
            spawn=lambda *_args, **_kwargs: FakeProcess(),
            bridge=bridge,
            bridge_ws_url="ws://127.0.0.1:18080/api/replay-bridge/ws",
        )
        runtime.set_target(1)
        self.assertEqual(runtime.sample(1).active_users, 0)
        sample = runtime.sample(1)
        self.assertEqual(sample.active_users, 1)
        self.assertEqual(sample.success_count, 1)
        self.assertEqual(sample.node_metrics["behavior_bot_count"], 1)
        sequence = json.loads(bridge.sent[0][1]["options"]["sequence_json"])
        self.assertGreater(len(sequence["actions"]), 0)
        runtime.stop_all()

    def test_behavior_repeat_is_preserved_in_replay_sequence(self) -> None:
        root = Path(self.temp.name)
        definition_payload = scenario_payload("unreal_headless")
        definition_payload["actors"] = [
            {
                "name": "player",
                "weight": 100,
                "behavior": [
                    {"action": "random_move", "duration_seconds": 0.2, "repeat": 3},
                    {"action": "fire_burst", "repeat": 2},
                ],
            }
        ]
        definition_payload["phases"] = [
            {"name": "single", "target_users": 1, "duration_seconds": 1}
        ]
        definition_payload["safety"]["maximum_users"] = 1
        definition = LoadScenarioDefinition.model_validate(definition_payload)
        runtime = LocalLoadNodeRuntime(root / "repeat-artifacts", definition)
        sequence = runtime._behavior_sequence("bot-00001")
        base_actions = [action for action in sequence["actions"] if action["game_time_sec"] < 1.1]
        move_actions = [action for action in base_actions if action["type"] == "2"]
        fire_actions = [action for action in sequence["actions"] if action["type"] == "5"]
        self.assertEqual(len(move_actions), 3)
        self.assertGreaterEqual(len(fire_actions), 4)

    def test_seeded_bot_behavior_is_reproducible_but_varies_by_bot(self) -> None:
        definition_payload = scenario_payload("unreal_headless")
        definition_payload["actors"] = [
            {
                "name": "combat",
                "weight": 100,
                "behavior": [
                    {"action": "random_move", "duration_seconds": 0.25, "repeat": 2},
                    {"action": "fire_burst", "repeat": 2},
                ],
            }
        ]
        definition_payload["behavior_mode"] = "scripted_combat"
        definition = LoadScenarioDefinition.model_validate(definition_payload)
        runtime = LocalLoadNodeRuntime(Path(self.temp.name) / "seeded", definition)
        first = runtime._behavior_sequence("bot-00001")
        repeated = runtime._behavior_sequence("bot-00001")
        second_bot = runtime._behavior_sequence("bot-00002")
        self.assertEqual(first, repeated)
        self.assertNotEqual(first["actions"], second_bot["actions"])
        self.assertTrue(any(action["type"] == "3" for action in first["actions"]))

    def test_mixed_actor_weights_are_fair_for_small_bot_counts(self) -> None:
        payload = scenario_payload("unreal_headless")
        payload["behavior_mode"] = "mixed"
        payload["actors"] = [
            {
                "name": "movement",
                "weight": 50,
                "behavior": [{"action": "random_move", "duration_seconds": 1}],
            },
            {
                "name": "combat",
                "weight": 50,
                "behavior": [{"action": "autonomous_combat"}],
            },
        ]
        definition = LoadScenarioDefinition.model_validate(payload)
        runtime = LocalLoadNodeRuntime(Path(self.temp.name) / "weighted", definition)
        assignments = [runtime._actor_for_bot(f"bot-{index:05d}").name for index in range(1, 17)]
        self.assertEqual(assignments.count("movement"), 8)
        self.assertEqual(assignments.count("combat"), 8)

    def test_autonomous_combat_uses_client_state_machine_evidence(self) -> None:
        root = Path(self.temp.name)
        executable = root / "LyraClient.exe"
        executable.touch()
        payload = scenario_payload("unreal_headless")
        payload["behavior_mode"] = "autonomous_combat"
        payload["actors"] = [
            {
                "name": "combat",
                "weight": 100,
                "behavior": [
                    {"action": "connect", "timeout_seconds": 17},
                    {
                        "action": "autonomous_combat",
                        "parameters": {
                            "preferred_combat_distance": 1200,
                            "fire_interval_seconds": 0.4,
                        },
                    },
                ],
            }
        ]
        payload["runtime"] = {"executable": str(executable), "startup_grace_seconds": 0}
        definition = LoadScenarioDefinition.model_validate(payload)
        bridge = FakeAutonomousReplayBridge()
        runtime = LocalLoadNodeRuntime(
            root / "autonomous-artifacts",
            definition,
            spawn=lambda *_args, **_kwargs: FakeProcess(),
            bridge=bridge,
            bridge_ws_url="ws://127.0.0.1:18080/api/replay-bridge/ws",
        )
        runtime.set_target(1)
        self.assertEqual(runtime.sample(1).active_users, 0)
        sample = runtime.sample(1)
        self.assertEqual(sample.active_users, 1)
        # Fire input is the action. Ammo, damage, and elimination events are
        # correlated evidence and must not inflate the action throughput.
        self.assertEqual(sample.success_count, 1)
        self.assertEqual(sample.node_metrics["autonomous_behavior_bot_count"], 1)
        self.assertEqual(sample.node_metrics["autonomous_fire_input_count"], 1)
        self.assertEqual(sample.node_metrics["confirmed_shot_count"], 1)
        self.assertEqual(sample.node_metrics["target_damage_observed_count"], 1)
        self.assertEqual(sample.node_metrics["target_elimination_observed_count"], 1)
        command = bridge.sent[0][1]
        self.assertEqual(command["action"], "start_load_bot")
        self.assertEqual(command["options"]["ready_timeout_seconds"], 17)
        self.assertEqual(command["options"]["preferred_combat_distance"], 1200)
        runtime.stop_all()

    def test_runtime_failure_settles_current_and_future_phases(self) -> None:
        root = Path(self.temp.name)
        service = LoadTestingService(
            self.database,
            self.queue,
            root / "load-runs-failing",
            runtime_factory=lambda *_args: FakeFailingRuntime(),
            sleep=lambda _seconds: None,
        )
        definition = LoadScenarioDefinition.model_validate(scenario_payload("unreal_headless"))
        scenario = service.create_scenario(LoadScenarioCreate(definition=definition))
        run = service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        job = self.queue.claim("failure-worker", {"load_test_run"})
        context = ExecutionContext(self.queue, job["id"], "failure-worker")
        with self.assertRaisesRegex(RuntimeError, "synthetic BotClient failure"):
            service.execute_job(job["payload"], context)
        failed = service.get_run(run["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["phases"][0]["status"], "failed")
        self.assertTrue(all(phase["status"] == "canceled" for phase in failed["phases"][1:]))

    def test_slo_limit_is_a_completed_experiment_not_infrastructure_failure(self) -> None:
        root = Path(self.temp.name)
        service = LoadTestingService(
            self.database,
            self.queue,
            root / "load-runs-slow",
            runtime_factory=lambda *_args: FakeSlowRuntime(),
            sleep=lambda _seconds: None,
        )
        definition = LoadScenarioDefinition.model_validate(scenario_payload("unreal_headless"))
        scenario = service.create_scenario(LoadScenarioCreate(definition=definition))
        run = service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        job = self.queue.claim("slow-worker", {"load_test_run"})
        context = ExecutionContext(self.queue, job["id"], "slow-worker")
        report = service.execute_job(job["payload"], context)
        completed = service.get_run(run["id"])
        self.assertEqual(completed["status"], "completed")
        self.assertFalse(report["passed"])
        self.assertEqual(report["limit_capacity"], 2)

    def test_capacity_limit_keeps_official_safe_capacity_with_confidence(self) -> None:
        root = Path(self.temp.name)
        service = LoadTestingService(
            self.database,
            self.queue,
            root / "load-runs-limit",
            runtime_factory=lambda *_args: FakeCapacityLimitRuntime(),
            sleep=lambda _seconds: None,
            server_metrics_provider=lambda *_args: {"cpu_percent": 50, "tick_ms": 10},
        )
        definition = LoadScenarioDefinition.model_validate(scenario_payload("unreal_headless"))
        scenario = service.create_scenario(LoadScenarioCreate(definition=definition))
        service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        job = self.queue.claim("limit-worker", {"load_test_run"})
        context = ExecutionContext(self.queue, job["id"], "limit-worker")
        report = service.execute_job(job["payload"], context)
        self.assertTrue(report["official"])
        self.assertEqual(report["safe_capacity"], 2)
        self.assertEqual(report["limit_capacity"], 4)
        self.assertEqual(report["confidence"], "high")
        self.assertFalse(report["passed"])

    def test_official_local_run_fails_fast_without_client_or_replay_bridge(self) -> None:
        scenario = self.create_scenario("unreal_headless")
        with self.assertRaisesRegex(ValueError, "BotClient executable"):
            self.service.create_run(LoadRunCreate(scenario_id=scenario["id"]))

    def test_reconcile_converges_domain_after_worker_job_failure(self) -> None:
        scenario = self.create_scenario()
        run = self.service.create_run(LoadRunCreate(scenario_id=scenario["id"]))
        job = self.queue.claim("lost-worker", {"load_test_run"})
        self.queue.fail(job["id"], "lost-worker", "worker crashed")
        self.assertEqual(self.service.reconcile_execution_jobs(), 1)
        failed = self.service.get_run(run["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertTrue(all(phase["status"] == "canceled" for phase in failed["phases"]))

    def test_reserved_bot_runtime_arguments_are_rejected(self) -> None:
        payload = scenario_payload("unreal_headless")
        payload["runtime"] = {"launch_args": ["-ReplayBridgeDeviceId=collision"]}
        definition = LoadScenarioDefinition.model_validate(payload)
        with self.assertRaisesRegex(ValueError, "managed by the platform"):
            self.service.validate_scenario(definition)


class LoadTestingFrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        frontend = Path(__file__).resolve().parents[2] / "frontend"
        cls.html = (frontend / "index.html").read_text(encoding="utf-8")
        cls.javascript = (frontend / "app.js").read_text(encoding="utf-8")

    def test_load_map_uses_project_map_selector(self) -> None:
        self.assertIn('<select id="loadTestMap"', self.html)
        self.assertNotIn('<input id="loadTestMap"', self.html)
        self.assertIn("els.loadTestMap.innerHTML = options", self.javascript)

    def test_room_mode_exposes_editable_managed_topology_with_lyra_cap(self) -> None:
        self.assertIn('<select id="loadTestTopologyMode"', self.html)
        self.assertIn('<input id="loadTestRoomCount" type="number" min="1" max="32"', self.html)
        self.assertIn('<input id="loadTestRoomLimit" type="number" min="1" max="16" value="16" readonly', self.html)
        self.assertIn("roomCount * 16", self.javascript)
        self.assertIn("max_players_per_room: 16", self.javascript)

    def test_seed_is_editable_in_both_room_modes(self) -> None:
        seed = '<input id="loadTestSeed" type="number" min="0" max="2147483647" value="1001" required />'
        self.assertEqual(self.html.count(seed), 1)
        common_position = self.html.index(seed)
        managed_position = self.html.index('id="loadTestManagedFields"')
        self.assertLess(common_position, managed_position)

    def test_pressure_process_uses_visual_rows_and_explains_ramp_semantics(self) -> None:
        self.assertIn('id="loadTestPhaseRows"', self.html)
        self.assertIn('id="loadTestAddPhase"', self.html)
        self.assertIn("阶段持续时间内，Bot 数量", self.html)
        self.assertNotIn('id="loadTestPhases"', self.html)
        self.assertIn('querySelectorAll("[data-load-phase]")', self.javascript)

    def test_frontend_exposes_autonomous_network_combat_parameters(self) -> None:
        self.assertIn('<option value="autonomous_combat">', self.html)
        self.assertIn('id="loadTestCombatDistance"', self.html)
        self.assertIn('id="loadTestFireInterval"', self.html)
        self.assertIn('action: "autonomous_combat"', self.javascript)


if __name__ == "__main__":
    unittest.main()
