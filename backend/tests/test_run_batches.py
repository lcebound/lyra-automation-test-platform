from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.database import Database
from app.services.adb import AdbService
from app.services.catalog import TestCatalogService as CatalogService
from app.services.execution_queue import PersistentExecutionQueue
from app.services.run_batches import TestRunBatchCreate as RunBatchCreate
from app.services.run_batches import TestRunBatchService as RunBatchService


class ImmediateCatalog:
    def __init__(self, path: Path) -> None:
        self.database = Database.for_sqlite(path)
        self.database.initialize_schema()
        self.calls: list[str] = []
        self.runs: dict[str, dict] = {}
        self.cases = {
            case_id: {
                "id": case_id,
                "name": name,
                "status": "ready",
                "framework": "cqtest",
                "suite": "Immediate",
                "map_name": f"/Maps/{case_id}",
                "run_filter": case_id,
                "automation_path": case_id,
                "target_platforms": ["android"],
                "supports_performance_capture": True,
                "execution_configs": [
                    {
                        "target_platform": "android",
                        "map_name": f"/Maps/{case_id}",
                        "run_filter": case_id,
                        "automation_path": case_id,
                    }
                ],
            }
            for case_id, name in (("case.fail", "Fail first"), ("case.after", "Must be skipped"))
        }

    def get_case(self, case_id: str):
        return self.cases.get(case_id)

    def run_case(self, case_id: str, _payload):
        self.calls.append(case_id)
        run_id = f"run-{len(self.calls)}"
        status = "failed" if case_id == "case.fail" else "passed"
        self.runs[run_id] = {
            "id": run_id,
            "status": status,
            "result_summary": f"{case_id} {status}",
        }
        return self.runs[run_id]

    def get_run(self, run_id: str):
        return self.runs.get(run_id)

    def mark_run_canceled(self, run_id: str) -> None:
        if run_id in self.runs:
            self.runs[run_id]["status"] = "canceled"


class NeverCanceledContext:
    @staticmethod
    def raise_if_cancelled() -> None:
        return None


class SharedWindowsCatalog(ImmediateCatalog):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.group_calls: list[list[str]] = []
        self.cases = {
            case_id: {
                "id": case_id,
                "name": case_id,
                "status": "ready",
                "framework": "cqtest",
                "suite": "Shared",
                "map_name": "/Maps/Shared",
                "run_filter": case_id,
                "automation_path": case_id,
                "target_platforms": ["windows_client"],
                "supports_performance_capture": True,
                "execution_configs": [
                    {
                        "target_platform": "windows_client",
                        "suite_id": "automation_platform_cqtest",
                        "map_name": "/Maps/Shared",
                        "run_filter": case_id,
                        "automation_path": case_id,
                        "client_count": None,
                        "server_address": "",
                        "profile_seconds": None,
                        "profile_server": False,
                        "client_random_walk": False,
                        "random_walk_change_seconds": None,
                        "extra_args": [],
                    }
                ],
            }
            for case_id in ("Project.Test.One", "Project.Test.Two")
        }

    def run_case(self, case_id: str, _payload):
        raise AssertionError(f"{case_id} should have used the shared CQTest session")

    def run_cqtest_group(self, items, _payload, _context):
        self.group_calls.append([item["case_id"] for item in items])
        result = []
        for item in items:
            run_id = f"shared-{len(self.runs) + 1}"
            run = {"id": run_id, "status": "passed", "result_summary": "passed"}
            self.runs[run_id] = run
            result.append(run)
        return result


class TestRunBatchServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        path = Path(self.temp_dir.name) / "run-batches.db"
        self.catalog = CatalogService(AdbService(), db_path=path)
        self.queue = PersistentExecutionQueue(self.catalog.database)
        self.service = RunBatchService(
            self.catalog,
            job_queue=self.queue,
            poll_interval_seconds=0.01,
        )

    @staticmethod
    def payload(*, execute: bool = False) -> RunBatchCreate:
        return RunBatchCreate.model_validate(
            {
                "name": "Android ordered smoke",
                "target": {
                    "platform": "android",
                    "device_id": "batch-device",
                    "package_name": "com.example.lyra",
                    "install_policy": "never",
                },
                "execution": {
                    "repeat_count": 2,
                    "stop_on_failure": True,
                    "default_retry_count": 1,
                    "default_timeout_seconds": 120,
                    "case_interval_seconds": 0,
                    "priority": 70,
                },
                "collection": {"performance_tool": "none"},
                "cases": [
                    {
                        "case_id": "lyra.cqtest.fire_weapon",
                        "order": 2,
                        "repeat_count": 1,
                    },
                    {"case_id": "lyra.cqtest.autorun", "order": 1},
                ],
                "execute": execute,
            }
        )

    def test_preview_orders_existing_cases_and_freezes_their_execution_config(self) -> None:
        preview = self.service.preview(self.payload())

        self.assertTrue(preview["valid"])
        self.assertEqual(preview["selected_case_count"], 2)
        self.assertEqual(preview["atomic_run_count"], 3)
        resolved = preview["resolved_config"]
        self.assertEqual(
            [item["case_id"] for item in resolved["cases"]],
            ["lyra.cqtest.autorun", "lyra.cqtest.fire_weapon"],
        )
        self.assertIn("L_ShooterTest_AutoRun", resolved["cases"][0]["map_name"])
        self.assertEqual(resolved["cases"][0]["retry_count"], 1)
        self.assertEqual(resolved["items"][0]["repeat_index"], 1)
        self.assertEqual(resolved["items"][1]["repeat_index"], 2)

    def test_preview_rejects_a_case_that_does_not_support_the_target(self) -> None:
        data = self.payload().model_dump()
        data.update(
            {
                "cases": [
                    {
                        "case_id": "lyra.cqtest.animation.weapon_melee_pistol",
                        "order": 1,
                    }
                ]
            }
        )
        payload = RunBatchCreate.model_validate(data)
        with self.assertRaisesRegex(ValueError, "does not support android"):
            self.service.preview(payload)

    def test_windows_target_routes_each_case_to_its_existing_windows_driver(self) -> None:
        data = self.payload().model_dump()
        data["target"] = {"platform": "windows", "device_id": "ignored-by-windows"}
        data["cases"] = [
            {"case_id": "lyra.cqtest.fire_weapon", "order": 1},
            {
                "case_id": "lyra.cqtest.agent_generated_packaged_network_movement",
                "order": 2,
            },
        ]
        preview = self.service.preview(RunBatchCreate.model_validate(data))

        self.assertEqual(preview["target_platform"], "windows")
        self.assertEqual(preview["device_id"], "local-windows")
        resolved = preview["resolved_config"]["cases"]
        self.assertEqual(
            [item["target_platform"] for item in resolved],
            ["windows_client", "windows_server"],
        )
        self.assertEqual(
            [item["device_id"] for item in resolved],
            ["local-windows-client", "local-windows-server"],
        )

    def test_dry_run_persists_resolved_snapshot_and_items_without_queueing(self) -> None:
        batch = self.service.create(self.payload(execute=False))

        self.assertEqual(batch["status"], "dry_run")
        self.assertEqual(len(batch["config_hash"]), 64)
        self.assertEqual(len(batch["items"]), 3)
        self.assertTrue(all(item["status"] == "skipped" for item in batch["items"]))
        self.assertEqual(self.queue.list(kind="test_run_batch")["total"], 0)

    def test_executing_batch_queues_a_coordinator_and_can_be_canceled(self) -> None:
        batch = self.service.create(self.payload(execute=True))
        jobs = self.queue.list(kind="test_run_batch")["items"]

        self.assertEqual(batch["status"], "queued")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["payload"]["batch_id"], batch["id"])
        self.assertEqual(jobs[0]["priority"], 70)

        canceled = self.service.request_cancel(batch["id"])
        self.assertEqual(canceled["status"], "canceled")
        self.assertTrue(canceled["cancel_requested"])
        self.assertTrue(all(item["status"] == "canceled" for item in canceled["items"]))
        self.assertEqual(self.queue.get(jobs[0]["id"])["status"], "canceled")

    def test_stop_on_failure_keeps_later_existing_cases_unexecuted(self) -> None:
        path = Path(self.temp_dir.name) / "ordered-execution.db"
        catalog = ImmediateCatalog(path)
        queue = PersistentExecutionQueue(catalog.database)
        service = RunBatchService(catalog, job_queue=queue, poll_interval_seconds=0.01)
        payload = RunBatchCreate.model_validate(
            {
                "name": "Stop after failure",
                "target": {"platform": "android", "device_id": "device"},
                "execution": {"stop_on_failure": True, "default_retry_count": 0},
                "cases": [
                    {"case_id": "case.fail", "order": 1},
                    {"case_id": "case.after", "order": 2},
                ],
                "execute": True,
            }
        )
        batch = service.create(payload)

        with self.assertRaisesRegex(RuntimeError, "1 failed item"):
            service.execute_job({"batch_id": batch["id"]}, NeverCanceledContext())

        finished = service.get(batch["id"])
        self.assertEqual(finished["status"], "failed")
        self.assertEqual(catalog.calls, ["case.fail"])
        self.assertEqual([item["status"] for item in finished["items"]], ["failed", "skipped"])

    def test_compatible_windows_cqtests_use_one_shared_session(self) -> None:
        path = Path(self.temp_dir.name) / "shared-execution.db"
        catalog = SharedWindowsCatalog(path)
        queue = PersistentExecutionQueue(catalog.database)
        service = RunBatchService(catalog, job_queue=queue, poll_interval_seconds=0.01)
        payload = RunBatchCreate.model_validate(
            {
                "name": "Shared Windows CQTests",
                "target": {"platform": "windows", "device_id": "ignored"},
                "execution": {
                    "stop_on_failure": False,
                    "default_retry_count": 0,
                    "case_interval_seconds": 0,
                },
                "collection": {"performance_tool": "unreal_insights"},
                "cases": [
                    {"case_id": "Project.Test.One", "order": 1},
                    {"case_id": "Project.Test.Two", "order": 2},
                ],
                "execute": True,
            }
        )
        batch = service.create(payload)

        result = service.execute_job({"batch_id": batch["id"]}, NeverCanceledContext())

        self.assertEqual(result["status"], "passed")
        self.assertEqual(catalog.group_calls, [["Project.Test.One", "Project.Test.Two"]])
        finished = service.get(batch["id"])
        self.assertEqual([item["status"] for item in finished["items"]], ["passed", "passed"])
        self.assertEqual([len(item["run_ids"]) for item in finished["items"]], [1, 1])


if __name__ == "__main__":
    unittest.main()
