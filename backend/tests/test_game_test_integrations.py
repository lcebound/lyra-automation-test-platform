from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import Database
from app.services.adb import AdbService
from app.services.artifact_storage import ArtifactStorage
from app.services.catalog import TestCatalogService
from app.services.execution_queue import PersistentExecutionQueue
from app.services.integrations.auth import ALL_INTEGRATION_SCOPES, IntegrationPrincipal
from app.services.integrations.evidence import IntegrationEvidenceService
from app.services.integrations.run_facade import IntegrationError, IntegrationRunFacade
from app.services.integrations.schemas import RunSubmit


class GameTestIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.database = Database.for_sqlite(root / "platform.db")
        self.queue = PersistentExecutionQueue(self.database)
        self.catalog = TestCatalogService(
            AdbService(),
            database=self.database,
            job_queue=self.queue,
            artifact_root=root / "artifacts",
        )
        self.facade = IntegrationRunFacade(
            self.database, self.catalog, self.queue, provider_id="platform-test"
        )
        self.evidence = IntegrationEvidenceService(
            self.database, self.catalog, ArtifactStorage(root / "artifacts")
        )
        self.principal = IntegrationPrincipal(
            "agent-test", ALL_INTEGRATION_SCOPES, frozenset({"game-a"})
        )
        self.case = next(
            case
            for case in self.catalog.list_cases(target_platform="android")
            if case["status"] == "ready" and case["framework"] != "recorded_input"
        )

    def tearDown(self) -> None:
        self.database.engine.dispose()
        self.temp_dir.cleanup()

    def payload(self, **updates) -> RunSubmit:
        data = {
            "project_id": "game-a",
            "investigation_id": "inv-1",
            "action_id": "act-1",
            "idempotency_key": "inv-1/act-1",
            "test_ref": {
                "test_id": f"case:{self.case['id']}",
                "version": self.case["updated_at"],
            },
            "build_ref": {"id": "build-42", "revision": "commit-1"},
            "target_selector": {"target_kind": "android", "target_id": "device-1"},
            "parameters": {"capture_profile": "none"},
            "origin": "agent",
            "root_event_id": "evt-1",
            "causation_id": "act-1",
            "investigation_depth": 1,
        }
        data.update(updates)
        return RunSubmit.model_validate(data)

    def test_submit_is_atomic_and_idempotent(self) -> None:
        first = self.facade.submit(self.payload(), self.principal)
        replay = self.facade.submit(self.payload(), self.principal)

        self.assertTrue(first["accepted"])
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(first["run_ref"], replay["run_ref"])
        with self.database.connect() as connection:
            run_count = connection.execute(
                "SELECT COUNT(*) AS total FROM test_case_runs"
            ).fetchone()["total"]
            job_count = connection.execute(
                "SELECT COUNT(*) AS total FROM execution_jobs"
            ).fetchone()["total"]
            command_count = connection.execute(
                "SELECT COUNT(*) AS total FROM integration_commands"
            ).fetchone()["total"]
        self.assertEqual((run_count, job_count, command_count), (1, 1, 1))

    def test_same_key_with_different_request_is_a_strict_conflict(self) -> None:
        self.facade.submit(self.payload(), self.principal)
        changed = self.payload(parameters={"capture_profile": "standard"})
        with self.assertRaises(IntegrationError) as raised:
            self.facade.submit(changed, self.principal)
        self.assertEqual(raised.exception.code, "IDEMPOTENCY_CONFLICT")
        self.assertEqual(raised.exception.status_code, 409)

    def test_invalid_submit_rolls_back_command_run_and_job(self) -> None:
        invalid = self.payload(parameters={"capture_profile": "unregistered-profile"})
        with self.assertRaises(IntegrationError) as raised:
            self.facade.submit(invalid, self.principal)
        self.assertEqual(raised.exception.code, "INVALID_ARGUMENT")
        with self.database.connect() as connection:
            counts = [
                connection.execute(f"SELECT COUNT(*) AS total FROM {table}").fetchone()["total"]
                for table in ("integration_commands", "integration_runs", "test_case_runs", "execution_jobs")
            ]
        self.assertEqual(counts, [0, 0, 0, 0])

    def test_run_result_separates_execution_and_test_verdict(self) -> None:
        accepted = self.facade.submit(self.payload(), self.principal)
        run_id = accepted["run_ref"]["run_id"]
        queued = self.facade.get(run_id, "game-a", self.principal)
        self.assertEqual(queued["execution_status"], "queued")
        self.assertEqual(queued["test_verdict"], "not_evaluated")

        native_id = queued["native_reference"]["id"]
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE test_case_runs
                SET status = 'failed', result_summary = 'Assertion failed',
                    log_excerpt = 'Expected health=100; actual=50',
                    finished_at = '2026-09-16T04:00:00+00:00'
                WHERE id = ?
                """,
                (native_id,),
            )
        failed = self.facade.get(run_id, "game-a", self.principal)
        self.assertEqual(failed["execution_status"], "failed")
        self.assertEqual(failed["test_verdict"], "failed")
        self.assertEqual(failed["revision"], 2)
        self.assertEqual(failed["findings"][0]["kind"], "test_failure")

        with patch.dict("os.environ", {"AGENT_INTEGRATION_ENABLED": "true"}):
            manifest = self.evidence.list(run_id, "game-a", self.principal)
        log = next(item for item in manifest["items"] if item["kind"] == "log")
        content, metadata = self.evidence.read(
            log["artifact_id"], "game-a", self.principal, offset=0, limit=100
        )
        self.assertIn(b"health=100", content)
        self.assertEqual(metadata["sha256"], log["hash"]["value"])
        with self.database.connect() as connection:
            event = connection.execute(
                "SELECT event_type, payload FROM agent_event_outbox WHERE event_type = 'game_test.evidence.updated'"
            ).fetchone()
        self.assertIsNotNone(event)
        self.assertIn(log["artifact_id"], event["payload"])

    def test_action_lookup_and_project_boundary(self) -> None:
        accepted = self.facade.submit(self.payload(), self.principal)
        found = self.facade.find_by_action("act-1", "game-a", self.principal)
        self.assertEqual(found["run_ref"], accepted["run_ref"])
        with self.assertRaises(IntegrationError) as raised:
            self.facade.get(accepted["run_ref"]["run_id"], "game-b", self.principal)
        self.assertEqual(raised.exception.code, "PERMISSION_DENIED")

    def test_action_budget_and_agent_child_lineage_are_enforced_before_writes(self) -> None:
        with self.assertRaises(IntegrationError) as budget_error:
            self.facade.submit(
                self.payload(constraints={"timeout_seconds": 600, "max_device_minutes": 5}),
                self.principal,
            )
        self.assertEqual(budget_error.exception.code, "INVALID_ARGUMENT")

        with self.assertRaises(IntegrationError) as lineage_error:
            self.facade.submit(
                self.payload(root_event_id=None, causation_id=None, investigation_depth=0),
                self.principal,
            )
        self.assertEqual(lineage_error.exception.code, "INVALID_ARGUMENT")
        with self.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM integration_commands").fetchone()[0], 0)

    def test_concurrent_quota_does_not_block_idempotent_reconciliation(self) -> None:
        with patch.dict("os.environ", {"AGENT_MAX_CONCURRENT_RUNS": "1"}):
            accepted = self.facade.submit(self.payload(), self.principal)
            replay = self.facade.submit(self.payload(), self.principal)
            self.assertEqual(replay["run_ref"], accepted["run_ref"])
            self.assertTrue(replay["idempotent_replay"])
            with self.assertRaises(IntegrationError) as quota_error:
                self.facade.submit(
                    self.payload(action_id="act-2", idempotency_key="inv-1/act-2", causation_id="act-2"),
                    self.principal,
                )
        self.assertEqual(quota_error.exception.code, "RATE_LIMITED")
        self.assertTrue(quota_error.exception.retryable)


if __name__ == "__main__":
    unittest.main()
