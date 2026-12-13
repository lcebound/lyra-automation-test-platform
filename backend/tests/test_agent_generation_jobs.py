from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import Database
from app.services.agent.orchestrator import AgentOrchestrator
from app.services.agent.schemas import AgentTaskRequest
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue
from LyraTestAgent.tools.llm_client import chat_json


class AgentGenerationJobsTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict("os.environ", {"LYRA_WORKER_TOKEN": "agent-generation-shared-worker-token-32-chars"})
        environment.start()
        self.addCleanup(environment.stop)
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.temp.name)
        self.database = Database.for_sqlite(self.root / "state.sqlite3")
        self.queue = PersistentExecutionQueue(self.database)
        self.agent = self.make_agent()

    def tearDown(self):
        self.database.engine.dispose()
        self.temp.cleanup()

    def make_agent(self, *, restore_records=True):
        return AgentOrchestrator(database=self.database, workspace_root=self.root, job_queue=self.queue,
            restore_records=restore_records)

    def review_task(self):
        return self.agent.import_testspec(AgentTaskRequest(message="Fire weapon", context={"generation_policy": {"token_budget": 1000}}), {
            "test_name": "Lyra.Generated.SameName", "target_behavior": "Verify ammo consumption",
            "arrange": ["Prepare a weapon"], "act": ["Fire weapon"], "assert": ["Ammo decreased"],
            "source_dependencies": ["Weapon"], "related_source_files": ["Weapons/Weapon.h"],
        })

    def worker(self, agent):
        worker = ExecutionWorker(self.queue, worker_id="generation-test")
        worker.register("agent_generation", agent.generation_jobs.execute)
        return worker

    @staticmethod
    def generated(agent, record, feedback):
        agent._trace_step(record, "generate_cqtest", "completed", "Fixture implementation")
        record.status = "PATCH_REVIEW_REQUIRED"
        record.patch_guard = {"status": "pass"}
        return agent._response(record, "Ready for review", [])

    def test_submit_is_durable_idempotent_and_does_not_store_credentials(self):
        task = self.review_task().task
        args = {"edited_testspec": task.result["testspec"], "llm_config": {"api_key": "private-test-secret"}}
        queued = self.agent.generation_jobs.submit(task.id, "approve_testspec", args)
        self.assertEqual(queued.task.status, "OPERATION_QUEUED")
        repeated = self.agent.generation_jobs.submit(task.id, "approve_testspec", args)
        self.assertEqual(repeated.task.result["pending_operation"], queued.task.result["pending_operation"])
        payload = self.agent._store.load(task.id)
        self.assertNotIn("private-test-secret", json.dumps(payload))
        self.assertNotIn("arguments", queued.task.result["pending_operation"])
        with self.database.connect() as connection:
            jobs = connection.execute("SELECT payload FROM execution_jobs").fetchall()
        self.assertEqual(len(jobs), 1)
        self.assertNotIn("private-test-secret", jobs[0][0])
        self.agent._generate_patch_for_record = lambda record, feedback: self.generated(self.agent, record, feedback)
        self.assertTrue(self.worker(self.agent).run_once())
        final = self.agent.get_task_response(task.id).task
        self.assertEqual(final.status, "PATCH_REVIEW_REQUIRED")
        self.assertFalse(final.result["pending_operation"])

    def test_terminal_failed_operation_can_be_resubmitted_without_reusing_dead_job(self):
        task = self.review_task().task
        arguments = {"edited_testspec": task.result["testspec"]}
        first = self.agent.generation_jobs.submit(task.id, "approve_testspec", arguments)
        leased = self.queue.claim("failed-worker", kinds=["agent_generation"])
        self.queue.fail(leased['id'], 'failed-worker', 'Simulated interrupted operation', fencing_token=leased['fencing_token'])
        second = self.agent.generation_jobs.submit(task.id, "approve_testspec", arguments)
        self.assertNotEqual(first.task.result['pending_operation']['operation_id'], second.task.result['pending_operation']['operation_id'])
        self.assertEqual(second.task.status, 'OPERATION_QUEUED')
        self.agent._generate_patch_for_record = lambda record, feedback: self.generated(self.agent, record, feedback)
        self.assertTrue(self.worker(self.agent).run_once())
        self.assertEqual(self.agent.get_task_response(task.id).task.status, 'PATCH_REVIEW_REQUIRED')

    def test_saved_real_execution_can_be_reassessed_but_running_task_cannot(self):
        task = self.review_task().task
        record = self.agent._refresh_record(task.id)
        record.status = 'COMPLETED_UNVERIFIED'
        record.patch_guard = {'status': 'pass'}
        record.human_review['patch_approved'] = True
        record.execution = {
            'build': {'executed':False,'passed':True,'status':'staged_editor_baseline'},
            'target_module_build': {'executed':True,'passed':True,'module':'ShooterTestsRuntime'},
            'build_scope': {'scope':'target_module_plus_staged_baseline','target_module':'ShooterTestsRuntime',
                            'target_module_passed':True,'staged_baseline_passed':True,'generated_file':'Source/ShooterTestsRuntime/Generated.cpp'},
            'discovery': {'executed':True,'status':'found'},
            'test': {'executed':True,'passed':True,'status':'passed'},
        }
        self.agent._response(record,'Saved real execution',[])
        response = self.agent.refresh_execution_verification(task.id)
        self.assertEqual(response.task.status,'COMPLETED')
        self.assertTrue(response.task.result['execution']['verification']['runtime_verified'])
        record = self.agent._refresh_record(task.id)
        record.status = 'RUNNING_TEST'
        self.agent._response(record,'Running',[])
        with self.assertRaisesRegex(RuntimeError,'运行中的任务'):
            self.agent.refresh_execution_verification(task.id)

    def test_fresh_worker_resumes_and_api_process_observes_results(self):
        task = self.review_task().task
        self.agent.generation_jobs.submit(task.id, "approve_testspec", {"edited_testspec": task.result["testspec"]})
        restarted = self.make_agent(restore_records=False)
        self.assertEqual(restarted._records, {})
        restarted._generate_patch_for_record = lambda record, feedback: self.generated(restarted, record, feedback)
        self.assertTrue(self.worker(restarted).run_once())
        self.assertEqual(self.agent.get_task_response(task.id).task.status, "PATCH_REVIEW_REQUIRED")
        self.assertEqual(self.agent.list_tasks()[0].status, "PATCH_REVIEW_REQUIRED")

    @patch.dict("os.environ", {"LYRA_WORKER_MODE": "external"})
    def test_fresh_worker_restores_temporary_key_and_clears_it_after_execution(self):
        task = self.review_task().task
        submitted = self.agent.generation_jobs.submit(task.id, "approve_testspec", {
            "edited_testspec": task.result["testspec"], "llm_config": {"api_key": "worker-private-key"}})
        scope = f"agent:{task.id}:{submitted.task.result['pending_operation']['operation_id']}"
        self.assertNotIn(task.id, self.agent.generation_jobs.credentials)
        self.assertNotIn("worker-private-key", str(self.agent._records[task.id].context))
        restarted = self.make_agent(restore_records=False)
        self.assertEqual(restarted._records, {})

        def generate(record, feedback):
            self.assertEqual(record.context["llm"]["api_key"], "worker-private-key")
            return self.generated(restarted, record, feedback)

        restarted._generate_patch_for_record = generate
        self.worker(restarted).run_once()
        self.assertEqual(restarted.get_task_response(task.id).task.status, "PATCH_REVIEW_REQUIRED")
        self.assertEqual(restarted.generation_jobs.credential_store.restore(scope, {}), {})
        self.assertNotIn("worker-private-key", str(restarted._store.load(task.id)))

    def test_failed_operation_marks_queue_failed_and_preserves_domain_error(self):
        task = self.review_task().task
        submitted = self.agent.generation_jobs.submit(task.id, "approve_testspec", {"edited_testspec": task.result["testspec"]})
        with patch.object(self.agent, "_generate_patch_for_record", side_effect=ValueError("fixture generation failure")):
            self.worker(self.agent).run_once()
        self.assertEqual(self.agent.get_task_response(task.id).task.status, "FAILED")
        queued = self.queue.get_by_key(f"agent:{task.id}:{submitted.task.result['pending_operation']['operation_id']}")
        self.assertEqual(queued["status"], "failed")
        self.assertIn("fixture generation failure", queued["error"])

    def test_queued_cancellation_prevents_generation(self):
        task = self.review_task().task
        self.agent.generation_jobs.submit(task.id, "approve_testspec", {"edited_testspec": task.result["testspec"]})
        self.agent.cancel_task(task.id)
        with patch.object(self.agent, "_generate_patch_for_record") as generate:
            self.assertFalse(self.worker(self.agent).run_once())
        generate.assert_not_called()
        self.assertEqual(self.agent.get_task_response(task.id).task.status, "CANCELLED")

    def test_running_cancellation_does_not_publish_patch(self):
        task = self.review_task().task
        started, release = threading.Event(), threading.Event()
        def slow(record, feedback):
            started.set()
            release.wait(5)
            return self.generated(self.agent, record, feedback)
        self.agent._generate_patch_for_record = slow
        self.agent.generation_jobs.submit(task.id, "approve_testspec", {"edited_testspec": task.result["testspec"]})
        thread = threading.Thread(target=self.worker(self.agent).run_once)
        thread.start()
        try:
            self.assertTrue(started.wait(3))
            self.agent.cancel_task(task.id)
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        final = self.agent.get_task_response(task.id).task
        self.assertEqual(final.status, "CANCELLED")
        self.assertFalse(final.result["patch"])

    def test_model_calls_share_budget_and_record_usage(self):
        task = self.review_task().task
        def generate(record, feedback):
            config = self.agent.generation_jobs.llm_config(record)
            result = chat_json(config=config, system_prompt="Review", user_prompt="Fire", timeout_seconds=90)
            self.assertEqual(result, {"ok": True})
            return self.generated(self.agent, record, feedback)
        self.agent._generate_patch_for_record = generate
        def model(**kwargs):
            self.assertLessEqual(kwargs["config"]["max_tokens"], 1000)
            kwargs["on_response"]({"usage": {"total_tokens": 42}})
            return {"ok": True}
        self.agent.generation_jobs.submit(task.id, "approve_testspec", {"edited_testspec": task.result["testspec"]})
        with patch("LyraTestAgent.tools.llm_client._chat_json", side_effect=model):
            self.worker(self.agent).run_once()
        final = self.agent.get_task_response(task.id).task
        self.assertEqual(final.status, "PATCH_REVIEW_REQUIRED")
        usage = next(step["data"] for step in final.result["workflow_trace"] if step["name"] == "llm_call")
        self.assertEqual(usage["charged_tokens"], 42)
        self.assertEqual(usage["budget"]["consumed"], 42)
        record = self.agent._records[task.id]
        record.workflow_trace = []
        self.agent._response(record, record.summary, [])
        restarted = self.make_agent()
        observed = []
        def regenerate(record, feedback):
            observed.append(restarted.generation_jobs.runtime[record.id]["budget"].snapshot()["consumed"])
            return self.generated(restarted, record, feedback)
        restarted._generate_patch_for_record = regenerate
        restarted.generation_jobs.submit(task.id, "regenerate_patch", {"user_feedback": "Retry implementation"})
        self.worker(restarted).run_once()
        self.assertEqual(observed, [42])

    def test_deadline_prevents_another_model_call(self):
        task = self.review_task().task
        def generate(record, feedback):
            self.agent.generation_jobs.runtime[record.id]["deadline"] = time.monotonic() - 1
            chat_json(config=self.agent.generation_jobs.llm_config(record), system_prompt="Review", user_prompt="Fire")
        self.agent._generate_patch_for_record = generate
        self.agent.generation_jobs.submit(task.id, "approve_testspec", {"edited_testspec": task.result["testspec"]})
        with patch("LyraTestAgent.tools.llm_client._chat_json") as model:
            self.worker(self.agent).run_once()
        model.assert_not_called()
        self.assertEqual(self.agent.get_task_response(task.id).task.status, "FAILED")

    def test_execution_timeouts_use_remaining_budget_and_expiry_blocks_more_steps(self):
        task = self.review_task().task
        record = self.agent._records[task.id]
        self.agent.generation_jobs.runtime[task.id] = {
            "deadline": time.monotonic() + 15, "context": None,
            "cancel": threading.Event(), "finishing": False,
        }
        with patch("LyraTestAgent.tools.ue_build.run_unreal_build", return_value={"passed": True}) as build:
            self.agent._run_build(True, self.root / "config.json", record=record)
            self.assertLessEqual(build.call_args.kwargs["timeout_seconds"], 15)
        self.agent.generation_jobs.runtime[task.id]["deadline"] = time.monotonic() - 1
        with patch("LyraTestAgent.tools.ue_test_runner.run_automation_discovery") as discovery:
            with self.assertRaises(TimeoutError):
                self.agent._run_discovery(record, True)
        discovery.assert_not_called()
        self.agent.generation_jobs.runtime.clear()

    def test_worker_lease_is_required_to_publish_results(self):
        task = self.review_task().task
        self.agent.generation_jobs.submit(task.id, "approve_testspec", {"edited_testspec": task.result["testspec"]})
        job = self.queue.claim("live-worker", {"agent_generation"})
        record = self.agent._store.load(task.id)
        with self.assertRaisesRegex(RuntimeError, "租约"):
            self.agent._store.save(task.id, record["updated_at"], {**record, "status": "COMPLETED"}, expected_version=record["record_version"], queue_lease=(job["id"], "stale-worker", job["fencing_token"]))
        self.assertEqual(self.agent._store.load(task.id)["status"], "OPERATION_QUEUED")

    def test_same_name_and_regeneration_preserve_separate_patch_artifacts(self):
        first = self.review_task().task
        second = self.review_task().task
        a = self.agent._records[first.id]
        b = self.agent._records[second.id]
        first_path = self.agent._save_patch_artifact(a, "SameName", "first patch")
        second_path = self.agent._save_patch_artifact(b, "SameName", "second patch")
        self.agent._start_operation(a)
        regenerated = self.agent._save_patch_artifact(a, "SameName", "regenerated patch")
        self.assertEqual(len({first_path, second_path, regenerated}), 3)
        self.assertEqual(first_path.read_text(), "first patch")
        self.assertEqual(second_path.read_text(), "second patch")

    def save_verified_draft(self):
        task = self.review_task().task
        record = self.agent._records[task.id]
        record.patch = "+ASSERT_TRUE(Ammo == 1);"
        record.patch_guard = {"status": "pass"}
        record.execution = {
            "build": {"executed": True, "passed": True},
            "discovery": {"executed": True, "status": "found"},
            "test": {"executed": True, "passed": True, "status": "passed"},
        }
        record.status = "COMPLETED"
        record.human_review["patch_reviewed"] = True
        record.human_review["patch_approved"] = True
        record.artifacts["case_draft_created"] = True
        self.agent._response(record, "Verified fixture", [])
        return record

    def test_drafts_and_promotion_survive_restart_and_cross_process_reads(self):
        self.save_verified_draft()
        fresh = self.make_agent()
        draft = fresh.list_case_drafts()[0]
        self.assertEqual(draft["status"], "ready")
        with patch.object(fresh, "_promote_draft_to_catalog", return_value={"id": draft["id"]}):
            self.assertTrue(fresh.promote_case_draft(draft["id"])["promoted"])
        self.assertEqual(self.agent.list_case_drafts()[0]["status"], "promoted")
        self.assertEqual(self.make_agent().list_case_drafts()[0]["status"], "promoted")

    def test_same_named_drafts_are_distinct_and_missing_catalog_does_not_promote(self):
        self.save_verified_draft()
        self.save_verified_draft()
        drafts = self.make_agent().list_case_drafts()
        self.assertEqual(len({draft["id"] for draft in drafts}), 2)
        self.assertFalse(self.agent.promote_case_draft(drafts[0]["id"])["promoted"])
        self.assertEqual(self.agent.list_case_drafts()[0]["status"], "ready")

    def test_new_patch_invalidates_old_execution_proof_but_keeps_history(self):
        record = self.save_verified_draft()
        record.artifacts["patch"] = "old.patch"
        self.agent._invalidate_execution_evidence(record)
        self.agent._response(record, record.summary, [])
        self.assertFalse(self.agent._ready_for_catalog(record))
        self.assertFalse(record.human_review["patch_approved"])
        self.assertEqual(record.artifacts["execution_history"][0]["patch"], "old.patch")
        self.assertEqual(self.make_agent().list_case_drafts(), [])


if __name__ == "__main__":
    unittest.main()
