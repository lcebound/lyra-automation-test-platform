from __future__ import annotations

import json
import math
import os
import socket
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.database import Database
from app.services.execution_queue import ExecutionCancelled, ExecutionContext, PersistentExecutionQueue
from app.services.load_testing.capacity import build_capacity_report, evaluate_phase
from app.services.load_testing.metrics import LatencyHistogram, aggregate_metric_windows
from app.services.load_testing.runtime import LocalLoadNodeRuntime
from app.services.load_testing.rooms import LocalRoomServerManager, MultiRoomLoadNodeRuntime
from app.services.load_testing.scenario_compiler import compile_scenario
from app.services.load_testing.schemas import (
    LoadMetricBatch,
    LoadNodeHeartbeat,
    LoadNodeRegister,
    LoadRunCreate,
    LoadScenarioCreate,
    LoadScenarioDefinition,
    LoadShardComplete,
)
from app.storage.schema import (
    load_metric_windows,
    load_nodes,
    load_test_phases,
    load_test_runs,
    load_test_scenarios,
    load_test_shards,
)


class LoadTestingService:
    TERMINAL_STATUSES = {"completed", "passed", "failed", "canceled"}
    LOCAL_NODE_ID = "local-load-node"

    def __init__(
        self,
        database: Database,
        queue: PersistentExecutionQueue,
        artifact_root: Path,
        *,
        default_client_executable: Path | None = None,
        default_server_executable: Path | None = None,
        runtime_factory: Callable[[Path, LoadScenarioDefinition], LocalLoadNodeRuntime] | None = None,
        room_manager_factory: Callable[[Path, LoadScenarioDefinition], LocalRoomServerManager]
        | None = None,
        sleep: Callable[[float], None] = time.sleep,
        replay_bridge_hub: Any = None,
        bridge_ws_url: str = "",
        server_metrics_provider: Callable[[str, str], dict[str, Any]] | None = None,
    ) -> None:
        self.database = database
        self.queue = queue
        self.artifact_root = artifact_root
        self.default_client_executable = default_client_executable
        self.default_server_executable = default_server_executable
        self.runtime_factory = runtime_factory
        self.room_manager_factory = room_manager_factory
        self.sleep = sleep
        self.replay_bridge_hub = replay_bridge_hub
        self.bridge_ws_url = bridge_ws_url
        self.server_metrics_provider = server_metrics_provider
        self.hard_max_bots = max(1, min(int(os.getenv("LYRA_LOAD_MAX_BOTS", "128")), 100000))
        self.node_stale_seconds = max(
            5, min(int(os.getenv("LYRA_LOAD_NODE_STALE_SECONDS", "30")), 3600)
        )
        self.database.initialize_schema()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def validate_scenario(self, definition: LoadScenarioDefinition) -> dict[str, Any]:
        compiled = compile_scenario(definition)
        if compiled["peak_users"] > self.hard_max_bots:
            raise ValueError(
                f"Peak users {compiled['peak_users']} exceeds platform hard limit {self.hard_max_bots}"
            )
        executable = definition.runtime.executable.strip()
        if any(ord(character) < 32 for character in definition.target.server_address):
            raise ValueError("Server address cannot contain control characters")
        reserved_arguments = (
            "-abslog=",
            "-loadbotid=",
            "-loadbotmode=",
            "-loadbotscenario=",
            "-replaybridgedeviceid=",
            "-lyratestagentorchestratorws=",
            "-fixedseed=",
        )
        for argument in definition.runtime.launch_args:
            lowered = argument.strip().lower()
            if any(ord(character) < 32 for character in argument):
                raise ValueError("BotClient launch arguments cannot contain control characters")
            if lowered.startswith(reserved_arguments):
                raise ValueError(f"BotClient launch argument is managed by the platform: {argument}")
        server_reserved_arguments = (
            "-port=",
            "-abslog=",
            "-replaybridgedeviceid=",
            "-lyratestagentorchestratorws=",
        )
        for argument in definition.topology.server_launch_args:
            lowered = argument.strip().lower()
            if any(ord(character) < 32 for character in argument):
                raise ValueError("Dedicated-server launch arguments cannot contain control characters")
            if lowered.startswith(server_reserved_arguments):
                raise ValueError(f"Dedicated-server launch argument is managed by the platform: {argument}")
        warnings: list[str] = []
        if definition.executor == "unreal_headless":
            resolved = Path(executable) if executable else self.default_client_executable
            if resolved is None or not resolved.is_file():
                warnings.append(f"BotClient executable is not available yet: {resolved or executable}")
        if definition.topology.launch_local_servers:
            server_configured = definition.topology.server_executable.strip()
            server_resolved = (
                Path(server_configured) if server_configured else self.default_server_executable
            )
            if server_resolved is None or not server_resolved.is_file():
                warnings.append(
                    f"Dedicated-server executable is not available yet: "
                    f"{server_resolved or server_configured}"
                )
            if not definition.target.map_name.strip():
                raise ValueError("map_name is required for platform-managed local rooms")
        return {
            "valid": True,
            "compiled": compiled,
            "platform_max_bots": self.hard_max_bots,
            "warnings": warnings,
        }

    def create_scenario(self, request: LoadScenarioCreate) -> dict[str, Any]:
        definition = request.definition
        self.validate_scenario(definition)
        compiled = compile_scenario(definition)
        now = self._now()
        scenario_id = str(uuid.uuid4())
        with self.database.engine.begin() as connection:
            latest = connection.execute(
                select(func.max(load_test_scenarios.c.version)).where(
                    load_test_scenarios.c.name == definition.name
                )
            ).scalar()
            version = int(latest or 0) + 1
            connection.execute(
                load_test_scenarios.insert().values(
                    id=scenario_id,
                    name=definition.name,
                    description=definition.description,
                    version=version,
                    executor=definition.executor,
                    definition=json.dumps(compiled["definition"], ensure_ascii=False),
                    digest=compiled["digest"],
                    enabled=1,
                    created_at=now,
                    updated_at=now,
                )
            )
        scenario = self.get_scenario(scenario_id)
        assert scenario is not None
        return scenario

    def get_scenario(self, scenario_id: str) -> dict[str, Any] | None:
        with self.database.engine.connect() as connection:
            row = connection.execute(
                select(load_test_scenarios).where(load_test_scenarios.c.id == scenario_id)
            ).mappings().first()
        return self._decode_scenario(row) if row else None

    def list_scenarios(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(load_test_scenarios)
                .order_by(load_test_scenarios.c.updated_at.desc())
                .limit(max(1, min(limit, 200)))
            ).mappings().all()
        return [self._decode_scenario(row) for row in rows]

    def preview_run(self, scenario_id: str) -> dict[str, Any]:
        scenario = self.get_scenario(scenario_id)
        if scenario is None:
            raise KeyError(f"Load scenario not found: {scenario_id}")
        definition = LoadScenarioDefinition.model_validate(scenario["definition"])
        compiled = compile_scenario(definition)
        if compiled["peak_users"] > self.hard_max_bots:
            raise ValueError(
                f"Peak users {compiled['peak_users']} exceeds platform hard limit {self.hard_max_bots}"
            )
        return {
            "scenario_id": scenario_id,
            "scenario_version": scenario["version"],
            "executor": definition.executor,
            "execution_source": "simulated" if definition.executor == "simulated" else "real",
            "peak_users": compiled["peak_users"],
            "total_duration_seconds": compiled["total_duration_seconds"],
            "behavior_mode": definition.behavior_mode,
            "topology": {
                **definition.topology.model_dump(mode="json"),
                "headless_capacity_per_room": definition.topology.headless_capacity_per_room,
                "total_headless_capacity": definition.topology.total_headless_capacity,
            },
            "phases": compiled["definition"]["phases"],
            "warnings": self.validate_scenario(definition)["warnings"],
        }

    def create_run(self, request: LoadRunCreate) -> dict[str, Any]:
        scenario = self.get_scenario(request.scenario_id)
        if scenario is None:
            raise KeyError(f"Load scenario not found: {request.scenario_id}")
        if not scenario["enabled"]:
            raise ValueError("Load scenario is disabled")
        definition = LoadScenarioDefinition.model_validate(scenario["definition"])
        compiled = compile_scenario(definition)
        compiled["dispatch_mode"] = request.dispatch_mode
        if request.dispatch_mode == "remote_auto":
            if definition.topology.launch_local_servers:
                raise ValueError("Platform-managed local rooms cannot use remote_auto dispatch")
            self._select_remote_nodes(definition, compiled["peak_users"])
        elif request.execute and definition.executor == "unreal_headless" and self.runtime_factory is None:
            executable = definition.runtime.executable.strip()
            resolved = Path(executable) if executable else self.default_client_executable
            if resolved is None or not resolved.is_file():
                raise ValueError(f"Windows BotClient executable does not exist: {resolved or executable}")
            if self.replay_bridge_hub is None or not self.bridge_ws_url:
                raise ValueError("ReplayBridge is required for an official Headless Bot load test")
        if (
            request.execute
            and definition.topology.launch_local_servers
            and self.room_manager_factory is None
        ):
            configured = definition.topology.server_executable.strip()
            resolved = Path(configured) if configured else self.default_server_executable
            if resolved is None or not resolved.is_file():
                raise ValueError(
                    f"Windows dedicated-server executable does not exist: {resolved or configured}"
                )
        if compiled["peak_users"] > self.hard_max_bots:
            raise ValueError(
                f"Peak users {compiled['peak_users']} exceeds platform hard limit {self.hard_max_bots}"
            )
        run_id = str(uuid.uuid4())
        artifact_dir = self.artifact_root / run_id
        now = self._now()
        execution_source = "simulated" if definition.executor == "simulated" else "real"
        initial_status = "planned" if not request.execute else "queued"
        with self.database.engine.begin() as connection:
            connection.execute(
                load_test_runs.insert().values(
                    id=run_id,
                    scenario_id=scenario["id"],
                    job_id="",
                    status=initial_status,
                    execution_source=execution_source,
                    target_address=definition.target.server_address,
                    config_snapshot=json.dumps(compiled, ensure_ascii=False),
                    artifact_dir=str(artifact_dir),
                    summary="{}",
                    error="",
                    cancel_requested=0,
                    created_at=now,
                    started_at=None,
                    finished_at=None,
                )
            )
            for phase in compiled["definition"]["phases"]:
                connection.execute(
                    load_test_phases.insert().values(
                        id=str(uuid.uuid4()),
                        run_id=run_id,
                        sequence_number=phase["sequence_number"],
                        name=phase["name"],
                        start_users=phase["start_users"],
                        target_users=phase["target_users"],
                        duration_seconds=phase["duration_seconds"],
                        status="planned" if not request.execute else "queued",
                        metrics="{}",
                        evaluation="{}",
                        started_at=None,
                        finished_at=None,
                    )
                )
        if request.execute:
            resources = []
            if definition.topology.launch_local_servers:
                resources.extend(
                    (
                        "windows_server",
                        f"{definition.topology.server_host}:{definition.topology.base_port + index}",
                    )
                    for index in range(definition.topology.room_count)
                )
            elif definition.executor == "unreal_headless":
                resources.append(("windows_server", definition.target.server_address))
            try:
                job = self.queue.enqueue(
                    "load_test_run",
                    {"run_id": run_id},
                    job_key=f"load-test-run:{run_id}",
                    target_platform="load_node",
                    target_id=self.LOCAL_NODE_ID,
                    priority=request.priority,
                    max_attempts=1,
                    required_resources=resources,
                )
            except Exception as exc:
                error = f"Failed to enqueue load test: {type(exc).__name__}: {exc}"
                self._update_run(
                    run_id,
                    status="failed",
                    error=error,
                    finished_at=self._now(),
                )
                self._settle_unfinished_phases(run_id, "failed", "canceled", error)
                raise
            self._update_run(run_id, job_id=job["id"])
        run = self.get_run(run_id)
        assert run is not None
        return run

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.database.engine.connect() as connection:
            row = connection.execute(
                select(load_test_runs).where(load_test_runs.c.id == run_id)
            ).mappings().first()
            if row is None:
                return None
            phases = connection.execute(
                select(load_test_phases)
                .where(load_test_phases.c.run_id == run_id)
                .order_by(load_test_phases.c.sequence_number)
            ).mappings().all()
        result = self._decode_run(row)
        result["phases"] = [self._decode_phase(item) for item in phases]
        return result

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(load_test_runs)
                .order_by(load_test_runs.c.created_at.desc())
                .limit(max(1, min(limit, 200)))
            ).mappings().all()
        output = []
        for row in rows:
            run = self.get_run(str(row["id"]))
            if run is not None:
                output.append(run)
        return output

    def request_cancel(self, run_id: str) -> dict[str, Any] | None:
        run = self.get_run(run_id)
        if run is None or run["status"] in self.TERMINAL_STATUSES:
            return run
        if run.get("job_id"):
            self.queue.request_cancel(run["job_id"])
        status = "canceled" if run["status"] in {"queued", "planned"} else run["status"]
        fields: dict[str, Any] = {"cancel_requested": 1, "status": status}
        if status == "canceled":
            fields["finished_at"] = self._now()
        self._update_run(run_id, **fields)
        if status == "canceled":
            self._settle_unfinished_phases(run_id, "canceled", "canceled", "Canceled before execution")
        return self.get_run(run_id)

    def execute_job(self, payload: dict[str, Any], context: ExecutionContext) -> dict[str, Any]:
        run_id = str(payload["run_id"])
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(f"Load run not found: {run_id}")
        self._update_run(run_id, status="running", started_at=self._now(), error="")
        runtime: LocalLoadNodeRuntime | MultiRoomLoadNodeRuntime | None = None
        room_manager: LocalRoomServerManager | None = None
        shard: dict[str, Any] | None = None
        phase_results: list[dict[str, Any]] = []
        sequence = 0
        consecutive_bad_windows = 0
        try:
            compiled = run["config_snapshot"]
            definition = LoadScenarioDefinition.model_validate(compiled["definition"])
            artifact_dir = Path(run["artifact_dir"])
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / "scenario.snapshot.json").write_text(
                json.dumps(compiled, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if compiled.get("dispatch_mode") == "remote_auto":
                return self._execute_remote_job(
                    run_id, run, definition, compiled, artifact_dir, context
                )
            if definition.topology.launch_local_servers:
                room_manager = (
                    self.room_manager_factory(artifact_dir, definition)
                    if self.room_manager_factory
                    else LocalRoomServerManager(
                        artifact_dir,
                        definition,
                        default_server_executable=self.default_server_executable,
                        bridge=self.replay_bridge_hub,
                        bridge_ws_url=self.bridge_ws_url,
                    )
                )
                rooms = room_manager.start_all(context.raise_if_cancelled)
                runtime = MultiRoomLoadNodeRuntime(
                    artifact_dir,
                    definition,
                    [room.address for room in rooms],
                    default_client_executable=self.default_client_executable,
                    bridge=self.replay_bridge_hub,
                    bridge_ws_url=self.bridge_ws_url,
                )
            else:
                runtime = (
                    self.runtime_factory(artifact_dir, definition)
                    if self.runtime_factory
                    else LocalLoadNodeRuntime(
                        artifact_dir,
                        definition,
                        default_client_executable=self.default_client_executable,
                        bridge=self.replay_bridge_hub,
                        bridge_ws_url=self.bridge_ws_url,
                    )
                )
            node = self._ensure_local_node(definition)
            shard = self._ensure_local_shard(run_id, node["id"], compiled["peak_users"])
            self._update_shard(
                shard["id"], status="running", started_at=self._now(), heartbeat_at=self._now()
            )
            for phase in run["phases"]:
                context.raise_if_cancelled()
                phase_id = phase["id"]
                self._update_phase(phase_id, status="running", started_at=self._now())
                windows: list[dict[str, Any]] = []
                interval = definition.safety.sample_interval_seconds
                window_count = max(1, math.ceil(phase["duration_seconds"] / interval))
                for window_index in range(window_count):
                    context.raise_if_cancelled()
                    fraction = (window_index + 1) / window_count
                    desired = round(
                        phase["start_users"]
                        + (phase["target_users"] - phase["start_users"]) * fraction
                    )
                    runtime.set_target(desired)
                    started_at = self._now()
                    window_duration = min(
                        interval,
                        max(0.0, phase["duration_seconds"] - window_index * interval),
                    )
                    self.sleep(window_duration)
                    context.raise_if_cancelled()
                    sample = runtime.sample(desired)
                    histogram = LatencyHistogram()
                    for latency in sample.latencies_ms:
                        histogram.observe(latency)
                    window = {
                        "phase_name": phase["name"],
                        "window_started_at": started_at,
                        "window_seconds": window_duration,
                        "target_users": sample.target_users,
                        "active_users": sample.active_users,
                        "started_users": sample.started_users,
                        "stopped_users": sample.stopped_users,
                        "success_count": sample.success_count,
                        "failure_count": sample.failure_count,
                        "latency_histogram": histogram.as_dict(),
                        "node_metrics": sample.node_metrics,
                        "server_metrics": self._server_metrics(
                            run_id,
                            phase["name"],
                            room_manager.describe() if room_manager is not None else None,
                        ),
                    }
                    self._insert_metric_window(run_id, shard["id"], sequence, window)
                    sequence += 1
                    windows.append(window)
                    bot_total = sample.active_users + sample.failure_count
                    error_rate = sample.failure_count / bot_total if bot_total else 0.0
                    if error_rate >= definition.safety.abort_error_rate:
                        consecutive_bad_windows += 1
                    else:
                        consecutive_bad_windows = 0
                    if consecutive_bad_windows >= definition.safety.abort_consecutive_windows:
                        raise RuntimeError(
                            f"Safety abort: error rate exceeded {definition.safety.abort_error_rate:.1%} "
                            f"for {consecutive_bad_windows} consecutive windows"
                        )
                    self._update_shard(shard["id"], last_sequence=sequence - 1, heartbeat_at=self._now())
                metrics = aggregate_metric_windows(windows)
                evaluation = evaluate_phase(metrics, definition)
                self._update_phase(
                    phase_id,
                    status="passed" if evaluation["passed"] else "failed",
                    metrics=json.dumps(metrics, ensure_ascii=False),
                    evaluation=json.dumps(evaluation, ensure_ascii=False),
                    finished_at=self._now(),
                )
                phase_results.append(
                    {"name": phase["name"], "target_users": phase["target_users"], "metrics": metrics, "evaluation": evaluation}
                )
            execution_source = runtime.execution_source
            runtime.stop_all()
            runtime = None
            room_details = room_manager.describe() if room_manager is not None else []
            if room_manager is not None:
                room_manager.stop_all()
                room_manager = None
            report = build_capacity_report(
                definition,
                phase_results,
                execution_source=execution_source,
            )
            report["rooms"] = room_details
            (artifact_dir / "capacity-report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self._update_shard(
                shard["id"], status="completed", result=json.dumps(report, ensure_ascii=False), finished_at=self._now()
            )
            self._update_run(
                run_id,
                status="completed",
                summary=json.dumps(report, ensure_ascii=False),
                finished_at=self._now(),
            )
            return report
        except ExecutionCancelled:
            if shard is not None:
                self._update_shard(shard["id"], status="canceled", finished_at=self._now())
            self._settle_active_shards(run_id, "canceled", "Execution canceled")
            self._settle_unfinished_phases(run_id, "canceled", "canceled", "Execution canceled")
            self._update_run(run_id, status="canceled", cancel_requested=1, finished_at=self._now())
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if shard is not None:
                self._update_shard(shard["id"], status="failed", error=error, finished_at=self._now())
            self._settle_active_shards(run_id, "failed", error)
            self._settle_unfinished_phases(run_id, "failed", "canceled", error)
            self._update_run(run_id, status="failed", error=error, finished_at=self._now())
            raise
        finally:
            if runtime is not None:
                try:
                    runtime.stop_all()
                except Exception:
                    # Preserve the original cancellation/failure. A successful run performs
                    # cleanup before report finalization, where cleanup errors remain fatal.
                    pass
            if room_manager is not None:
                try:
                    room_manager.stop_all()
                except Exception:
                    pass

    def register_node(self, request: LoadNodeRegister) -> dict[str, Any]:
        if request.max_bots > self.hard_max_bots:
            raise ValueError(
                f"LoadNode max_bots {request.max_bots} exceeds platform hard limit {self.hard_max_bots}"
            )
        now = self._now()
        values = {
            "name": request.name,
            "host": request.host,
            "status": "ready",
            "agent_version": request.agent_version,
            "max_bots": request.max_bots,
            "capabilities": json.dumps(request.capabilities, ensure_ascii=False),
            "metadata": json.dumps(request.metadata, ensure_ascii=False),
            "heartbeat_at": now,
            "updated_at": now,
        }
        with self.database.engine.begin() as connection:
            existing = connection.execute(
                select(load_nodes.c.id).where(load_nodes.c.id == request.node_id)
            ).first()
            if existing:
                connection.execute(load_nodes.update().where(load_nodes.c.id == request.node_id).values(**values))
            else:
                connection.execute(load_nodes.insert().values(id=request.node_id, registered_at=now, **values))
        node = self.get_node(request.node_id)
        assert node is not None
        return node

    def heartbeat_node(self, node_id: str, request: LoadNodeHeartbeat) -> dict[str, Any] | None:
        now = self._now()
        with self.database.engine.begin() as connection:
            row = connection.execute(select(load_nodes).where(load_nodes.c.id == node_id)).mappings().first()
            if row is None:
                return None
            if request.active_bots > int(row["max_bots"]):
                raise ValueError(
                    f"LoadNode active_bots {request.active_bots} exceeds registered max_bots {row['max_bots']}"
                )
            metadata = self._json(row.get("metadata"))
            metadata["runtime"] = request.model_dump(mode="json")
            connection.execute(
                load_nodes.update().where(load_nodes.c.id == node_id).values(
                    status=request.status,
                    metadata=json.dumps(metadata, ensure_ascii=False),
                    heartbeat_at=now,
                    updated_at=now,
                )
            )
        return self.get_node(node_id)

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        with self.database.engine.connect() as connection:
            row = connection.execute(select(load_nodes).where(load_nodes.c.id == node_id)).mappings().first()
        return self._with_node_health(self._decode_node(row)) if row else None

    def list_nodes(self) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(select(load_nodes).order_by(load_nodes.c.name)).mappings().all()
        return [self._with_node_health(self._decode_node(row)) for row in rows]

    def list_node_assignments(self, node_id: str) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(load_test_shards, load_test_runs.c.config_snapshot)
                .join(load_test_runs, load_test_shards.c.run_id == load_test_runs.c.id)
                .where(load_test_shards.c.node_id == node_id)
                .where(load_test_shards.c.status == "assigned")
                .order_by(load_test_shards.c.assigned_at)
            ).mappings().all()
        assignments = [self._decode_shard(row) for row in rows]
        for assignment in assignments:
            assignment["config_snapshot"] = self._shard_snapshot(assignment)
            assignment["bridge_ws_url"] = self.bridge_ws_url
        return assignments

    def start_shard(self, run_id: str, shard_id: str, assignment_token: str) -> dict[str, Any]:
        shard = self._get_shard(shard_id)
        if shard is None or shard["run_id"] != run_id:
            raise KeyError("Load shard not found")
        if shard["assignment_token"] != assignment_token:
            raise PermissionError("Invalid load shard assignment token")
        if shard["status"] == "assigned":
            self._update_shard(
                shard_id, status="running", started_at=self._now(), heartbeat_at=self._now()
            )
        started = self._get_shard(shard_id)
        assert started is not None
        return started

    def ingest_metric(self, run_id: str, shard_id: str, batch: LoadMetricBatch) -> dict[str, Any]:
        shard = self._get_shard(shard_id)
        if shard is None or shard["run_id"] != run_id:
            raise KeyError("Load shard not found")
        if shard["assignment_token"] != batch.assignment_token:
            raise PermissionError("Invalid load shard assignment token")
        if shard["status"] != "running":
            raise ValueError(f"Load shard is not running: {shard['status']}")
        last_sequence = shard.get("last_sequence")
        expected_sequence = int(last_sequence if last_sequence is not None else -1) + 1
        if batch.sequence_number < expected_sequence:
            with self.database.engine.connect() as connection:
                existing = connection.execute(
                    select(load_metric_windows.c.id).where(
                        load_metric_windows.c.shard_id == shard_id,
                        load_metric_windows.c.sequence_number == batch.sequence_number,
                    )
                ).first()
            if existing:
                return {"accepted": True, "duplicate": True, "sequence_number": batch.sequence_number}
        if batch.sequence_number != expected_sequence:
            raise ValueError(
                f"Metric sequence {batch.sequence_number} is out of order; expected {expected_sequence}"
            )
        duplicate = False
        try:
            self._insert_metric_window(run_id, shard_id, batch.sequence_number, batch.model_dump(mode="json"))
        except IntegrityError:
            duplicate = True
        if not duplicate:
            self._update_shard(shard_id, last_sequence=batch.sequence_number, heartbeat_at=self._now())
        return {"accepted": True, "duplicate": duplicate, "sequence_number": batch.sequence_number}

    def complete_shard(self, run_id: str, shard_id: str, payload: LoadShardComplete) -> dict[str, Any]:
        shard = self._get_shard(shard_id)
        if shard is None or shard["run_id"] != run_id:
            raise KeyError("Load shard not found")
        if shard["assignment_token"] != payload.assignment_token:
            raise PermissionError("Invalid load shard assignment token")
        if shard["status"] in {"completed", "failed", "canceled"}:
            if shard["status"] == payload.status:
                return shard
            raise ValueError(f"Load shard is already terminal: {shard['status']}")
        if shard["status"] != "running":
            raise ValueError(f"Load shard is not running: {shard['status']}")
        self._update_shard(
            shard_id,
            status=payload.status,
            result=json.dumps(payload.result, ensure_ascii=False),
            error=payload.error,
            finished_at=self._now(),
        )
        completed = self._get_shard(shard_id)
        assert completed is not None
        return completed

    def metric_windows(self, run_id: str, limit: int = 1000) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(load_metric_windows)
                .where(load_metric_windows.c.run_id == run_id)
                .order_by(load_metric_windows.c.id.desc())
                .limit(max(1, min(limit, 5000)))
            ).mappings().all()
        output = []
        for row in reversed(rows):
            item = dict(row)
            for key in ("latency_histogram", "node_metrics", "server_metrics"):
                item[key] = self._json(item.get(key))
            output.append(item)
        return output

    def reconcile_execution_jobs(self) -> int:
        """Converge domain state after queue lease recovery or an interrupted worker."""
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(load_test_runs.c.id, load_test_runs.c.job_id, load_test_runs.c.status)
                .where(load_test_runs.c.status.in_(("queued", "running")))
            ).mappings().all()
        reconciled = 0
        for row in rows:
            job_id = str(row.get("job_id") or "")
            job = self.queue.get(job_id) if job_id else None
            if job is None or job["status"] in {"queued", "running"}:
                continue
            if job["status"] == "canceled":
                status = "canceled"
                error = str(job.get("error") or "Execution job was canceled")
                self._settle_unfinished_phases(str(row["id"]), "canceled", "canceled", error)
                self._update_run(
                    str(row["id"]),
                    status=status,
                    cancel_requested=1,
                    error=error,
                    finished_at=self._now(),
                )
            elif job["status"] == "failed":
                status = "failed"
                error = str(job.get("error") or "Execution job failed before domain finalization")
                self._settle_unfinished_phases(str(row["id"]), "failed", "canceled", error)
                self._update_run(
                    str(row["id"]), status=status, error=error, finished_at=self._now()
                )
            else:
                status = "failed"
                error = "Execution job completed without finalizing the load-test domain record"
                self._settle_unfinished_phases(str(row["id"]), "failed", "canceled", error)
                self._update_run(
                    str(row["id"]), status=status, error=error, finished_at=self._now()
                )
            reconciled += 1
        return reconciled

    def _select_remote_nodes(
        self, definition: LoadScenarioDefinition, peak_users: int
    ) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            reserved_rows = connection.execute(
                select(
                    load_test_shards.c.node_id,
                    func.sum(load_test_shards.c.target_users).label("reserved_bots"),
                )
                .where(load_test_shards.c.status.in_(("assigned", "running")))
                .group_by(load_test_shards.c.node_id)
            ).mappings().all()
        reserved_by_node = {
            str(row["node_id"]): int(row["reserved_bots"] or 0) for row in reserved_rows
        }
        candidates = []
        for node in self.list_nodes():
            if node["id"] == self.LOCAL_NODE_ID or not node.get("online"):
                continue
            if node.get("status") not in {"ready", "busy"}:
                continue
            if definition.executor not in (node.get("capabilities") or []):
                continue
            runtime = (node.get("metadata") or {}).get("runtime") or {}
            occupied = max(
                int(runtime.get("active_bots") or 0), reserved_by_node.get(str(node["id"]), 0)
            )
            available = max(0, int(node["max_bots"]) - occupied)
            if available:
                candidates.append({**node, "available_bots": available})
        candidates.sort(key=lambda item: (-item["available_bots"], item["id"]))
        selected: list[dict[str, Any]] = []
        capacity = 0
        for node in candidates:
            selected.append(node)
            capacity += int(node["available_bots"])
            if capacity >= peak_users:
                break
        if peak_users > 0 and capacity < peak_users:
            raise ValueError(
                f"Remote LoadNode capacity {capacity} is below scenario peak {peak_users}"
            )
        if not selected:
            raise ValueError(
                f"No online remote LoadNode supports executor {definition.executor}"
            )
        return selected

    def _execute_remote_job(
        self,
        run_id: str,
        run: dict[str, Any],
        definition: LoadScenarioDefinition,
        compiled: dict[str, Any],
        artifact_dir: Path,
        context: ExecutionContext,
    ) -> dict[str, Any]:
        nodes = self._select_remote_nodes(definition, int(compiled["peak_users"]))
        self._create_remote_shards(run_id, nodes, int(compiled["peak_users"]))
        for phase in run["phases"]:
            self._update_phase(phase["id"], status="running", started_at=self._now())
        grace = max(10, min(int(os.getenv("LYRA_LOAD_REMOTE_TIMEOUT_GRACE_SECONDS", "120")), 3600))
        deadline = time.monotonic() + float(compiled["total_duration_seconds"]) + grace
        while True:
            context.raise_if_cancelled()
            shards = self._list_shards(run_id)
            if shards and all(item["status"] in {"completed", "failed", "canceled"} for item in shards):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("Remote LoadNode execution timed out")
            self.sleep(min(1.0, max(0.1, deadline - time.monotonic())))
        failed = [item for item in shards if item["status"] != "completed"]
        if failed:
            detail = "; ".join(
                f"{item['node_id']}: {item.get('error') or item['status']}" for item in failed
            )
            raise RuntimeError(f"Remote LoadNode shard failed: {detail}")
        phase_results: list[dict[str, Any]] = []
        for phase in run["phases"]:
            windows = self._phase_metric_windows(run_id, phase["name"])
            if not windows:
                raise RuntimeError(f"Remote LoadNode returned no metrics for phase {phase['name']}")
            server_metrics = self._server_metrics(run_id, phase["name"])
            if server_metrics:
                for window in windows:
                    if not window.get("server_metrics"):
                        window["server_metrics"] = server_metrics
            metrics = aggregate_metric_windows(windows)
            evaluation = evaluate_phase(metrics, definition)
            self._update_phase(
                phase["id"],
                status="passed" if evaluation["passed"] else "failed",
                metrics=json.dumps(metrics, ensure_ascii=False),
                evaluation=json.dumps(evaluation, ensure_ascii=False),
                finished_at=self._now(),
            )
            phase_results.append(
                {
                    "name": phase["name"],
                    "target_users": phase["target_users"],
                    "metrics": metrics,
                    "evaluation": evaluation,
                }
            )
        report = build_capacity_report(
            definition,
            phase_results,
            execution_source="simulated" if definition.executor == "simulated" else "real",
        )
        report["dispatch_mode"] = "remote_auto"
        report["load_nodes"] = [item["node_id"] for item in shards]
        (artifact_dir / "capacity-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._update_run(
            run_id,
            status="completed",
            summary=json.dumps(report, ensure_ascii=False),
            finished_at=self._now(),
        )
        return report

    def _create_remote_shards(
        self, run_id: str, nodes: list[dict[str, Any]], peak_users: int
    ) -> list[dict[str, Any]]:
        remaining = peak_users
        offset = 0
        now = self._now()
        with self.database.engine.begin() as connection:
            for index, node in enumerate(nodes):
                capacity = min(remaining, int(node["available_bots"]))
                if capacity <= 0 and not (peak_users == 0 and index == 0):
                    continue
                connection.execute(
                    load_test_shards.insert().values(
                        id=str(uuid.uuid4()),
                        run_id=run_id,
                        node_id=node["id"],
                        assignment_token=uuid.uuid4().hex,
                        target_users=capacity,
                        status="assigned",
                        last_sequence=-1,
                        result=json.dumps(
                            {"allocation_index": index, "user_offset": offset},
                            ensure_ascii=False,
                        ),
                        error="",
                        assigned_at=now,
                        heartbeat_at=None,
                        started_at=None,
                        finished_at=None,
                    )
                )
                remaining -= capacity
                offset += capacity
        return self._list_shards(run_id)

    def _shard_snapshot(self, assignment: dict[str, Any]) -> dict[str, Any]:
        snapshot = deepcopy(assignment.get("config_snapshot") or {})
        definition = snapshot.get("definition") or {}
        allocation = assignment.get("result") or {}
        offset = int(allocation.get("user_offset") or 0)
        capacity = int(assignment.get("target_users") or 0)

        def allocated(global_users: int) -> int:
            return max(0, min(int(global_users), offset + capacity) - offset)

        definition["phases"] = [
            {
                **phase,
                "start_users": allocated(int(phase.get("start_users") or 0)),
                "target_users": allocated(int(phase.get("target_users") or 0)),
            }
            for phase in definition.get("phases") or []
        ]
        if isinstance(definition.get("safety"), dict):
            definition["safety"]["maximum_users"] = max(1, capacity)
        snapshot["definition"] = definition
        snapshot["allocation"] = {
            "user_offset": offset,
            "maximum_users": capacity,
            "global_peak_users": snapshot.get("peak_users"),
        }
        snapshot["peak_users"] = capacity
        return snapshot

    def _list_shards(self, run_id: str) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(load_test_shards)
                .where(load_test_shards.c.run_id == run_id)
                .order_by(load_test_shards.c.assigned_at, load_test_shards.c.node_id)
            ).mappings().all()
        return [self._decode_shard(row) for row in rows]

    def _phase_metric_windows(self, run_id: str, phase_name: str) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(load_metric_windows)
                .where(
                    load_metric_windows.c.run_id == run_id,
                    load_metric_windows.c.phase_name == phase_name,
                )
                .order_by(load_metric_windows.c.shard_id, load_metric_windows.c.sequence_number)
            ).mappings().all()
        output = []
        for row in rows:
            item = dict(row)
            for key in ("latency_histogram", "node_metrics", "server_metrics"):
                item[key] = self._json(item.get(key))
            output.append(item)
        return output

    def _settle_active_shards(self, run_id: str, status: str, error: str) -> None:
        with self.database.engine.begin() as connection:
            connection.execute(
                load_test_shards.update()
                .where(
                    load_test_shards.c.run_id == run_id,
                    load_test_shards.c.status.in_(("assigned", "running")),
                )
                .values(status=status, error=error, finished_at=self._now())
            )

    def _ensure_local_node(self, definition: LoadScenarioDefinition) -> dict[str, Any]:
        return self.register_node(
            LoadNodeRegister(
                node_id=self.LOCAL_NODE_ID,
                name="Local Load Node",
                host=socket.gethostname(),
                max_bots=definition.safety.maximum_users,
                capabilities=["simulated", "unreal_headless"],
                metadata={"managed_by": "platform-worker"},
            )
        )

    def _ensure_local_shard(self, run_id: str, node_id: str, target_users: int) -> dict[str, Any]:
        with self.database.engine.begin() as connection:
            existing = connection.execute(
                select(load_test_shards).where(
                    load_test_shards.c.run_id == run_id,
                    load_test_shards.c.node_id == node_id,
                )
            ).mappings().first()
            if existing is None:
                shard_id = str(uuid.uuid4())
                connection.execute(
                    load_test_shards.insert().values(
                        id=shard_id,
                        run_id=run_id,
                        node_id=node_id,
                        assignment_token=uuid.uuid4().hex,
                        target_users=target_users,
                        status="assigned",
                        last_sequence=-1,
                        result="{}",
                        error="",
                        assigned_at=self._now(),
                        heartbeat_at=None,
                        started_at=None,
                        finished_at=None,
                    )
                )
            else:
                shard_id = existing["id"]
        shard = self._get_shard(shard_id)
        assert shard is not None
        return shard

    def _insert_metric_window(self, run_id: str, shard_id: str, sequence: int, window: dict[str, Any]) -> None:
        with self.database.engine.begin() as connection:
            connection.execute(
                load_metric_windows.insert().values(
                    run_id=run_id,
                    shard_id=shard_id,
                    sequence_number=sequence,
                    phase_name=window["phase_name"],
                    window_started_at=window["window_started_at"],
                    window_seconds=window["window_seconds"],
                    target_users=window["target_users"],
                    active_users=window["active_users"],
                    started_users=window.get("started_users", 0),
                    stopped_users=window.get("stopped_users", 0),
                    success_count=window.get("success_count", 0),
                    failure_count=window.get("failure_count", 0),
                    latency_histogram=json.dumps(window.get("latency_histogram") or {}, ensure_ascii=False),
                    node_metrics=json.dumps(window.get("node_metrics") or {}, ensure_ascii=False),
                    server_metrics=json.dumps(window.get("server_metrics") or {}, ensure_ascii=False),
                    created_at=self._now(),
                )
            )

    def _server_metrics(
        self,
        run_id: str,
        phase_name: str,
        rooms: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if self.server_metrics_provider is None:
            return {}
        collector = getattr(self.server_metrics_provider, "collect", None)
        if rooms and callable(collector):
            samples: list[dict[str, Any]] = []
            errors: list[dict[str, str]] = []
            for room in rooms:
                try:
                    metrics = collector(
                        run_id,
                        phase_name,
                        room_id=str(room.get("room_id") or ""),
                        server_address=str(room.get("address") or ""),
                    )
                    samples.append(
                        {
                            "room_id": str(room.get("room_id") or ""),
                            "server_address": str(room.get("address") or ""),
                            "metrics": metrics if isinstance(metrics, dict) else {},
                        }
                    )
                except Exception as exc:
                    errors.append(
                        {
                            "room_id": str(room.get("room_id") or ""),
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
            numeric_keys = {
                key
                for sample in samples
                for key, value in sample["metrics"].items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            }
            aggregate = {
                key: max(
                    float(sample["metrics"][key])
                    for sample in samples
                    if isinstance(sample["metrics"].get(key), (int, float))
                )
                for key in numeric_keys
            }
            aggregate["rooms_sampled"] = len(samples)
            aggregate["rooms_expected"] = len(rooms)
            aggregate["per_room"] = samples
            if errors:
                aggregate["collector_errors"] = errors
            return aggregate
        try:
            metrics = self.server_metrics_provider(run_id, phase_name)
            return metrics if isinstance(metrics, dict) else {}
        except Exception as exc:
            return {"collector_error": f"{type(exc).__name__}: {exc}"}

    def _settle_unfinished_phases(
        self,
        run_id: str,
        running_status: str,
        pending_status: str,
        detail: str,
    ) -> None:
        now = self._now()
        evaluation = json.dumps({"passed": False, "reasons": [detail]}, ensure_ascii=False)
        with self.database.engine.begin() as connection:
            connection.execute(
                load_test_phases.update()
                .where(
                    load_test_phases.c.run_id == run_id,
                    load_test_phases.c.status == "running",
                )
                .values(status=running_status, evaluation=evaluation, finished_at=now)
            )
            connection.execute(
                load_test_phases.update()
                .where(
                    load_test_phases.c.run_id == run_id,
                    load_test_phases.c.status.in_(("queued", "planned")),
                )
                .values(status=pending_status, evaluation=evaluation, finished_at=now)
            )

    def _get_shard(self, shard_id: str) -> dict[str, Any] | None:
        with self.database.engine.connect() as connection:
            row = connection.execute(
                select(load_test_shards).where(load_test_shards.c.id == shard_id)
            ).mappings().first()
        return self._decode_shard(row) if row else None

    def _update_run(self, run_id: str, **values: Any) -> None:
        with self.database.engine.begin() as connection:
            connection.execute(load_test_runs.update().where(load_test_runs.c.id == run_id).values(**values))

    def _update_phase(self, phase_id: str, **values: Any) -> None:
        with self.database.engine.begin() as connection:
            connection.execute(load_test_phases.update().where(load_test_phases.c.id == phase_id).values(**values))

    def _update_shard(self, shard_id: str, **values: Any) -> None:
        with self.database.engine.begin() as connection:
            connection.execute(load_test_shards.update().where(load_test_shards.c.id == shard_id).values(**values))

    @classmethod
    def _decode_scenario(cls, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["definition"] = cls._json(item.get("definition"))
        item["enabled"] = bool(item.get("enabled"))
        return item

    @classmethod
    def _decode_run(cls, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["config_snapshot"] = cls._json(item.get("config_snapshot"))
        item["summary"] = cls._json(item.get("summary"))
        item["cancel_requested"] = bool(item.get("cancel_requested"))
        return item

    @classmethod
    def _decode_phase(cls, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["metrics"] = cls._json(item.get("metrics"))
        item["evaluation"] = cls._json(item.get("evaluation"))
        return item

    @classmethod
    def _decode_node(cls, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["capabilities"] = cls._json(item.get("capabilities"), fallback=[])
        item["metadata"] = cls._json(item.get("metadata"))
        return item

    def _with_node_health(self, node: dict[str, Any]) -> dict[str, Any]:
        heartbeat = node.get("heartbeat_at")
        try:
            heartbeat_at = datetime.fromisoformat(str(heartbeat))
            if heartbeat_at.tzinfo is None:
                heartbeat_at = heartbeat_at.replace(tzinfo=timezone.utc)
            age = max(0.0, (datetime.now(timezone.utc) - heartbeat_at).total_seconds())
        except (TypeError, ValueError):
            age = float("inf")
        node["heartbeat_age_seconds"] = round(age, 3) if math.isfinite(age) else None
        node["online"] = age <= self.node_stale_seconds
        if not node["online"]:
            node["status"] = "offline"
        return node

    @classmethod
    def _decode_shard(cls, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["result"] = cls._json(item.get("result"))
        if "config_snapshot" in item:
            item["config_snapshot"] = cls._json(item.get("config_snapshot"))
        return item

    @staticmethod
    def _json(value: Any, fallback: Any = None) -> Any:
        default = {} if fallback is None else fallback
        if isinstance(value, (dict, list)):
            return value
        try:
            return json.loads(value or "{}")
        except (TypeError, json.JSONDecodeError):
            return default
