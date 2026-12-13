from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from sqlalchemy import String, inspect
from sqlalchemy.dialects import mysql

from app.database import Database
from app.storage.migrations import SchemaMigrationLockError, schema_migration_connection
from app.storage.schema import (
    agent_orchestrator_checkpoints,
    agent_orchestrator_tasks,
    metadata,
    test_case_runs,
)


class SchemaMigrationTests(unittest.TestCase):
    def test_worker_progress_backfill_compiles_for_mysql_without_loading_payload(self):
        from app.storage.migrations import _create_worker_delivery_progress
        connection = MagicMock()
        connection.dialect.name = "mysql"
        connection.execute.return_value.first.return_value = None
        with patch("sqlalchemy.schema.Table.create"), patch("sqlalchemy.schema.Index.create"):
            _create_worker_delivery_progress(connection)
        statements = [str(call.args[0].compile(dialect=mysql.dialect()))
                      for call in connection.execute.call_args_list]
        self.assertIn("ON DUPLICATE KEY UPDATE", statements[-1])
        self.assertIn("GROUP BY", statements[-1])
        self.assertNotIn("payload", statements[-1])

    def test_supervised_child_checks_ledger_without_running_migrations(self):
        from app.storage.migrations import MIGRATIONS
        with tempfile.TemporaryDirectory() as directory:
            database = Database.for_sqlite(Path(directory) / "schema.db")
            database.initialize_schema()
            child = Database.for_sqlite(database.sqlite_path)
            try:
                with patch("app.database.apply_schema_migrations", side_effect=AssertionError("child ran DDL")):
                    child.require_current_schema()
                    child.initialize_schema()
                self.assertTrue(child._schema_initialized)
                with database.connect() as connection:
                    connection.execute("DELETE FROM schema_migrations WHERE version = ?", (MIGRATIONS[-1][0],))
                with self.assertRaisesRegex(RuntimeError, "schema is not current"):
                    child.require_current_schema()
                self.assertFalse(child._schema_initialized)
            finally:
                child.engine.dispose()
                database.engine.dispose()

    def test_mysql_migration_lock_is_always_released(self):
        engine = MagicMock()
        connection = MagicMock()
        connection.dialect.name = "mysql"
        connection.execute.return_value.scalar_one_or_none.return_value = 1
        connection.in_transaction.return_value = False
        engine.connect.return_value.__enter__.return_value = connection

        with self.assertRaisesRegex(RuntimeError, "migration failed"):
            with schema_migration_connection(engine):
                raise RuntimeError("migration failed")

        statements = [str(call.args[0]) for call in connection.execute.call_args_list]
        self.assertEqual(statements, [
            "SELECT GET_LOCK(:lock_name, :timeout_seconds)",
            "SELECT RELEASE_LOCK(:lock_name)",
        ])

    def test_mysql_migration_lock_timeout_fails_closed(self):
        engine = MagicMock()
        connection = MagicMock()
        connection.dialect.name = "mysql"
        connection.execute.return_value.scalar_one_or_none.return_value = 0
        engine.connect.return_value.__enter__.return_value = connection

        with patch.dict("os.environ", {"LYRA_DB_MIGRATION_LOCK_TIMEOUT_SECONDS": "1"}):
            with self.assertRaises(SchemaMigrationLockError):
                with schema_migration_connection(engine):
                    self.fail("lock timeout must not enter the migration section")

        statements = [str(call.args[0]) for call in connection.execute.call_args_list]
        self.assertEqual(statements, ["SELECT GET_LOCK(:lock_name, :timeout_seconds)"])

    def test_agent_snapshot_payloads_compile_to_mysql_longtext(self):
        dialect = mysql.dialect()
        self.assertEqual(agent_orchestrator_tasks.c.payload.type.compile(dialect=dialect), "LONGTEXT")
        self.assertEqual(agent_orchestrator_checkpoints.c.payload.type.compile(dialect=dialect), "LONGTEXT")

    def test_performance_summary_compiles_to_mysql_longtext(self):
        dialect = mysql.dialect()
        self.assertEqual(test_case_runs.c.performance_summary.type.compile(dialect=dialect), "LONGTEXT")

    def test_mysql_text_defaults_use_expression_syntax(self):
        dialect = mysql.dialect()
        invalid: list[str] = []
        for table in metadata.tables.values():
            for column in table.columns:
                type_name = column.type.compile(dialect=dialect).upper()
                if not any(name in type_name for name in ("TEXT", "BLOB", "JSON")):
                    continue
                if column.server_default is None:
                    continue
                default = str(column.server_default.arg).strip()
                if not (default.startswith("(") and default.endswith(")")):
                    invalid.append(f"{table.name}.{column.name}={default}")
        self.assertEqual(invalid, [])

    def test_mysql_utf8mb4_indexes_fit_innodb_key_limit(self):
        oversized: list[str] = []
        for table in metadata.tables.values():
            for item in (*table.indexes, *table.constraints):
                columns = list(getattr(item, "columns", ()))
                worst_case_bytes = sum(
                    (column.type.length or 0) * 4
                    for column in columns
                    if isinstance(column.type, String)
                )
                if worst_case_bytes > 3072:
                    oversized.append(f"{table.name}.{item.name}={worst_case_bytes}")
        self.assertEqual(oversized, [])

    def test_execution_queue_migration_is_versioned_and_idempotent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database.for_sqlite(Path(temp_dir) / "migration.db")

            database.initialize_schema()
            database.initialize_schema()

            tables = set(inspect(database.engine).get_table_names())
            self.assertIn("execution_jobs", tables)
            self.assertIn("execution_resource_leases", tables)
            self.assertIn("execution_job_resources", tables)
            self.assertIn("execution_resource_claims", tables)
            self.assertIn("performance_ingest_batches", tables)
            self.assertIn("performance_fault_plans", tables)
            self.assertIn("performance_fault_runs", tables)
            self.assertIn("chaos_plans", tables)
            self.assertIn("chaos_runs", tables)
            self.assertIn("chaos_experiments", tables)
            self.assertIn("chaos_recovery_records", tables)
            self.assertIn("agent_orchestrator_tasks", tables)
            self.assertIn("agent_orchestrator_checkpoints", tables)
            self.assertIn("test_run_batches", tables)
            self.assertIn("test_run_batch_items", tables)
            self.assertIn("load_test_scenarios", tables)
            self.assertIn("load_test_runs", tables)
            self.assertIn("load_test_phases", tables)
            self.assertIn("load_nodes", tables)
            self.assertIn("load_test_shards", tables)
            self.assertIn("load_metric_windows", tables)
            self.assertIn("worker_nodes", tables)
            self.assertIn("device_monitor_nodes", tables)
            self.assertIn("device_health_samples", tables)
            self.assertIn("audit_events", tables)
            self.assertIn("visual_inspection_results", tables)
            self.assertIn("visual_baselines", tables)
            self.assertIn("visual_baseline_audit", tables)
            self.assertIn("integration_runs", tables)
            self.assertIn("integration_commands", tables)
            self.assertIn("integration_result_snapshots", tables)
            self.assertIn("integration_artifacts", tables)
            self.assertIn("integration_artifact_holds", tables)
            self.assertIn("agent_trigger_jobs", tables)
            self.assertIn("agent_trigger_rules", tables)
            self.assertIn("agent_findings", tables)
            self.assertIn("agent_event_outbox", tables)
            self.assertIn("agent_event_inbox", tables)
            self.assertIn("agent_investigation_links", tables)
            task_columns = {column["name"] for column in inspect(database.engine).get_columns("agent_orchestrator_tasks")}
            self.assertIn("version", task_columns)
            job_columns = {
                column["name"]
                for column in inspect(database.engine).get_columns("execution_jobs")
            }
            self.assertTrue(
                {
                    "assigned_node_id",
                    "fencing_token",
                    "available_at",
                    "failure_class",
                    "scheduler_reason",
                    "requested_target_id",
                    "assignment_policy",
                }.issubset(job_columns)
            )
            device_columns = {
                column["name"]
                for column in inspect(database.engine).get_columns("devices")
            }
            self.assertTrue(
                {
                    "owner_node_id",
                    "labels",
                    "capabilities",
                    "health_status",
                    "schedulable",
                    "last_seen_at",
                }.issubset(device_columns)
            )
            chaos_run_columns = {
                column["name"]
                for column in inspect(database.engine).get_columns("chaos_runs")
            }
            self.assertTrue({
                "experiment_revision_id", "campaign_id", "variant_name",
                "repeat_index", "is_control", "environment_snapshot",
            }.issubset(chaos_run_columns))
            with database.connect() as connection:
                rows = connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()
            self.assertEqual(
                [row["version"] for row in rows],
                [
                    "20260722_001_persistent_execution_queue",
                    "20260803_001_performance_ingest",
                    "20260803_002_performance_faults",
                    "20260817_001_agent_durable_checkpoints",
                    "20260820_001_test_design_domain",
                    "20260821_001_agent_snapshot_longtext",
                    "20260821_002_test_case_run_performance_summary_longtext",
                    "20260822_001_test_run_batches",
                    "20260828_001_multi_resource_execution_queue",
                    "20260828_002_chaos_domain",
                    "20260829_001_load_testing_domain",
                    "20260902_001_distributed_execution_control_plane",
                    "20260902_002_execution_assignment_provenance",
                    "20260902_003_durable_audit_events",
                    "20260906_001_execution_correlation_ids",
                    "20260907_001_visual_inspection_domain",
                    "20260908_001_visual_baseline_identity",
                    "20260909_001_chaos_experiment_library",
                    "20260909_002_chaos_regression_and_recovery",
                    "20260916_001_game_test_integration_domain",
                    "20260916_002_game_test_event_domain",
                    "20261028_001_central_execution_dispatch",
                    "20261028_002_worker_performance_delivery",
                    "20261028_003_worker_performance_metadata",
                    "20261103_001_device_health_monitor",
                    "20261103_002_device_health_http",
                    "20261108_001_worker_delivery_progress",
                    "20261108_002_worker_retention",
                ],
            )


if __name__ == "__main__":
    unittest.main()
