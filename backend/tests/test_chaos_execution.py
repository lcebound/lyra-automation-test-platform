from __future__ import annotations

import json
import threading
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.services.chaos import ChaosAction, ChaosAssertion, compile_chaos_plan, generate_chaos_case, ChaosCaseGenerateRequest
from app.services.chaos_execution import ChaosActionExecutor, ChaosAssertionEvaluator


class Context:
    def raise_if_cancelled(self):
        return None


class Bridge:
    def __init__(self, states=None):
        self.states = list(states or [{"player": {"ready": True, "alive": True}}])
        self.queries = []
        self.messages = []
        self.events = []
        self.performance_active = False

    def query_state(self, device_id, fields, timeout_seconds=5, player_id=None):
        self.queries.append((device_id, fields, player_id))
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def clear_events(self, _device_id, **kwargs):
        self.events.clear()

    def send(self, device_id, payload):
        self.messages.append((device_id, payload))

    def wait_for_event(self, _device_id, names, _timeout):
        if "replay_started" in names:
            return {"event": "replay_started"}
        if "replay_checkpoint" in names:
            return {"event": "replay_checkpoint", "action_index": 2}
        if "replay_resumed" in names:
            return {"event": "replay_resumed"}
        return {"event": "replay_complete"}

    def query_performance_fault(self, _device_id, timeout_seconds=5):
        return {
            "active": self.performance_active,
            "capabilities": {
                "game_thread_cpu": True,
                "render_thread_cpu": True,
                "gpu": True,
                "memory_retention": True,
                "disk_io": True,
                "synchronous_asset_load": True,
            },
        }

    def start_performance_fault(self, _device_id, fault, timeout_seconds=10):
        self.performance_active = True
        return "performance-request", {
            "event": "performance_fault_started",
            "fault_id": fault["id"],
            "actual_start_ns": "100",
            "actual_intensity": fault["intensity"],
        }

    def wait_performance_fault_finished(self, _device_id, _request_id, _timeout):
        self.performance_active = False
        return {
            "event": "performance_fault_stopped",
            "actual_end_ns": "200",
        }

    def stop_performance_fault(self, _device_id, timeout_seconds=5):
        self.performance_active = False
        return {"event": "performance_fault_stopped"}


class ChaosExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.artifacts = Path(self.temp_dir.name)
        self.handle = SimpleNamespace(
            nodes={
                "windows_client": SimpleNamespace(
                    bridge_device_id="bridge-win", ready=True, kind="windows_client"
                ),
                "server": SimpleNamespace(
                    bridge_device_id="bridge-server", ready=True, kind="dedicated_server"
                ),
            }
        )
        self.context = Context()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_query_state_action_writes_receipt(self):
        bridge = Bridge()
        action = ChaosAction(
            action_id="capture",
            role_id="windows_client",
            at_seconds=5,
            action="query_state",
            parameters={"fields": ["player"]},
        )

        result = ChaosActionExecutor(bridge).execute(
            self.handle, action, self.artifacts, self.context
        )

        self.assertTrue(result["receipt"]["state"]["player"]["ready"])
        records = (self.artifacts / "action_timeline.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(records[0])["action_id"], "capture")

    def test_recording_replay_can_run_while_fault_timeline_continues(self):
        class Adapter:
            def compile(self, recording_id):
                return (
                    {"actions": [{"type": "2"}], "end_time_us": 4_000_000},
                    [],
                    {"name": "Movement"},
                )

        bridge = Bridge()
        executor = ChaosActionExecutor(bridge, Adapter())
        action = ChaosAction(
            action_id="replay",
            role_id="windows_client",
            at_seconds=5,
            action="start_replay",
            parameters={"recording_id": "recording-1", "wait_for_completion": False},
        )

        result = executor.execute(self.handle, action, self.artifacts, self.context)

        self.assertTrue(result["receipt"]["pending_completion"])
        self.assertEqual(result["receipt"]["action_count"], 1)
        executor.finish_pending_replays(
            self.handle, [result], self.artifacts, self.context
        )
        self.assertEqual(result["receipt"]["completed_event"]["event"], "replay_complete")

    def test_recording_anchor_pauses_before_action_and_resumes_after_injection(self):
        class Adapter:
            def compile(self, recording_id):
                return (
                    {"actions": [{"type": "3"}, {"type": "2"}, {"type": "5"}], "end_time_us": 4_000_000},
                    [],
                    {"name": "Combat"},
                )

        bridge = Bridge()
        executor = ChaosActionExecutor(bridge, Adapter())
        started = executor.execute(
            self.handle,
            ChaosAction(
                action_id="replay_anchor",
                role_id="windows_client",
                at_seconds=5,
                action="start_replay",
                parameters={
                    "recording_id": "recording-1",
                    "wait_for_completion": False,
                    "anchor_action_index": 2,
                },
            ),
            self.artifacts,
            self.context,
        )
        resumed = executor.execute(
            self.handle,
            ChaosAction(
                action_id="resume_anchor",
                role_id="windows_client",
                at_seconds=8,
                action="resume_replay",
            ),
            self.artifacts,
            self.context,
        )

        start_payload = next(payload for _device, payload in bridge.messages if payload["action"] == "start_replay")
        self.assertEqual(start_payload["options"]["checkpoint_before_action_index"], 2)
        self.assertEqual(started["receipt"]["checkpoint_event"]["action_index"], 2)
        self.assertEqual(resumed["receipt"]["resumed_event"]["event"], "replay_resumed")

    def test_next_replay_consumes_previous_completion_before_clearing_events(self):
        class Adapter:
            def compile(self, recording_id):
                return (
                    {"actions": [{"type": "2"}], "end_time_us": 2_000_000},
                    [],
                    {"name": recording_id},
                )

        bridge = Bridge()
        executor = ChaosActionExecutor(bridge, Adapter())
        first = executor.execute(
            self.handle,
            ChaosAction(
                action_id="replay_first",
                role_id="windows_client",
                at_seconds=5,
                action="start_replay",
                parameters={"recording_id": "first", "wait_for_completion": False},
            ),
            self.artifacts,
            self.context,
        )
        second = executor.execute(
            self.handle,
            ChaosAction(
                action_id="replay_second",
                role_id="windows_client",
                at_seconds=10,
                action="start_replay",
                parameters={"recording_id": "second", "wait_for_completion": False},
            ),
            self.artifacts,
            self.context,
        )

        self.assertEqual(first["receipt"]["completed_event"]["event"], "replay_complete")
        self.assertNotIn("pending_completion", first["receipt"])
        self.assertTrue(second["receipt"]["pending_completion"])

    def test_query_state_records_movement_displacement(self):
        bridge = Bridge([{"player": {"position": {"x": 30, "y": 40}}}])
        action = ChaosAction(
            action_id="movement_evidence",
            role_id="windows_client",
            at_seconds=7,
            action="query_state",
            parameters={
                "fields": ["player"],
                "minimum_displacement_from": {"x": 0, "y": 0, "z": 0},
                "minimum_displacement_2d": 25,
            },
        )

        result = ChaosActionExecutor(bridge).execute(
            self.handle, action, self.artifacts, self.context
        )

        self.assertEqual(result["receipt"]["displacement_2d"], 50)
        self.assertTrue(result["assertion_result"]["passed"])

    def test_query_state_polls_for_movement_within_fault_window(self):
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        bridge = Bridge(
            [
                {"player": {"position": {"x": 10, "y": 0}}},
                {"player": {"position": {"x": 30, "y": 0}}},
            ]
        )
        action = ChaosAction(
            action_id="movement_window",
            role_id="windows_client",
            at_seconds=7,
            action="query_state",
            parameters={
                "fields": ["player"],
                "minimum_displacement_from": {"x": 0, "y": 0, "z": 0},
                "minimum_displacement_2d": 25,
                "within_seconds": 1,
            },
        )

        result = ChaosActionExecutor(
            bridge, clock=lambda: now[0], sleep=sleep
        ).execute(self.handle, action, self.artifacts, self.context)

        self.assertEqual(result["receipt"]["displacement_2d"], 30)
        self.assertEqual(len(bridge.queries), 2)
        self.assertTrue(result["assertion_result"]["passed"])

    def test_missing_recorded_movement_is_a_business_assertion_not_runtime_failure(self):
        bridge = Bridge([{"player": {"position": {"x": 0, "y": 0}}}])
        action = ChaosAction(
            action_id="movement_not_observed",
            role_id="windows_client",
            at_seconds=7,
            action="query_state",
            parameters={
                "fields": ["player"],
                "minimum_displacement_from": {"x": 0, "y": 0, "z": 0},
                "minimum_displacement_2d": 25,
                "fault_id": "disk_fault",
            },
        )

        result = ChaosActionExecutor(bridge).execute(
            self.handle, action, self.artifacts, self.context
        )

        self.assertFalse(result["receipt"]["movement_observed"])
        self.assertFalse(result["assertion_result"]["passed"])
        self.assertEqual(result["assertion_result"]["fault_id"], "disk_fault")

    def test_authority_pair_records_fault_offset_and_asserts_recovery_convergence(self):
        bridge = Bridge(
            [
                {
                    "player": {
                        "player_id": 7,
                        "position": {"x": 100, "y": 50, "z": 10},
                    }
                },
                {"player": {"position": {"x": 110, "y": 50, "z": 10}}},
                {"player": {"position": {"x": 100, "y": 50, "z": 10}}},
            ]
        )
        action = ChaosAction(
            action_id="authority_after_recovery",
            role_id="server",
            at_seconds=10,
            action="query_authority_pair",
            parameters={
                "client_role_id": "windows_client",
                "phase": "recovery",
                "fault_id": "windows_loss",
                "max_position_error_2d": 25,
            },
        )

        result = ChaosActionExecutor(bridge).execute(
            self.handle, action, self.artifacts, self.context
        )

        self.assertEqual(result["receipt"]["player_id"], 7)
        self.assertEqual(result["receipt"]["position_error_2d"], 10)
        self.assertTrue(result["assertion_result"]["passed"])
        self.assertEqual(bridge.queries[1][2], 7)
        self.assertEqual(result["receipt"]["alignment_method"], "bracketed_client_interpolation")
        self.assertTrue(result["receipt"]["evidence_complete"])
        self.assertTrue((self.artifacts / "assertion_timeline.jsonl").is_file())

    def test_authority_pair_rejects_position_evidence_with_excessive_time_skew(self):
        now = [0.0]

        class SlowBridge(Bridge):
            def query_state(self, *args, **kwargs):
                result = super().query_state(*args, **kwargs)
                now[0] += 0.2
                return result

        bridge = SlowBridge([
            {"player": {"player_id": 7, "position": {"x": 100, "y": 50, "z": 10}}},
            {"player": {"position": {"x": 100, "y": 50, "z": 10}}},
            {"player": {"position": {"x": 100, "y": 50, "z": 10}}},
        ])
        action = ChaosAction(
            action_id="authority_skewed",
            role_id="server",
            at_seconds=10,
            action="query_authority_pair",
            parameters={
                "client_role_id": "windows_client",
                "phase": "recovery",
                "fault_id": "windows_loss",
                "max_position_error_2d": 25,
                "max_sample_skew_ms": 50,
                "alignment_attempts": 1,
            },
        )

        result = ChaosActionExecutor(bridge, clock=lambda: now[0]).execute(
            self.handle, action, self.artifacts, self.context
        )

        self.assertGreater(result["receipt"]["sample_skew_ms"], 50)
        self.assertFalse(result["receipt"]["evidence_complete"])
        self.assertFalse(result["assertion_result"]["passed"])
        self.assertIn("time skew", result["assertion_result"]["error"])

    def test_ue_performance_fault_is_capability_checked_and_restored(self):
        bridge = Bridge()
        executor = ChaosActionExecutor(bridge)
        started = executor.execute(
            self.handle,
            ChaosAction(
                action_id="start_cpu_fault",
                role_id="windows_client",
                at_seconds=5,
                action="start_performance_fault",
                parameters={
                    "fault": {
                        "id": "windows_client_game_thread_cpu_01",
                        "type": "game_thread_cpu",
                        "duration_seconds": 5,
                        "intensity": 8,
                        "pattern": "sustained",
                    }
                },
            ),
            self.artifacts,
            self.context,
        )
        stopped = executor.execute(
            self.handle,
            ChaosAction(
                action_id="stop_cpu_fault",
                role_id="windows_client",
                at_seconds=10,
                action="stop_performance_fault",
                parameters={"fault_id": "windows_client_game_thread_cpu_01"},
            ),
            self.artifacts,
            self.context,
        )

        self.assertTrue(started["receipt"]["pending_restore"])
        self.assertTrue(stopped["receipt"]["restored"])
        self.assertTrue(stopped["assertion_result"]["passed"])
        self.assertEqual(stopped["fault_result"]["provider"], "ue_performance_fault")
        overlay_messages = [payload for _device, payload in bridge.messages if payload.get("action") == "show_chaos_overlay"]
        self.assertEqual([message["phase"] for message in overlay_messages], ["active", "recovery"])

    def test_fault_overlay_is_broadcast_to_clients_but_not_the_server(self):
        bridge = Bridge()
        receipts = ChaosActionExecutor(bridge).show_fault_overlay(
            self.handle,
            phase="active",
            fault_type="packet_loss",
            target_role_id="server",
            duration_seconds=5,
            detail="packet_loss_percent=20",
            artifact_dir=self.artifacts,
        )

        self.assertEqual(receipts, [
            {"role_id": "windows_client", "phase": "active", "shown": True}
        ])
        self.assertEqual(bridge.messages[0][0], "bridge-win")
        self.assertEqual(bridge.messages[0][1]["fault_type"], "packet_loss")
        self.assertTrue((self.artifacts / "overlay_timeline.jsonl").is_file())

    def test_recovery_assertion_polls_until_metric_matches(self):
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        bridge = Bridge(
            [
                {"player": {"ready": False}},
                {"player": {"ready": True}},
            ]
        )
        evaluator = ChaosAssertionEvaluator(bridge, clock=lambda: now[0], sleep=sleep)
        plan = compile_chaos_plan(
            generate_chaos_case(ChaosCaseGenerateRequest(topology="windows"))
        )
        assertion = ChaosAssertion(
            assertion_id="recovers",
            phase="recovery",
            observer_role_id="windows_client",
            metric="player.ready",
            operator="equals",
            expected=True,
            within_seconds=2,
        )

        result = evaluator._evaluate_with_deadline(
            self.handle, assertion, "recovery", self.artifacts, self.context, plan.faults[0]
        )

        self.assertTrue(result["passed"])
        self.assertEqual(len(bridge.queries), 2)

    def test_query_latency_measures_bridge_round_trip(self):
        now = [0.0]

        class SlowBridge(Bridge):
            def query_state(self, *args, **kwargs):
                now[0] += 0.048
                return super().query_state(*args, **kwargs)

        evaluator = ChaosAssertionEvaluator(SlowBridge(), clock=lambda: now[0])
        assertion = ChaosAssertion(
            assertion_id="responsiveness", phase="during_fault",
            observer_role_id="windows_client", metric="observation.query_latency_ms",
            operator="less_than_or_equal", expected=20,
        )
        result = evaluator._evaluate_with_deadline(
            self.handle, assertion, "during_fault", self.artifacts, self.context, None
        )
        self.assertFalse(result["passed"])
        self.assertAlmostEqual(result["actual"], 48)
        self.assertEqual(result["valid_sample_count"], 1)

    def test_missing_metric_is_an_assertion_failure_with_evidence(self):
        evaluator = ChaosAssertionEvaluator(Bridge([{"player": {}}]))
        assertion = ChaosAssertion(
            assertion_id="missing",
            phase="during_fault",
            observer_role_id="windows_client",
            metric="player.ready",
            operator="equals",
            expected=True,
        )

        result = evaluator._evaluate_with_deadline(
            self.handle, assertion, "during_fault", self.artifacts, self.context, None
        )

        self.assertFalse(result["passed"])
        self.assertIn("state metric not found", result["error"])

    def test_recovery_records_each_sample_and_resets_stability(self):
        now = [0.0]
        bridge = Bridge([{"player": {"ready": value}} for value in [True, False, True, True, True]])
        evaluator = ChaosAssertionEvaluator(bridge, clock=lambda: now[0],
            sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        assertion = ChaosAssertion(assertion_id="stable", phase="recovery",
            observer_role_id="windows_client", metric="player.ready", operator="equals",
            expected=True, within_seconds=2, stable_for_seconds=0.5)
        result = evaluator._evaluate_with_deadline(self.handle, assertion, "recovery",
            self.artifacts, self.context, None)
        self.assertTrue(result["passed"])
        self.assertEqual(result["sample_count"], 5)
        self.assertEqual(result["elapsed_seconds"], 1)
        records = [json.loads(line) for line in (self.artifacts / "assertion_timeline.jsonl").read_text().splitlines()]
        self.assertEqual(len(records), 5)
        self.assertFalse(records[1]["passed"])

    def test_recovery_assertions_share_deadline(self):
        now = [0.0]
        evaluator = ChaosAssertionEvaluator(Bridge([{"player": {"ready": False}}]),
            clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        assertions = [ChaosAssertion(assertion_id=f"recover_{i}", phase="recovery",
            observer_role_id="windows_client", metric="player.ready", operator="equals",
            expected=True, within_seconds=1) for i in range(3)]
        results = evaluator._observe(self.handle, assertions, "recovery", self.artifacts, self.context, None)
        self.assertEqual(now[0], 1)
        self.assertTrue(all(not r["passed"] for r in results))
        self.assertTrue(all(r["sample_count"] > 1 for r in results))

    def test_during_fault_remembers_transient_violation(self):
        now = [0.0]
        evaluator = ChaosAssertionEvaluator(Bridge([{"player": {"ready": value}} for value in [True, False, True]]),
            clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        assertion = ChaosAssertion(assertion_id="continuous", phase="during_fault",
            observer_role_id="windows_client", metric="player.ready", operator="equals", expected=True)
        result = evaluator._observe(self.handle, [assertion], "during_fault", self.artifacts,
            self.context, None, observation_seconds=1)[0]
        self.assertFalse(result["passed"])
        self.assertTrue(result["actual"])
        self.assertEqual(result["sample_count"], 4)

    def test_during_fault_observes_until_actual_stop_after_planned_end(self):
        now = [0.0]
        stopped = threading.Event()

        def advance(seconds):
            now[0] += seconds
            if now[0] >= 2:
                stopped.set()

        bridge = Bridge([{"player": {"ready": True}}])
        evaluator = ChaosAssertionEvaluator(
            bridge, clock=lambda: now[0], sleep=advance,
        )
        assertion = ChaosAssertion(
            assertion_id="extended", phase="during_fault",
            observer_role_id="windows_client", metric="player.ready",
            operator="equals", expected=True,
        )
        result = evaluator._observe(
            self.handle, [assertion], "during_fault", self.artifacts,
            self.context, None, observation_seconds=1, stop_event=stopped,
        )[0]
        self.assertTrue(result["passed"])
        self.assertGreater(result["elapsed_seconds"], 1)
        self.assertGreater(result["sample_count"], 4)

    def test_late_recovery_response_cannot_pass(self):
        now = [0.0]
        class SlowBridge(Bridge):
            def query_state(self, *args, **kwargs):
                now[0] = 2
                return {"player": {"ready": True}}
        evaluator = ChaosAssertionEvaluator(SlowBridge(), clock=lambda: now[0])
        assertion = ChaosAssertion(assertion_id="late", phase="recovery",
            observer_role_id="windows_client", metric="player.ready", operator="equals",
            expected=True, within_seconds=1)
        result = evaluator._evaluate_with_deadline(self.handle, assertion, "recovery",
            self.artifacts, self.context, None)
        self.assertFalse(result["passed"])
        self.assertIn("deadline", result["error"])


if __name__ == "__main__":
    unittest.main()
