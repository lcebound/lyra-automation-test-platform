from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.database import Database
from app.services.execution_queue import ExecutionContext, ExecutionCancelled, PersistentExecutionQueue
from app.services.fault_workload import require_workload_capability, validate_workload_receipt
from app.services.fault_execution_report import build_fault_execution_report
from app.services.performance_faults import (
    DETECTOR_VERSION,
    DetectorConfig,
    FaultPlan,
    FaultPlanConfig,
    GroundTruthInterval,
    RobustPerformanceDetector,
    ResourceTelemetryPoint,
    TelemetryPoint,
    evaluate_detections,
    generate_fault_plan,
)
from app.services.performance_ingest import PerformanceIngestStore
from app.services.performance_fault_runtime import PerformanceFaultTargetRuntime, PerformanceFaultRuntimeHandle
from app.services.replay_bridge import ReplayBridgeHub, ReplayBridgeSequenceCompiler
from app.storage.schema import performance_fault_plans, performance_fault_runs


class PerformanceFaultRunCreate(BaseModel):
    target_platform: str = Field(pattern="^(android|windows|windows_client)$")
    device_id: str = Field(min_length=1, max_length=255)
    plan: FaultPlanConfig
    priority: int = Field(default=50, ge=0, le=100)


class PerformanceFaultService:
    def __init__(
        self,
        database: Database,
        queue: PersistentExecutionQueue,
        bridge: ReplayBridgeHub,
        ingest: PerformanceIngestStore,
        artifact_root: Path,
        runtime: PerformanceFaultTargetRuntime | None = None,
        recording_root: Path | None = None,
    ) -> None:
        self.database = database
        self.queue = queue
        self.bridge = bridge
        self.ingest = ingest
        self.artifact_root = artifact_root
        self.runtime = runtime
        self.recording_root = recording_root or artifact_root.parent / "recordings"
        self.replay_compiler = ReplayBridgeSequenceCompiler()
        self.database.initialize_schema()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def create_run(self, request: PerformanceFaultRunCreate) -> dict[str, Any]:
        if request.plan.recording_id:
            recording = self._load_recording(request.plan.recording_id)
            self.replay_compiler.compile(recording)
        if request.plan.reference_control_run_id:
            reference = self.get_run(request.plan.reference_control_run_id)
            if reference is None:
                raise ValueError("reference control run does not exist")
            if not reference["plan"].get("control") or reference["status"] != "completed":
                raise ValueError("reference run must be a completed control run")
            if reference["target_platform"] != request.target_platform or reference["device_id"] != request.device_id:
                raise ValueError("reference control run must use the same platform and device")
            reference_plan = reference["plan"]
            for field in (
                "scenario_id", "recording_id", "quality_profile", "build_commit",
                "expected_frame_budget_ms",
            ):
                if reference_plan.get(field) != getattr(request.plan, field):
                    raise ValueError(f"reference control run has a different {field}")
        plan = generate_fault_plan(request.plan)
        plan_id = str(uuid.uuid4())
        run_id = str(uuid.uuid4())
        session_id = f"perf-fault-{run_id}"
        artifact_dir = self.artifact_root / run_id
        created_at = self._now()
        with self.database.engine.begin() as connection:
            existing = connection.execute(
                select(performance_fault_plans.c.id).where(performance_fault_plans.c.digest == plan.digest)
            ).first()
            if existing:
                plan_id = existing.id
            else:
                connection.execute(performance_fault_plans.insert().values(
                    id=plan_id,
                    seed=str(request.plan.seed),
                    is_control=int(request.plan.control),
                    digest=plan.digest,
                    config=request.plan.model_dump_json(),
                    plan=plan.model_dump_json(),
                    created_at=created_at,
                ))
            connection.execute(performance_fault_runs.insert().values(
                id=run_id,
                plan_id=plan_id,
                job_id="",
                session_id=session_id,
                target_platform=request.target_platform,
                device_id=request.device_id,
                status="queued",
                artifact_dir=str(artifact_dir),
                capabilities="{}",
                detection="[]",
                evaluation="{}",
                error="",
                created_at=created_at,
                started_at=None,
                finished_at=None,
            ))
        job = self.queue.enqueue(
            "performance_fault_run",
            {"run_id": run_id},
            job_key=f"performance-fault:{run_id}",
            target_platform=request.target_platform,
            target_id=request.device_id,
            priority=request.priority,
        )
        with self.database.engine.begin() as connection:
            connection.execute(
                performance_fault_runs.update()
                .where(performance_fault_runs.c.id == run_id)
                .values(job_id=job["id"])
            )
        result = self.get_run(run_id)
        assert result is not None
        return result

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.database.engine.connect() as connection:
            row = connection.execute(
                select(performance_fault_runs, performance_fault_plans.c.plan)
                .join(performance_fault_plans, performance_fault_runs.c.plan_id == performance_fault_plans.c.id)
                .where(performance_fault_runs.c.id == run_id)
            ).mappings().first()
        return self._decode_run(row) if row else None

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(performance_fault_runs, performance_fault_plans.c.plan)
                .join(performance_fault_plans, performance_fault_runs.c.plan_id == performance_fault_plans.c.id)
                .order_by(performance_fault_runs.c.created_at.desc())
                .limit(max(1, min(limit, 100)))
            ).mappings().all()
        return [self._decode_run(row) for row in rows]

    @staticmethod
    def _decode_run(row) -> dict[str, Any]:
        result = dict(row)
        for field, fallback in (("plan", {}), ("capabilities", {}), ("detection", []), ("evaluation", {})):
            result[field] = json.loads(result.get(field) or json.dumps(fallback))
        return result

    def execute_job(self, payload: dict[str, Any], context: ExecutionContext) -> dict[str, Any]:
        run_id = str(payload["run_id"])
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(f"Performance fault run not found: {run_id}")
        plan = FaultPlan.model_validate(run["plan"])
        artifact_dir = Path(run["artifact_dir"])
        artifact_dir.mkdir(parents=True, exist_ok=True)
        self._write_json(artifact_dir / "plan.json", plan.model_dump())
        self._update_run(run_id, status="running", started_at=self._now(), error="")
        ground_truth: list[GroundTruthInterval] = []
        fault_receipts: dict[str, dict] = {}
        execution_error: Exception | None = None
        cleanup_errors: list[str] = []
        observation_started = False
        runtime_handle: PerformanceFaultRuntimeHandle | None = None
        gate: dict[str, Any] = {"status": "not_started"}
        experiment_validity = "valid"
        validity_reasons: list[str] = []
        detector_config = DetectorConfig(expected_frame_budget_ms=plan.expected_frame_budget_ms)
        recording = self._load_recording(plan.recording_id) if plan.recording_id else None
        replay_sequence: dict[str, Any] | None = None
        replay_warnings: list[str] = []
        replay_result: dict[str, Any] = {"status": "not_configured"}
        if recording:
            replay_sequence, replay_warnings = self.replay_compiler.compile(recording)
            self._write_json(
                artifact_dir / "scenario.json",
                {
                    "recording_id": plan.recording_id,
                    "name": recording.get("name"),
                    "map_name": recording.get("map_name"),
                    "action_count": len(replay_sequence["actions"]),
                    "duration_seconds": replay_sequence["end_time_us"] / 1_000_000,
                    "warnings": replay_warnings,
                },
            )
        try:
            context.raise_if_cancelled()
            if self.runtime is not None:
                runtime_handle = self.runtime.prepare(
                    run["target_platform"], run["device_id"], artifact_dir, context, recording
                )
            if recording and runtime_handle and runtime_handle.server_device_id:
                environment = recording.get("test_environment") or {}
                initial_pose = recording.get("initial_pose") or {}
                prepare_options = {
                    "seed": int(environment.get("seed", 1001)),
                    "bot_count": int(environment.get("bot_count", 0)),
                    "team_id": int(environment.get("team_id", 1)),
                    "control_yaw": float(initial_pose.get("control_yaw", 0.0)),
                    "control_pitch": float(initial_pose.get("control_pitch", 0.0)),
                    "refill_ammo": True,
                    "required_game_phase": str(
                        environment.get("required_game_phase", "ShooterGame.GamePhase.Playing")
                    ),
                }
                if initial_pose.get("location"):
                    prepare_options["location"] = initial_pose["location"]
                prepared = self.bridge.prepare_test_environment(
                    runtime_handle.server_device_id, prepare_options
                )
                self._write_json(artifact_dir / "environment_preparation.json", prepared)
                time.sleep(0.75)
            capabilities = self.bridge.query_performance_fault(run["device_id"])
            self._update_run(run_id, capabilities=json.dumps(capabilities, ensure_ascii=False))
            runtime_capabilities = capabilities.get("capabilities", {})
            for fault in plan.faults:
                require_workload_capability(fault.model_dump(), runtime_capabilities)
            unavailable = [fault.type for fault in plan.faults if runtime_capabilities.get(fault.type) is False]
            if unavailable:
                experiment_validity = "inconclusive"
                validity_reasons.extend(f"runtime_capability_unavailable:{item}" for item in unavailable)
            self.bridge.begin_observation_window(run["device_id"], run["session_id"])
            observation_started = True
            started_monotonic = time.monotonic()
            self._wait_until(started_monotonic + plan.warmup_seconds, context)
            baseline_ready, gate = self._wait_for_stable_baseline(
                run["session_id"], detector_config, plan.baseline_timeout_seconds, context
            )
            if not baseline_ready:
                experiment_validity = "invalid_environment"
                validity_reasons.append("stable_baseline_not_found_before_timeout")
            environment = self._environment_manifest(run, plan, capabilities, gate)
            if baseline_ready and plan.reference_control_run_id:
                mismatch = self._control_environment_mismatch(plan.reference_control_run_id, environment)
                if mismatch:
                    experiment_validity = "invalid_environment"
                    validity_reasons.extend(mismatch)
            schedule_origin = time.monotonic()
            if experiment_validity == "valid":
                if replay_sequence:
                    required_seconds = max(
                        (
                            fault.planned_start_seconds - plan.warmup_seconds
                            + fault.duration_seconds + plan.cooldown_seconds
                            for fault in plan.faults
                        ),
                        default=plan.cooldown_seconds,
                    )
                    replay_duration = replay_sequence["end_time_us"] / 1_000_000
                    if replay_duration < required_seconds:
                        raise ValueError(
                            f"recording duration {replay_duration:.3f}s is shorter than the "
                            f"fault/cooldown window {required_seconds:.3f}s"
                        )
                    if run["target_platform"] in {"windows", "windows_client"}:
                        replay_sequence["has_initial_pose"] = False
                    self.bridge.clear_events(run["device_id"])
                    replay_sent_at = time.time()
                    self.bridge.send(
                        run["device_id"],
                        {
                            "action": "start_replay",
                            "options": {
                                "sequence_json": json.dumps(
                                    replay_sequence, ensure_ascii=False, separators=(",", ":")
                                )
                            },
                        },
                    )
                    replay_started = self.bridge.wait_for_event(
                        run["device_id"], {"replay_started", "replay_failed"}, 30
                    )
                    if replay_started.get("event") == "replay_failed":
                        raise RuntimeError(f"ReplayBridge rejected performance scenario: {replay_started}")
                    replay_result = {
                        "status": "running",
                        "recording_id": plan.recording_id,
                        "started_event": replay_started,
                        "sent_at": replay_sent_at,
                    }
                    schedule_origin = time.monotonic()
                for fault in plan.faults:
                    jitter_after_warmup = max(0.0, fault.planned_start_seconds - plan.warmup_seconds)
                    self._wait_until(schedule_origin + jitter_after_warmup, context)
                    request_id, started = self.bridge.start_performance_fault(run["device_id"], fault.model_dump())
                    fault_receipts[fault.id] = {"started": started}
                    finished = self.bridge.wait_performance_fault_finished(
                        run["device_id"], request_id, fault.duration_seconds + fault.stop_timeout_seconds + 5
                    )
                    fault_receipts[fault.id]["finished"] = finished
                    status = "completed" if finished.get("event") == "performance_fault_stopped" else "failed"
                    evidence = finished.get("workload_evidence") or {}
                    ground_truth.append(GroundTruthInterval(
                        fault_id=fault.id,
                        type=fault.type,
                        actual_start_ns=int(started.get("actual_start_ns") or 0),
                        actual_end_ns=int(finished.get("actual_end_ns") or 0),
                        actual_intensity=float(started.get("actual_intensity", fault.intensity)),
                        status=status,
                        detail=str(finished.get("detail", "")),
                        workload_evidence=evidence,
                    ))
                    if status != "completed":
                        raise RuntimeError(f"Fault {fault.id} failed: {finished.get('detail') or finished}")
                    try:
                        validate_workload_receipt(fault.model_dump(), finished)
                    except RuntimeError:
                        ground_truth[-1].status = "failed"
                        raise
                final_offset = max(
                    (fault.planned_start_seconds - plan.warmup_seconds + fault.duration_seconds for fault in plan.faults),
                    default=0.0,
                )
                self._wait_until(schedule_origin + final_offset + plan.cooldown_seconds, context)
                if replay_sequence:
                    replay_finished = self.bridge.wait_for_event(
                        run["device_id"],
                        {"replay_complete", "replay_failed"},
                        replay_sequence["end_time_us"] / 1_000_000 + 30,
                    )
                    if replay_finished.get("event") == "replay_failed":
                        raise RuntimeError(f"Performance scenario replay failed: {replay_finished}")
                    replay_result.update(status="completed", finished_event=replay_finished)
        except Exception as exc:
            execution_error = exc
        finally:
            self._update_run(run_id, status="recovering")
            if observation_started:
                try:
                    cleanup = self.bridge.stop_performance_fault(run["device_id"], timeout_seconds=max(
                        (fault.stop_timeout_seconds + 2 for fault in plan.faults), default=7))
                    if cleanup.get("event") == "performance_fault_failed" and cleanup.get("restoration_verified") is not True:
                        cleanup_errors.append(str(cleanup.get("detail") or "fault stop failed"))
                    cleanup_fault_id = cleanup.get("fault_id")
                    if cleanup_fault_id in fault_receipts:
                        fault_receipts[cleanup_fault_id]["cleanup"] = cleanup
                        fault_receipts[cleanup_fault_id].setdefault("finished", cleanup)
                except Exception as exc:
                    cleanup_errors.append(f"fault stop: {type(exc).__name__}: {exc}")
                try:
                    self.bridge.end_observation_window(run["device_id"], run["session_id"])
                except Exception as exc:
                    cleanup_errors.append(f"observation stop: {type(exc).__name__}: {exc}")
            if runtime_handle is not None and self.runtime is not None:
                # EndCollectionWindow queues its final HTTP batch on the UE reporter.
                # Give that bounded flush a chance to leave the process before teardown.
                time.sleep(0.5)
                try:
                    self.runtime.stop(runtime_handle)
                except Exception as exc:
                    cleanup_errors.append(f"runtime stop: {type(exc).__name__}: {exc}")
            self._write_jsonl(artifact_dir / "ground_truth.jsonl", ground_truth)
            self._write_json(artifact_dir / "scenario_result.json", replay_result)
            self._write_json(artifact_dir / "fault_receipts.json", fault_receipts)
            self._write_json(artifact_dir / "cleanup.json", {"status": "unconfirmed" if cleanup_errors else "completed",
                                                            "errors": cleanup_errors})
        if cleanup_errors and execution_error is None:
            execution_error = RuntimeError("Cleanup unconfirmed: " + "; ".join(cleanup_errors))
        if execution_error is not None:
            fault_reports = [build_fault_execution_report(fault.model_dump(),
                fault_receipts.get(fault.id, {}).get("started", {}),
                fault_receipts.get(fault.id, {}).get("finished", {}), comparable=False,
                cleanup=fault_receipts.get(fault.id, {}).get("cleanup")) for fault in plan.faults]
            failure_report = {"run_id": run_id, "fault_reports": fault_reports,
                              "experiment_validity": "inconclusive", "cleanup_errors": cleanup_errors,
                              "error": f"{type(execution_error).__name__}: {execution_error}"}
            self._write_json(artifact_dir / "fault_execution_reports.json", fault_reports)
            self._write_json(artifact_dir / "report.json", failure_report)
            self._update_run(run_id, status="cancelled" if isinstance(execution_error, ExecutionCancelled) else "failed", error=failure_report["error"],
                             evaluation=json.dumps(failure_report, ensure_ascii=False), finished_at=self._now())
            raise execution_error
        telemetry = self.ingest.telemetry_for_session(run["session_id"], wait_for_final_seconds=10)
        resources = (
            self.ingest.resource_telemetry_for_session(run["session_id"])
            if hasattr(self.ingest, "resource_telemetry_for_session")
            else []
        )
        self._write_jsonl(artifact_dir / "telemetry.jsonl", telemetry)
        self._write_jsonl(artifact_dir / "resource_telemetry.jsonl", resources)
        reference_telemetry: list[TelemetryPoint] = []
        reference_resources: list[ResourceTelemetryPoint] = []
        reference_anchor_ns: int | None = None
        current_anchor_ns = self._replay_anchor_ns(replay_result)
        if plan.reference_control_run_id:
            reference_run = self.get_run(plan.reference_control_run_id)
            if reference_run is None:
                raise RuntimeError("reference control run disappeared before evaluation")
            reference_path = Path(reference_run["artifact_dir"]) / "telemetry.jsonl"
            reference_telemetry = self._read_telemetry_jsonl(reference_path)
            reference_resource_path = Path(reference_run["artifact_dir"]) / "resource_telemetry.jsonl"
            if reference_resource_path.is_file():
                reference_resources = self._read_resource_jsonl(reference_resource_path)
            reference_report_path = Path(reference_run["artifact_dir"]) / "report.json"
            if reference_report_path.is_file():
                reference_report = json.loads(reference_report_path.read_text(encoding="utf-8"))
                reference_anchor_ns = self._replay_anchor_ns(
                    reference_report.get("scenario_replay") or {}
                )
        detector = RobustPerformanceDetector(
            config=detector_config,
            reference_telemetry=reference_telemetry,
            reference_resources=reference_resources,
            reference_anchor_ns=reference_anchor_ns,
            current_anchor_ns=current_anchor_ns,
        )
        detections = detector.detect(telemetry, resources)
        quality_status = str(detector.last_metadata.get("quality", {}).get("status", "valid"))
        if experiment_validity == "valid" and quality_status != "valid":
            experiment_validity = quality_status if quality_status in {"invalid_environment", "inconclusive"} else "inconclusive"
            validity_reasons.append(str(detector.last_metadata.get("quality", {}).get("reason", quality_status)))
        detector_manifest = {
            "detector_version": DETECTOR_VERSION,
            "threshold_config_hash": detector_config.digest(),
            "dataset_split": plan.dataset_split,
            "random_seed": plan.seed,
            "build_commit": plan.build_commit,
            "reference_control_run_id": plan.reference_control_run_id,
            "recording_id": plan.recording_id,
            "scenario_replay": replay_result,
            "replay_alignment": {
                "reference_anchor_ns": reference_anchor_ns,
                "current_anchor_ns": current_anchor_ns,
                "enabled": bool(reference_anchor_ns and current_anchor_ns),
            },
            "baseline": detector.last_metadata,
            "online_baseline_gate": gate,
            "experiment_validity": experiment_validity,
            "validity_reasons": validity_reasons,
            "config": detector_config.model_dump(),
        }
        self._write_json(artifact_dir / "detector_manifest.json", detector_manifest)
        self._write_json(artifact_dir / "detections.json", [item.model_dump() for item in detections])
        unsupported_diagnosis = []
        if any(fault.type == "memory_bandwidth" for fault in plan.faults):
            unsupported_diagnosis.append("memory_bandwidth_has_no_independent_detector")
        if any(fault.type == "memory_churn" for fault in plan.faults) and not any(
            point.allocation_rate is not None and point.free_rate is not None for point in resources
        ):
            unsupported_diagnosis.append("allocator_rates_unavailable_for_churn_diagnosis")
        diagnosis_validity = "inconclusive" if unsupported_diagnosis else experiment_validity
        detector_manifest.update(diagnosis_validity=diagnosis_validity, diagnosis_reasons=unsupported_diagnosis)
        self._write_json(artifact_dir / "detector_manifest.json", detector_manifest)
        fault_reports = []
        for fault in plan.faults:
            receipt = fault_receipts.get(fault.id, {})
            started, finished = receipt.get("started", {}), receipt.get("finished", {})
            baseline_frames = baseline_resources = None
            basis = "pre_fault_window"
            if reference_anchor_ns and current_anchor_ns and started.get("actual_start_ns"):
                reference_start = reference_anchor_ns + int(started["actual_start_ns"]) - current_anchor_ns
                reference_end = reference_start + int(float((finished.get("workload_evidence") or {}).get(
                    "elapsed_seconds", fault.duration_seconds)) * 1e9)
                baseline_frames = [point for point in reference_telemetry if reference_start <= point.timestamp_ns <= reference_end]
                baseline_resources = [point for point in reference_resources if reference_start <= point.timestamp_ns <= reference_end]
                basis = "control_run_time_aligned"
            fault_reports.append(build_fault_execution_report(fault.model_dump(), started, finished,
                frames=telemetry, resources=resources, baseline_frames=baseline_frames,
                baseline_resources=baseline_resources, comparable=experiment_validity == "valid", comparison_basis=basis,
                cleanup=receipt.get("cleanup")))
        self._write_json(artifact_dir / "fault_execution_reports.json", fault_reports)
        evaluation = evaluate_detections(ground_truth, detections, plan.total_duration_seconds)
        evaluation_payload = {
            **evaluation.model_dump(),
            "evaluation_role": (
                "false_positive_validation" if plan.control and plan.reference_control_run_id
                else "calibration_control" if plan.control
                else "fault_detection_evaluation"
            ),
            "experiment_validity": diagnosis_validity,  # legacy grading gate
            "environment_validity": experiment_validity,
            "diagnosis_validity": diagnosis_validity,
            "diagnosis_reasons": unsupported_diagnosis,
            "fault_reports": fault_reports,
            "validity_reasons": validity_reasons,
            "environment": environment,
            "injection_evidence": [
                {"fault_id": item.fault_id,
                 "requested": next((fault.model_dump() for fault in plan.faults if fault.id == item.fault_id), {}),
                 "actual": item.workload_evidence}
                for item in ground_truth
            ],
        }
        self._write_json(artifact_dir / "evaluation.json", evaluation_payload)
        report = {
            "run_id": run_id,
            "session_id": run["session_id"],
            "plan_digest": plan.digest,
            "control": plan.control,
            "dataset_split": plan.dataset_split,
            "random_seed": plan.seed,
            "build_commit": plan.build_commit,
            "reference_control_run_id": plan.reference_control_run_id,
            "recording_id": plan.recording_id,
            "scenario_replay": replay_result,
            "detector_version": DETECTOR_VERSION,
            "threshold_config_hash": detector_config.digest(),
            "baseline": detector.last_metadata,
            "online_baseline_gate": gate,
            "experiment_validity": diagnosis_validity,
            "environment_validity": experiment_validity,
            "diagnosis_validity": diagnosis_validity,
            "fault_reports": fault_reports,
            "validity_reasons": validity_reasons,
            "environment": environment,
            "telemetry_points": len(telemetry),
            "resource_points": len(resources),
            "detection_count": len(detections),
            "injection_evidence": [
                {"fault_id": item.fault_id,
                 "requested": next((fault.model_dump() for fault in plan.faults if fault.id == item.fault_id), {}),
                 "actual": item.workload_evidence}
                for item in ground_truth
            ],
            "evaluation": evaluation_payload,
        }
        self._write_json(artifact_dir / "report.json", report)
        self._update_run(
            run_id,
            status="completed",
            detection=json.dumps([item.model_dump() for item in detections], ensure_ascii=False),
            evaluation=json.dumps(evaluation_payload, ensure_ascii=False),
            finished_at=self._now(),
        )
        return report

    @staticmethod
    def _replay_anchor_ns(replay_result: dict[str, Any]) -> int | None:
        """Return the host receipt timestamp for the first replay action window event."""
        started = replay_result.get("started_event") or {}
        value = started.get("received_at") or started.get("timestamp") or replay_result.get("sent_at")
        try:
            return int(float(value) * 1_000_000_000) if value else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _wait_until(deadline: float, context: ExecutionContext) -> None:
        while True:
            context.raise_if_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.2, remaining))

    def _wait_for_stable_baseline(
        self,
        session_id: str,
        config: DetectorConfig,
        timeout_seconds: float,
        context: ExecutionContext,
    ) -> tuple[bool, dict[str, Any]]:
        deadline = time.monotonic() + timeout_seconds
        detector = RobustPerformanceDetector(config=config)
        latest: dict[str, Any] = {"status": "collecting"}
        while time.monotonic() < deadline:
            context.raise_if_cancelled()
            telemetry = self.ingest.telemetry_for_session(session_id)
            ready, latest = detector.baseline_ready(telemetry)
            if ready:
                return True, latest
            time.sleep(0.2)
        return False, {**latest, "status": "timeout", "timeout_seconds": timeout_seconds}

    @staticmethod
    def _environment_manifest(run: dict[str, Any], plan: FaultPlan, capabilities: dict, gate: dict) -> dict[str, Any]:
        quality = gate.get("quality", {}) if isinstance(gate, dict) else {}
        environment = {
            "target_platform": run["target_platform"],
            "device_id": run["device_id"],
            "scenario_id": plan.scenario_id,
            "recording_id": plan.recording_id,
            "quality_profile": plan.quality_profile,
            "build_commit": plan.build_commit,
            "expected_frame_budget_ms": plan.expected_frame_budget_ms,
            "map_name": gate.get("map_name") if isinstance(gate, dict) else None,
            "game_phase": gate.get("game_phase") if isinstance(gate, dict) else None,
            "screen_width": gate.get("screen_width") if isinstance(gate, dict) else None,
            "screen_height": gate.get("screen_height") if isinstance(gate, dict) else None,
            "fps_limit": gate.get("fps_limit") if isinstance(gate, dict) else None,
            "metric_capabilities": capabilities.get("capabilities", capabilities),
            "baseline_quality": quality,
        }
        canonical = json.dumps(environment, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        environment["fingerprint"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return environment

    def _control_environment_mismatch(self, control_run_id: str, current: dict[str, Any]) -> list[str]:
        control = self.get_run(control_run_id)
        if control is None:
            return ["reference_control_missing"]
        report_path = Path(control["artifact_dir"]) / "report.json"
        if not report_path.is_file():
            return ["reference_control_report_missing"]
        reference = json.loads(report_path.read_text(encoding="utf-8")).get("environment", {})
        fields = ("target_platform", "device_id", "scenario_id", "recording_id", "quality_profile", "build_commit", "expected_frame_budget_ms", "map_name", "game_phase", "screen_width", "screen_height", "fps_limit")
        return [f"control_environment_mismatch:{field}" for field in fields if reference.get(field) != current.get(field)]

    def _load_recording(self, recording_id: str | None) -> dict[str, Any]:
        if not recording_id or not re.fullmatch(r"[A-Za-z0-9._-]+", recording_id):
            raise ValueError("recording_id is invalid")
        path = self.recording_root / f"{recording_id}.json"
        if not path.is_file():
            raise ValueError(f"recording does not exist: {recording_id}")
        recording = json.loads(path.read_text(encoding="utf-8"))
        if str(recording.get("id") or recording_id) != recording_id:
            raise ValueError(f"recording id mismatch: {recording_id}")
        if not recording.get("actions"):
            raise ValueError(f"recording has no actions: {recording_id}")
        return recording

    def _update_run(self, run_id: str, **values) -> None:
        with self.database.engine.begin() as connection:
            connection.execute(
                performance_fault_runs.update().where(performance_fault_runs.c.id == run_id).values(**values)
            )

    @staticmethod
    def _write_json(path: Path, value: Any) -> None:
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _write_jsonl(path: Path, values: list) -> None:
        path.write_text(
            "".join(json.dumps(item.model_dump(), ensure_ascii=False) + "\n" for item in values),
            encoding="utf-8",
        )

    @staticmethod
    def _read_telemetry_jsonl(path: Path) -> list[TelemetryPoint]:
        if not path.is_file():
            raise RuntimeError(f"control telemetry artifact is missing: {path}")
        return [
            TelemetryPoint.model_validate_json(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    @staticmethod
    def _read_resource_jsonl(path: Path) -> list[ResourceTelemetryPoint]:
        return [
            ResourceTelemetryPoint.model_validate_json(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
