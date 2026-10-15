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

    def test_platform_origin_run_is_readable_without_granting_cancel_ownership(self) -> None:
        accepted = self.facade.submit(self.payload(), self.principal)
        run_id = accepted["run_ref"]["run_id"]
        with self.database.connect() as conn:
            conn.execute("UPDATE integration_runs SET service_principal = 'platform-system', origin = 'platform' WHERE external_run_id = ?", (run_id,))
        self.assertEqual(self.facade.get(run_id, "game-a", self.principal)["run_ref"]["run_id"], run_id)
        self.evidence.list(run_id, "game-a", self.principal)
        with self.assertRaises(IntegrationError) as raised:
            self.facade.cancel(run_id, "game-a", self.principal)
        self.assertEqual(raised.exception.code, "NOT_FOUND")
        with self.database.connect() as conn:
            conn.execute("UPDATE integration_runs SET service_principal = 'another-adapter' WHERE external_run_id = ?", (run_id,))
        with self.assertRaises(IntegrationError):
            self.facade.get(run_id, "game-a", self.principal)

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

    def test_suite_and_pipeline_use_durable_delegated_submission(self) -> None:
        class Automation:
            def __init__(self):
                self.runs = {}

            def list_suites(self):
                return [{"id": "smoke", "name": "Smoke"}]

            def create_run(self, payload, background=True, run_id=None):
                run = {
                    "id": run_id or "auto-1", "status": "queued", "device_id": payload.device_id,
                    "target_platform": payload.target_id, "execution_source": "real",
                }
                self.runs[run["id"]] = run
                return run

            def get_run(self, run_id):
                return self.runs.get(run_id)

            def mark_automation_canceled(self, run_id):
                self.runs[run_id]["status"] = "canceled"

        class Ci:
            def __init__(self):
                self.runs = {}

            def get_test_plan(self, plan_id):
                return {"id": plan_id} if plan_id == "regression" else None

            def create_pipeline(self, payload, background=True):
                run = {"id": "pipeline-1", "status": "queued", "device_id": payload.device_id,
                       "target_platform": payload.target_platform}
                self.runs[run["id"]] = run
                return run

            def get_pipeline(self, run_id):
                return self.runs.get(run_id)

            def request_cancel(self, run_id):
                self.runs[run_id]["status"] = "canceled"
                return self.runs[run_id]

        automation, ci = Automation(), Ci()
        self.facade.bind_delegates(automation=automation, ci=ci)
        for index, test_ref in enumerate(("suite:smoke", "pipeline:regression"), start=2):
            request = self.payload(
                action_id=f"act-{index}", idempotency_key=f"inv-1/act-{index}", causation_id=f"act-{index}",
                test_ref={"test_id": test_ref}, target_selector={"target_kind": "windows_client"},
            )
            accepted = self.facade.submit(request, self.principal)
            pending = self.facade.get(accepted["run_ref"]["run_id"], "game-a", self.principal)
            self.assertEqual(pending["execution_status"], "queued")
            job = self.queue.get(accepted["operation_id"])
            result = self.facade.execute_delegated_submit(job["payload"], None)
            normalized = self.facade.get(accepted["run_ref"]["run_id"], "game-a", self.principal)
            self.assertEqual(normalized["native_reference"]["kind"], result["native_kind"])


if __name__ == "__main__":
    unittest.main()
