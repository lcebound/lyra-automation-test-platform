from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.database import Database
from app.services.artifact_storage import ArtifactStorage
from app.services.execution_queue import ExecutionContext, PersistentExecutionQueue, RetryableExecutionError

from .detectors import baseline_difference, black_screen, load_validated_image
from .schemas import BaselineCreate, BaselineFromInspectionCreate, BaselineReview, InspectionCreate, InspectionReview, ScreenshotMetadata


class VisualInspectionService:
    SCHEMA_VERSION = 1
    TERMINAL = {"completed", "failed", "canceled"}
    MATCH_FIELDS = ("platform", "map_name", "camera", "quality", "rhi", "width", "height", "orientation", "language", "ui_scale", "scene_version")

    def __init__(self, database: Database, artifacts: ArtifactStorage, job_queue: PersistentExecutionQueue | None = None) -> None:
        self.database = database
        self.artifacts = artifacts
        self.job_queue = job_queue
        self.database.initialize_schema()

    def submit(self, payload: InspectionCreate, *, background: bool = True) -> dict[str, Any]:
        try:
            source = self.artifacts.resolve_key(payload.source_artifact_id, require_file=True)
        except FileNotFoundError:
            source = None
        digest = self._sha256(source) if source else hashlib.sha256(
            f"missing:{payload.source_artifact_id}".encode()
        ).hexdigest()
        baseline = self._matching_baseline(payload) if payload.detector != "rules" else None
        baseline_version = str(baseline["version"]) if baseline else ""
        key_material = "|".join((payload.run_id, payload.attempt_id, payload.checkpoint_id, digest,
                                 payload.detector, payload.model_version, baseline_version, payload.policy.version))
        idempotency_key = hashlib.sha256(key_material.encode()).hexdigest()
        existing = self._get_by_idempotency_key(idempotency_key)
        if existing:
            return {**existing, "idempotent_replay": True}
        inspection_id = str(uuid.uuid4())
        now = self._now()
        metadata = payload.metadata.model_dump(mode="json")
        with self.database.connect() as conn:
            try:
                conn.execute(
                    """INSERT INTO visual_inspection_results (
                    id, idempotency_key, run_id, attempt_id, case_id, checkpoint_id, image_sha256,
                    status, visual_status, required, detector, model_version, baseline_version,
                    policy_version, score, reason_code, metadata_json, regions_json, artifacts_json,
                    report_json, review_json, error, job_id, created_at, updated_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 'unavailable', ?, ?, ?, ?, ?, NULL, '', ?, '[]', '{}', '{}', '{}', '', '', ?, ?, NULL)""",
                    (inspection_id, idempotency_key, payload.run_id, payload.attempt_id, payload.case_id,
                     payload.checkpoint_id, digest, int(payload.required), payload.detector,
                     payload.model_version, baseline_version, payload.policy.version,
                     json.dumps(metadata, ensure_ascii=False), now, now),
                )
            except IntegrityError:
                existing = self._get_by_idempotency_key(idempotency_key)
                if existing:
                    return {**existing, "idempotent_replay": True}
                raise
        request_path = self._inspection_dir(payload) / "request.json"
        request_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_json(request_path, payload.model_dump(mode="json"))
        if background and self.job_queue is not None:
            job = self.job_queue.enqueue(
                "visual_inspection", {"inspection_id": inspection_id, "request": payload.model_dump(mode="json")},
                job_key=f"visual-inspection:{idempotency_key}", target_platform="analysis", target_id="cpu",
                priority=40, max_attempts=3,
            )
            self._update(inspection_id, job_id=job["id"])
        else:
            self.analyze(inspection_id, payload)
        result = self.get(inspection_id)
        assert result is not None
        return result

    def execute_job(self, job: dict[str, Any], context: ExecutionContext) -> dict[str, Any]:
        payload = InspectionCreate.model_validate(job["request"])
        context.raise_if_cancelled()
        result = self.analyze(job["inspection_id"], payload)
        if result["status"] == "failed":
            raise RetryableExecutionError(result.get("error") or "Visual analysis infrastructure failed.")
        return result

    def analyze(self, inspection_id: str, payload: InspectionCreate) -> dict[str, Any]:
        current = self.get(inspection_id)
        if current is None:
            raise KeyError(inspection_id)
        if current["status"] == "completed":
            return current
        self._update(inspection_id, status="running")
        output_dir = self._inspection_dir(payload)
        output_dir.mkdir(parents=True, exist_ok=True)
        try:
            if not payload.applicable or payload.metadata.platform == "server":
                return self._complete(inspection_id, payload, "not_applicable", None, "not_applicable", [], {}, output_dir)
            try:
                source_path = self.artifacts.resolve_key(payload.source_artifact_id, require_file=True)
            except FileNotFoundError:
                return self._complete(inspection_id, payload, "unavailable", None, "screenshot_missing", [], {}, output_dir)
            try:
                validated = load_validated_image(source_path, payload.metadata.width, payload.metadata.height)
            except ValueError as exc:
                return self._complete(inspection_id, payload, "unavailable", None, str(exc).split(":", 1)[0], [],
                                      {"input_validation": str(exc)}, output_dir)
            if payload.metadata.capture_source != "game" or not payload.metadata.foreground_verified:
                return self._complete(inspection_id, payload, "unavailable", None, "capture_source_unverified", [], {}, output_dir)
            if not payload.metadata.scene_ready_verified:
                return self._complete(inspection_id, payload, "unavailable", None, "scene_not_ready", [], {}, output_dir)
            if not payload.metadata.stability_verified:
                return self._complete(inspection_id, payload, "unavailable", None, "visual_stability_unverified", [], {}, output_dir)
            source_copy = output_dir / "source.png"
            validated.image.save(source_copy, "PNG")
            detector_details: dict[str, Any] = {}
            regions: list[dict[str, float]] = []
            visual_status = "pass"
            reason = "no_visual_anomaly"
            score: float | None = 0.0
            if payload.detector in {"rules", "rules_and_baseline"}:
                rule = black_screen(validated.image, payload.policy, payload.roi)
                detector_details["black_screen"] = rule
                if rule["failed"]:
                    visual_status, reason, score = "fail", "persistent_black_screen", float(rule["score"])
                    if rule["region"]:
                        regions.append(rule["region"])
            baseline = self._matching_baseline(payload) if payload.detector != "rules" else None
            baseline_copy = output_dir / "baseline.png"
            diff_copy = output_dir / "difference.png"
            if visual_status != "fail" and payload.detector in {"baseline", "rules_and_baseline"}:
                if baseline is None:
                    return self._complete(inspection_id, payload, "unavailable", None, "baseline_not_found", [], detector_details, output_dir)
                try:
                    baseline_path = self.artifacts.resolve_key(str(baseline["artifact_id"]), require_file=True)
                except FileNotFoundError:
                    return self._complete(inspection_id, payload, "unavailable", None, "baseline_artifact_missing", [], detector_details, output_dir)
                reference = load_validated_image(baseline_path, None, None).image
                masks = self._regions(baseline["mask_json"])
                comparison, rendered = baseline_difference(validated.image, reference, payload.policy, payload.roi, masks)
                detector_details["baseline"] = comparison
                reference.save(baseline_copy, "PNG")
                rendered.save(diff_copy, "PNG")
                score = float(comparison["score"])
                if comparison["region"]:
                    regions.append(comparison["region"])
                if score >= payload.policy.baseline_fail_threshold:
                    visual_status, reason = "fail", "baseline_difference_exceeded"
                elif score >= payload.policy.baseline_review_threshold:
                    visual_status, reason = "review", "baseline_difference_requires_review"
            artifacts = {"source": self.artifacts.key_for(source_copy)}
            if baseline_copy.exists(): artifacts["baseline"] = self.artifacts.key_for(baseline_copy)
            if diff_copy.exists(): artifacts["difference"] = self.artifacts.key_for(diff_copy)
            return self._complete(inspection_id, payload, visual_status, score, reason, regions, detector_details, output_dir, artifacts)
        except Exception as exc:
            self._update(inspection_id, status="failed", visual_status="unavailable", reason_code="analysis_failed",
                         error=str(exc), finished_at=self._now())
            self._refresh_attempt_reports(payload)
            result = self.get(inspection_id)
            assert result is not None
            return result

    def create_baseline(self, payload: BaselineCreate) -> dict[str, Any]:
        if not payload.metadata.foreground_verified or not payload.metadata.scene_ready_verified or not payload.metadata.stability_verified:
            raise ValueError("Baseline candidates require verified foreground, scene readiness, and visual stability")
        source = self.artifacts.resolve_key(payload.source_artifact_id, require_file=True)
        validated = load_validated_image(source, payload.metadata.width, payload.metadata.height)
        baseline_id = str(uuid.uuid4())
        directory = self.artifacts.root / "visual" / "baselines" / baseline_id
        directory.mkdir(parents=True, exist_ok=False)
        copied = directory / "source.png"
        validated.image.save(copied, "PNG")
        digest = self._sha256(copied)
        now = self._now()
        match_key = self.match_key(payload.metadata.model_dump(mode="json"))
        identity_sha256 = self.baseline_identity(
            payload.case_id, payload.checkpoint_id, match_key, payload.version
        )
        with self.database.connect() as conn:
            conn.execute("""INSERT INTO visual_baselines (
                id, case_id, checkpoint_id, match_key, version, identity_sha256,
                status, image_sha256, artifact_id,
                metadata_json, mask_json, actor, reason, created_at, approved_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'candidate', ?, ?, ?, ?, ?, ?, ?, NULL)""",
                (baseline_id, payload.case_id, payload.checkpoint_id, match_key, payload.version,
                 identity_sha256, digest,
                 self.artifacts.key_for(copied), payload.metadata.model_dump_json(),
                 json.dumps([item.model_dump() for item in payload.masks]), payload.actor, payload.reason, now))
            conn.execute("""INSERT INTO visual_baseline_audit
                (id, baseline_id, action, actor, reason, old_status, new_status, created_at)
                VALUES (?, ?, 'create', ?, ?, '', 'candidate', ?)""",
                (str(uuid.uuid4()), baseline_id, payload.actor, payload.reason, now))
        return self.get_baseline(baseline_id)

    def create_baseline_from_inspection(
        self, inspection_id: str, payload: BaselineFromInspectionCreate
    ) -> dict[str, Any] | None:
        inspection = self.get(inspection_id)
        if inspection is None:
            return None
        source_artifact_id = str((inspection.get("artifacts") or {}).get("source") or "")
        if not source_artifact_id:
            raise ValueError("Inspection has no validated source image to promote")
        return self.create_baseline(BaselineCreate(
            case_id=inspection["case_id"],
            checkpoint_id=inspection["checkpoint_id"],
            source_artifact_id=source_artifact_id,
            version=payload.version,
            metadata=ScreenshotMetadata.model_validate(inspection["metadata"]),
            masks=payload.masks,
            actor=payload.actor,
            reason=payload.reason,
        ))

    def approve_baseline(self, baseline_id: str, payload: BaselineReview) -> dict[str, Any] | None:
        baseline = self.get_baseline(baseline_id)
        if baseline is None: return None
        now = self._now()
        with self.database.connect() as conn:
            conn.execute("""UPDATE visual_baselines SET status = 'retired'
                WHERE case_id = ? AND checkpoint_id = ? AND match_key = ? AND status = 'approved' AND id <> ?""",
                (baseline["case_id"], baseline["checkpoint_id"], baseline["match_key"], baseline_id))
            conn.execute("UPDATE visual_baselines SET status = 'approved', approved_at = ?, actor = ?, reason = ? WHERE id = ?",
                         (now, payload.actor, payload.reason, baseline_id))
            conn.execute("""INSERT INTO visual_baseline_audit
                (id, baseline_id, action, actor, reason, old_status, new_status, created_at)
                VALUES (?, ?, 'approve', ?, ?, ?, 'approved', ?)""",
                (str(uuid.uuid4()), baseline_id, payload.actor, payload.reason, baseline["status"], now))
        return self.get_baseline(baseline_id)

    def retire_baseline(self, baseline_id: str, payload: BaselineReview) -> dict[str, Any] | None:
        baseline = self.get_baseline(baseline_id)
        if baseline is None:
            return None
        now = self._now()
        with self.database.connect() as conn:
            conn.execute("UPDATE visual_baselines SET status = 'retired', actor = ?, reason = ? WHERE id = ?",
                         (payload.actor, payload.reason, baseline_id))
            conn.execute("""INSERT INTO visual_baseline_audit
                (id, baseline_id, action, actor, reason, old_status, new_status, created_at)
                VALUES (?, ?, 'retire', ?, ?, ?, 'retired', ?)""",
                (str(uuid.uuid4()), baseline_id, payload.actor, payload.reason, baseline["status"], now))
        return self.get_baseline(baseline_id)

    def review(self, inspection_id: str, payload: InspectionReview) -> dict[str, Any] | None:
        current = self.get(inspection_id)
        if current is None: return None
        event = {
            **payload.model_dump(),
            "reviewed_at": self._now(),
            "original_visual_status": (current.get("report") or {}).get("visual_status", current["visual_status"]),
            "previous_visual_status": current["visual_status"],
        }
        history = list((current.get("review") or {}).get("history") or [])
        history.append(event)
        review = {**event, "history": history}
        self._update(inspection_id, visual_status=payload.decision, review_json=review)
        return self.get(inspection_id)

    def get(self, inspection_id: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM visual_inspection_results WHERE id = ?", (inspection_id,)).fetchone()
        return self._result(row) if row else None

    def list(self, *, run_id: str = "", status: str = "", page: int = 1, page_size: int = 50) -> dict[str, Any]:
        clauses, values = [], []
        if run_id: clauses.append("run_id = ?"); values.append(run_id)
        if status: clauses.append("visual_status = ?"); values.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        page_size = max(1, min(page_size, 100)); offset = (max(1, page) - 1) * page_size
        with self.database.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM visual_inspection_results {where}", values).fetchone()[0]
            rows = conn.execute(f"SELECT * FROM visual_inspection_results {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                                (*values, page_size, offset)).fetchall()
        return {"items": [self._result(row) for row in rows], "total": int(total), "page": max(1, page), "page_size": page_size}

    def run_summary(self, run_id: str) -> dict[str, Any]:
        items = self.list(run_id=run_id, page_size=100)["items"]
        counts = {name: sum(1 for item in items if item["visual_status"] == name)
                  for name in ("pass", "fail", "review", "unavailable", "not_applicable")}
        pending = sum(1 for item in items if item["status"] not in self.TERMINAL)
        applicable = len(items) - counts["not_applicable"]
        return {"run_id": run_id, "total": len(items), "applicable": applicable, "pending": pending,
                "required_unavailable": sum(1 for item in items if item["required"] and item["visual_status"] == "unavailable"),
                **counts}

    def wait_for_runs(self, run_ids: list[str], timeout_seconds: float, poll_interval: float = 0.25) -> dict[str, Any]:
        deadline = time.monotonic() + max(0, timeout_seconds)
        while True:
            summaries = [self.run_summary(run_id) for run_id in run_ids]
            if all(summary["pending"] == 0 for summary in summaries): return {"timed_out": False, "runs": summaries}
            if time.monotonic() >= deadline: return {"timed_out": True, "runs": summaries}
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))

    def get_baseline(self, baseline_id: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM visual_baselines WHERE id = ?", (baseline_id,)).fetchone()
            history = conn.execute(
                "SELECT action, actor, reason, old_status, new_status, created_at FROM visual_baseline_audit "
                "WHERE baseline_id = ? ORDER BY created_at, id",
                (baseline_id,),
            ).fetchall()
        if not row: return None
        result = dict(row); result["metadata"] = json.loads(result.pop("metadata_json") or "{}"); result["masks"] = json.loads(result.pop("mask_json") or "[]")
        result["history"] = [dict(item) for item in history]
        return result

    def list_baselines(
        self, *, case_id: str = "", checkpoint_id: str = "", status: str = "", page: int = 1, page_size: int = 50
    ) -> dict[str, Any]:
        clauses: list[str] = []
        values: list[Any] = []
        for name, value in (("case_id", case_id), ("checkpoint_id", checkpoint_id), ("status", status)):
            if value:
                clauses.append(f"{name} = ?")
                values.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        page = max(1, page)
        page_size = max(1, min(page_size, 100))
        with self.database.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM visual_baselines {where}", values).fetchone()[0]
            rows = conn.execute(
                f"SELECT id FROM visual_baselines {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*values, page_size, (page - 1) * page_size),
            ).fetchall()
        return {"items": [self.get_baseline(str(row["id"])) for row in rows], "total": int(total),
                "page": page, "page_size": page_size}

    @classmethod
    def match_key(cls, metadata: dict[str, Any]) -> str:
        # Driver and build hash are retained for traceability but intentionally
        # excluded from baseline grouping, as specified by the design.
        normalized = {field: metadata.get(field, "") for field in cls.MATCH_FIELDS}
        return hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def baseline_identity(case_id: str, checkpoint_id: str, match_key: str, version: str) -> str:
        payload = json.dumps(
            [case_id, checkpoint_id, match_key, version],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _matching_baseline(self, payload: InspectionCreate):
        key = self.match_key(payload.metadata.model_dump(mode="json"))
        with self.database.connect() as conn:
            return conn.execute("""SELECT * FROM visual_baselines
                WHERE case_id = ? AND checkpoint_id = ? AND match_key = ? AND status = 'approved'
                ORDER BY approved_at DESC LIMIT 1""", (payload.case_id, payload.checkpoint_id, key)).fetchone()

    def _complete(self, inspection_id, payload, visual_status, score, reason, regions, details, output_dir, artifacts=None):
        report = {"schema_version": self.SCHEMA_VERSION, "run_id": payload.run_id, "attempt_id": payload.attempt_id,
                  "case_id": payload.case_id, "checkpoint_id": payload.checkpoint_id,
                  "execution_source": payload.execution_source, "analysis_status": "completed",
                  "visual_status": visual_status, "detector": payload.detector, "model_version": payload.model_version,
                  "baseline_version": (self.get(inspection_id) or {}).get("baseline_version", ""),
                  "policy_version": payload.policy.version, "score": score,
                  "score_semantics": "normalized_detector_score_not_probability", "reason_code": reason,
                  "regions": regions, "artifacts": artifacts or {}, "detector_details": details,
                  "metadata": payload.metadata.model_dump(mode="json")}
        report_path = output_dir / "checkpoint-report.json"; self._write_json(report_path, report)
        report["artifacts"]["report"] = self.artifacts.key_for(report_path)
        self._update(inspection_id, status="completed", visual_status=visual_status, score=score,
                     reason_code=reason, regions_json=regions, artifacts_json=report["artifacts"], report_json=report,
                     error="", finished_at=self._now())
        self._refresh_attempt_reports(payload)
        return self.get(inspection_id)

    def _refresh_attempt_reports(self, payload: InspectionCreate) -> None:
        with self.database.connect() as conn:
            rows = conn.execute("""SELECT * FROM visual_inspection_results
                WHERE run_id = ? AND attempt_id = ? ORDER BY checkpoint_id, created_at""",
                (payload.run_id, payload.attempt_id)).fetchall()
        items = [self._result(row) for row in rows]
        visual_dir = self.artifacts.root / "visual_runs" / self._safe(payload.run_id) / self._safe(payload.attempt_id) / "visual"
        visual_dir.mkdir(parents=True, exist_ok=True)
        manifest = {"schema_version": 1, "run_id": payload.run_id, "attempt_id": payload.attempt_id,
                    "images": [{"checkpoint_id": item["checkpoint_id"], "sha256": item["image_sha256"],
                                "source": item["artifacts"].get("source", "")} for item in items]}
        self._write_json(visual_dir / "manifest.json", manifest)
        self._write_json(visual_dir / "report.json", {"schema_version": 1, "run_id": payload.run_id,
                         "attempt_id": payload.attempt_id, "results": [item["report"] for item in items]})

    def _inspection_dir(self, payload: InspectionCreate) -> Path:
        return self.artifacts.root / "visual_runs" / self._safe(payload.run_id) / self._safe(payload.attempt_id) / "visual" / self._safe(payload.checkpoint_id)

    def _get_by_idempotency_key(self, key):
        with self.database.connect() as conn:
            row = conn.execute("SELECT * FROM visual_inspection_results WHERE idempotency_key = ?", (key,)).fetchone()
        return self._result(row) if row else None

    def _update(self, inspection_id: str, **updates) -> None:
        if not updates: return
        json_fields = {"regions_json", "artifacts_json", "report_json", "review_json"}
        values = []
        for name in updates:
            value = updates[name]
            values.append(json.dumps(value, ensure_ascii=False) if name in json_fields else value)
        with self.database.connect() as conn:
            conn.execute(f"UPDATE visual_inspection_results SET {', '.join(f'{name} = ?' for name in updates)}, updated_at = ? WHERE id = ?",
                         (*values, self._now(), inspection_id))

    @staticmethod
    def _result(row) -> dict[str, Any]:
        result = dict(row)
        for stored, exposed, fallback in (("metadata_json", "metadata", {}), ("regions_json", "regions", []),
                                           ("artifacts_json", "artifacts", {}), ("report_json", "report", {}),
                                           ("review_json", "review", {})):
            result[exposed] = json.loads(result.pop(stored) or json.dumps(fallback))
        result["required"] = bool(result["required"])
        return result

    @staticmethod
    def _regions(value):
        from .schemas import NormalizedRegion
        return [NormalizedRegion.model_validate(item) for item in json.loads(value or "[]")]

    @staticmethod
    def _write_json(path: Path, value: Any):
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""): digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _safe(value: str) -> str:
        return "".join(character if character.isalnum() or character in "._-" else "_" for character in value)[:255] or "unknown"

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
