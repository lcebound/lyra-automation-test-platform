from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from app.database import Database
from app.services.integrations.events import canonical_json, payload_hash, utc_now


class ReportMessageError(ValueError):
    pass


class InvestigationReportStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def consume(self, message: dict[str, Any]) -> dict[str, Any]:
        encoded = canonical_json(message).encode("utf-8")
        if len(encoded) > 256 * 1024:
            raise ReportMessageError("Report event exceeds the 256 KiB contract limit")
        self._validate(message)
        digest = payload_hash(message)
        data = message["data"]
        source = str(message["source"])
        event_id = str(message["event_id"])
        now = utc_now()
        with self.database.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM agent_event_inbox WHERE source = ? AND event_id = ?",
                (source, event_id),
            ).fetchone()
            if existing is not None:
                if existing["payload_hash"] != digest:
                    raise ReportMessageError("The same source/event_id was received with different content")
                return {"duplicate": True, "status": existing["status"], "investigation_id": data["investigation_id"]}
            conn.execute(
                """
                INSERT INTO agent_event_inbox
                  (id, source, event_id, event_type, payload_hash, status, error, received_at, processed_at)
                VALUES (?, ?, ?, ?, ?, 'processing', '', ?, NULL)
                """,
                (str(uuid.uuid4()), source, event_id, message["event_type"], digest, now),
            )
            current = conn.execute(
                "SELECT * FROM agent_investigation_links WHERE investigation_id = ?",
                (data["investigation_id"],),
            ).fetchone()
            revision = int(data["revision"])
            if current is not None and current["project_id"] != message["project_id"]:
                raise ReportMessageError("Investigation project cannot change between revisions")
            if current is not None and current["root_event_id"] != data["root_event_id"]:
                raise ReportMessageError("Investigation root event cannot change between revisions")
            stale = current is not None and int(current["revision"]) >= revision
            if not stale:
                run_refs = data.get("run_refs") or []
                external_run_id = next(
                    (item.get("run_id") for item in run_refs if item.get("project_id") == message["project_id"]),
                    None,
                )
                report = data.get("report") or {"summary": data["summary"]}
                if current is None:
                    conn.execute(
                        """
                        INSERT INTO agent_investigation_links
                          (investigation_id, project_id, root_event_id, external_run_id, revision,
                           status, resolution, summary, report_ref, report_hash, run_refs, report,
                           created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            data["investigation_id"], message["project_id"], data["root_event_id"],
                            external_run_id, revision, data["status"], data["resolution"], data["summary"],
                            data["report_ref"], data["report_hash"], canonical_json(run_refs),
                            canonical_json(report), now, now,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE agent_investigation_links SET external_run_id = ?, revision = ?,
                          status = ?, resolution = ?, summary = ?, report_ref = ?, report_hash = ?,
                          run_refs = ?, report = ?, updated_at = ? WHERE investigation_id = ?
                        """,
                        (
                            external_run_id, revision, data["status"], data["resolution"], data["summary"],
                            data["report_ref"], data["report_hash"], canonical_json(run_refs),
                            canonical_json(report), now, data["investigation_id"],
                        ),
                    )
                self._update_artifact_holds(
                    conn,
                    investigation_id=str(data["investigation_id"]),
                    run_refs=run_refs,
                    completed=data["status"] in {"completed", "canceled", "system_error"},
                    now=now,
                )
            inbox_status = "stale" if stale else "processed"
            conn.execute(
                "UPDATE agent_event_inbox SET status = ?, processed_at = ? WHERE source = ? AND event_id = ?",
                (inbox_status, now, source, event_id),
            )
            return {"duplicate": False, "status": inbox_status, "investigation_id": data["investigation_id"]}

    def list(self, project_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.database.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_investigation_links WHERE project_id = ? "
                "ORDER BY updated_at DESC LIMIT ?",
                (project_id, max(1, min(limit, 100))),
            ).fetchall()
        return [self._decode(dict(row)) for row in rows]

    def get(self, investigation_id: str, project_id: str) -> dict[str, Any] | None:
        with self.database.connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_investigation_links WHERE investigation_id = ? AND project_id = ?",
                (investigation_id, project_id),
            ).fetchone()
        return self._decode(dict(row)) if row else None

    @staticmethod
    def _decode(value: dict[str, Any]) -> dict[str, Any]:
        value["run_refs"] = json.loads(str(value.get("run_refs") or "[]"))
        value["report"] = json.loads(str(value.get("report") or "{}"))
        return value

    @staticmethod
    def _update_artifact_holds(
        conn,
        *,
        investigation_id: str,
        run_refs: list[dict[str, Any]],
        completed: bool,
        now: str,
    ) -> None:
        if completed:
            conn.execute(
                "DELETE FROM integration_artifact_holds WHERE investigation_id = ?",
                (investigation_id,),
            )
            return
        try:
            configured_days = int(os.getenv("AGENT_EVIDENCE_HOLD_DAYS", "7"))
        except ValueError:
            configured_days = 7
        hold_days = max(1, min(configured_days, 30))
        expires_at = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() + hold_days * 86400, timezone.utc
        ).isoformat()
        for run_id in {str(item.get("run_id")) for item in run_refs if item.get("run_id")}:
            artifacts = conn.execute(
                "SELECT artifact_id FROM integration_artifacts WHERE external_run_id = ?",
                (run_id,),
            ).fetchall()
            for artifact in artifacts:
                conn.execute(
                    """
                    INSERT INTO integration_artifact_holds
                      (id, artifact_id, investigation_id, expires_at, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(artifact_id, investigation_id) DO UPDATE SET
                      expires_at=excluded.expires_at
                    """,
                    (str(uuid.uuid4()), artifact["artifact_id"], investigation_id, expires_at, now),
                )

    @staticmethod
    def _validate(message: dict[str, Any]) -> None:
        required = {"schema_version", "event_id", "event_type", "source", "project_id", "data"}
        if not required <= message.keys():
            raise ReportMessageError("Report event is missing required envelope fields")
        if str(message["schema_version"]).split(".", 1)[0] != "1":
            raise ReportMessageError("Unsupported report event schema major version")
        if message["event_type"] not in {
            "game_test.investigation.updated", "game_test.investigation.completed"
        }:
            raise ReportMessageError("Unsupported report event type")
        allowed_sources = {
            item.strip() for item in os.getenv("AGENT_REPORT_SOURCE_IDS", "game-test-agent").split(",") if item.strip()
        }
        if message["source"] not in allowed_sources:
            raise ReportMessageError("Report event source is not trusted")
        projects = {
            item.strip() for item in os.getenv("AGENT_PROJECT_IDS", "default").split(",") if item.strip()
        }
        if "*" not in projects and message["project_id"] not in projects:
            raise ReportMessageError("Report event project is not configured")
        data = message["data"]
        data_required = {
            "investigation_id", "revision", "status", "resolution", "root_event_id",
            "run_refs", "summary", "report_ref", "report_hash",
        }
        if not isinstance(data, dict) or not data_required <= data.keys() or int(data["revision"]) < 1:
            raise ReportMessageError("Report event data is invalid")
