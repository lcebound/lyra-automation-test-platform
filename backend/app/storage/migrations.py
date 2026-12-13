from __future__ import annotations

import os
import threading
import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import Connection, Engine, case, func, inspect, select, text

from app.storage.schema import (
    agent_orchestrator_checkpoints,
    agent_orchestrator_tasks,
    audit_events,
    chaos_experiments,
    chaos_recovery_records,
    chaos_plans,
    chaos_runs,
    execution_jobs,
    execution_job_resources,
    execution_resource_claims,
    execution_resource_leases,
    execution_resource_epochs,
    execution_dispatch_outbox,
    execution_device_sessions,
    device_ownership_transfers,
    devices,
    device_monitor_nodes,
    device_health_samples,
    integration_artifacts,
    integration_artifact_holds,
    integration_commands,
    integration_result_snapshots,
    integration_runs,
    agent_trigger_jobs,
    agent_trigger_rules,
    agent_findings,
    agent_event_outbox,
    agent_event_inbox,
    agent_investigation_links,
    worker_nodes,
    performance_ingest_batches,
    performance_worker_batches,
    performance_worker_streams,
    performance_worker_archives,
    performance_fault_plans,
    performance_fault_runs,
    schema_migrations,
    test_design_jobs,
    requirement_documents,
    requirement_versions,
    requirement_facts,
    requirement_blocks,
    test_design_units,
    test_design_cases,
    test_design_case_revisions,
    test_design_checkpoints,
    test_run_batches,
    test_run_batch_items,
    load_test_scenarios,
    load_test_runs,
    load_test_phases,
    load_nodes,
    load_test_shards,
    load_metric_windows,
    metadata,
    visual_baseline_audit,
    visual_baselines,
    visual_inspection_results,
)


Migration = Callable[[Connection], None]

_SCHEMA_MIGRATION_LOCK = threading.RLock()
_MYSQL_SCHEMA_LOCK_NAME = "lyra_platform_schema_migrations_v1"


class SchemaMigrationLockError(RuntimeError):
    """Raised when another process owns the database schema migration lock."""


def _migration_lock_timeout_seconds() -> int:
    try:
        value = int(os.getenv("LYRA_DB_MIGRATION_LOCK_TIMEOUT_SECONDS", "120"))
    except ValueError:
        value = 120
    return max(1, min(value, 900))


@contextmanager
def schema_migration_connection(engine: Engine) -> Iterator[Connection]:
    """Serialize schema changes in-process and, on MySQL, across processes."""
    with _SCHEMA_MIGRATION_LOCK:
        with engine.connect() as connection:
            lock_acquired = False
            if connection.dialect.name == "mysql":
                result = connection.execute(
                    text("SELECT GET_LOCK(:lock_name, :timeout_seconds)"),
                    {
                        "lock_name": _MYSQL_SCHEMA_LOCK_NAME,
                        "timeout_seconds": _migration_lock_timeout_seconds(),
                    },
                ).scalar_one_or_none()
                connection.commit()
                if result != 1:
                    raise SchemaMigrationLockError(
                        "Timed out waiting for the MySQL schema migration lock"
                    )
                lock_acquired = True
            try:
                yield connection
            finally:
                if connection.in_transaction():
                    connection.rollback()
                if lock_acquired:
                    connection.execute(
                        text("SELECT RELEASE_LOCK(:lock_name)"),
                        {"lock_name": _MYSQL_SCHEMA_LOCK_NAME},
                    )
                    connection.commit()


def _create_persistent_execution_queue(connection: Connection) -> None:
    execution_jobs.create(connection, checkfirst=True)
    execution_resource_leases.create(connection, checkfirst=True)
    for index in execution_jobs.indexes:
        index.create(connection, checkfirst=True)


def _create_multi_resource_execution_queue(connection: Connection) -> None:
    execution_job_resources.create(connection, checkfirst=True)
    execution_resource_claims.create(connection, checkfirst=True)
    for table in (execution_job_resources, execution_resource_claims):
        for index in table.indexes:
            index.create(connection, checkfirst=True)
    insert_prefix = "INSERT IGNORE" if connection.dialect.name == "mysql" else "INSERT OR IGNORE"
    connection.execute(
        text(
            f"""
            {insert_prefix} INTO execution_job_resources (job_id, target_id)
            SELECT id, target_id FROM execution_jobs
            """
        )
    )


def _create_performance_ingest(connection: Connection) -> None:
    performance_ingest_batches.create(connection, checkfirst=True)
    for index in performance_ingest_batches.indexes:
        index.create(connection, checkfirst=True)


def _create_performance_faults(connection: Connection) -> None:
    performance_fault_plans.create(connection, checkfirst=True)
    performance_fault_runs.create(connection, checkfirst=True)
    for table in (performance_fault_plans, performance_fault_runs):
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_chaos_domain(connection: Connection) -> None:
    for table in (chaos_plans, chaos_runs):
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_chaos_experiment_library(connection: Connection) -> None:
    chaos_experiments.create(connection, checkfirst=True)
    for index in chaos_experiments.indexes:
        index.create(connection, checkfirst=True)
    columns = {str(item["name"]) for item in inspect(connection).get_columns("chaos_runs")}
    if "experiment_revision_id" not in columns:
        connection.execute(
            text("ALTER TABLE chaos_runs ADD COLUMN experiment_revision_id VARCHAR(255) NULL")
        )


def _create_chaos_regression_and_recovery(connection: Connection) -> None:
    chaos_recovery_records.create(connection, checkfirst=True)
    for index in chaos_recovery_records.indexes:
        index.create(connection, checkfirst=True)
    columns = {str(item["name"]) for item in inspect(connection).get_columns("chaos_runs")}
    additions = {
        "campaign_id": "VARCHAR(255) NULL",
        "variant_name": "VARCHAR(255) NOT NULL DEFAULT 'default'",
        "repeat_index": "INTEGER NOT NULL DEFAULT 1",
        "is_control": "INTEGER NOT NULL DEFAULT 0",
        "environment_snapshot": "TEXT NOT NULL DEFAULT '{}'",
    }
    if connection.dialect.name == "mysql":
        additions["environment_snapshot"] = "LONGTEXT NOT NULL"
    for name, definition in additions.items():
        if name not in columns:
            connection.execute(text(f"ALTER TABLE chaos_runs ADD COLUMN {name} {definition}"))
    for index in chaos_runs.indexes:
        index.create(connection, checkfirst=True)


def _create_load_testing_domain(connection: Connection) -> None:
    tables = (
        load_test_scenarios,
        load_test_runs,
        load_test_phases,
        load_nodes,
        load_test_shards,
        load_metric_windows,
    )
    for table in tables:
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_agent_durable_checkpoints(connection: Connection) -> None:
    agent_orchestrator_tasks.create(connection, checkfirst=True)
    columns = {str(item["name"]) for item in inspect(connection).get_columns("agent_orchestrator_tasks")}
    if "version" not in columns:
        connection.execute(text("ALTER TABLE agent_orchestrator_tasks ADD COLUMN version INTEGER NOT NULL DEFAULT 0"))
    agent_orchestrator_checkpoints.create(connection, checkfirst=True)
    for index in agent_orchestrator_checkpoints.indexes:
        index.create(connection, checkfirst=True)


def _create_test_design_domain(connection: Connection) -> None:
    tables = (
        test_design_jobs,
        requirement_documents,
        requirement_versions,
        requirement_facts,
        requirement_blocks,
        test_design_units,
        test_design_cases,
        test_design_case_revisions,
        test_design_checkpoints,
    )
    for table in tables:
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _expand_agent_snapshot_payloads(connection: Connection) -> None:
    """Agent records can contain source evidence and generated patches larger than 64 KiB."""
    if connection.dialect.name != "mysql":
        return
    connection.execute(text("ALTER TABLE agent_orchestrator_tasks MODIFY COLUMN payload LONGTEXT NOT NULL"))
    connection.execute(text("ALTER TABLE agent_orchestrator_checkpoints MODIFY COLUMN payload LONGTEXT NOT NULL"))


def _expand_test_case_run_performance_summary(connection: Connection) -> None:
    """A run summary includes downsampled chart series and can exceed MySQL TEXT's 64 KiB limit."""
    if connection.dialect.name != "mysql":
        return
    connection.execute(
        text("ALTER TABLE test_case_runs MODIFY COLUMN performance_summary LONGTEXT NOT NULL")
    )


def _create_test_run_batches(connection: Connection) -> None:
    for table in (test_run_batches, test_run_batch_items):
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_distributed_execution_control_plane(connection: Connection) -> None:
    worker_nodes.create(connection, checkfirst=True)
    for index in worker_nodes.indexes:
        index.create(connection, checkfirst=True)

    devices.create(connection, checkfirst=True)
    device_columns = {str(item["name"]) for item in inspect(connection).get_columns("devices")}
    device_additions = {
        "owner_node_id": "VARCHAR(255) NOT NULL DEFAULT ''",
        "labels": "TEXT NULL",
        "capabilities": "TEXT NULL",
        "health_status": "VARCHAR(64) NOT NULL DEFAULT 'healthy'",
        "schedulable": "INTEGER NOT NULL DEFAULT 1",
        "last_seen_at": "VARCHAR(64) NULL",
    }
    for name, definition in device_additions.items():
        if name not in device_columns:
            connection.execute(text(f"ALTER TABLE devices ADD COLUMN {name} {definition}"))
    connection.execute(text("UPDATE devices SET labels = '{}' WHERE labels IS NULL OR labels = ''"))
    connection.execute(text("UPDATE devices SET capabilities = '{}' WHERE capabilities IS NULL OR capabilities = ''"))
    for index in devices.indexes:
        index.create(connection, checkfirst=True)

    job_columns = {str(item["name"]) for item in inspect(connection).get_columns("execution_jobs")}
    job_additions = {
        "assigned_node_id": "VARCHAR(255) NOT NULL DEFAULT ''",
        "fencing_token": "INTEGER NOT NULL DEFAULT 0",
        "available_at": "VARCHAR(64) NULL",
        "failure_class": "VARCHAR(64) NOT NULL DEFAULT ''",
        "scheduler_reason": "TEXT NULL",
    }
    for name, definition in job_additions.items():
        if name not in job_columns:
            connection.execute(text(f"ALTER TABLE execution_jobs ADD COLUMN {name} {definition}"))
    connection.execute(
        text("UPDATE execution_jobs SET scheduler_reason = '' WHERE scheduler_reason IS NULL")
    )
    for index in execution_jobs.indexes:
        index.create(connection, checkfirst=True)


def _add_execution_assignment_provenance(connection: Connection) -> None:
    job_columns = {str(item["name"]) for item in inspect(connection).get_columns("execution_jobs")}
    additions = {
        "requested_target_id": "VARCHAR(512) NOT NULL DEFAULT ''",
        "assignment_policy": "VARCHAR(64) NOT NULL DEFAULT 'legacy'",
    }
    for name, definition in additions.items():
        if name not in job_columns:
            connection.execute(text(f"ALTER TABLE execution_jobs ADD COLUMN {name} {definition}"))
    connection.execute(
        text(
            "UPDATE execution_jobs SET requested_target_id = target_id "
            "WHERE requested_target_id IS NULL OR requested_target_id = ''"
        )
    )
    connection.execute(
        text(
            "UPDATE execution_jobs SET assignment_policy = 'legacy' "
            "WHERE assignment_policy IS NULL OR assignment_policy = ''"
        )
    )


def _create_audit_events(connection: Connection) -> None:
    audit_events.create(connection, checkfirst=True)
    for index in audit_events.indexes:
        index.create(connection, checkfirst=True)


def _add_execution_correlation_ids(connection: Connection) -> None:
    columns = {str(item["name"]) for item in inspect(connection).get_columns("execution_jobs")}
    additions = {
        "request_id": "VARCHAR(128) NOT NULL DEFAULT ''",
        "trace_id": "VARCHAR(64) NOT NULL DEFAULT ''",
    }
    for name, definition in additions.items():
        if name not in columns:
            connection.execute(text(f"ALTER TABLE execution_jobs ADD COLUMN {name} {definition}"))


def _create_visual_inspection_domain(connection: Connection) -> None:
    for table in (visual_inspection_results, visual_baselines, visual_baseline_audit):
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _add_visual_baseline_identity(connection: Connection) -> None:
    columns = {str(item["name"]) for item in inspect(connection).get_columns("visual_baselines")}
    if "identity_sha256" not in columns:
        connection.execute(text("ALTER TABLE visual_baselines ADD COLUMN identity_sha256 VARCHAR(64) NULL"))
    rows = connection.execute(
        text("SELECT id, case_id, checkpoint_id, match_key, version FROM visual_baselines")
    ).mappings()
    for row in rows:
        identity = hashlib.sha256(
            json.dumps(
                [row["case_id"], row["checkpoint_id"], row["match_key"], row["version"]],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        connection.execute(
            text("UPDATE visual_baselines SET identity_sha256 = :identity WHERE id = :id"),
            {"identity": identity, "id": row["id"]},
        )
    if connection.dialect.name == "mysql":
        connection.execute(
            text("ALTER TABLE visual_baselines MODIFY COLUMN match_key VARCHAR(64) NOT NULL")
        )
        connection.execute(
            text("ALTER TABLE visual_baselines MODIFY COLUMN identity_sha256 VARCHAR(64) NOT NULL")
        )
    for index in visual_baselines.indexes:
        index.create(connection, checkfirst=True)


def _create_game_test_integration_domain(connection: Connection) -> None:
    for table in (
        integration_runs,
        integration_commands,
        integration_result_snapshots,
        integration_artifacts,
    ):
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_game_test_event_domain(connection: Connection) -> None:
    for table in (
        integration_artifact_holds,
        agent_trigger_jobs,
        agent_trigger_rules,
        agent_findings,
        agent_event_outbox,
        agent_event_inbox,
        agent_investigation_links,
    ):
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_central_execution_dispatch(connection: Connection) -> None:
    columns = {str(item["name"]) for item in inspect(connection).get_columns("execution_jobs")}
    for name, definition in {
        "assignment_version": "INTEGER NOT NULL DEFAULT 0",
        "dispatch_mode": "VARCHAR(32) NOT NULL DEFAULT 'poll'",
        "dispatch_deadline": "VARCHAR(64) NULL",
        "execution_receipt": "TEXT NOT NULL DEFAULT ('{}')",
    }.items():
        if name not in columns:
            connection.execute(text(f"ALTER TABLE execution_jobs ADD COLUMN {name} {definition}"))
    for table in (execution_resource_epochs, execution_dispatch_outbox, execution_device_sessions, device_ownership_transfers):
        table.create(connection, checkfirst=True)
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_worker_performance(connection: Connection) -> None:
    performance_worker_batches.create(connection, checkfirst=True)
    # Native UE batches may exceed MySQL TEXT's 64 KiB at the supported 600 frames.
    if connection.dialect.name == "mysql":
        connection.exec_driver_sql("ALTER TABLE performance_ingest_batches MODIFY payload LONGTEXT NOT NULL")


def _add_worker_performance_metadata(connection: Connection) -> None:
    columns = {column["name"] for column in inspect(connection).get_columns("performance_worker_batches")}
    for name, definition in (("is_final", "INTEGER NOT NULL DEFAULT 0"),
                             ("sample_count", "INTEGER NOT NULL DEFAULT 0"),
                             ("expected_batches", "INTEGER NULL")):
        if name not in columns:
            connection.exec_driver_sql(f"ALTER TABLE performance_worker_batches ADD COLUMN {name} {definition}")
    # Upgrade existing data once, in bounded keyset pages. Request-time status
    # queries thereafter use only indexed scalar metadata, never sample JSON.
    last_stream, last_sequence = "", 0
    while True:
        rows = connection.execute(text("""SELECT stream_id, sequence, payload FROM performance_worker_batches
            WHERE stream_id > :stream OR (stream_id = :stream AND sequence > :sequence)
            ORDER BY stream_id, sequence LIMIT 500"""), {"stream": last_stream, "sequence": last_sequence}).mappings().all()
        if not rows:
            break
        updates = []
        for row in rows:
            payload = json.loads(row["payload"])
            updates.append(dict(stream=row["stream_id"], sequence=row["sequence"],
                                final=int(payload["is_final"]), samples=len(payload["samples"]),
                                expected=payload.get("expected_batches")))
        connection.execute(text("""UPDATE performance_worker_batches SET is_final=:final,
            sample_count=:samples, expected_batches=:expected WHERE stream_id=:stream AND sequence=:sequence"""), updates)
        last_stream, last_sequence = rows[-1]["stream_id"], rows[-1]["sequence"]
    for index in performance_worker_batches.indexes:
        index.create(connection, checkfirst=True)


def _create_device_health(connection: Connection) -> None:
    for table in (device_monitor_nodes, device_health_samples):
        table.create(connection, checkfirst=True)


def _require_device_health(connection: Connection) -> None:
    columns = {column["name"] for column in inspect(connection).get_columns("worker_nodes")}
    if "device_monitor_required" not in columns:
        connection.exec_driver_sql("ALTER TABLE worker_nodes ADD COLUMN device_monitor_required INTEGER NOT NULL DEFAULT 0")


def _create_worker_delivery_progress(connection: Connection) -> None:
    """One-time metadata backfill. Deploy with all telemetry writers stopped."""
    performance_worker_streams.create(connection, checkfirst=True)
    source = performance_worker_batches.c
    inconsistent = connection.execute(select(source.stream_id).group_by(source.stream_id).having(
        func.count(func.distinct(source.session_id)) > 1).limit(1)).first()
    if inconsistent:
        raise RuntimeError("A performance stream belongs to multiple sessions; resolve its metadata before migrating")
    sequence = case((source.is_final == 0, source.sequence), else_=None)
    columns = ["stream_id", "session_id", "persisted_batches", "persisted_samples", "expected_batches",
               "has_final", "first_sequence", "last_sequence"]
    aggregate = select(source.stream_id, source.session_id, func.count(sequence),
        func.sum(source.sample_count), func.max(source.expected_batches), func.max(source.is_final),
        func.min(sequence), func.max(sequence)).where(source.stream_id.is_not(None)).group_by(
            source.stream_id, source.session_id)
    if connection.dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import insert
        statement = insert(performance_worker_streams).from_select(columns, aggregate)
        statement = statement.on_duplicate_key_update(**{
            key: statement.inserted[key] for key in columns if key != "stream_id"})
    else:
        from sqlalchemy.dialects.sqlite import insert
        statement = insert(performance_worker_streams).from_select(columns, aggregate)
        statement = statement.on_conflict_do_update(index_elements=["stream_id"], set_={
            key: statement.excluded[key] for key in columns if key != "stream_id"})
    connection.execute(statement)
    for table in (performance_worker_streams, performance_worker_batches):
        for index in table.indexes:
            index.create(connection, checkfirst=True)


def _create_worker_retention(connection: Connection) -> None:
    columns = {item["name"] for item in inspect(connection).get_columns("performance_worker_streams")}
    if "archived" not in columns:
        connection.exec_driver_sql("ALTER TABLE performance_worker_streams ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
    performance_worker_archives.create(connection, checkfirst=True)
    for index in performance_worker_archives.indexes:
        index.create(connection, checkfirst=True)


MIGRATIONS: tuple[tuple[str, Migration], ...] = (
    ("20260722_001_persistent_execution_queue", _create_persistent_execution_queue),
    ("20260803_001_performance_ingest", _create_performance_ingest),
    ("20260803_002_performance_faults", _create_performance_faults),
    ("20260817_001_agent_durable_checkpoints", _create_agent_durable_checkpoints),
    ("20260820_001_test_design_domain", _create_test_design_domain),
    ("20260821_001_agent_snapshot_longtext", _expand_agent_snapshot_payloads),
    ("20260821_002_test_case_run_performance_summary_longtext", _expand_test_case_run_performance_summary),
    ("20260822_001_test_run_batches", _create_test_run_batches),
    ("20260828_001_multi_resource_execution_queue", _create_multi_resource_execution_queue),
    ("20260828_002_chaos_domain", _create_chaos_domain),
    ("20260829_001_load_testing_domain", _create_load_testing_domain),
    ("20260902_001_distributed_execution_control_plane", _create_distributed_execution_control_plane),
    ("20260902_002_execution_assignment_provenance", _add_execution_assignment_provenance),
    ("20260902_003_durable_audit_events", _create_audit_events),
    ("20260906_001_execution_correlation_ids", _add_execution_correlation_ids),
    ("20260907_001_visual_inspection_domain", _create_visual_inspection_domain),
    ("20260908_001_visual_baseline_identity", _add_visual_baseline_identity),
    ("20260909_001_chaos_experiment_library", _create_chaos_experiment_library),
    ("20260909_002_chaos_regression_and_recovery", _create_chaos_regression_and_recovery),
    ("20260916_001_game_test_integration_domain", _create_game_test_integration_domain),
    ("20260916_002_game_test_event_domain", _create_game_test_event_domain),
    ("20261028_001_central_execution_dispatch", _create_central_execution_dispatch),
    ("20261028_002_worker_performance_delivery", _create_worker_performance),
    ("20261028_003_worker_performance_metadata", _add_worker_performance_metadata),
    ("20261103_001_device_health_monitor", _create_device_health),
    ("20261103_002_device_health_http", _require_device_health),
    ("20261108_001_worker_delivery_progress", _create_worker_delivery_progress),
    ("20261108_002_worker_retention", _create_worker_retention),
)


def apply_schema_migrations(engine: Engine) -> list[str]:
    """Apply ordered additive migrations and return versions applied this call."""
    applied_now: list[str] = []
    with schema_migration_connection(engine) as connection:
        schema_migrations.create(connection, checkfirst=True)
        # A pristine database has no legacy base tables yet.  Additive
        # migrations may inspect or alter those tables, so materialize the
        # current compatible schema before replaying the migration ledger.
        # Existing databases are unaffected because create_all is idempotent.
        metadata.create_all(connection, checkfirst=True)
        connection.commit()
        for version, migration in MIGRATIONS:
            with connection.begin():
                exists = connection.execute(
                    select(schema_migrations.c.version).where(
                        schema_migrations.c.version == version
                    )
                ).first()
                if exists is not None:
                    continue
                migration(connection)
                connection.execute(
                    schema_migrations.insert().values(
                        version=version,
                        applied_at=datetime.now(timezone.utc).isoformat(),
                    )
                )
                applied_now.append(version)
        # New tables and additive migrations must share one critical section.
        metadata.create_all(connection, checkfirst=True)
        connection.commit()
    return applied_now
