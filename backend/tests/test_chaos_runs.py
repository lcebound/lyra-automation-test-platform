from __future__ import annotations

import json
import tempfile
import unittest
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.chaos import create_chaos_router
from app.database import Database
from app.services.chaos import ChaosCaseConfig, ChaosCaseGenerateRequest, generate_chaos_case
from app.services.chaos_run_service import ChaosRunCreate, ChaosRunService
from app.services.execution_queue import ExecutionCancelled, ExecutionWorker, PersistentExecutionQueue


def load_case() -> ChaosCaseConfig:
    path = Path(__file__).resolve().parents[2] / "examples" / "chaos_network_case.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["topology"]["roles"][1]["device_id"] = "android-001"
    return ChaosCaseConfig.model_validate(payload)


def recorded_case() -> ChaosCaseConfig:
    payload = load_case().model_dump(mode="json")
    payload["faults"][0]["start_jitter_seconds"] = 0
    payload["actions"].extend([
        {
            "action_id": "start_business_replay", "role_id": "client_a",
            "at_seconds": 5, "action": "start_replay",
            "parameters": {"recording_id": "business-recording", "wait_for_completion": False},
        },
        {
            "action_id": "recovery_authority", "role_id": "server",
            "at_seconds": 24, "action": "query_authority_pair",
            "parameters": {
                "client_role_id": "client_a", "fault_id": "client_a_loss", "phase": "recovery",
            },
        },
    ])
    return ChaosCaseConfig.model_validate(payload)


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def wait_until(self, deadline, context):
        context.raise_if_cancelled()
        self.now = max(self.now, deadline)


class FakeRecordingAdapter:
    def describe(self, recording_id):
        return {
            "recording_id": recording_id,
            "map_name": load_case().map_name,
            "duration_seconds": 40,
        }


class FakeTopologyRuntime:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.prepare_calls: list[dict] = []
        self.stop_calls: list[object] = []

    def prepare(self, plan, run_id, artifact_dir, context):
        self.prepare_calls.append(
            {"plan": plan, "run_id": run_id, "artifact_dir": artifact_dir}
        )
        context.raise_if_cancelled()
        if self.failure:
            raise self.failure
        manifest = {
            "schema_version": 1,
            "run_id": run_id,
            "game_port": 19001,
            "nodes": [
                {"role_id": role.role_id, "kind": role.kind, "ready": True}
                for role in plan.topology.roles
            ],
        }
        (artifact_dir / "topology_runtime.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return SimpleNamespace(run_id=run_id, stopped=False)

    def stop(self, handle) -> None:
        handle.stopped = True
        self.stop_calls.append(handle)


class FakeNetworkInjector:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.stopped: list[str] = []
        self.restore_calls = 0

    def start_fault(self, _handle, _plan, fault, _artifact_dir, context):
        context.raise_if_cancelled()
        self.started.append(fault.fault_id)
        return {
            "runtime_event": {
                "event": "network_fault_started",
                "actual_start_ns": "100",
            }
        }

    def stop_fault(self, fault, _artifact_dir, context):
        context.raise_if_cancelled()
        self.stopped.append(fault.fault_id)
        return {
            "runtime_event": {
                "event": "network_fault_stopped",
                "actual_start_ns": "100",
                "actual_end_ns": "200",
            }
        }

    def restore_all(self, _artifact_dir):
        self.restore_calls += 1
        return []


class TimelineNetworkInjector(FakeNetworkInjector):
    def __init__(self) -> None:
        super().__init__()
        self.active_fault_id = ""

    def start_fault(self, _handle, _plan, fault, artifact_dir, context):
        result = super().start_fault(_handle, _plan, fault, artifact_dir, context)
        self.active_fault_id = fault.fault_id
        event = {
            "phase": "started",
            "fault_id": fault.fault_id,
            "fault_type": fault.type,
            "runtime_event": {
                **result["runtime_event"],
                "applied_settings": {"outgoing_loss_percent": 10},
            },
        }
        (artifact_dir / "network_fault_timeline.jsonl").write_text(
            json.dumps(event) + "\n", encoding="utf-8"
        )
        return {"runtime_event": event["runtime_event"]}

    def restore_all(self, artifact_dir):
        super().restore_all(artifact_dir)
        if self.active_fault_id:
            with (artifact_dir / "network_fault_timeline.jsonl").open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(
                    json.dumps(
                        {
                            "phase": "cleanup",
                            "fault_id": self.active_fault_id,
                            "runtime_event": {"event": "network_fault_stopped"},
                        }
                    )
                    + "\n"
                )
            self.active_fault_id = ""
        return []


class FakeActionExecutor:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def execute(self, _handle, action, _artifact_dir, context):
        context.raise_if_cancelled()
        self.executed.append(action.action_id)
        return {"action_id": action.action_id, "receipt": {"state": {}}}

    def prepare_environment(self, _handle, _plan, _artifact_dir, context):
        context.raise_if_cancelled()
        return {"event": "test_ready", "bot_count": 0}

    def finish_pending_replays(
        self, _handle, _action_results, _artifact_dir, context
    ):
        context.raise_if_cancelled()

    def restore_all_performance_faults(self, _artifact_dir):
        return []


class EvidenceActionExecutor(FakeActionExecutor):
    def execute(self, handle, action, artifact_dir, context):
        result = super().execute(handle, action, artifact_dir, context)
        result["action"] = action.action
        if action.action == "start_replay":
            result["receipt"] = {
                "recording_id": action.parameters["recording_id"],
                "duration_seconds": 40,
                "completed_event": {"event": "replay_complete"},
            }
        elif action.action == "query_authority_pair":
            result["receipt"] = {
                **action.parameters,
                "evidence_complete": True,
                "passed": True,
            }
        return result


class PerformanceEvidenceExecutor(FakeActionExecutor):
    def execute(self, handle, action, artifact_dir, context):
        result = super().execute(handle, action, artifact_dir, context)
        if action.action == "stop_performance_fault":
            fault_id = action.parameters["fault_id"]
            result["fault_result"] = {"fault_id": fault_id, "restored": True}
            result["assertion_result"] = {
                "assertion_id": f"{fault_id}_restored",
                "phase": "recovery", "passed": True,
            }
        return result


class FailingActionExecutor(FakeActionExecutor):
    def execute(self, _handle, action, _artifact_dir, context):
        context.raise_if_cancelled()
        raise RuntimeError(f"action evidence failed: {action.action_id}")


class FakeAssertionEvaluator:
    def __init__(self, passed: bool = True) -> None:
        self.passed = passed
        self.phases: list[str] = []

    def evaluate_phase(self, _handle, plan, phase, _artifact_dir, context, fault=None, **kwargs):
        context.raise_if_cancelled()
        self.phases.append(phase)
        selected = [
            item for item in plan.assertions
            if item.phase == phase and (item.fault_id is None or (fault and item.fault_id == fault.fault_id))
        ]
        return [
            {
                "assertion_id": item.assertion_id,
                "phase": phase,
                "passed": self.passed or phase == "steady_state",
            }
            for item in selected
        ]


class ChaosRunServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.database = Database.for_sqlite(self.root / "chaos.db")
        self.queue = PersistentExecutionQueue(self.database, lease_seconds=15)
        self.runtime = FakeTopologyRuntime()
        self.service = ChaosRunService(
            self.database,
            self.queue,
            self.runtime,
            self.root / "artifacts",
        )

    def tearDown(self) -> None:
        self.database.engine.dispose()
        self.temp_dir.cleanup()

    def create(self):
        return self.service.create_run(ChaosRunCreate(case=load_case(), priority=60))

    def execute_full(self, injector=None, assertions=None, actions=None):
        timing = FakeClock()
        service = ChaosRunService(
            self.database, self.queue, self.runtime, self.root / "full",
            network_injector=injector or FakeNetworkInjector(),
            action_executor=actions or EvidenceActionExecutor(),
            assertion_evaluator=assertions or FakeAssertionEvaluator(),
            recording_adapter=FakeRecordingAdapter(),
            clock=timing,
            wait_until=timing.wait_until,
        )
        created = service.create_run(ChaosRunCreate(case=recorded_case()))
        worker = ExecutionWorker(self.queue, worker_id="regression-worker")
        worker.register("chaos_run", service.execute_job)
        self.assertTrue(worker.run_once())
        return service.get_run(created["id"])

    def test_precondition_failure_never_injects_or_replays(self):
        class Unready(FakeAssertionEvaluator):
            def evaluate_phase(self, *args, **kwargs):
                return [{"assertion_id": "not_ready", "passed": False, "phase": "steady_state"}]
        injector, actions = FakeNetworkInjector(), FakeActionExecutor()
        run = self.execute_full(injector, Unready(), actions)
        self.assertEqual(run["status"], "precondition_failed")
        self.assertEqual(injector.started, [])
        self.assertEqual(actions.executed, [])
        self.assertEqual(run["result"]["business_outcome"], "inconclusive")
        self.assertEqual(run["result"]["cleanup_status"], "completed")
        self.assertEqual(len(self.runtime.stop_calls), 1)

    def test_returned_cleanup_errors_cannot_pass(self):
        class Dirty(FakeNetworkInjector):
            def restore_all(self, artifact_dir):
                return ["bridge restoration unconfirmed"]
        run = self.execute_full(Dirty())
        self.assertEqual(run["status"], "cleanup_failed")
        self.assertEqual(run["result"]["business_outcome"], "passed")
        self.assertEqual(run["result"]["cleanup_status"], "failed")
        self.assertEqual(self.queue.get(run["job_id"])["status"], "failed")
        self.assertEqual(len(self.runtime.stop_calls), 1)

    def test_cleanup_exception_does_not_skip_topology_stop(self):
        class Broken(FakeNetworkInjector):
            def restore_all(self, artifact_dir):
                raise RuntimeError("cleanup transport unavailable")
        run = self.execute_full(Broken())
        self.assertEqual(run["status"], "cleanup_failed")
        self.assertIn("cleanup transport unavailable", run["error"])
        self.assertEqual(len(self.runtime.stop_calls), 1)

    def test_cancel_keeps_partial_evidence_and_cleans_before_terminal(self):
        class Cancel(FakeActionExecutor):
            def execute(self, handle, action, artifact_dir, context):
                if action.action == "query_state":
                    raise ExecutionCancelled("user canceled")
                return super().execute(handle, action, artifact_dir, context)
        run = self.execute_full(TimelineNetworkInjector(), actions=Cancel())
        self.assertEqual(run["status"], "canceled")
        self.assertTrue(run["cancel_requested"])
        self.assertEqual(run["result"]["cleanup_status"], "completed")
        self.assertEqual([e["phase"] for e in run["result"]["network_fault_timeline"]], ["started", "cleanup"])
        self.assertTrue((Path(run["artifact_dir"]) / "result.json").is_file())

    def test_sampling_does_not_block_fault_stop(self):
        stopped = threading.Event()
        class Injector(FakeNetworkInjector):
            def stop_fault(self, *args, **kwargs):
                stopped.set()
                return super().stop_fault(*args, **kwargs)
        class Observer(FakeAssertionEvaluator):
            def evaluate_phase(self, handle, plan, phase, artifact_dir, context, **kwargs):
                if phase == "during_fault" and not stopped.wait(2):
                    raise RuntimeError("sampling blocked the scheduler")
                return super().evaluate_phase(handle, plan, phase, artifact_dir, context, **kwargs)
        run = self.execute_full(Injector(), Observer())
        self.assertEqual(run["status"], "passed")

    def test_expired_worker_quarantines_resources_until_acknowledged(self):
        created = self.create()
        claimed = self.queue.claim("lost-worker", {"chaos_run"})
        self.assertEqual(claimed["id"], created["job_id"])
        with self.database.connect() as connection:
            connection.execute("UPDATE execution_jobs SET lease_expires_at = ? WHERE id = ?",
                               ("2000-01-01T00:00:00+00:00", claimed["id"]))
        self.queue.recover_expired()
        run = self.service.get_run(created["id"])
        self.assertEqual(run["status"], "interrupted")
        self.assertEqual(run["result"]["cleanup_status"], "unconfirmed")
        next_run = self.create()
        self.assertIsNone(self.queue.claim("replacement-worker", {"chaos_run"}))
        acknowledged = self.service.acknowledge_cleanup(created["id"], "Worker stopped and all game processes verified closed")
        self.assertEqual(acknowledged["status"], "cleanup_acknowledged")
        self.assertEqual(acknowledged["result"]["business_outcome"], "inconclusive")
        self.assertEqual(self.queue.claim("replacement-worker", {"chaos_run"})["id"], next_run["job_id"])

    def test_missing_observation_does_not_become_business_failure(self):
        class Missing(FakeAssertionEvaluator):
            def evaluate_phase(self, *args, **kwargs):
                results = super().evaluate_phase(*args, **kwargs)
                if args[2] == "recovery":
                    for result in results:
                        result.update(passed=False, valid_sample_count=0)
                return results
        run = self.execute_full(assertions=Missing())
        self.assertEqual(run["status"], "inconclusive")
        self.assertEqual(run["result"]["business_outcome"], "inconclusive")

    def test_disk_failure_still_cleans_and_persists_database_terminal(self):
        original = Path.write_text
        def write(path, *args, **kwargs):
            if path.name in {"cleanup.json", "result.json"}:
                raise OSError("disk full")
            return original(path, *args, **kwargs)
        with patch.object(Path, "write_text", write):
            run = self.execute_full()
        self.assertEqual(run["status"], "cleanup_failed")
        self.assertEqual(len(self.runtime.stop_calls), 1)
        self.assertIn("disk full", run["error"])
        self.assertEqual(self.queue.get(run["job_id"])["status"], "failed")

    def test_cleanup_quarantine_also_blocks_other_job_kinds(self):
        class Dirty(FakeNetworkInjector):
            def restore_all(self, artifact_dir):
                return ["network restoration failed"]
        self.execute_full(Dirty())
        self.queue.enqueue("other_test", {}, job_key="other-test", target_platform="windows_server",
                           target_id="local-windows-server")
        self.assertIsNone(self.queue.claim("other-worker", {"other_test"}))

    def test_observation_api_paginates_and_requires_explicit_cleanup_confirmation(self):
        created = self.create()
        path = Path(created["artifact_dir"])
        path.mkdir(parents=True)
        (path / "assertion_timeline.jsonl").write_text("\n".join(json.dumps({"sample": i}) for i in range(3)), encoding="utf-8")
        app = FastAPI()
        app.include_router(create_chaos_router(self.service))
        client = TestClient(app)
        first = client.get(f"/api/chaos/runs/{created['id']}/observations?limit=2").json()
        self.assertEqual(first, {"items": [{"sample": 0}, {"sample": 1}], "next_offset": 2})
        last = client.get(f"/api/chaos/runs/{created['id']}/observations?offset=2&limit=2").json()
        self.assertEqual(last, {"items": [{"sample": 2}], "next_offset": None})
        self.assertEqual(client.get("/api/chaos/runs/missing/observations").status_code, 404)
        self.assertEqual(client.post(f"/api/chaos/runs/{created['id']}/acknowledge-cleanup",
            json={"note": "verified", "environment_verified": False}).status_code, 422)
        self.assertEqual(client.post(f"/api/chaos/runs/{created['id']}/acknowledge-cleanup",
            json={"note": "verified", "environment_verified": True}).status_code, 409)

    def test_create_run_persists_plan_and_declares_all_topology_resources(self):
        run = self.create()

        self.assertEqual(run["status"], "queued")
        self.assertEqual(run["plan"]["case_id"], "android_packet_loss_recovery")
        job = self.queue.get(run["job_id"])
        self.assertEqual(job["kind"], "chaos_run")
        self.assertEqual(job["priority"], 60)
        with self.database.connect() as connection:
            resources = connection.execute(
                """
                SELECT target_id FROM execution_job_resources
                WHERE job_id = ? ORDER BY target_id
                """,
                (run["job_id"],),
            ).fetchall()
        self.assertEqual(
            [item["target_id"] for item in resources],
            ["android:android-001", "windows:client", "windows:server"],
        )

    def test_worker_validates_topology_and_records_honest_execution_scope(self):
        created = self.create()
        worker = ExecutionWorker(self.queue, worker_id="chaos-worker")
        worker.register("chaos_run", self.service.execute_job)

        self.assertTrue(worker.run_once())

        run = self.service.get_run(created["id"])
        self.assertEqual(run["status"], "topology_validated")
        self.assertTrue(run["result"]["topology_ready"])
        self.assertFalse(run["result"]["faults_executed"])
        self.assertFalse(run["result"]["assertions_evaluated"])
        self.assertEqual(len(run["topology_manifest"]["nodes"]), 3)
        self.assertTrue((Path(run["artifact_dir"]) / "plan.json").is_file())
        self.assertEqual(len(self.runtime.stop_calls), 1)
        self.assertEqual(self.queue.get(created["job_id"])["status"], "passed")
        self.assertEqual(self.queue.list_resource_leases(), [])

    def test_worker_executes_network_faults_but_does_not_claim_assertion_pass(self):
        injector = FakeNetworkInjector()
        service = ChaosRunService(
            self.database,
            self.queue,
            self.runtime,
            self.root / "network-artifacts",
            network_injector=injector,
            clock=lambda: 100.0,
            wait_until=lambda _deadline, context: context.raise_if_cancelled(),
        )
        created = service.create_run(ChaosRunCreate(case=load_case()))
        worker = ExecutionWorker(self.queue, worker_id="network-chaos-worker")
        worker.register("chaos_run", service.execute_job)

        self.assertTrue(worker.run_once())

        run = service.get_run(created["id"])
        self.assertEqual(run["status"], "faults_executed")
        self.assertEqual(run["result"]["execution_scope"], "fault_injection_only")
        self.assertTrue(run["result"]["faults_executed"])
        self.assertFalse(run["result"]["assertions_evaluated"])
        self.assertEqual(injector.started, ["client_a_loss"])
        self.assertEqual(injector.stopped, ["client_a_loss"])
        self.assertEqual(injector.restore_calls, 1)

    def test_runtime_failure_marks_run_and_job_failed(self):
        self.runtime.failure = RuntimeError("server failed to boot")
        created = self.create()
        worker = ExecutionWorker(self.queue, worker_id="chaos-worker")
        worker.register("chaos_run", self.service.execute_job)

        self.assertTrue(worker.run_once())

        run = self.service.get_run(created["id"])
        self.assertEqual(run["status"], "failed")
        self.assertIn("server failed to boot", run["error"])
        self.assertEqual(self.queue.get(created["job_id"])["status"], "failed")
        self.assertEqual(self.queue.list_resource_leases(), [])

    def test_execution_failure_persists_cleanup_timeline_and_partial_evidence(self):
        injector = TimelineNetworkInjector()
        service = ChaosRunService(
            self.database,
            self.queue,
            self.runtime,
            self.root / "partial-failure-artifacts",
            network_injector=injector,
            action_executor=FailingActionExecutor(),
            assertion_evaluator=FakeAssertionEvaluator(),
            clock=lambda: 100.0,
            wait_until=lambda _deadline, context: context.raise_if_cancelled(),
        )
        created = service.create_run(ChaosRunCreate(case=load_case()))
        worker = ExecutionWorker(self.queue, worker_id="failed-chaos-worker")
        worker.register("chaos_run", service.execute_job)

        self.assertTrue(worker.run_once())

        run = service.get_run(created["id"])
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["result"]["outcome"], "failed")
        self.assertEqual(
            [item["phase"] for item in run["result"]["network_fault_timeline"]],
            ["started", "cleanup"],
        )
        self.assertEqual(run["result"]["cleanup_errors"], [])
        self.assertEqual(run["result"]["progress"]["percent"], 100)
        self.assertTrue(run["topology_manifest"])
        self.assertEqual(injector.restore_calls, 1)
        self.assertEqual(len(self.runtime.stop_calls), 1)

    def test_full_execution_marks_case_passed_after_actions_and_assertions(self):
        injector = FakeNetworkInjector()
        actions = EvidenceActionExecutor()
        assertions = FakeAssertionEvaluator()
        timing = FakeClock()
        service = ChaosRunService(
            self.database,
            self.queue,
            self.runtime,
            self.root / "full-artifacts",
            network_injector=injector,
            action_executor=actions,
            assertion_evaluator=assertions,
            recording_adapter=FakeRecordingAdapter(),
            clock=timing,
            wait_until=timing.wait_until,
        )
        created = service.create_run(ChaosRunCreate(case=recorded_case()))
        worker = ExecutionWorker(self.queue, worker_id="full-chaos-worker")
        worker.register("chaos_run", service.execute_job)

        self.assertTrue(worker.run_once())

        run = service.get_run(created["id"])
        self.assertEqual(run["status"], "passed")
        self.assertEqual(run["result"]["execution_scope"], "full_chaos_case")
        self.assertEqual(run["result"]["outcome"], "passed")
        self.assertTrue(run["result"]["assertions_evaluated"])
        self.assertEqual(actions.executed, [
            "start_business_replay", "client_a_state_probe", "recovery_authority",
        ])
        self.assertEqual(assertions.phases[0], "steady_state")
        self.assertCountEqual(assertions.phases, ["steady_state", "during_fault", "recovery", "cooldown"])
        self.assertGreaterEqual(run["result"]["fault_results"][0]["observed_duration_seconds"], 15)

    def test_slow_action_preserves_fault_duration_and_cooldown(self):
        timing = FakeClock()

        class SlowReplay(EvidenceActionExecutor):
            def execute(self, handle, action, artifact_dir, context):
                if action.action == "start_replay":
                    timing.now += 30
                return super().execute(handle, action, artifact_dir, context)

        class TimedInjector(FakeNetworkInjector):
            def __init__(self):
                super().__init__()
                self.events = []

            def start_fault(self, *args):
                self.events.append(("start", timing.now))
                return super().start_fault(*args)

            def stop_fault(self, *args):
                self.events.append(("stop", timing.now))
                return super().stop_fault(*args)

        injector = TimedInjector()
        service = ChaosRunService(
            self.database, self.queue, self.runtime, self.root / "delayed",
            network_injector=injector, action_executor=SlowReplay(),
            assertion_evaluator=FakeAssertionEvaluator(),
            recording_adapter=FakeRecordingAdapter(),
            clock=timing, wait_until=timing.wait_until,
        )
        run = service.create_run(ChaosRunCreate(case=recorded_case()))
        service.execute_job({"run_id": run["id"]}, SimpleNamespace(raise_if_cancelled=lambda: None))
        finished = service.get_run(run["id"])
        self.assertEqual(finished["status"], "passed")
        self.assertEqual(injector.events[1][1] - injector.events[0][1], 15)
        self.assertGreaterEqual(timing.now - injector.events[1][1], 5)

    def test_short_fault_receipt_cannot_produce_a_pass(self):
        service = ChaosRunService(
            self.database, self.queue, self.runtime, self.root / "short-fault",
            network_injector=FakeNetworkInjector(), action_executor=EvidenceActionExecutor(),
            assertion_evaluator=FakeAssertionEvaluator(),
            recording_adapter=FakeRecordingAdapter(),
            clock=lambda: 100.0,
            wait_until=lambda _deadline, context: context.raise_if_cancelled(),
        )
        run = service.create_run(ChaosRunCreate(case=recorded_case()))
        service.execute_job({"run_id": run["id"]}, SimpleNamespace(raise_if_cancelled=lambda: None))
        finished = service.get_run(run["id"])
        self.assertEqual(finished["status"], "inconclusive")
        self.assertEqual(finished["result"]["short_faults"], ["client_a_loss"])
        self.assertEqual(finished["result"]["missing_network_business_evidence"], [])

    def test_network_case_without_recorded_business_evidence_is_inconclusive(self):
        timing = FakeClock()
        service = ChaosRunService(
            self.database, self.queue, self.runtime, self.root / "no-business-evidence",
            network_injector=FakeNetworkInjector(), action_executor=FakeActionExecutor(),
            assertion_evaluator=FakeAssertionEvaluator(),
            clock=timing, wait_until=timing.wait_until,
        )
        case = generate_chaos_case(ChaosCaseGenerateRequest())
        run = service.create_run(ChaosRunCreate(case=case))
        service.execute_job({"run_id": run["id"]}, SimpleNamespace(raise_if_cancelled=lambda: None))
        finished = service.get_run(run["id"])
        self.assertEqual(finished["status"], "inconclusive")
        self.assertEqual(len(finished["result"]["missing_network_business_evidence"]), 1)

    def test_control_preserves_observation_windows_without_injecting_fault(self):
        timing = FakeClock()
        injector = FakeNetworkInjector()
        assertions = FakeAssertionEvaluator()
        service = ChaosRunService(
            self.database, self.queue, self.runtime, self.root / "matched-control",
            network_injector=injector, action_executor=EvidenceActionExecutor(),
            assertion_evaluator=assertions, recording_adapter=FakeRecordingAdapter(),
            clock=timing, wait_until=timing.wait_until,
        )
        original = recorded_case()
        control = service._control_case(original)
        self.assertEqual(control.faults, original.faults)
        self.assertEqual(control.assertions, original.assertions)
        run = service.create_run(ChaosRunCreate(case=control), is_control=True)
        service.execute_job({"run_id": run["id"]}, SimpleNamespace(raise_if_cancelled=lambda: None))
        finished = service.get_run(run["id"])
        self.assertEqual(finished["status"], "passed")
        self.assertEqual(injector.started, [])
        self.assertFalse(finished["result"]["faults_executed"])
        self.assertEqual(finished["result"]["control_windows"][0]["duration_seconds"], 15)
        self.assertCountEqual(assertions.phases, ["steady_state", "during_fault", "recovery", "cooldown"])

    def test_control_skips_ue_fault_actions_but_keeps_observation_windows(self):
        timing = FakeClock()
        actions = FakeActionExecutor()
        assertions = FakeAssertionEvaluator()
        service = ChaosRunService(
            self.database, self.queue, self.runtime, self.root / "ue-control",
            network_injector=FakeNetworkInjector(), action_executor=actions,
            assertion_evaluator=assertions, clock=timing, wait_until=timing.wait_until,
        )
        case = generate_chaos_case(ChaosCaseGenerateRequest(
            topology="windows", business_profile="resource",
            fault_chain=[{
                "type": "game_thread_cpu", "target_role_id": "windows_client",
                "intensity": 8, "duration_seconds": 2, "recovery_seconds": 2,
            }],
        ))
        run = service.create_run(ChaosRunCreate(case=service._control_case(case)), is_control=True)
        service.execute_job({"run_id": run["id"]}, SimpleNamespace(raise_if_cancelled=lambda: None))
        finished = service.get_run(run["id"])
        self.assertEqual(finished["status"], "passed")
        self.assertFalse(any("performance_fault" in action_id for action_id in actions.executed))
        self.assertEqual(finished["result"]["control_windows"][0]["duration_seconds"], 2)
        self.assertCountEqual(assertions.phases, ["steady_state", "during_fault", "recovery", "cooldown"])

    def test_cooldown_failure_changes_business_result(self):
        class LateFailure(FakeAssertionEvaluator):
            def evaluate_phase(self, *args, **kwargs):
                results = super().evaluate_phase(*args, **kwargs)
                if args[2] == "cooldown":
                    for result in results:
                        result["passed"] = False
                        result["valid_sample_count"] = 1
                return results

        run = self.execute_full(assertions=LateFailure())
        self.assertEqual(run["status"], "assertions_failed")
        self.assertTrue(any(
            item["phase"] == "cooldown" and not item["passed"]
            for item in run["result"]["assertion_results"]
        ))

    def test_junit_reports_cleanup_failure_even_when_assertions_pass(self):
        class Dirty(FakeNetworkInjector):
            def restore_all(self, artifact_dir):
                return ["network restoration unconfirmed"]

        run = self.execute_full(Dirty())
        suite = ET.fromstring(self.service.junit_xml(run["id"]))
        self.assertEqual(run["status"], "cleanup_failed")
        self.assertGreater(int(suite.attrib["errors"]), 0)
        self.assertEqual(int(suite.attrib["skipped"]), 0)
        queued = self.create()
        queued_suite = ET.fromstring(self.service.junit_xml(queued["id"]))
        self.assertGreater(int(queued_suite.attrib["errors"]), 0)

    def test_ue_performance_fault_runs_business_observation_during_and_after_fault(self):
        assertions = FakeAssertionEvaluator()
        actions = PerformanceEvidenceExecutor()
        timing = FakeClock()
        service = ChaosRunService(
            self.database,
            self.queue,
            self.runtime,
            self.root / "ue-observation-artifacts",
            network_injector=FakeNetworkInjector(),
            action_executor=actions,
            assertion_evaluator=assertions,
            clock=timing,
            wait_until=timing.wait_until,
        )
        case = generate_chaos_case(ChaosCaseGenerateRequest(
            topology="windows",
            business_profile="resource",
            fault_chain=[{
                "type": "game_thread_cpu",
                "target_role_id": "windows_client",
                "intensity": 8,
                "duration_seconds": 2,
                "recovery_seconds": 2,
            }],
        ))
        created = service.create_run(ChaosRunCreate(case=case))
        worker = ExecutionWorker(self.queue, worker_id="ue-business-observer")
        worker.register("chaos_run", service.execute_job)

        self.assertTrue(worker.run_once())

        run = service.get_run(created["id"])
        self.assertEqual(run["status"], "passed")
        self.assertCountEqual(assertions.phases, ["steady_state", "during_fault", "recovery", "cooldown"])
        self.assertTrue(any(item.fault_id and "game_thread_cpu" in item.fault_id for item in case.assertions))

    def test_failed_business_assertion_is_not_an_infrastructure_error(self):
        timing = FakeClock()
        service = ChaosRunService(
            self.database,
            self.queue,
            self.runtime,
            self.root / "failed-assertion-artifacts",
            network_injector=FakeNetworkInjector(),
            action_executor=EvidenceActionExecutor(),
            assertion_evaluator=FakeAssertionEvaluator(passed=False),
            recording_adapter=FakeRecordingAdapter(),
            clock=timing,
            wait_until=timing.wait_until,
        )
        created = service.create_run(ChaosRunCreate(case=recorded_case()))
        worker = ExecutionWorker(self.queue, worker_id="assertion-chaos-worker")
        worker.register("chaos_run", service.execute_job)

        self.assertTrue(worker.run_once())

        run = service.get_run(created["id"])
        self.assertEqual(run["status"], "assertions_failed")
        self.assertEqual(run["result"]["outcome"], "failed")
        self.assertEqual(self.queue.get(created["job_id"])["status"], "passed")

    def test_queued_run_can_be_canceled(self):
        created = self.create()

        canceled = self.service.request_cancel(created["id"])

        self.assertEqual(canceled["status"], "canceled")
        self.assertTrue(canceled["cancel_requested"])
        self.assertEqual(self.queue.get(created["job_id"])["status"], "canceled")

    def test_running_cancel_enters_canceling_state_before_worker_cleanup(self):
        created = self.create()
        self.service._update_run(created["id"], status="running", started_at=self.service._now())

        canceling = self.service.request_cancel(created["id"])

        self.assertEqual(canceling["status"], "canceling")
        self.assertTrue(canceling["cancel_requested"])

    def test_identical_cases_reuse_canonical_plan(self):
        first = self.create()
        second = self.create()

        self.assertEqual(first["plan_id"], second["plan_id"])
        with self.database.connect() as connection:
            count = connection.execute("SELECT COUNT(*) FROM chaos_plans").fetchone()[0]
        self.assertEqual(count, 1)

    def test_run_api_supports_create_list_get_and_cancel(self):
        app = FastAPI()
        app.include_router(create_chaos_router(self.service))
        client = TestClient(app)
        payload = load_case().model_dump(mode="json")

        created_response = client.post("/api/chaos/runs", json={"case": payload})
        self.assertEqual(created_response.status_code, 202, created_response.text)
        created = created_response.json()
        listed = client.get("/api/chaos/runs").json()
        fetched = client.get(f"/api/chaos/runs/{created['id']}").json()
        canceled = client.post(f"/api/chaos/runs/{created['id']}/cancel").json()

        self.assertEqual(len(listed), 1)
        self.assertEqual(fetched["id"], created["id"])
        self.assertEqual(canceled["status"], "canceled")

    def test_experiment_library_versions_copies_filters_and_runs_saved_revision(self):
        app = FastAPI()
        app.include_router(create_chaos_router(self.service))
        client = TestClient(app)
        case = load_case().model_dump(mode="json")

        created_response = client.post("/api/chaos/experiments", json={
            "name": "Android 丢包恢复",
            "description": "战斗场景冒烟",
            "owner": "network-team",
            "tags": ["smoke", "Android", "smoke", ""],
            "case": case,
        })
        self.assertEqual(created_response.status_code, 201, created_response.text)
        created = created_response.json()
        self.assertEqual(created["version"], 1)
        self.assertEqual(created["tags"], ["smoke", "Android"])

        case["seed"] = 99
        version_response = client.post(
            f"/api/chaos/experiments/{created['experiment_id']}/versions",
            json={"case": case, "description": "扩大随机覆盖"},
        )
        self.assertEqual(version_response.status_code, 201, version_response.text)
        version = version_response.json()
        self.assertEqual(version["version"], 2)
        self.assertEqual(version["case"]["seed"], 99)
        self.assertEqual(version["name"], created["name"])

        filtered = client.get("/api/chaos/experiments?tag=android&owner=network-team").json()
        self.assertEqual([item["experiment_id"] for item in filtered], [created["experiment_id"]])
        versions = client.get(
            f"/api/chaos/experiments/{created['experiment_id']}/versions"
        ).json()
        self.assertEqual([item["version"] for item in versions], [2, 1])

        copied_response = client.post(
            f"/api/chaos/experiments/{created['experiment_id']}/copy",
            json={"name": "Android 丢包恢复副本", "version": 1},
        )
        self.assertEqual(copied_response.status_code, 201, copied_response.text)
        copied = copied_response.json()
        self.assertNotEqual(copied["experiment_id"], created["experiment_id"])
        self.assertEqual(copied["case"]["seed"], created["case"]["seed"])

        run_response = client.post(
            f"/api/chaos/experiments/{created['experiment_id']}/runs",
            json={"version": 1, "priority": 70},
        )
        self.assertEqual(run_response.status_code, 202, run_response.text)
        run = run_response.json()
        self.assertEqual(run["experiment_id"], created["experiment_id"])
        self.assertEqual(run["experiment_version"], 1)
        self.assertEqual(run["experiment_name"], created["name"])
        self.assertEqual(self.queue.get(run["job_id"])["priority"], 70)
        self.assertEqual(run_response.status_code, 202, run_response.text)
        run = run_response.json()
        self.assertEqual(run["experiment_revision_id"], created["revision_id"])
        self.assertEqual(self.queue.get(run["job_id"])["priority"], 70)

    def test_experiment_library_returns_not_found_for_unknown_experiment(self):
        app = FastAPI()
        app.include_router(create_chaos_router(self.service))
        client = TestClient(app)
        self.assertEqual(client.get("/api/chaos/experiments/missing").status_code, 404)
        self.assertEqual(client.get("/api/chaos/experiments/missing/versions").status_code, 404)
        self.assertEqual(
            client.post("/api/chaos/experiments/missing/runs", json={}).status_code,
            404,
        )

    def test_campaign_expands_control_repetitions_and_supports_reporting(self):
        app = FastAPI()
        app.include_router(create_chaos_router(self.service))
        client = TestClient(app)
        response = client.post("/api/chaos/campaigns", json={
            "variants": [{"name": "loss-10", "case": load_case().model_dump(mode="json")}],
            "repetitions": 2,
            "include_control": True,
        })
        self.assertEqual(response.status_code, 202, response.text)
        campaign = response.json()
        self.assertEqual(campaign["run_count"], 4)
        self.assertEqual(sum(bool(item["is_control"]) for item in campaign["runs"]), 2)
        self.assertTrue(all(item["environment_snapshot"]["plan_digest"] for item in campaign["runs"]))
        filtered = client.get(f"/api/chaos/runs?campaign_id={campaign['campaign_id']}").json()
        self.assertEqual(len(filtered), 4)
        report = client.get(f"/api/chaos/campaigns/{campaign['campaign_id']}").json()
        self.assertEqual(report["total_runs"], 4)
        self.assertEqual(report["valid_runs"], 0)

    def test_run_comparison_junit_and_recovery_ledger(self):
        first, second = self.create(), self.create()
        app = FastAPI()
        app.include_router(create_chaos_router(self.service))
        client = TestClient(app)
        compared = client.post("/api/chaos/runs/compare", json={
            "run_ids": [first["id"], second["id"]],
        })
        self.assertEqual(compared.status_code, 200, compared.text)
        self.assertEqual(len(compared.json()["runs"]), 2)
        junit = client.get(f"/api/chaos/runs/{first['id']}/junit")
        self.assertEqual(junit.status_code, 200)
        self.assertIn("testsuite", junit.text)
        records = client.get("/api/chaos/recovery-records?state=reserved").json()
        self.assertEqual({item["run_id"] for item in records}, {first["id"], second["id"]})


if __name__ == "__main__":
    unittest.main()
