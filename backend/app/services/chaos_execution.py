from __future__ import annotations

import json
import math
import time
import threading
from pathlib import Path
from typing import Any, Callable

from app.services.chaos import ChaosAction, ChaosAssertion, ChaosPlan, PlannedNetworkFault
from app.services.fault_workload import require_workload_capability, validate_workload_receipt, validate_workload_payload
from app.services.fault_execution_report import build_fault_execution_report
from app.services.chaos_topology_runtime import ChaosTopologyHandle
from app.services.chaos_recording_adapter import ChaosRecordingAdapter
from app.services.execution_queue import ExecutionContext
from app.services.replay_bridge import ReplayBridgeHub


class ChaosActionExecutor:
    """Execute the deliberately small, auditable action vocabulary used by chaos cases."""
    _artifact_lock = threading.Lock()

    SUPPORTED_ACTIONS = {
        "query_state",
        "query_authority_pair",
        "start_replay",
        "resume_replay",
        "start_performance_fault",
        "stop_performance_fault",
    }

    def __init__(
        self,
        bridge: ReplayBridgeHub,
        recording_adapter: ChaosRecordingAdapter | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.bridge = bridge
        self.recording_adapter = recording_adapter
        self.clock = clock
        self.sleep = sleep
        self._pending_replays: dict[str, dict[str, Any]] = {}
        self._active_performance_faults: dict[str, dict[str, Any]] = {}

    def prepare_environment(
        self,
        handle: ChaosTopologyHandle,
        plan: ChaosPlan,
        artifact_dir: Path,
        context: ExecutionContext,
    ) -> dict[str, Any]:
        context.raise_if_cancelled()
        server = next(
            (node for node in handle.nodes.values() if node.kind == "dedicated_server"),
            None,
        )
        if server is None or not server.ready:
            raise RuntimeError("Chaos dedicated server is not ready for environment preparation")
        pose = plan.environment.initial_pose or {}
        options: dict[str, Any] = {
            "seed": plan.environment.seed,
            "bot_count": plan.environment.bot_count,
            "team_id": plan.environment.team_id,
            "refill_ammo": plan.environment.refill_ammo,
            "required_game_phase": plan.environment.required_game_phase,
            "control_yaw": float(pose.get("control_yaw", 0.0)),
            "control_pitch": float(pose.get("control_pitch", 0.0)),
        }
        if pose.get("location"):
            options["location"] = pose["location"]
        prepared = self.bridge.prepare_test_environment(server.bridge_device_id, options)
        (artifact_dir / "environment_preparation.json").write_text(
            json.dumps(prepared, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return prepared

    def execute(
        self,
        handle: ChaosTopologyHandle,
        action: ChaosAction,
        artifact_dir: Path,
        context: ExecutionContext,
    ) -> dict[str, Any]:
        context.raise_if_cancelled()
        if action.action not in self.SUPPORTED_ACTIONS:
            raise ValueError(f"Unsupported chaos action: {action.action}")
        node = handle.nodes.get(action.role_id)
        if node is None or not node.ready:
            raise RuntimeError(f"Chaos action role is not ready: {action.role_id}")
        started_ns = time.time_ns()
        if action.action == "query_state":
            fields = action.parameters.get("fields") or ["world", "player", "diagnostics"]
            if not isinstance(fields, list) or not all(isinstance(item, str) for item in fields):
                raise ValueError("query_state parameters.fields must be a list of strings")
            state = self.bridge.query_state(node.bridge_device_id, fields)
            receipt: dict[str, Any] = {"state": state}
            origin = action.parameters.get("minimum_displacement_from")
            minimum = action.parameters.get("minimum_displacement_2d")
            if origin is not None or minimum is not None:
                if not isinstance(origin, dict) or not isinstance(minimum, (int, float)):
                    raise ValueError(
                        "query_state displacement evidence requires an origin and numeric minimum"
                    )
                within_seconds = max(
                    0.0, float(action.parameters.get("within_seconds") or 0.0)
                )
                deadline = self.clock() + within_seconds
                while True:
                    position = (state.get("player") or {}).get("position") or {}
                    displacement = math.hypot(
                        float(position.get("x", 0)) - float(origin.get("x", 0)),
                        float(position.get("y", 0)) - float(origin.get("y", 0)),
                    )
                    if displacement >= float(minimum) or self.clock() >= deadline:
                        break
                    context.raise_if_cancelled()
                    self.sleep(min(0.1, max(0.0, deadline - self.clock())))
                    state = self.bridge.query_state(node.bridge_device_id, fields)
                    receipt["state"] = state
                receipt["displacement_2d"] = displacement
                receipt["minimum_displacement_2d"] = float(minimum)
                receipt["observation_seconds"] = within_seconds
                receipt["movement_observed"] = displacement >= float(minimum)
        elif action.action == "query_authority_pair":
            client_role_id = str(action.parameters.get("client_role_id") or "").strip()
            phase = str(action.parameters.get("phase") or "").strip()
            fault_id = str(action.parameters.get("fault_id") or "").strip()
            if not client_role_id or phase not in {"during_fault", "recovery"}:
                raise ValueError(
                    "query_authority_pair requires client_role_id and a valid phase"
                )
            client_node = handle.nodes.get(client_role_id)
            server_node = next(
                (candidate for candidate in handle.nodes.values()
                 if candidate.kind == "dedicated_server"),
                None,
            )
            if client_node is None or not client_node.ready:
                raise RuntimeError(f"Chaos client role is not ready: {client_role_id}")
            if server_node is None or not server_node.ready:
                raise RuntimeError("Chaos dedicated server is not ready")

            fields = ["world", "player", "diagnostics"]
            maximum_skew_ms = float(action.parameters.get("max_sample_skew_ms", 100.0))
            maximum_attempts = max(1, min(5, int(action.parameters.get("alignment_attempts", 3))))
            best_sample: dict[str, Any] | None = None
            for attempt in range(1, maximum_attempts + 1):
                before_started = self.clock()
                client_state_before = self.bridge.query_state(client_node.bridge_device_id, fields)
                before_finished = self.clock()
                client_player = client_state_before.get("player") or {}
                player_id = int(client_player.get("player_id", -1))
                if player_id < 0:
                    raise RuntimeError(
                        f"client role {client_role_id} did not expose a valid PlayerId"
                    )
                server_started = self.clock()
                server_state = self.bridge.query_state(
                    server_node.bridge_device_id,
                    fields,
                    player_id=player_id,
                )
                server_finished = self.clock()
                after_started = self.clock()
                client_state_after = self.bridge.query_state(client_node.bridge_device_id, fields)
                after_finished = self.clock()
                before_time = (before_started + before_finished) / 2
                server_time = (server_started + server_finished) / 2
                after_time = (after_started + after_finished) / 2
                before_position = self._position(client_state_before, client_role_id)
                after_position = self._position(client_state_after, client_role_id)
                denominator = after_time - before_time
                ratio = 0.5 if denominator <= 0 else max(0.0, min(1.0, (server_time - before_time) / denominator))
                client_position = {
                    axis: before_position[axis] + (after_position[axis] - before_position[axis]) * ratio
                    for axis in ("x", "y", "z")
                }
                sample_skew_ms = max(0.0, (after_time - before_time) * 1000)
                candidate = {
                    "client_state": client_state_before,
                    "client_state_after": client_state_after,
                    "server_state": server_state,
                    "client_position": client_position,
                    "client_position_before": before_position,
                    "client_position_after": after_position,
                    "server_position": self._position(server_state, "server"),
                    "sample_skew_ms": sample_skew_ms,
                    "alignment_attempts": attempt,
                    "interpolation_ratio": ratio,
                    "player_id": player_id,
                }
                if best_sample is None or sample_skew_ms < best_sample["sample_skew_ms"]:
                    best_sample = candidate
                if sample_skew_ms <= maximum_skew_ms:
                    break
            assert best_sample is not None
            client_state = best_sample["client_state"]
            server_state = best_sample["server_state"]
            client_position = best_sample["client_position"]
            server_position = best_sample["server_position"]
            player_id = best_sample["player_id"]
            position_error_2d = math.hypot(
                client_position["x"] - server_position["x"],
                client_position["y"] - server_position["y"],
            )
            receipt = {
                "client_role_id": client_role_id,
                "player_id": player_id,
                "phase": phase,
                "fault_id": fault_id,
                "client_position": client_position,
                "server_position": server_position,
                "position_error_2d": position_error_2d,
                "client_state": client_state,
                "client_state_after": best_sample["client_state_after"],
                "server_state": server_state,
                "alignment_method": "bracketed_client_interpolation",
                "sample_skew_ms": best_sample["sample_skew_ms"],
                "max_sample_skew_ms": maximum_skew_ms,
                "alignment_attempts": best_sample["alignment_attempts"],
                "interpolation_ratio": best_sample["interpolation_ratio"],
                "evidence_complete": best_sample["sample_skew_ms"] <= maximum_skew_ms,
            }
            if phase == "recovery":
                maximum = float(action.parameters.get("max_position_error_2d", 150.0))
                receipt["max_position_error_2d"] = maximum
                receipt["passed"] = receipt["evidence_complete"] and position_error_2d <= maximum
        elif action.action == "start_performance_fault":
            fault = action.parameters.get("fault")
            if not isinstance(fault, dict):
                raise ValueError("start_performance_fault requires parameters.fault")
            fault_type = str(fault.get("type") or "")
            fault_id = str(fault.get("id") or "")
            if not fault_type or not fault_id:
                raise ValueError("performance fault requires id and type")
            validate_workload_payload(fault)
            if node.bridge_device_id in self._active_performance_faults:
                raise RuntimeError(f"Chaos role already has an active fault: {action.role_id}")
            capability_state = self.bridge.query_performance_fault(node.bridge_device_id)
            capabilities = capability_state.get("capabilities") or {}
            require_workload_capability(fault, capabilities)
            if capabilities.get(fault_type) is not True:
                reason = capabilities.get(f"{fault_type}_reason") or "runtime unavailable"
                raise RuntimeError(
                    f"performance fault {fault_type} is unavailable on {action.role_id}: {reason}"
                )
            request_id, started = self.bridge.start_performance_fault(
                node.bridge_device_id, fault
            )
            self._active_performance_faults[node.bridge_device_id] = {
                "request_id": request_id,
                "fault": fault,
                "role_id": action.role_id,
                "started_event": started,
            }
            overlay = self.show_fault_overlay(
                handle,
                phase="active",
                fault_type=fault_type,
                target_role_id=action.role_id,
                duration_seconds=float(fault.get("duration_seconds") or 0),
                detail=self._performance_fault_overlay_detail(fault),
                artifact_dir=artifact_dir,
            )
            receipt = {
                "fault_id": fault_id,
                "fault_type": fault_type,
                "requested_fault": fault,
                "capabilities": capabilities,
                "started_event": started,
                "pending_restore": True,
                "overlay": overlay,
            }
        elif action.action == "stop_performance_fault":
            active = self._active_performance_faults.get(node.bridge_device_id)
            if active is None:
                raise RuntimeError(f"Chaos role has no active performance fault: {action.role_id}")
            expected_fault_id = str(action.parameters.get("fault_id") or "")
            fault = active["fault"]
            if expected_fault_id and expected_fault_id != str(fault.get("id") or ""):
                raise RuntimeError(
                    f"active performance fault does not match stop action: {expected_fault_id}"
                )
            duration = float(fault.get("duration_seconds") or 0)
            finished = self.bridge.wait_performance_fault_finished(
                node.bridge_device_id,
                active["request_id"],
                max(10.0, duration + float(fault.get("stop_timeout_seconds", 5)) + 5.0),
            )
            fault_report = build_fault_execution_report(fault, active["started_event"], finished)
            self._append(artifact_dir / "fault_execution_reports.jsonl", fault_report)
            if finished.get("event") != "performance_fault_stopped":
                raise RuntimeError(f"performance fault did not restore cleanly: {finished}")
            restored_state = self.bridge.query_performance_fault(node.bridge_device_id)
            workload_evidence = validate_workload_receipt(fault, finished)
            restoration_verified = (
                finished.get("restoration_verified") is True
                if str(fault.get("type") or "") in {"world_time_dilation", "gpu"}
                else True
            )
            restored = restored_state.get("active") is False and restoration_verified
            self._active_performance_faults.pop(node.bridge_device_id, None)
            overlay = self.show_fault_overlay(
                handle,
                phase="recovery",
                fault_type=str(fault.get("type") or ""),
                target_role_id=action.role_id,
                duration_seconds=3.0,
                detail="fault restored; validating recovery",
                artifact_dir=artifact_dir,
            )
            receipt = {
                "fault_id": str(fault.get("id") or ""),
                "fault_type": str(fault.get("type") or ""),
                "requested_fault": fault,
                "started_event": active["started_event"],
                "stopped_event": finished,
                "restored_state": restored_state,
                "restored": restored,
                "workload_evidence": workload_evidence,
                "fault_report": fault_report,
                "overlay": overlay,
            }
        elif action.action == "resume_replay":
            self.bridge.send(node.bridge_device_id, {"action": "resume_replay"})
            resumed = self.bridge.wait_for_event(
                node.bridge_device_id, {"replay_resumed", "replay_failed"}, 10
            )
            if resumed.get("event") == "replay_failed":
                raise RuntimeError(f"ReplayBridge could not resume replay: {resumed}")
            receipt = {"resumed_event": resumed}
        else:
            options = action.parameters.get("options")
            recording_id = str(action.parameters.get("recording_id") or "").strip()
            replay_metadata: dict[str, Any] = {}
            if recording_id:
                if self.recording_adapter is None:
                    raise RuntimeError("recording-backed chaos replay is not configured")
                sequence, warnings, recording = self.recording_adapter.compile(recording_id)
                options = {
                    "sequence_json": json.dumps(
                        sequence, ensure_ascii=False, separators=(",", ":")
                    )
                }
                if action.parameters.get("anchor_action_index") is not None:
                    options["checkpoint_before_action_index"] = int(
                        action.parameters["anchor_action_index"]
                    )
                replay_metadata = {
                    "recording_id": recording_id,
                    "recording_name": recording.get("name"),
                    "action_count": len(sequence["actions"]),
                    "duration_seconds": sequence["end_time_us"] / 1_000_000,
                    "warnings": warnings,
                }
            if not isinstance(options, dict):
                raise ValueError("start_replay requires parameters.options or recording_id")
            previous_receipt = self._pending_replays.pop(node.bridge_device_id, None)
            if previous_receipt and previous_receipt.pop("pending_completion", False):
                previous_completed = self.bridge.wait_for_event(
                    node.bridge_device_id, {"replay_complete", "replay_failed"}, 30
                )
                if previous_completed.get("event") == "replay_failed":
                    raise RuntimeError(
                        f"ReplayBridge previous chaos action failed: {previous_completed}"
                    )
                previous_receipt["completed_event"] = previous_completed
            self.bridge.clear_events(node.bridge_device_id, event_prefix="replay_")
            self.bridge.send(
                node.bridge_device_id,
                {"action": "start_replay", "options": options},
            )
            started = self.bridge.wait_for_event(
                node.bridge_device_id, {"replay_started", "replay_failed"}, 30
            )
            if started.get("event") == "replay_failed":
                raise RuntimeError(f"ReplayBridge rejected chaos action: {started}")
            receipt = {"started_event": started, **replay_metadata}
            if action.parameters.get("anchor_action_index") is not None:
                checkpoint = self.bridge.wait_for_event(
                    node.bridge_device_id, {"replay_checkpoint", "replay_failed"}, 330
                )
                if checkpoint.get("event") == "replay_failed":
                    raise RuntimeError(f"ReplayBridge checkpoint failed: {checkpoint}")
                expected_index = int(action.parameters["anchor_action_index"])
                if int(checkpoint.get("action_index", -1)) != expected_index:
                    raise RuntimeError(
                        f"ReplayBridge paused at action {checkpoint.get('action_index')}, "
                        f"expected {expected_index}"
                    )
                receipt["checkpoint_event"] = checkpoint
            if action.parameters.get("wait_for_completion", True):
                completed = self.bridge.wait_for_event(
                    node.bridge_device_id, {"replay_complete", "replay_failed"}, 330
                )
                if completed.get("event") == "replay_failed":
                    raise RuntimeError(f"ReplayBridge chaos action failed: {completed}")
                receipt["completed_event"] = completed
            else:
                receipt["pending_completion"] = True
                self._pending_replays[node.bridge_device_id] = receipt
        record = {
            "action_id": action.action_id,
            "role_id": action.role_id,
            "action": action.action,
            "planned_at_seconds": action.at_seconds,
            "actual_start_ns": started_ns,
            "actual_end_ns": time.time_ns(),
            "receipt": receipt,
        }
        if action.action == "query_state" and "movement_observed" in receipt:
            assertion = {
                "assertion_id": action.action_id,
                "phase": "during_fault",
                "fault_id": action.parameters.get("fault_id"),
                "observer_role_id": action.role_id,
                "metric": "recording.displacement_2d",
                "operator": "greater_than_or_equal",
                "expected": receipt["minimum_displacement_2d"],
                "actual": receipt["displacement_2d"],
                "passed": receipt["movement_observed"],
                "error": "" if receipt["movement_observed"] else "recorded movement was not observed",
                "evaluated_at_ns": time.time_ns(),
            }
            record["assertion_result"] = assertion
            self._append(artifact_dir / "assertion_timeline.jsonl", assertion)
        elif action.action == "query_authority_pair" and receipt["phase"] == "recovery":
            assertion = {
                "assertion_id": f"{receipt['client_role_id']}_server_position_converged",
                "phase": "recovery",
                "fault_id": receipt["fault_id"] or None,
                "observer_role_id": action.role_id,
                "subject_role_id": receipt["client_role_id"],
                "metric": "client_server.position_error_2d",
                "operator": "less_than_or_equal",
                "expected": receipt["max_position_error_2d"],
                "actual": receipt["position_error_2d"],
                "passed": receipt["passed"],
                "error": (
                    "authority samples exceeded the allowed time skew"
                    if not receipt["evidence_complete"]
                    else "positions did not converge within the allowed error"
                    if not receipt["passed"]
                    else ""
                ),
                "evidence_complete": receipt["evidence_complete"],
                "evaluated_at_ns": time.time_ns(),
            }
            record["assertion_result"] = assertion
            self._append(artifact_dir / "assertion_timeline.jsonl", assertion)
        elif action.action == "stop_performance_fault":
            assertion = {
                "assertion_id": f"{receipt['fault_id']}_restored",
                "phase": "recovery",
                "fault_id": receipt["fault_id"],
                "observer_role_id": action.role_id,
                "metric": "performance_fault.active",
                "operator": "equals",
                "expected": False,
                "actual": not receipt["restored"],
                "passed": receipt["restored"],
                "error": "" if receipt["restored"] else "runtime still reports an active fault",
                "evaluated_at_ns": time.time_ns(),
            }
            record["assertion_result"] = assertion
            record["fault_result"] = {
                "fault_id": receipt["fault_id"],
                "fault_type": receipt["fault_type"],
                "provider": "ue_performance_fault",
                "role_id": action.role_id,
                "start_event": receipt["started_event"],
                "stop_event": receipt["stopped_event"],
                "restored": receipt["restored"],
            }
            self._append(artifact_dir / "assertion_timeline.jsonl", assertion)
        self._append(artifact_dir / "action_timeline.jsonl", record)
        return record

    @staticmethod
    def _position(state: dict[str, Any], role_id: str) -> dict[str, float]:
        position = (state.get("player") or {}).get("position")
        if not isinstance(position, dict):
            raise RuntimeError(f"Chaos role {role_id} did not expose a player position")
        try:
            return {
                "x": float(position["x"]),
                "y": float(position["y"]),
                "z": float(position.get("z", 0.0)),
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(
                f"Chaos role {role_id} exposed an invalid player position"
            ) from exc

    def finish_pending_replays(
        self,
        handle: ChaosTopologyHandle,
        action_results: list[dict[str, Any]],
        artifact_dir: Path,
        context: ExecutionContext,
    ) -> None:
        for result in action_results:
            receipt = result.get("receipt") or {}
            if not receipt.pop("pending_completion", False):
                continue
            context.raise_if_cancelled()
            node = handle.nodes[result["role_id"]]
            timeout = max(30.0, float(receipt.get("duration_seconds") or 0) + 30.0)
            completed = self.bridge.wait_for_event(
                node.bridge_device_id, {"replay_complete", "replay_failed"}, timeout
            )
            if completed.get("event") == "replay_failed":
                raise RuntimeError(f"ReplayBridge chaos action failed: {completed}")
            receipt["completed_event"] = completed
            self._pending_replays.pop(node.bridge_device_id, None)
            result["actual_end_ns"] = time.time_ns()
            self._append(
                artifact_dir / "action_timeline.jsonl",
                {"event": "replay_completed", **result},
            )

    def restore_all_performance_faults(self, artifact_dir: Path) -> list[str]:
        errors: list[str] = []
        for device_id, active in list(self._active_performance_faults.items()):
            try:
                event = self.bridge.stop_performance_fault(device_id, timeout_seconds=3)
                if event.get("event") == "performance_fault_failed":
                    raise RuntimeError(event.get("detail") or "performance fault restoration failed")
                self._append(
                    artifact_dir / "action_timeline.jsonl",
                    {
                        "event": "performance_fault_cleanup",
                        "role_id": active["role_id"],
                        "fault_id": active["fault"].get("id"),
                        "receipt": event,
                    },
                )
            except Exception as exc:
                errors.append(
                    f"{active['fault'].get('id')}: {type(exc).__name__}: {exc}"
                )
            finally:
                self._active_performance_faults.pop(device_id, None)
        return errors

    def show_fault_overlay(
        self,
        handle: ChaosTopologyHandle,
        *,
        phase: str,
        fault_type: str = "",
        target_role_id: str = "",
        duration_seconds: float = 0.0,
        detail: str = "",
        artifact_dir: Path | None = None,
    ) -> list[dict[str, Any]]:
        """Best-effort broadcast of a test-only in-game overlay to every client role."""
        receipts: list[dict[str, Any]] = []
        payload = {
            "action": "show_chaos_overlay",
            "phase": phase,
            "fault_type": fault_type,
            "target_role_id": target_role_id,
            "duration_seconds": duration_seconds,
            "detail": detail,
        }
        for role_id, node in handle.nodes.items():
            if node.kind == "dedicated_server" or not node.ready:
                continue
            receipt = {"role_id": role_id, "phase": phase, "shown": False}
            try:
                self.bridge.send(node.bridge_device_id, payload)
                receipt["shown"] = True
            except Exception as exc:
                receipt["error"] = f"{type(exc).__name__}: {exc}"
            receipts.append(receipt)
        if artifact_dir is not None:
            self._append(
                artifact_dir / "overlay_timeline.jsonl",
                {"at_ns": time.time_ns(), "payload": payload, "receipts": receipts},
            )
        return receipts

    @staticmethod
    def _performance_fault_overlay_detail(fault: dict[str, Any]) -> str:
        parts = []
        if fault.get("intensity") is not None:
            parts.append(f"intensity={fault['intensity']}")
        if fault.get("pattern"):
            parts.append(f"pattern={fault['pattern']}")
        return " | ".join(parts)

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with ChaosActionExecutor._artifact_lock, path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


class ChaosAssertionEvaluator:
    """Evaluate role-local state paths and retain every observation as evidence."""

    def __init__(
        self,
        bridge: ReplayBridgeHub,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.bridge = bridge
        self.clock = clock
        self.sleep = sleep

    def evaluate_phase(
        self, handle, plan, phase, artifact_dir, context, fault=None,
        phase_origin=None, observation_seconds=0, stop_event=None,
    ) -> list[dict[str, Any]]:
        assertions = [item for item in plan.assertions if item.phase == phase
                      and (item.fault_id is None or (fault and item.fault_id == fault.fault_id))]
        return self._observe(handle, assertions, phase, artifact_dir, context, fault,
                             phase_origin, observation_seconds, stop_event)

    def _evaluate_with_deadline(
        self, handle, assertion, phase, artifact_dir, context, fault,
    ) -> dict[str, Any]:
        return self._observe(handle, [assertion], phase, artifact_dir, context, fault)[0]

    def _observe(self, handle, assertions, phase, artifact_dir, context, fault,
                 phase_origin=None, observation_seconds=0, stop_event=None):
        origin = self.clock() if phase_origin is None else phase_origin
        pending = {a.assertion_id: {"assertion": a, "stable_since": None,
                   "samples": 0, "valid_samples": 0, "errors": 0, "violation": False} for a in assertions}
        results = {}
        while pending:
            for key, entry in list(pending.items()):
                context.raise_if_cancelled()
                assertion = entry["assertion"]
                window = assertion.within_seconds or observation_seconds
                deadline = origin + window
                continuous = phase in {"during_fault", "cooldown"} and observation_seconds > 0
                # A fault may outlive its planned end when an earlier action runs
                # late. Keep observing until the scheduler actually stops it.
                if phase == "during_fault" and stop_event is not None:
                    deadline = float("inf")
                window_ended = self.clock() >= deadline or (stop_event is not None and stop_event.is_set())
                if continuous and window_ended and entry.get("last"):
                    record = dict(entry["last"], final=True, passed=not entry["violation"])
                    if not record["passed"]:
                        record["error"] = "metric violated during fault window"
                    results[key] = record
                    ChaosActionExecutor._append(artifact_dir / "assertion_results.jsonl", record)
                    del pending[key]
                    continue
                actual, passed, error = None, False, ""
                try:
                    if assertion.subject_role_id not in {None, assertion.observer_role_id}:
                        raise ValueError("cross-role state assertions require an authority observer")
                    node = handle.nodes.get(assertion.observer_role_id)
                    if node is None or not node.ready:
                        raise RuntimeError("observer role is not ready")
                    if continuous and window_ended:
                        raise TimeoutError("observation window ended before any sample was collected")
                    if window and self.clock() > deadline:
                        raise TimeoutError("observation deadline exceeded")
                    query_started = self.clock()
                    state = self.bridge.query_state(
                        node.bridge_device_id, [assertion.metric.split(".", 1)[0]],
                        timeout_seconds=min(1.0, max(0.001, deadline - self.clock())) if window else 1.0,
                    )
                    state = {**state, "observation": {
                        "query_latency_ms": max(0.0, (self.clock() - query_started) * 1000),
                        "scope": "game_state_query_round_trip",
                    }}
                    if continuous and stop_event is not None and stop_event.is_set():
                        if entry.get("last"):
                            continue  # Do not classify a post-restoration response as a fault sample.
                        raise TimeoutError("fault ended before observation response")
                    actual = self._resolve(state, assertion.metric)
                    passed = self._compare(actual, assertion.operator, assertion.expected)
                    entry["valid_samples"] += 1
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                context.raise_if_cancelled()
                now = self.clock()
                if window and now > deadline:
                    passed = False
                    error = error or "observation arrived after deadline"
                entry["samples"] += 1
                entry["errors"] += bool(error)
                entry["violation"] |= not passed
                if passed:
                    if entry["stable_since"] is None:
                        entry["stable_since"] = now
                else:
                    entry["stable_since"] = None
                stable = now - entry["stable_since"] if entry["stable_since"] is not None else 0
                accepted = passed and stable >= assertion.stable_for_seconds
                finished = ((now >= deadline or window_ended or (stop_event is not None and stop_event.is_set()))
                            if continuous else accepted or not window or now >= deadline)
                record = self._record(artifact_dir, assertion, phase, fault, actual, passed, error,
                    elapsed_seconds=max(0, now - origin), sample_count=entry["samples"],
                    stable_seconds=stable, valid_sample_count=entry["valid_samples"],
                    evidence_complete=not (continuous and entry["errors"]), final=finished)
                entry["last"] = record
                if finished:
                    record = dict(record)
                    record["passed"] = not entry["violation"] if continuous else accepted
                    if not record["passed"] and not record["error"]:
                        record["error"] = ("metric violated during fault window" if continuous
                                           else "recovery deadline or stability requirement not met")
                    results[key] = record
                    ChaosActionExecutor._append(artifact_dir / "assertion_results.jsonl", record)
                    del pending[key]
            if pending:
                next_deadline = min(
                    float("inf") if phase == "during_fault" and stop_event is not None
                    else origin + (e["assertion"].within_seconds or observation_seconds)
                    for e in pending.values()
                )
                self.sleep(min(0.25, max(0, next_deadline - self.clock())))
        return [results[a.assertion_id] for a in assertions]

    @staticmethod
    def _resolve(state: dict[str, Any], path: str) -> Any:
        value: Any = state
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                raise KeyError(f"state metric not found: {path}")
            value = value[part]
        return value

    @staticmethod
    def _compare(actual: Any, operator: str, expected: Any) -> bool:
        if operator == "equals":
            return actual == expected
        if operator == "not_equals":
            return actual != expected
        if operator == "less_than":
            return actual < expected
        if operator == "less_than_or_equal":
            return actual <= expected
        if operator == "greater_than":
            return actual > expected
        if operator == "greater_than_or_equal":
            return actual >= expected
        if operator == "contains":
            return expected in actual
        if operator == "not_contains":
            return expected not in actual
        raise ValueError(f"Unsupported assertion operator: {operator}")

    def _record(
        self,
        artifact_dir: Path,
        assertion: ChaosAssertion,
        phase: str,
        fault: PlannedNetworkFault | None,
        actual: Any,
        passed: bool,
        error: str,
        **observation: Any,
    ) -> dict[str, Any]:
        record = {
            "assertion_id": assertion.assertion_id,
            "phase": phase,
            "fault_id": fault.fault_id if fault else None,
            "observer_role_id": assertion.observer_role_id,
            "metric": assertion.metric,
            "operator": assertion.operator,
            "expected": assertion.expected,
            "actual": actual,
            "passed": passed,
            "error": error,
            "evaluated_at_ns": time.time_ns(),
            **observation,
        }
        ChaosActionExecutor._append(artifact_dir / "assertion_timeline.jsonl", record)
        return record
