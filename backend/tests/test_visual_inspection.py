from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app.database import Database
from app.services.artifact_storage import ArtifactStorage
from app.services.ci import CiPipelineService, CiQualityGate
from app.services.catalog import TestCatalogService as CatalogService, TestCaseRunCreate as CaseRunCreate
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue, RetryableExecutionError
from app.services.recording_actions import ReplayAction
from app.services.visual_inspection import (
    BaselineCreate,
    BaselineFromInspectionCreate,
    BaselineReview,
    InspectionCreate,
    InspectionReview,
    VisualInspectionService,
)
from app.services.visual_inspection.schemas import ScreenshotMetadata


class VisualInspectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.database = Database.for_sqlite(self.root / "platform.db")
        self.queue = PersistentExecutionQueue(self.database)
        self.storage = ArtifactStorage(self.root / "artifacts")
        self.service = VisualInspectionService(self.database, self.storage, self.queue)
        self.metadata = ScreenshotMetadata(
            platform="android", device="pixel-family", gpu="adreno", driver="v1",
            map_name="L_Convolution_Blockout", camera="hud-fixed", quality="high", rhi="vulkan",
            width=64, height=64, orientation="landscape", language="zh-CN", ui_scale=1,
            scene_version="hud-v1", foreground_verified=True,
            scene_ready_verified=True, stability_verified=True,
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def image(self, name: str, color: str, rectangle: tuple[int, int, int, int] | None = None) -> str:
        path = self.storage.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        image = Image.new("RGB", (64, 64), color)
        if rectangle:
            ImageDraw.Draw(image).rectangle(rectangle, fill="red")
        image.save(path)
        return self.storage.key_for(path)

    def inspection(self, artifact_id: str, **updates) -> InspectionCreate:
        values = dict(
            run_id="run-1", attempt_id="attempt-1", case_id="hud-case", checkpoint_id="hud-ready",
            source_artifact_id=artifact_id, metadata=self.metadata, detector="rules_and_baseline", required=True,
        )
        values.update(updates)
        return InspectionCreate(**values)

    def approved_baseline(self, artifact_id: str):
        candidate = self.service.create_baseline(BaselineCreate(
            case_id="hud-case", checkpoint_id="hud-ready", source_artifact_id=artifact_id,
            version="hud-baseline-v1", metadata=self.metadata, actor="qa", reason="verified golden image",
        ))
        return self.service.approve_baseline(candidate["id"], BaselineReview(actor="lead", reason="reviewed"))

    def test_black_screen_is_a_blocking_rule_without_baseline(self):
        result = self.service.submit(self.inspection(self.image("black.png", "black"), detector="rules"), background=False)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["visual_status"], "fail")
        self.assertEqual(result["reason_code"], "persistent_black_screen")
        self.assertEqual(result["report"]["score_semantics"], "normalized_detector_score_not_probability")
        self.assertTrue(result["regions"])

    def test_unverified_capture_is_unavailable_not_pass(self):
        metadata = self.metadata.model_copy(update={"foreground_verified": False})
        result = self.service.submit(self.inspection(self.image("screen.png", "white"), detector="rules", metadata=metadata), background=False)

        self.assertEqual(result["visual_status"], "unavailable")
        self.assertEqual(result["reason_code"], "capture_source_unverified")

    def test_missing_and_corrupt_images_are_persisted_as_unavailable(self):
        missing = self.service.submit(self.inspection("does-not-exist.png", detector="rules"), background=False)
        self.assertEqual(missing["status"], "completed")
        self.assertEqual(missing["visual_status"], "unavailable")
        self.assertEqual(missing["reason_code"], "screenshot_missing")

        corrupt_path = self.storage.root / "corrupt.png"
        corrupt_path.write_bytes(b"not an image")
        corrupt = self.service.submit(self.inspection("corrupt.png", detector="rules", run_id="run-corrupt"), background=False)
        self.assertEqual(corrupt["visual_status"], "unavailable")
        self.assertEqual(corrupt["reason_code"], "screenshot_decode_failed")

    def test_candidate_is_not_used_until_approved_and_approved_baseline_detects_change(self):
        reference = self.image("golden.png", "white")
        candidate = self.service.create_baseline(BaselineCreate(
            case_id="hud-case", checkpoint_id="hud-ready", source_artifact_id=reference,
            version="v1", metadata=self.metadata, actor="qa", reason="candidate",
        ))
        unavailable = self.service.submit(self.inspection(reference), background=False)
        self.assertEqual(unavailable["reason_code"], "baseline_not_found")

        approved = self.service.approve_baseline(candidate["id"], BaselineReview(actor="lead", reason="looks correct"))
        self.assertEqual(approved["status"], "approved")
        changed = self.image("changed.png", "white", (0, 0, 40, 40))
        result = self.service.submit(self.inspection(changed, run_id="run-2"), background=False)

        self.assertEqual(result["visual_status"], "fail")
        self.assertEqual(result["reason_code"], "baseline_difference_exceeded")
        self.assertIn("difference", result["artifacts"])

    def test_submission_is_idempotent_and_writes_attempt_manifest(self):
        source = self.image("normal.png", "white")
        self.approved_baseline(source)
        first = self.service.submit(self.inspection(source), background=False)
        second = self.service.submit(self.inspection(source), background=False)

        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["idempotent_replay"])
        manifest = self.storage.root / "visual_runs" / "run-1" / "attempt-1" / "visual" / "manifest.json"
        report = manifest.with_name("report.json")
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["images"][0]["sha256"], first["image_sha256"])
        self.assertTrue(report.exists())
        self.assertEqual(first["visual_status"], "pass")

    def test_visual_job_uses_analysis_resource_and_worker_completes_it(self):
        source = self.image("queued.png", "white")
        payload = self.inspection(source, detector="rules")
        submitted = self.service.submit(payload, background=True)
        job = self.queue.get(submitted["job_id"])
        self.assertEqual(job["target_platform"], "analysis")
        self.assertEqual(job["target_id"], "analysis:cpu")

        worker = ExecutionWorker(self.queue, worker_id="visual-worker")
        worker.register("visual_inspection", self.service.execute_job)
        self.assertTrue(worker.run_once())
        self.assertEqual(self.service.get(submitted["id"])["visual_status"], "pass")

    def test_infrastructure_failure_is_retryable_but_input_unavailable_is_terminal(self):
        source = self.image("retry.png", "white")
        submitted = self.service.submit(self.inspection(source, detector="rules"), background=True)
        job = self.queue.get(submitted["job_id"])
        context = type("Context", (), {"raise_if_cancelled": lambda _self: None})()
        with patch.object(self.service, "_complete", side_effect=RuntimeError("analysis runtime unavailable")):
            with self.assertRaisesRegex(RetryableExecutionError, "analysis runtime unavailable"):
                self.service.execute_job(job["payload"], context)
        self.assertEqual(self.service.get(submitted["id"])["status"], "failed")

        missing = self.service.submit(self.inspection("missing-terminal.png", detector="rules", run_id="missing"), background=True)
        missing_job = self.queue.get(missing["job_id"])
        result = self.service.execute_job(missing_job["payload"], context)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["visual_status"], "unavailable")

    def test_review_keeps_original_decision_in_audit_payload(self):
        result = self.service.submit(self.inspection(self.image("review.png", "black"), detector="rules"), background=False)
        reviewed = self.service.review(result["id"], InspectionReview(decision="pass", actor="qa", reason="expected fade"))
        self.assertEqual(reviewed["visual_status"], "pass")
        self.assertEqual(reviewed["review"]["original_visual_status"], "fail")
        reviewed_again = self.service.review(
            result["id"], InspectionReview(decision="review", actor="lead", reason="needs owner confirmation")
        )
        self.assertEqual(len(reviewed_again["review"]["history"]), 2)
        self.assertEqual(reviewed_again["review"]["original_visual_status"], "fail")

    def test_ci_required_visual_evidence_cannot_treat_missing_or_unavailable_as_pass(self):
        gate = CiQualityGate(require_tests=True, require_visual_analysis=True)
        result = CiPipelineService._evaluate_quality_gate([
            {"status": "passed", "visual_summary": {"total": 1, "unavailable": 1, "required_unavailable": 1, "pending": 0}}
        ], gate)
        self.assertFalse(result["passed"])
        self.assertIn("Required visual checkpoints unavailable", " ".join(result["reasons"]))

        missing = CiPipelineService._evaluate_quality_gate([{"status": "passed", "visual_summary": {}}], gate)
        self.assertFalse(missing["passed"])
        self.assertIn("Required visual evidence is missing", " ".join(missing["reasons"]))

    def test_recorded_checkpoint_contract_automatically_queues_visual_analysis(self):
        replay_dir = self.storage.root / "replay_runs" / "run-auto"
        screenshot = replay_dir / "checkpoints" / "001-hud-ready.png"
        screenshot.parent.mkdir(parents=True)
        Image.new("RGB", (64, 64), "white").save(screenshot)
        (replay_dir / "actual_timeline.json").write_text(json.dumps({"events": [{
            "recorded_at": "2026-09-07T00:00:00Z", "name": "hud-ready", "condition": "scene_ready",
            "last_observed": True, "screenshot": str(screenshot), "screenshot_status": "captured",
            "visual_stability": {"mode": "semantic", "verified": True},
        }]}), encoding="utf-8")
        recording = {"map_name": "/Game/Test", "viewport": {"orientation": "landscape"}, "actions": [{
            "at_ms": 10, "type": "checkpoint", "name": "hud-ready", "condition": "scene_ready",
            "visual_inspection": {"required": True, "detector": "rules", "stability_mode": "semantic"},
        }]}
        catalog = CatalogService.__new__(CatalogService)
        catalog.visual_inspection_service = self.service
        catalog.recording_service = type("Recording", (), {"get_recording": lambda _self, _identifier: recording})()

        submitted = catalog._submit_visual_checkpoints(
            "run-auto",
            {"id": "hud-case", "framework": "recorded_input", "automation_path": "recording.json", "map_name": "/Game/Test"},
            CaseRunCreate(device_id="android-1", target_platform="android"),
            replay_dir,
        )

        self.assertEqual(len(submitted), 1)
        result = self.service.get(submitted[0]["id"])
        self.assertEqual(result["status"], "queued")
        self.assertTrue(result["required"])
        self.assertTrue(result["metadata"]["scene_ready_verified"])

    def test_visual_contract_cannot_disable_its_required_screenshot(self):
        with self.assertRaisesRegex(ValueError, "requires capture_screenshot"):
            ReplayAction(
                at_ms=0,
                type="checkpoint",
                name="hud",
                capture_screenshot=False,
                visual_inspection={"detector": "rules"},
            )

    def test_baseline_can_be_listed_and_retired_with_audit_state(self):
        candidate = self.service.create_baseline(BaselineCreate(
            case_id="hud-case", checkpoint_id="hud-ready", source_artifact_id=self.image("retire.png", "white"),
            version="retire-v1", metadata=self.metadata, actor="qa", reason="candidate",
        ))
        listing = self.service.list_baselines(case_id="hud-case", status="candidate")
        self.assertEqual([item["id"] for item in listing["items"]], [candidate["id"]])

        retired = self.service.retire_baseline(candidate["id"], BaselineReview(actor="lead", reason="obsolete scene"))
        self.assertEqual(retired["status"], "retired")
        self.assertEqual([item["action"] for item in retired["history"]], ["create", "retire"])
        self.assertEqual(self.service.list_baselines(status="candidate")["total"], 0)

    def test_validated_inspection_source_can_create_candidate_but_never_auto_approves(self):
        result = self.service.submit(
            self.inspection(self.image("promote.png", "white"), detector="rules", run_id="promote-run"),
            background=False,
        )
        candidate = self.service.create_baseline_from_inspection(
            result["id"],
            BaselineFromInspectionCreate(version="promoted-v1", actor="qa", reason="manually checked source"),
        )
        self.assertEqual(candidate["status"], "candidate")
        self.assertEqual(candidate["case_id"], result["case_id"])
        self.assertEqual(candidate["checkpoint_id"], result["checkpoint_id"])


if __name__ == "__main__":
    unittest.main()
