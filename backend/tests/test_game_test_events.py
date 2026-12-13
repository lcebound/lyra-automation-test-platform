from __future__ import annotations

import json

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import Database
from app.services.integrations.outbox import IntegrationOutbox
from app.services.integrations.report_consumer import InvestigationReportStore, ReportMessageError
from app.services.integrations.store import IntegrationEventStore
from app.services.runtime_store import RuntimeStore


class RecordingPublisher:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, bytes, str]] = []

    def publish(self, routing_key: str, payload: bytes, event_id: str) -> None:
        self.calls.append((routing_key, payload, event_id))
        if self.error:
            raise self.error


class GameTestEventTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database.for_sqlite(Path(self.temp.name) / "events.sqlite3")
        self.database.initialize_schema()
        self.env = patch.dict(
            os.environ,
            {
                "AGENT_INTEGRATION_ENABLED": "true",
                "AGENT_AUTO_TRIGGER_ENABLED": "false",
                "AGENT_PLATFORM_ID": "platform-test",
                "AGENT_PROJECT_IDS": "default",
                "AGENT_DEFAULT_PROJECT_ID": "default",
                "AGENT_REPORT_SOURCE_IDS": "agent-test",
            },
        )
        self.env.start()
        self.store = IntegrationEventStore(self.database)

    def tearDown(self) -> None:
        self.env.stop()
        self.database.engine.dispose()
        self.temp.cleanup()

    def test_terminal_snapshot_and_trigger_job_roll_back_with_business_transaction(self) -> None:
        self._insert_native("native-rollback", "device-real")
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with self.database.connect() as conn:
                self.store.capture_catalog_result(
                    conn,
                    run_id="native-rollback",
                    status="failed",
                    result_summary="assertion failed",
                    log_excerpt="expected true",
                    performance_summary={},
                )
                raise RuntimeError("rollback")
        with self.database.connect() as conn:
            snapshots = conn.execute("SELECT COUNT(*) FROM integration_result_snapshots").fetchone()
            jobs = conn.execute("SELECT COUNT(*) FROM agent_trigger_jobs").fetchone()
        self.assertEqual(snapshots[0], 0)
        self.assertEqual(jobs[0], 0)

    def test_shadow_rule_records_finding_without_outbox_event(self) -> None:
        self._capture_failure("native-shadow", "device-real")
        decision = self.store.process_next_trigger("worker-test")
        self.assertEqual(decision["status"], "shadow")
        self.assertEqual(len(decision["finding_ids"]), 1)
        with self.database.connect() as conn:
            findings = conn.execute("SELECT trigger_decision FROM agent_findings").fetchall()
            events = conn.execute("SELECT event_id FROM agent_event_outbox").fetchall()
        self.assertEqual([row["trigger_decision"] for row in findings], ["shadow"])
        self.assertEqual(events, [])

    def test_runtime_terminal_result_and_trigger_are_atomic(self) -> None:
        runtime = RuntimeStore(self.database)
        runtime.terminal_result_sink = self.store
        runtime.save(
            "automation_run", "automation-1",
            {
                "id": "automation-1", "suite_id": "smoke", "status": "failed",
                "execution_source": "real", "created_at": "2026-09-16T00:00:00Z",
                "finished_at": "2026-09-16T00:01:00Z", "output_tail": ["assertion failed"],
                "target_id": "windows_client", "device_id": "device-1",
            },
        )
        with self.database.connect() as conn:
            mapping = conn.execute(
                "SELECT native_kind FROM integration_runs WHERE native_id = 'automation-1'"
            ).fetchone()
            snapshot_count = conn.execute("SELECT COUNT(*) FROM integration_result_snapshots").fetchone()[0]
            trigger_count = conn.execute("SELECT COUNT(*) FROM agent_trigger_jobs").fetchone()[0]
        self.assertEqual(mapping["native_kind"], "automation_run")
        self.assertEqual((snapshot_count, trigger_count), (1, 1))

    def test_chaos_failure_preserves_native_reference_and_deduplicates_trigger(self) -> None:
        payload = {
            "id": "chaos-pressure", "status": "assertions_failed",
            "created_at": "2026-10-16T04:00:00Z", "finished_at": "2026-10-16T04:01:00Z",
            "result": {"faults_executed": True, "assertion_results": [{"passed": False}]},
        }
        with self.database.connect() as conn:
            first = self.store.capture_chaos_result(conn, payload)
            second = self.store.capture_chaos_result(conn, payload)
            snapshots = conn.execute("SELECT result FROM integration_result_snapshots").fetchall()
            jobs = conn.execute("SELECT id FROM agent_trigger_jobs").fetchall()
        self.assertEqual(first, second)
        self.assertEqual((len(snapshots), len(jobs)), (1, 1))
        snapshot = json.loads(snapshots[0]["result"])
        self.assertEqual(snapshot["raw_status"], "assertions_failed")
        self.assertEqual(snapshot["native_reference"]["id"], "chaos-pressure")
        self.assertEqual(snapshot["native_reference"]["kind"], "chaos_run")
        self.assertEqual(snapshot["execution_source"], "real")

    def test_reconciler_repairs_terminal_runtime_row_without_duplicate(self) -> None:
        with self.database.connect() as conn:
            conn.execute(
                "INSERT INTO runtime_tasks(namespace, id, updated_at, payload) VALUES (?, ?, ?, ?)",
                (
                    "basic_run", "basic-recovered", "2026-09-16T00:01:00Z",
                    '{"id":"basic-recovered","name":"smoke","status":"failed",'
                    '"execution_source":"real","finished_at":"2026-09-16T00:01:00Z"}',
                ),
            )
        self.assertEqual(self.store.reconcile_terminal_results(), 1)
        self.assertEqual(self.store.reconcile_terminal_results(), 0)

    def test_simulated_and_agent_child_runs_do_not_open_new_investigations(self) -> None:
        self._capture_failure("native-demo", "demo-device-1")
        first = self.store.process_next_trigger("worker-test")
        self.assertEqual(first["suppressed_reason"], "simulated_execution")

        self._insert_native("native-child", "device-real")
        with self.database.connect() as conn:
            self.store.capture_catalog_result(
                conn,
                run_id="native-child",
                status="failed",
                result_summary="assertion failed",
                log_excerpt="",
                performance_summary={},
            )
            conn.execute(
                "UPDATE integration_runs SET origin = 'agent', investigation_id = 'inv-parent' "
                "WHERE native_id = 'native-child'"
            )
        second = self.store.process_next_trigger("worker-test")
        self.assertEqual(second["suppressed_reason"], "agent_child_run")

    def test_reconciler_recovers_catalog_results_after_activation_only_once(self) -> None:
        self._insert_native("native-old", "device-real")
        self._insert_native("native-new", "device-real")
        with self.database.connect() as conn:
            conn.execute("UPDATE test_case_runs SET finished_at = '2026-09-17T00:01:00Z' WHERE id = 'native-new'")
        with patch.dict(os.environ, {"AGENT_INTEGRATION_FROM": "2026-09-17T00:00:00+00:00", "AGENT_AUTO_TRIGGER_ENABLED": "true"}):
            self.assertEqual(self.store.reconcile_terminal_results(), 1)
            self.assertEqual(self.store.reconcile_terminal_results(), 0)
            decision = self.store.process_next_trigger()
        self.assertEqual(decision["status"], "emitted")
        with self.database.connect() as conn:
            rows = conn.execute("SELECT native_id FROM integration_runs").fetchall()
        self.assertEqual([row["native_id"] for row in rows], ["native-new"])

    def test_subscription_can_avoid_triggering_nested_execution_wrappers(self) -> None:
        runtime = RuntimeStore(self.database)
        runtime.terminal_result_sink = self.store
        runtime.save("basic_run", "nested-runtime", {
            "id": "nested-runtime", "name": "smoke", "status": "failed", "execution_source": "real",
            "finished_at": "2026-09-16T00:01:00Z", "summary": "assertion failed",
        })
        with patch.dict(os.environ, {"AGENT_AUTO_TRIGGER_NATIVE_KINDS": "test_case", "AGENT_AUTO_TRIGGER_ENABLED": "true"}):
            decision = self.store.process_next_trigger()
        self.assertEqual(decision["status"], "suppressed")
        self.assertEqual(decision["suppressed_reason"], "native_kind_not_subscribed")

    def test_read_enrichment_does_not_retrigger_an_unchanged_terminal_run(self) -> None:
        self._capture_failure("native-enriched", "device-real")
        with self.database.connect() as conn:
            row = conn.execute("SELECT id, result FROM integration_result_snapshots LIMIT 1").fetchone()
            import json
            result = json.loads(str(row["result"]))
            result["findings"] = [{"kind": "test_failure", "summary": "read-time enrichment"}]
            conn.execute("UPDATE integration_result_snapshots SET result = ?, result_hash = ? WHERE id = ?", (json.dumps(result), "b" * 64, row["id"]))
        self.assertEqual(self.store.reconcile_terminal_results(), 0)
        with self.database.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_trigger_jobs").fetchone()[0], 1)

    def test_outbox_retries_same_event_and_marks_confirmed_publish(self) -> None:
        with patch.dict(os.environ, {"AGENT_AUTO_TRIGGER_ENABLED": "true"}):
            self._capture_failure("native-outbox", "device-real")
            decision = self.store.process_next_trigger("worker-test")
        event_id = decision["event_ids"][0]
        outbox = IntegrationOutbox(self.database)
        failed = RecordingPublisher(RuntimeError("broker unavailable"))
        with self.assertRaisesRegex(RuntimeError, "broker unavailable"):
            outbox.publish_next(failed, "publisher-a")
        with self.database.connect() as conn:
            conn.execute(
                "UPDATE agent_event_outbox SET next_attempt_at = '2000-01-01T00:00:00Z' "
                "WHERE event_id = ?",
                (event_id,),
            )
        succeeded = RecordingPublisher()
        self.assertTrue(outbox.publish_next(succeeded, "publisher-b"))
        self.assertEqual(failed.calls[0][2], event_id)
        self.assertEqual(succeeded.calls[0][2], event_id)
        with self.database.connect() as conn:
            row = conn.execute("SELECT status FROM agent_event_outbox WHERE event_id = ?", (event_id,)).fetchone()
        self.assertEqual(row["status"], "published")

    def test_report_inbox_is_idempotent_and_old_revision_is_stale(self) -> None:
        reports = InvestigationReportStore(self.database)
        newer = self._report_event("report-2", revision=2, summary="new")
        self.assertEqual(reports.consume(newer)["status"], "processed")
        self.assertTrue(reports.consume(newer)["duplicate"])
        older = self._report_event("report-1", revision=1, summary="old")
        self.assertEqual(reports.consume(older)["status"], "stale")
        saved = reports.get("inv-1", "default")
        self.assertEqual(saved["revision"], 2)
        self.assertEqual(saved["summary"], "new")

        conflict = dict(newer)
        conflict["data"] = {**newer["data"], "summary": "mutated duplicate"}
        with self.assertRaisesRegex(ReportMessageError, "different content"):
            reports.consume(conflict)

    def test_investigation_update_holds_artifacts_and_completion_releases_them(self) -> None:
        with self.database.connect() as conn:
            conn.execute(
                """
                INSERT INTO integration_artifacts
                  (artifact_id, external_run_id, project_id, kind, mime_type, size_bytes,
                   sha256, storage_key, availability, producer, producer_version, redacted,
                   source, captured_at, expires_at, created_at, updated_at)
                VALUES ('artifact-1', 'run-1', 'default', 'log', 'text/plain', 3,
                        ?, 'inline:log', 'ready', 'test', '1', 0, '{}',
                        '2026-09-16T00:00:00Z', '2026-09-17T00:00:00Z',
                        '2026-09-16T00:00:00Z', '2026-09-16T00:00:00Z')
                """,
                ("a" * 64,),
            )
        reports = InvestigationReportStore(self.database)
        active = self._report_event("report-active", revision=1, summary="working")
        active["event_type"] = "game_test.investigation.updated"
        active["data"]["status"] = "investigating"
        active["data"]["run_refs"] = [
            {"provider_id": "platform-test", "project_id": "default", "run_id": "run-1"}
        ]
        reports.consume(active)
        with self.database.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM integration_artifact_holds").fetchone()[0], 1)
        completed = self._report_event("report-complete", revision=2, summary="done")
        completed["data"]["run_refs"] = active["data"]["run_refs"]
        reports.consume(completed)
        with self.database.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM integration_artifact_holds").fetchone()[0], 0)

    def _capture_failure(self, run_id: str, device_id: str) -> None:
        self._insert_native(run_id, device_id)
        with self.database.connect() as conn:
            external = self.store.capture_catalog_result(
                conn,
                run_id=run_id,
                status="failed",
                result_summary="assertion failed",
                log_excerpt="Expected value did not match",
                performance_summary={},
            )
        self.assertIsNotNone(external)

    def _insert_native(self, run_id: str, device_id: str) -> None:
        with self.database.connect() as conn:
            conn.execute(
                """
                INSERT INTO test_case_runs
                  (id, case_id, case_name, device_id, target_platform, package_name, status,
                   started_at, finished_at, result_summary, log_excerpt, performance_summary)
                VALUES (?, 'case-1', 'Case One', ?, 'windows_client', 'game', 'failed',
                        '2026-09-16T00:00:00Z', '2026-09-16T00:01:00Z',
                        'assertion failed', 'Expected value did not match', '{}')
                """,
                (run_id, device_id),
            )

    @staticmethod
    def _report_event(event_id: str, *, revision: int, summary: str) -> dict:
        return {
            "schema_version": "1.0",
            "event_id": event_id,
            "event_type": "game_test.investigation.completed",
            "source": "agent-test",
            "project_id": "default",
            "data": {
                "investigation_id": "inv-1",
                "revision": revision,
                "status": "completed",
                "resolution": "diagnosed",
                "root_event_id": "root-1",
                "run_refs": [],
                "summary": summary,
                "report_ref": "report://inv-1",
                "report_hash": "a" * 64,
                "report": {"summary": summary, "verification": {"fix_applied": False, "fix_verified": False}},
            },
        }


if __name__ == "__main__":
    unittest.main()
