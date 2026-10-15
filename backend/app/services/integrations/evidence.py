from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from app.database import Database
from app.services.artifact_storage import ArtifactStorage
from app.services.catalog import TestCatalogService
from app.services.integrations.auth import IntegrationPrincipal
from app.services.integrations.run_facade import IntegrationError
from app.services.integrations.events import canonical_json, payload_hash, platform_id


class IntegrationEvidenceService:
    def __init__(
        self,
        database: Database,
        catalog: TestCatalogService,
        storage: ArtifactStorage,
    ) -> None:
        self.database = database
        self.catalog = catalog
        self.storage = storage
        self.automation = None
        self.ci = None

    def bind_delegates(self, *, automation: Any, ci: Any) -> None:
        self.automation = automation
        self.ci = ci

    def list(
        self, external_run_id: str, project_id: str, principal: IntegrationPrincipal
    ) -> dict[str, Any]:
        mapping = self._mapping(external_run_id, project_id, principal)
        native = self._native(mapping)
        if native is None:
            raise IntegrationError("NOT_FOUND", "The native run no longer exists", status_code=404)
        self._index_current_evidence(mapping, native)
        with self.database.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM integration_artifacts
                WHERE external_run_id = ? AND project_id = ?
                ORDER BY captured_at, artifact_id
                """,
                (external_run_id, project_id),
            ).fetchall()
        items = [self._record(row) for row in rows]
        return {"schema_version": "1.0", "items": items, "total": len(items)}

    def read(
        self,
        artifact_id: str,
        project_id: str,
        principal: IntegrationPrincipal,
        *,
        offset: int = 0,
        limit: int = 1024 * 1024,
    ) -> tuple[bytes, dict[str, Any]]:
        if not principal.permits_project(project_id):
            raise IntegrationError("PERMISSION_DENIED", "Project access denied", status_code=403)
        with self.database.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM integration_artifacts
                WHERE artifact_id = ? AND project_id = ?
                """,
                (artifact_id, project_id),
            ).fetchone()
        if row is None:
            raise IntegrationError("NOT_FOUND", "Evidence artifact not found", status_code=404)
        record = dict(row)
        if record["availability"] == "pending":
            raise IntegrationError(
                "EVIDENCE_PENDING", "Evidence is not ready", status_code=409,
                retryable=True, retry_after_ms=2000,
            )
        if record["availability"] != "ready":
            code = "EVIDENCE_EXPIRED" if record["availability"] == "expired" else "NOT_FOUND"
            raise IntegrationError(code, "Evidence is unavailable", status_code=410 if code.endswith("EXPIRED") else 404)
        expires_at = record.get("expires_at")
        if expires_at and expires_at < self._now() and not self._has_active_hold(artifact_id):
            with self.database.connect() as conn:
                conn.execute(
                    "UPDATE integration_artifacts SET availability = 'expired', updated_at = ? WHERE artifact_id = ?",
                    (self._now(), artifact_id),
                )
            raise IntegrationError("EVIDENCE_EXPIRED", "Evidence retention has expired", status_code=410)

        source = self._json(record.get("source"), {})
        if record["storage_key"].startswith("inline:"):
            content = str(source.get("inline_text") or "").encode("utf-8")
        else:
            try:
                path = self.storage.resolve_key(record["storage_key"], require_file=True)
            except FileNotFoundError as exc:
                raise IntegrationError("NOT_FOUND", "Evidence file is missing", status_code=404) from exc
            except (ValueError, IsADirectoryError) as exc:
                raise IntegrationError("PERMISSION_DENIED", "Invalid evidence storage reference", status_code=403) from exc
            with path.open("rb") as stream:
                stream.seek(offset)
                content = stream.read(limit)
            return content, {
                "mime_type": record["mime_type"],
                "sha256": record["sha256"],
                "size_bytes": record["size_bytes"],
                "offset": offset,
                "returned_bytes": len(content),
            }
        sliced = content[offset : offset + limit]
        return sliced, {
            "mime_type": record["mime_type"],
            "sha256": record["sha256"],
            "size_bytes": len(content),
            "offset": offset,
            "returned_bytes": len(sliced),
        }

    def _index_current_evidence(self, mapping: dict[str, Any], native: dict[str, Any]) -> None:
        now = self._now()
        candidates: list[tuple[str, str, dict[str, Any]]] = []
        output = native.get("output_tail") or native.get("logs") or []
        log_excerpt = str(native.get("log_excerpt") or ("\n".join(str(item) for item in output) if output else ""))
        if log_excerpt:
            candidates.append(
                (
                    "inline:log_excerpt",
                    "log",
                    {"inline_text": log_excerpt, "locator": {"field": "log_excerpt"}},
                )
            )
        report = self.catalog.run_report(mapping["native_id"]) or {} if mapping["native_kind"] == "test_case" else native
        for path_value, kind in self._artifact_paths(report):
            try:
                path = self.storage.resolve(path_value, require_file=True)
                storage_key = self.storage.key_for(path)
            except (FileNotFoundError, ValueError, IsADirectoryError, OSError):
                continue
            candidates.append((storage_key, kind, {"original_kind": kind}))

        with self.database.connect() as conn:
            changed: list[dict[str, Any]] = []
            for storage_key, kind, source in candidates:
                if storage_key.startswith("inline:"):
                    raw = str(source["inline_text"]).encode("utf-8")
                    size_bytes = len(raw)
                    digest = hashlib.sha256(raw).hexdigest()
                    mime_type = "text/plain; charset=utf-8"
                    captured_at = native.get("finished_at") or native.get("started_at") or now
                else:
                    path = self.storage.resolve_key(storage_key, require_file=True)
                    size_bytes = path.stat().st_size
                    digest = self._hash_file(path)
                    mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                    captured_at = datetime.fromtimestamp(
                        path.stat().st_mtime, timezone.utc
                    ).isoformat()
                artifact_id = "artifact-" + hashlib.sha256(
                    f"{mapping['external_run_id']}\0{storage_key}".encode("utf-8")
                ).hexdigest()[:24]
                previous = conn.execute(
                    "SELECT sha256, availability FROM integration_artifacts "
                    "WHERE external_run_id = ? AND storage_key = ?",
                    (mapping["external_run_id"], storage_key),
                ).fetchone()
                conn.execute(
                    """
                    INSERT INTO integration_artifacts (
                      artifact_id, external_run_id, project_id, kind, mime_type,
                      size_bytes, sha256, storage_key, availability, producer,
                      producer_version, redacted, source, captured_at, expires_at,
                      created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', 'lyra-platform',
                              '1.0', 0, ?, ?, NULL, ?, ?)
                    ON CONFLICT(external_run_id, storage_key) DO UPDATE SET
                      kind=excluded.kind,
                      mime_type=excluded.mime_type,
                      size_bytes=excluded.size_bytes,
                      sha256=excluded.sha256,
                      availability=excluded.availability,
                      source=excluded.source,
                      captured_at=excluded.captured_at,
                      updated_at=excluded.updated_at
                    """,
                    (
                        artifact_id,
                        mapping["external_run_id"],
                        mapping["project_id"],
                        kind,
                        mime_type,
                        size_bytes,
                        digest,
                        storage_key,
                        json.dumps(source, ensure_ascii=False, sort_keys=True),
                        captured_at,
                        now,
                        now,
                    ),
                )
                if previous is None or previous["sha256"] != digest or previous["availability"] != "ready":
                    changed.append({"artifact_id": artifact_id, "kind": kind, "sha256": digest})
            if changed and os.getenv("AGENT_INTEGRATION_ENABLED", "false").strip().lower() in {"1", "true", "yes"}:
                self._emit_evidence_updated(conn, mapping, changed, now)

    @staticmethod
    def _emit_evidence_updated(conn, mapping: dict[str, Any], artifacts: list[dict[str, Any]], now: str) -> None:
        detail = conn.execute(
            "SELECT investigation_id, root_event_id, causation_id, investigation_depth FROM integration_runs "
            "WHERE external_run_id = ?",
            (mapping["external_run_id"],),
        ).fetchone()
        if detail is None or not detail["investigation_id"]:
            # A platform-origin run has no Agent investigation to signal yet.
            return
        snapshot = conn.execute(
            "SELECT MAX(revision) AS revision FROM integration_result_snapshots WHERE external_run_id = ?",
            (mapping["external_run_id"],),
        ).fetchone()
        event_id = f"evt-{uuid.uuid4()}"
        event = {
            "schema_version": "1.0", "event_id": event_id,
            "event_type": "game_test.evidence.updated", "source": platform_id(),
            "tenant_id": os.getenv("AGENT_TENANT_ID", "default").strip() or "default",
            "project_id": mapping["project_id"], "occurred_at": now, "published_at": now,
            "correlation_id": mapping["external_run_id"],
            "causation_id": detail["causation_id"] if detail else None,
            "root_event_id": (detail["root_event_id"] if detail else None) or event_id,
            "investigation_id": detail["investigation_id"] if detail else None,
            "origin": "agent", "investigation_depth": int(detail["investigation_depth"] or 1),
            "data": {
                "run_ref": {
                    "provider_id": platform_id(), "project_id": mapping["project_id"],
                    "run_id": mapping["external_run_id"],
                },
                "result_revision": int(snapshot["revision"] or 1),
                "evidence_refs": [artifact["artifact_id"] for artifact in artifacts],
                "evidence_pending": False,
            },
        }
        encoded = canonical_json(event)
        conn.execute(
            """
            INSERT INTO agent_event_outbox
              (event_id, event_type, routing_key, payload_hash, payload, status,
               attempt, lease_owner, lease_expires_at, next_attempt_at, last_error,
               created_at, published_at)
            VALUES (?, ?, ?, ?, ?, 'pending', 0, '', NULL, ?, '', ?, NULL)
            """,
            (
                event_id, event["event_type"], f"evidence.updated.{platform_id()}",
                payload_hash(event), encoded, now, now,
            ),
        )

    @staticmethod
    def _hash_file(path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _artifact_paths(value: Any, key: str = "") -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        if isinstance(value, dict):
            for child_key, child in value.items():
                found.extend(IntegrationEvidenceService._artifact_paths(child, str(child_key)))
        elif isinstance(value, list):
            for child in value:
                found.extend(IntegrationEvidenceService._artifact_paths(child, key))
        elif isinstance(value, str) and value.strip() and (
            key.endswith("_path") or key.endswith("_paths") or key in {"trace_file", "screenshot"}
        ):
            lower = key.lower()
            kind = (
                "trace" if "trace" in lower else
                "screenshot" if "screenshot" in lower or "image" in lower else
                "metrics" if "csv" in lower or "perf" in lower else
                "log" if "log" in lower else
                "test_report"
            )
            found.append((value, kind))
        return found

    def _mapping(
        self, external_run_id: str, project_id: str, principal: IntegrationPrincipal
    ) -> dict[str, Any]:
        if not principal.permits_project(project_id):
            raise IntegrationError("PERMISSION_DENIED", "Project access denied", status_code=403)
        with self.database.connect() as conn:
            row = conn.execute(
                """
                SELECT external_run_id, project_id, native_kind, native_id FROM integration_runs
                WHERE external_run_id = ? AND project_id = ?
                  AND service_principal IN (?, 'platform-system')
                """,
                (external_run_id, project_id, principal.principal_id),
            ).fetchone()
        if row is None:
            raise IntegrationError("NOT_FOUND", "Run not found", status_code=404)
        return dict(row)

    def _native(self, mapping: dict[str, Any]) -> dict[str, Any] | None:
        if mapping["native_kind"] == "test_case":
            return self.catalog.get_run(mapping["native_id"])
        if mapping["native_kind"] == "automation_run" and self.automation is not None:
            return self.automation.get_run(mapping["native_id"])
        if mapping["native_kind"] == "ci_pipeline" and self.ci is not None:
            return self.ci.get_pipeline(mapping["native_id"])
        return None

    def _has_active_hold(self, artifact_id: str) -> bool:
        with self.database.connect() as conn:
            row = conn.execute(
                "SELECT id FROM integration_artifact_holds "
                "WHERE artifact_id = ? AND expires_at > ? LIMIT 1",
                (artifact_id, self._now()),
            ).fetchone()
        return row is not None

    @staticmethod
    def _record(row) -> dict[str, Any]:
        data = dict(row)
        data.pop("storage_key", None)
        data["evidence_id"] = data["artifact_id"]
        data["artifact_ref"] = {
            "artifact_id": data["artifact_id"],
            "content_url": f"/api/integrations/v1/artifacts/{data['artifact_id']}/content",
        }
        data["hash"] = {"algorithm": "sha256", "value": data.pop("sha256")}
        data["redacted"] = bool(data.get("redacted"))
        data["source"] = IntegrationEvidenceService._json(data.get("source"), {})
        return data

    @staticmethod
    def _json(value: str | None, default: Any) -> Any:
        try:
            return json.loads(value or "")
        except (json.JSONDecodeError, TypeError):
            return default

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
