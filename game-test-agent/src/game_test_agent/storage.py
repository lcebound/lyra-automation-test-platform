from __future__ import annotations

import hashlib
import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    select,
    update,
)
from sqlalchemy.engine import Connection, Engine

from game_test_agent.contracts import InvestigationCreate, utc_now


metadata = MetaData()

investigations = Table(
    "investigations", metadata,
    Column("id", String(64), primary_key=True),
    Column("tenant_id", String(128), nullable=False),
    Column("project_id", String(128), nullable=False),
    Column("platform_id", String(128), nullable=False),
    Column("workflow_id", String(255), nullable=False, unique=True),
    Column("status", String(32), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("transition_seq", Integer, nullable=False),
    Column("goal", Text, nullable=False),
    Column("scope", JSON, nullable=False),
    Column("budget", JSON, nullable=False),
    Column("root_event_id", String(255)),
    Column("incident_key", String(255)),
    Column("supersedes_id", String(64)),
    Column("cancel_requested", Boolean, nullable=False, default=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

investigation_observations = Table(
    "investigation_observations", metadata,
    Column("id", String(64), primary_key=True),
    Column("investigation_id", String(64), nullable=False),
    Column("source", String(128), nullable=False),
    Column("event_id", String(255), nullable=False),
    Column("finding_id", String(255)),
    Column("payload", JSON, nullable=False),
    Column("created_at", String(40), nullable=False),
    UniqueConstraint("source", "event_id", name="uq_observation_event"),
)

event_inbox = Table(
    "event_inbox", metadata,
    Column("id", String(64), primary_key=True),
    Column("source", String(128), nullable=False),
    Column("event_id", String(255), nullable=False),
    Column("event_type", String(128), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    Column("received_at", String(40), nullable=False),
    UniqueConstraint("source", "event_id", name="uq_event_inbox_source_event"),
)

workflow_start_outbox = Table(
    "workflow_start_outbox", metadata,
    Column("id", String(64), primary_key=True),
    Column("investigation_id", String(64), nullable=False, unique=True),
    Column("workflow_id", String(255), nullable=False, unique=True),
    Column("status", String(32), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("last_error", Text, nullable=False),
    Column("lease_owner", String(128), nullable=False),
    Column("lease_expires_at", String(40)),
    Column("next_attempt_at", String(40), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

workflow_command_outbox = Table(
    "workflow_command_outbox", metadata,
    Column("id", String(64), primary_key=True),
    Column("investigation_id", String(64), nullable=False),
    Column("command_id", String(64), nullable=False, unique=True),
    Column("kind", String(32), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("status", String(32), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("last_error", Text, nullable=False),
    Column("lease_owner", String(128), nullable=False),
    Column("lease_expires_at", String(40)),
    Column("next_attempt_at", String(40), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

reports = Table(
    "reports", metadata,
    Column("id", String(64), primary_key=True),
    Column("investigation_id", String(64), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("body", JSON, nullable=False),
    Column("report_hash", String(64), nullable=False),
    Column("created_at", String(40), nullable=False),
    UniqueConstraint("investigation_id", "revision", name="uq_report_revision"),
)

event_outbox = Table(
    "event_outbox", metadata,
    Column("event_id", String(64), primary_key=True),
    Column("event_type", String(128), nullable=False),
    Column("routing_key", String(255), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("status", String(32), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("last_error", Text, nullable=False),
    Column("lease_owner", String(128), nullable=False),
    Column("lease_expires_at", String(40)),
    Column("next_attempt_at", String(40), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

progress_events = Table(
    "progress_events", metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("investigation_id", String(64), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("created_at", String(40), nullable=False),
)

investigation_actions = Table(
    "investigation_actions", metadata,
    Column("id", String(64), primary_key=True),
    Column("investigation_id", String(64), nullable=False),
    Column("action_key", String(255), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("provider_id", String(128), nullable=False),
    Column("capability_id", String(128), nullable=False),
    Column("status", String(32), nullable=False),
    Column("permit", JSON, nullable=False),
    Column("operation_ref", JSON, nullable=True),
    Column("reserved_device_minutes", Integer, nullable=False),
    Column("actual_device_minutes", Integer, nullable=True),
    Column("attempt", Integer, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
    UniqueConstraint("investigation_id", "action_key", name="uq_investigation_action_key"),
)

budget_reservations = Table(
    "budget_reservations", metadata,
    Column("id", String(64), primary_key=True),
    Column("investigation_id", String(64), nullable=False),
    Column("action_id", String(64), nullable=False, unique=True),
    Column("kind", String(64), nullable=False),
    Column("reserved", Integer, nullable=False),
    Column("actual", Integer, nullable=True),
    Column("status", String(32), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

budget_counters = Table(
    "budget_counters", metadata,
    Column("id", String(64), primary_key=True),
    Column("investigation_id", String(64), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("used", Integer, nullable=False),
    Column("updated_at", String(40), nullable=False),
    UniqueConstraint("investigation_id", "kind", name="uq_investigation_budget_kind"),
)

knowledge_cases = Table(
    "knowledge_cases", metadata,
    Column("id", String(64), primary_key=True),
    Column("tenant_id", String(128), nullable=False),
    Column("project_id", String(128), nullable=False),
    Column("engine", String(64), nullable=False),
    Column("engine_version", String(128)),
    Column("status", String(32), nullable=False),
    Column("body", JSON, nullable=False),
    Column("reviewed_by", String(128), nullable=False),
    Column("created_at", String(40), nullable=False),
)

# Domain ledgers required by the design. They deliberately store immutable JSON revisions first;
# richer indexes can be added without changing cross-system contracts.
_ledger_tables: dict[str, Table] = {}
for _name in (
    "investigation_plans", "reasoning_steps",
    "facts", "evidence_records", "evidence_relations", "hypotheses", "capability_snapshots", "audit_events",
):
    _ledger_tables[_name] = Table(
        _name, metadata,
        Column("id", String(64), primary_key=True),
        Column("investigation_id", String(64), nullable=False),
        Column("revision", Integer, nullable=False),
        Column("body", JSON, nullable=False),
        Column("created_at", String(40), nullable=False),
        UniqueConstraint("investigation_id", "revision", "id", name=f"uq_{_name}_revision"),
    )


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


class AgentStore:
    BUDGET_DEFAULTS = {
        "max_rounds": 4,
        "max_real_retests": 3,
        "max_tool_reads": 40,
        "max_model_calls": 8,
        "max_model_tokens": 32_000,
        "max_parallel_analysts": 2,
        "max_wall_seconds": 1_800,
        "max_device_minutes": 20,
    }

    def __init__(self, database_url: str) -> None:
        self.engine: Engine = create_engine(database_url, future=True)

    def create_schema(self) -> None:
        metadata.create_all(self.engine)
        # Additive bootstrap migration for early development databases.
        from sqlalchemy import inspect, text
        migrations = {
            "investigations": {"platform_id": "VARCHAR(128) NOT NULL DEFAULT 'platform-local'"},
            "workflow_start_outbox": {
                "lease_owner": "VARCHAR(128) NOT NULL DEFAULT ''", "lease_expires_at": "VARCHAR(40)",
                "next_attempt_at": "VARCHAR(40) NOT NULL DEFAULT '1970-01-01T00:00:00Z'",
            },
            "workflow_command_outbox": {
                "lease_owner": "VARCHAR(128) NOT NULL DEFAULT ''", "lease_expires_at": "VARCHAR(40)",
                "next_attempt_at": "VARCHAR(40) NOT NULL DEFAULT '1970-01-01T00:00:00Z'",
            },
            "event_outbox": {
                "lease_owner": "VARCHAR(128) NOT NULL DEFAULT ''", "lease_expires_at": "VARCHAR(40)",
                "next_attempt_at": "VARCHAR(40) NOT NULL DEFAULT '1970-01-01T00:00:00Z'",
            },
        }
        with self.engine.begin() as conn:
            inspector = inspect(conn)
            for table_name, columns in migrations.items():
                existing = {item["name"] for item in inspector.get_columns(table_name)}
                for name, ddl in columns.items():
                    if name not in existing:
                        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {name} {ddl}"))

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        with self.engine.begin() as connection:
            yield connection

    def create(self, request: InvestigationCreate, idempotency_key: str, *, supersedes_id: str | None = None) -> dict[str, Any]:
        if not idempotency_key.strip():
            raise ValueError("Idempotency-Key is required")
        stable = hashlib.sha256(
            f"{request.tenant_id}:{request.project_id}:{idempotency_key}".encode()
        ).hexdigest()[:32]
        investigation_id = f"inv-{stable}"
        now = utc_now()
        budget = {**self.BUDGET_DEFAULTS, **request.budget}
        with self.transaction() as conn:
            row = conn.execute(select(investigations).where(investigations.c.id == investigation_id)).mappings().first()
            if row:
                return dict(row)
            workflow_id = f"investigation/{investigation_id}"
            conn.execute(investigations.insert().values(
                id=investigation_id, tenant_id=request.tenant_id, project_id=request.project_id,
                platform_id=str(request.scope.get("provider_id") or os.getenv("AGENT_DEFAULT_PLATFORM_ID", "platform-local")),
                workflow_id=workflow_id, status="accepted", revision=1, transition_seq=0,
                goal=request.goal, scope=request.scope, budget=budget, supersedes_id=supersedes_id,
                cancel_requested=False, created_at=now, updated_at=now,
            ))
            conn.execute(workflow_start_outbox.insert().values(
                id=str(uuid.uuid4()), investigation_id=investigation_id, workflow_id=workflow_id,
                status="pending", attempt=0, last_error="", lease_owner="", lease_expires_at=None,
                next_attempt_at=now, created_at=now, updated_at=now,
            ))
            self._progress(conn, investigation_id, "accepted", {"source": "api"})
            self._audit(conn, investigation_id, "investigation.accepted", {"source": "api"})
            return dict(conn.execute(select(investigations).where(investigations.c.id == investigation_id)).mappings().one())

    def accept_anomaly(self, message: dict[str, Any]) -> dict[str, Any]:
        self._validate_anomaly(message)
        digest = hashlib.sha256(canonical(message).encode()).hexdigest()
        now = utc_now()
        with self.transaction() as conn:
            existing = conn.execute(select(event_inbox).where(
                (event_inbox.c.source == message["source"]) & (event_inbox.c.event_id == message["event_id"])
            )).mappings().first()
            if existing:
                if existing["payload_hash"] != digest:
                    raise ValueError("same source/event_id has different content")
                obs = conn.execute(select(investigation_observations).where(
                    (investigation_observations.c.source == message["source"])
                    & (investigation_observations.c.event_id == message["event_id"])
                )).mappings().one()
                return {"duplicate": True, "investigation_id": obs["investigation_id"]}

            data = message["data"]
            incident_key = str(data["incident_key"])
            active = conn.execute(select(investigations).where(
                (investigations.c.tenant_id == message.get("tenant_id", "default"))
                & (investigations.c.project_id == message["project_id"])
                & (investigations.c.incident_key == incident_key)
                & investigations.c.status.not_in(("completed", "canceled", "failed"))
            ).order_by(investigations.c.created_at.desc())).mappings().first()
            if active:
                investigation_id = active["id"]
            else:
                investigation_id = f"inv-{uuid.uuid4()}"
                workflow_id = f"investigation/{investigation_id}"
                conn.execute(investigations.insert().values(
                    id=investigation_id, tenant_id=message.get("tenant_id", "default"),
                    project_id=message["project_id"], platform_id=message["source"],
                    workflow_id=workflow_id, status="accepted",
                    revision=1, transition_seq=0, goal=f"Investigate {data['kind']} anomaly",
                    scope={"run_ref": data["run_ref"]}, budget=dict(self.BUDGET_DEFAULTS),
                    root_event_id=message.get("root_event_id") or message["event_id"], incident_key=incident_key,
                    cancel_requested=False, created_at=now, updated_at=now,
                ))
                conn.execute(workflow_start_outbox.insert().values(
                    id=str(uuid.uuid4()), investigation_id=investigation_id, workflow_id=workflow_id,
                    status="pending", attempt=0, last_error="", lease_owner="", lease_expires_at=None,
                    next_attempt_at=now, created_at=now, updated_at=now,
                ))
                self._progress(conn, investigation_id, "accepted", {"source": "event"})
            conn.execute(event_inbox.insert().values(
                id=str(uuid.uuid4()), source=message["source"], event_id=message["event_id"],
                event_type=message["event_type"], payload_hash=digest, status="processed", received_at=now,
            ))
            conn.execute(investigation_observations.insert().values(
                id=str(uuid.uuid4()), investigation_id=investigation_id, source=message["source"],
                event_id=message["event_id"], finding_id=data.get("finding_id"), payload=message, created_at=now,
            ))
            self._audit(conn, investigation_id, "event.observed", {
                "source": message["source"], "event_id": message["event_id"],
            })
            return {"duplicate": False, "investigation_id": investigation_id}

    def accept_event(self, message: dict[str, Any]) -> dict[str, Any]:
        if message.get("event_type") == "game_test.anomaly.detected":
            return self.accept_anomaly(message)
        if message.get("event_type") != "game_test.evidence.updated":
            raise ValueError("unsupported event type")
        required = {"schema_version", "event_id", "source", "project_id", "data"}
        if not required <= message.keys() or "run_ref" not in message["data"]:
            raise ValueError("invalid evidence update event")
        digest = hashlib.sha256(canonical(message).encode()).hexdigest()
        now = utc_now()
        with self.transaction() as conn:
            existing = conn.execute(select(event_inbox).where(
                (event_inbox.c.source == message["source"]) & (event_inbox.c.event_id == message["event_id"])
            )).mappings().first()
            if existing:
                if existing["payload_hash"] != digest:
                    raise ValueError("same source/event_id has different content")
                return {"duplicate": True, "investigation_id": message.get("investigation_id")}
            investigation_id = message.get("investigation_id")
            investigation = self.get(investigation_id) if investigation_id else None
            if not investigation:
                run_id = message["data"]["run_ref"].get("run_id")
                rows = conn.execute(select(investigations).where(
                    (investigations.c.project_id == message["project_id"])
                    & investigations.c.status.not_in(("completed", "canceled", "failed"))
                )).mappings()
                investigation = next((row for row in rows if (row["scope"] or {}).get("run_ref", {}).get("run_id") == run_id), None)
                investigation_id = investigation["id"] if investigation else None
            conn.execute(event_inbox.insert().values(
                id=str(uuid.uuid4()), source=message["source"], event_id=message["event_id"],
                event_type=message["event_type"], payload_hash=digest,
                status="processed" if investigation_id else "unmatched", received_at=now,
            ))
            if investigation_id:
                conn.execute(investigation_observations.insert().values(
                    id=str(uuid.uuid4()), investigation_id=investigation_id, source=message["source"],
                    event_id=message["event_id"], finding_id=None, payload=message, created_at=now,
                ))
                command_id = str(uuid.uuid4())
                conn.execute(workflow_command_outbox.insert().values(
                    id=str(uuid.uuid4()), investigation_id=investigation_id, command_id=command_id,
                    kind="evidence", payload={"event_id": message["event_id"]}, status="pending",
                    attempt=0, last_error="", lease_owner="", lease_expires_at=None,
                    next_attempt_at=now, created_at=now, updated_at=now,
                ))
                self._progress(conn, investigation_id, "evidence_updated", {"event_id": message["event_id"]})
            return {"duplicate": False, "investigation_id": investigation_id}

    def get(self, investigation_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(investigations).where(investigations.c.id == investigation_id)).mappings().first()
            return dict(row) if row else None

    def command(self, investigation_id: str, kind: str, payload: dict[str, Any], expected_revision: int | None) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as conn:
            row = conn.execute(select(investigations).where(investigations.c.id == investigation_id)).mappings().first()
            if not row:
                raise KeyError(investigation_id)
            if expected_revision is not None and row["revision"] != expected_revision:
                raise RuntimeError(f"revision conflict: current revision is {row['revision']}")
            command_id = str(uuid.uuid4())
            conn.execute(workflow_command_outbox.insert().values(
                id=str(uuid.uuid4()), investigation_id=investigation_id, command_id=command_id,
                kind=kind, payload=payload, status="pending", attempt=0, last_error="",
                lease_owner="", lease_expires_at=None, next_attempt_at=now, created_at=now, updated_at=now,
            ))
            values: dict[str, Any] = {"revision": row["revision"] + 1, "updated_at": now}
            if kind == "cancel":
                values["cancel_requested"] = True
                values["status"] = "canceling"
            conn.execute(update(investigations).where(investigations.c.id == investigation_id).values(**values))
            self._progress(conn, investigation_id, kind, {"command_id": command_id, **payload})
            self._audit(conn, investigation_id, f"command.{kind}", {"command_id": command_id})
            return {"command_id": command_id, "revision": row["revision"] + 1, "accepted": True}

    def events(self, investigation_id: str, cursor: int, limit: int = 100) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(progress_events).where(
                (progress_events.c.investigation_id == investigation_id) & (progress_events.c.seq > cursor)
            ).order_by(progress_events.c.seq).limit(min(max(limit, 1), 200))).mappings()
            return [dict(row) for row in rows]

    def report(self, investigation_id: str, revision: int) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(reports).where(
                (reports.c.investigation_id == investigation_id) & (reports.c.revision == revision)
            )).mappings().first()
            return dict(row) if row else None

    def _claim(self, table: Table, key_column: Column, worker_id: str, lease_seconds: int) -> dict[str, Any] | None:
        now = utc_now()
        with self.transaction() as conn:
            candidates = conn.execute(select(table).where(
                table.c.status.in_(("pending", "retry", "publishing")),
                table.c.next_attempt_at <= now,
            ).order_by(table.c.created_at).limit(20)).mappings().all()
            for candidate in candidates:
                claimable = table.c.status.in_(("pending", "retry")) | (
                    (table.c.status == "publishing")
                    & (table.c.lease_expires_at.is_not(None))
                    & (table.c.lease_expires_at <= now)
                )
                result = conn.execute(update(table).where(
                    (key_column == candidate[key_column.name]) & claimable
                ).values(
                    status="publishing", lease_owner=worker_id,
                    lease_expires_at=_after(lease_seconds), updated_at=now,
                ))
                if result.rowcount:
                    return dict(conn.execute(select(table).where(
                        key_column == candidate[key_column.name]
                    )).mappings().one())
        return None

    def claim_start(self, worker_id: str, lease_seconds: int = 30) -> dict[str, Any] | None:
        return self._claim(workflow_start_outbox, workflow_start_outbox.c.id, worker_id, lease_seconds)

    def pending_start(self) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(workflow_start_outbox).where(
                workflow_start_outbox.c.status.in_(("pending", "retry"))
            ).order_by(workflow_start_outbox.c.created_at).limit(1)).mappings().first()
            return dict(row) if row else None

    def mark_start(self, row_id: str, *, started: bool, error: str = "", worker_id: str | None = None) -> None:
        with self.transaction() as conn:
            condition = workflow_start_outbox.c.id == row_id
            if worker_id is not None:
                condition &= workflow_start_outbox.c.lease_owner == worker_id
            current = conn.execute(select(workflow_start_outbox.c.attempt).where(condition)).scalar()
            failed = not started and int(current or 0) + 1 >= int(os.getenv("AGENT_OUTBOX_MAX_ATTEMPTS", "12"))
            conn.execute(update(workflow_start_outbox).where(condition).values(
                status="started" if started else "failed" if failed else "retry",
                attempt=workflow_start_outbox.c.attempt + 1,
                last_error=error[:4000], lease_owner="", lease_expires_at=None,
                # The dispatcher already applies a process-level retry delay. Keeping the
                # first database retry immediately eligible also makes confirmation-loss
                # recovery deterministic after a worker restart.
                next_attempt_at=utc_now(), updated_at=utc_now(),
            ))

    def claim_command(self, worker_id: str, lease_seconds: int = 30) -> dict[str, Any] | None:
        return self._claim(workflow_command_outbox, workflow_command_outbox.c.id, worker_id, lease_seconds)

    def pending_command(self) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(workflow_command_outbox).where(
                workflow_command_outbox.c.status.in_(("pending", "retry"))
            ).order_by(workflow_command_outbox.c.created_at).limit(1)).mappings().first()
            return dict(row) if row else None

    def mark_command(self, row_id: str, *, sent: bool, error: str = "", worker_id: str | None = None) -> None:
        with self.transaction() as conn:
            condition = workflow_command_outbox.c.id == row_id
            if worker_id is not None:
                condition &= workflow_command_outbox.c.lease_owner == worker_id
            current = conn.execute(select(workflow_command_outbox.c.attempt).where(condition)).scalar()
            failed = not sent and int(current or 0) + 1 >= int(os.getenv("AGENT_OUTBOX_MAX_ATTEMPTS", "12"))
            conn.execute(update(workflow_command_outbox).where(condition).values(
                status="sent" if sent else "failed" if failed else "retry", attempt=workflow_command_outbox.c.attempt + 1,
                last_error=error[:4000], lease_owner="", lease_expires_at=None,
                next_attempt_at=utc_now(), updated_at=utc_now(),
            ))

    def observations(self, investigation_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(investigation_observations).where(
                investigation_observations.c.investigation_id == investigation_id
            ).order_by(investigation_observations.c.created_at)).mappings()
            return [dict(row) for row in rows]

    def transition(self, investigation_id: str, status: str, transition_seq: int) -> bool:
        with self.transaction() as conn:
            result = conn.execute(update(investigations).where(
                (investigations.c.id == investigation_id)
                & (investigations.c.transition_seq < transition_seq)
            ).values(status=status, transition_seq=transition_seq, updated_at=utc_now()))
            if result.rowcount:
                self._progress(conn, investigation_id, status, {"transition_seq": transition_seq})
            return bool(result.rowcount)

    def publish_report(
        self, investigation_id: str, body: dict[str, Any], *, completed: bool,
        final_status: str = "completed",
    ) -> dict[str, Any]:
        """Atomically save an immutable report revision and its integration event."""
        now = utc_now()
        encoded = canonical(body)
        report_hash = hashlib.sha256(encoded.encode()).hexdigest()
        with self.transaction() as conn:
            investigation = conn.execute(select(investigations).where(
                investigations.c.id == investigation_id
            )).mappings().one()
            revision = int(investigation["revision"]) + 1
            report_id = str(uuid.uuid4())
            conn.execute(reports.insert().values(
                id=report_id, investigation_id=investigation_id, revision=revision,
                body=body, report_hash=report_hash, created_at=now,
            ))
            event_id = str(uuid.uuid4())
            event_type = "game_test.investigation.completed" if completed else "game_test.investigation.updated"
            run_refs = []
            scope = investigation["scope"] or {}
            if scope.get("run_ref"):
                run_refs.append(scope["run_ref"])
            event = {
                "schema_version": "1.0", "event_id": event_id, "event_type": event_type,
                "source": "game-test-agent", "tenant_id": investigation["tenant_id"],
                "project_id": investigation["project_id"], "occurred_at": now, "published_at": now,
                "correlation_id": investigation_id, "causation_id": investigation["root_event_id"],
                "root_event_id": investigation["root_event_id"] or f"api-{investigation_id}",
                "data": {
                    "investigation_id": investigation_id, "revision": revision,
                    "status": final_status if completed else investigation["status"],
                    "resolution": body["resolution"],
                    "root_event_id": investigation["root_event_id"] or f"api-{investigation_id}",
                    "run_refs": run_refs, "summary": body["summary"],
                    "report_ref": f"agent://investigations/{investigation_id}/reports/{revision}",
                    "report_hash": report_hash, "report": body,
                },
            }
            conn.execute(event_outbox.insert().values(
                event_id=event_id, event_type=event_type,
                routing_key=f"{'investigation.completed' if completed else 'investigation.updated'}.{investigation['platform_id']}",
                payload=event, status="pending", attempt=0, last_error="",
                lease_owner="", lease_expires_at=None, next_attempt_at=now,
                created_at=now, updated_at=now,
            ))
            conn.execute(update(investigations).where(investigations.c.id == investigation_id).values(
                status=final_status if completed else investigation["status"], revision=revision,
                transition_seq=investigation["transition_seq"] + 1, updated_at=now,
            ))
            self._progress(conn, investigation_id, "report_published", {"revision": revision, "completed": completed})
            self._audit(conn, investigation_id, "report.persisted", {
                "revision": revision, "event_id": event_id, "report_hash": report_hash,
            })
            return event

    def pending_event(self) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(event_outbox).where(
                event_outbox.c.status.in_(("pending", "retry"))
            ).order_by(event_outbox.c.created_at).limit(1)).mappings().first()
            return dict(row) if row else None

    def claim_event(self, worker_id: str, lease_seconds: int = 30) -> dict[str, Any] | None:
        return self._claim(event_outbox, event_outbox.c.event_id, worker_id, lease_seconds)

    def mark_event(self, event_id: str, *, published: bool, error: str = "", worker_id: str | None = None) -> None:
        with self.transaction() as conn:
            condition = event_outbox.c.event_id == event_id
            if worker_id is not None:
                condition &= event_outbox.c.lease_owner == worker_id
            current = conn.execute(select(event_outbox.c.attempt).where(condition)).scalar()
            failed = not published and int(current or 0) + 1 >= int(os.getenv("AGENT_OUTBOX_MAX_ATTEMPTS", "12"))
            conn.execute(update(event_outbox).where(condition).values(
                status="published" if published else "failed" if failed else "retry",
                attempt=event_outbox.c.attempt + 1,
                last_error=error[:4000], lease_owner="", lease_expires_at=None,
                next_attempt_at=utc_now(), updated_at=utc_now(),
            ))

    def reserve_action(
        self, investigation_id: str, action_key: str, provider_id: str,
        capability_id: str, parameters: dict[str, Any], device_minutes: int,
    ) -> dict[str, Any]:
        """Atomically enforce the investigation device budget and issue a server permit."""
        if device_minutes < 0:
            raise ValueError("device_minutes must be non-negative")
        request_hash = hashlib.sha256(canonical(parameters).encode()).hexdigest()
        now = utc_now()
        with self.transaction() as conn:
            existing = conn.execute(select(investigation_actions).where(
                (investigation_actions.c.investigation_id == investigation_id)
                & (investigation_actions.c.action_key == action_key)
            )).mappings().first()
            if existing:
                if existing["request_hash"] != request_hash:
                    raise RuntimeError("action key was reused with different parameters")
                return dict(existing)
            investigation = conn.execute(select(investigations).where(
                investigations.c.id == investigation_id
            )).mappings().one()
            limit = int((investigation["budget"] or {}).get("max_device_minutes", 20))
            used = conn.execute(select(budget_reservations.c.reserved).where(
                (budget_reservations.c.investigation_id == investigation_id)
                & budget_reservations.c.status.in_(("reserved", "settled"))
            )).scalars().all()
            if sum(int(value) for value in used) + device_minutes > limit:
                raise RuntimeError("device minute budget exhausted")
            action_id = str(uuid.uuid4())
            permit = {
                "permit_id": str(uuid.uuid4()), "investigation_id": investigation_id,
                "action_id": action_id, "request_hash": request_hash, "issued_at": now,
            }
            conn.execute(investigation_actions.insert().values(
                id=action_id, investigation_id=investigation_id, action_key=action_key,
                request_hash=request_hash, provider_id=provider_id, capability_id=capability_id,
                status="reserved", permit=permit, operation_ref=None,
                reserved_device_minutes=device_minutes, actual_device_minutes=None,
                attempt=0, created_at=now, updated_at=now,
            ))
            conn.execute(budget_reservations.insert().values(
                id=str(uuid.uuid4()), investigation_id=investigation_id, action_id=action_id,
                kind="device_minutes", reserved=device_minutes, actual=None,
                status="reserved", created_at=now, updated_at=now,
            ))
            self._audit(conn, investigation_id, "action.reserved", {
                "action_id": action_id, "action_key": action_key,
                "provider_id": provider_id, "capability_id": capability_id,
                "reserved_device_minutes": device_minutes,
            })
            return dict(conn.execute(select(investigation_actions).where(
                investigation_actions.c.id == action_id
            )).mappings().one())

    def consume_budget(self, investigation_id: str, kind: str, amount: int = 1) -> dict[str, int]:
        """Atomically consume a whole-investigation budget dimension."""
        return self.consume_budgets(investigation_id, {kind: amount})[kind]

    def consume_budgets(
        self, investigation_id: str, requested: dict[str, int]
    ) -> dict[str, dict[str, int]]:
        """Reserve several budget dimensions in one transaction, or none."""
        if not requested:
            return {}
        key_map = {
            "rounds": "max_rounds", "real_retests": "max_real_retests",
            "tool_reads": "max_tool_reads", "model_calls": "max_model_calls",
            "model_tokens": "max_model_tokens",
        }
        if any(kind not in key_map for kind in requested):
            unknown = next(kind for kind in requested if kind not in key_map)
            raise ValueError(f"unsupported budget kind: {unknown}")
        if any(amount <= 0 for amount in requested.values()):
            raise ValueError("budget amount must be positive")
        now = utc_now()
        output: dict[str, dict[str, int]] = {}
        with self.transaction() as conn:
            investigation = conn.execute(select(investigations).where(
                investigations.c.id == investigation_id
            )).mappings().one()
            for kind, amount in requested.items():
                key = key_map[kind]
                limit = int((investigation["budget"] or {}).get(key, self.BUDGET_DEFAULTS[key]))
                row = conn.execute(select(budget_counters).where(
                    (budget_counters.c.investigation_id == investigation_id)
                    & (budget_counters.c.kind == kind)
                )).mappings().first()
                used = int(row["used"]) if row else 0
                if used + amount > limit:
                    raise RuntimeError(f"{kind} budget exhausted")
                if row is None:
                    conn.execute(budget_counters.insert().values(
                        id=str(uuid.uuid4()), investigation_id=investigation_id,
                        kind=kind, used=amount, updated_at=now,
                    ))
                else:
                    result = conn.execute(update(budget_counters).where(
                        (budget_counters.c.id == row["id"])
                        & (budget_counters.c.used == used)
                        & (budget_counters.c.used + amount <= limit)
                    ).values(used=budget_counters.c.used + amount, updated_at=now))
                    if not result.rowcount:
                        raise RuntimeError(f"concurrent {kind} budget reservation; retry")
                new_used = used + amount
                output[kind] = {"used": new_used, "limit": limit, "remaining": limit - new_used}
        return output

    def budget_summary(self, investigation_id: str) -> dict[str, dict[str, int]]:
        investigation = self.get(investigation_id)
        if not investigation:
            raise KeyError(investigation_id)
        with self.engine.connect() as conn:
            consumed = {
                row["kind"]: int(row["used"])
                for row in conn.execute(select(budget_counters).where(
                    budget_counters.c.investigation_id == investigation_id
                )).mappings()
            }
        reverse = {
            "rounds": "max_rounds", "real_retests": "max_real_retests",
            "tool_reads": "max_tool_reads", "model_calls": "max_model_calls",
            "model_tokens": "max_model_tokens",
        }
        return {
            kind: {"used": consumed.get(kind, 0), "limit": int(investigation["budget"][key]),
                   "remaining": max(0, int(investigation["budget"][key]) - consumed.get(kind, 0))}
            for kind, key in reverse.items()
        }

    def append_ledger(self, ledger: str, investigation_id: str, body: dict[str, Any], *,
                      record_id: str | None = None, revision: int | None = None) -> dict[str, Any]:
        if ledger not in _ledger_tables:
            raise ValueError(f"unknown ledger: {ledger}")
        table = _ledger_tables[ledger]
        record_id = record_id or str(uuid.uuid4())
        now = utc_now()
        with self.transaction() as conn:
            existing = conn.execute(select(table).where(table.c.id == record_id)).mappings().first()
            if existing:
                if canonical(existing["body"]) != canonical(body):
                    raise RuntimeError("immutable ledger record content conflict")
                return dict(existing)
            if revision is None:
                current = conn.execute(select(table.c.revision).where(
                    table.c.investigation_id == investigation_id
                ).order_by(table.c.revision.desc()).limit(1)).scalar()
                revision = int(current or 0) + 1
            conn.execute(table.insert().values(
                id=record_id, investigation_id=investigation_id, revision=revision,
                body=body, created_at=now,
            ))
            return dict(conn.execute(select(table).where(table.c.id == record_id)).mappings().one())

    def ledger(self, ledger: str, investigation_id: str) -> list[dict[str, Any]]:
        if ledger not in _ledger_tables:
            raise ValueError(f"unknown ledger: {ledger}")
        table = _ledger_tables[ledger]
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(select(table).where(
                table.c.investigation_id == investigation_id
            ).order_by(table.c.revision, table.c.created_at)).mappings()]

    def capability_snapshots(self, tenant_id: str, project_id: str, limit: int = 20) -> list[dict[str, Any]]:
        table = _ledger_tables["capability_snapshots"]
        with self.engine.connect() as conn:
            rows = conn.execute(select(table).join(
                investigations, investigations.c.id == table.c.investigation_id
            ).where(
                (investigations.c.tenant_id == tenant_id)
                & (investigations.c.project_id == project_id)
            ).order_by(table.c.created_at.desc()).limit(min(max(limit, 1), 100))).mappings()
            return [dict(row) for row in rows]

    def reasoning_cached(self, investigation_id: str, step_id: str) -> dict[str, Any] | None:
        table = _ledger_tables["reasoning_steps"]
        with self.engine.connect() as conn:
            row = conn.execute(select(table).where(
                (table.c.investigation_id == investigation_id) & (table.c.id == step_id)
            )).mappings().first()
            return dict(row["body"]) if row else None

    def add_reviewed_case(
        self, *, tenant_id: str, project_id: str, engine: str, engine_version: str | None,
        body: dict[str, Any], reviewed_by: str,
    ) -> dict[str, Any]:
        if not reviewed_by.strip():
            raise ValueError("reviewed_by is required")
        case_id = "case-" + hashlib.sha256(canonical({
            "tenant": tenant_id, "project": project_id, "engine": engine,
            "version": engine_version, "body": body,
        }).encode()).hexdigest()[:32]
        with self.transaction() as conn:
            existing = conn.execute(select(knowledge_cases).where(knowledge_cases.c.id == case_id)).mappings().first()
            if existing:
                return dict(existing)
            conn.execute(knowledge_cases.insert().values(
                id=case_id, tenant_id=tenant_id, project_id=project_id, engine=engine,
                engine_version=engine_version, status="reviewed", body=body,
                reviewed_by=reviewed_by, created_at=utc_now(),
            ))
            return dict(conn.execute(select(knowledge_cases).where(knowledge_cases.c.id == case_id)).mappings().one())

    def search_reviewed_cases(
        self, *, tenant_id: str, project_id: str, engine: str, engine_version: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        condition = (
            (knowledge_cases.c.tenant_id == tenant_id)
            & (knowledge_cases.c.project_id == project_id)
            & (knowledge_cases.c.engine == engine)
            & (knowledge_cases.c.status == "reviewed")
        )
        if engine_version:
            condition &= (knowledge_cases.c.engine_version == engine_version) | knowledge_cases.c.engine_version.is_(None)
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(select(knowledge_cases).where(condition).order_by(
                knowledge_cases.c.created_at.desc()
            ).limit(min(max(limit, 1), 50))).mappings()]

    def settle_action(self, action_id: str, status: str, operation_ref: dict[str, Any], actual_minutes: int) -> None:
        if status not in {"succeeded", "failed", "canceled", "unknown"}:
            raise ValueError("invalid terminal action state")
        with self.transaction() as conn:
            action = conn.execute(select(investigation_actions).where(
                investigation_actions.c.id == action_id
            )).mappings().one()
            if action["status"] in {"succeeded", "failed", "canceled"}:
                return
            conn.execute(update(investigation_actions).where(investigation_actions.c.id == action_id).values(
                status=status, operation_ref=operation_ref, actual_device_minutes=max(0, actual_minutes),
                updated_at=utc_now(),
            ))
            # Unknown side effects retain their reservation until reconciliation.
            conn.execute(update(budget_reservations).where(
                budget_reservations.c.action_id == action_id
            ).values(
                status="reserved" if status == "unknown" else "settled",
                actual=None if status == "unknown" else max(0, actual_minutes), updated_at=utc_now(),
            ))
            self._audit(conn, action["investigation_id"], "action.settled", {
                "action_id": action_id, "status": status, "actual_device_minutes": max(0, actual_minutes),
            })

    def action(self, action_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(investigation_actions).where(
                investigation_actions.c.id == action_id
            )).mappings().first()
            return dict(row) if row else None

    def mark_action_waiting(self, action_id: str, operation_ref: dict[str, Any]) -> None:
        with self.transaction() as conn:
            conn.execute(update(investigation_actions).where(
                investigation_actions.c.id == action_id
            ).values(
                status="waiting", operation_ref=operation_ref,
                attempt=investigation_actions.c.attempt + 1, updated_at=utc_now(),
            ))

    def metrics(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        with self.engine.connect() as conn:
            for name, table in (
                ("investigations", investigations), ("event_inbox", event_inbox),
                ("event_outbox", event_outbox), ("workflow_start_outbox", workflow_start_outbox),
                ("workflow_command_outbox", workflow_command_outbox), ("actions", investigation_actions),
            ):
                rows = conn.execute(select(table.c.status, table.c.id if "id" in table.c else table.c.event_id)).all()
                counts: dict[str, int] = {}
                for status_value, _identifier in rows:
                    counts[str(status_value)] = counts.get(str(status_value), 0) + 1
                values[name] = counts
            unknown = conn.execute(select(investigation_actions.c.id).where(
                investigation_actions.c.status == "unknown"
            )).all()
            failed_outbox = sum(
                values.get(name, {}).get("failed", 0)
                for name in ("event_outbox", "workflow_start_outbox", "workflow_command_outbox")
            )
            values["alerts"] = {
                "unknown_external_side_effects": len(unknown),
                "failed_outbox_records": failed_outbox,
            }
        return values

    @staticmethod
    def _progress(conn: Connection, investigation_id: str, kind: str, payload: dict[str, Any]) -> None:
        conn.execute(progress_events.insert().values(
            investigation_id=investigation_id, kind=kind, payload=payload, created_at=utc_now()
        ))

    @staticmethod
    def _audit(conn: Connection, investigation_id: str, kind: str, payload: dict[str, Any]) -> None:
        table = _ledger_tables["audit_events"]
        conn.execute(table.insert().values(
            id=str(uuid.uuid4()), investigation_id=investigation_id,
            revision=0, body={"kind": kind, "payload": payload}, created_at=utc_now(),
        ))

    @staticmethod
    def _validate_anomaly(message: dict[str, Any]) -> None:
        required = {"schema_version", "event_id", "event_type", "source", "project_id", "data"}
        if not required <= message.keys() or message["event_type"] != "game_test.anomaly.detected":
            raise ValueError("invalid anomaly event envelope")
        if str(message["schema_version"]).split(".", 1)[0] != "1":
            raise ValueError("unsupported schema major version")
        if not {"incident_key", "kind", "run_ref"} <= message["data"].keys():
            raise ValueError("invalid anomaly event data")
