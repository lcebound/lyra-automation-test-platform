from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.config import get_unreal_project_config
from app.services.adb import AdbService
from app.services.agent.orchestrator import (
    STATE_CANCELLED,
    STATE_BUILDING,
    STATE_COMPLETED_UNVERIFIED,
    STATE_PATCH_REVIEW_REQUIRED,
    STATE_FAILED,
    STATE_TESTSPEC_APPROVED,
    STATE_EXPLORATION_REQUIRED,
    STATE_TESTSPEC_REVIEW_REQUIRED,
    AgentOrchestrator,
    AgentTaskRecord,
)
from app.services.agent.schemas import AgentTaskRequest
from app.services.automation import AutomationService
from app.services.catalog import TestCatalogService as CatalogService
from app.services.input_recording import InputRecordingService
from app.services.unreal import UnrealProjectService


class AgentHarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.workspace = Path(self.temp_dir.name)
        self.config = get_unreal_project_config()
        self.adb = AdbService()
        self.automation = AutomationService(self.config, self.adb)
        self.recording = InputRecordingService(
            adb_service=self.adb,
            config=self.config,
            recording_dir=self.workspace / "recordings",
        )
        self.catalog = CatalogService(
            adb_service=self.adb,
            db_path=self.workspace / "platform.db",
            recording_service=self.recording,
            automation_service=self.automation,
        )
        self.unreal = UnrealProjectService(self.config)
        self.agent = AgentOrchestrator(
            config=self.config,
            unreal_service=self.unreal,
            catalog_service=self.catalog,
            automation_service=self.automation,
            workspace_root=self.workspace,
            state_db_path=self.workspace / "agent-state.sqlite3",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_frontend_shows_real_progress_for_code_generation(self) -> None:
        javascript = (Path(__file__).resolve().parents[2] / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn('agentProgressMode = "code"', javascript)
        self.assertIn('trace: "implementation_plan"', javascript)
        self.assertIn('trace: "generate_cqtest"', javascript)
        self.assertIn('trace: "patch_guard"', javascript)
        self.assertIn('beginAgentCodeProgress(lastAgentTask', javascript)
        self.assertIn('renderAgentProgress(response)', javascript)
        self.assertIn("agentGenerationIssues(implementationPlan.generation_failure)", javascript)
        self.assertIn('generation_failed: "生成校验失败"', javascript)

    def test_given_agent_harness_when_tools_are_listed_then_core_tools_are_registered(self):
        tools = {tool.name for tool in self.agent.list_tools()}

        self.assertIn("generate_testspec", tools)
        self.assertIn("cqtest_generator", tools)
        self.assertIn("patch_guard", tools)

    def test_imported_test_design_keeps_trace_and_waits_for_human_review(self):
        response = self.agent.import_testspec(
            AgentTaskRequest(
                message="来自测试设计 GTC-001",
                target_platforms=["windows"],
                context={"test_design": {"source_case_id": "GTC-001"}},
            ),
            {
                "test_name": "Lyra.Generated.DesignTrace",
                "target_behavior": "验证拾取到开火的状态传递",
                "arrange": ["初始化测试环境"],
                "act": ["拾取武器", "装备并开火"],
                "assert": ["当前装备实例保持一致"],
                "source_case_id": "GTC-001",
                "requirement_refs": [{"block_id": "B-001", "fact_ids": ["RF-001"]}],
                "environment": {"net_mode": "standalone"},
                "oracle_contracts": [{"oracle_id": "ORACLE-1", "subject": "weapon.instance"}],
                "requested_platforms": ["windows"],
                "recommended_runner": "cqtest",
                "design_version": 3,
            },
        )

        self.assertEqual(response.task.status, STATE_TESTSPEC_REVIEW_REQUIRED)
        self.assertEqual(response.task.result["testspec"]["source_case_id"], "GTC-001")
        self.assertEqual(response.task.result["testspec"]["design_version"], 3)
        restored = AgentOrchestrator(
            workspace_root=self.workspace,
            state_db_path=self.workspace / "agent-state.sqlite3",
        ).get_task_response(response.task.id)
        self.assertEqual(restored.task.result["testspec"]["requirement_refs"][0]["block_id"], "B-001")

    def test_given_request_when_testspec_is_generated_then_task_waits_for_human_review(self):
        response = self._create_review_task()

        self.assertEqual(response.task.status, STATE_TESTSPEC_REVIEW_REQUIRED)
        self.assertEqual(response.task.result["testspec"]["test_name"], "Lyra.Weapon.FireDamage")
        self.assertEqual(response.task.result["grounding"]["similar_tests"][0]["id"], "fixture.fire")
        self.assertEqual(self.agent.list_tasks()[0].id, response.task.id)
        self.assertEqual(response.tool_calls[-1]["tool_name"], "generate_testspec")

    def test_async_testspec_generation_returns_task_before_worker_finishes(self):
        started = threading.Event()
        release = threading.Event()

        def slow_generation(record, user_feedback):
            started.set()
            release.wait(timeout=2)
            return self._fake_generate_testspec_for_record(record, user_feedback)

        self.agent._generate_testspec_for_record = slow_generation
        response = self.agent.start_testspec_generation(
            AgentTaskRequest(message="Generate a fire weapon test", target_platforms=["windows"])
        )

        self.assertEqual(response.task.status, "TESTSPEC_GENERATING")
        self.assertTrue(started.wait(timeout=1))
        self.assertEqual(self.agent.get_task_response(response.task.id).task.status, "TESTSPEC_GENERATING")

        release.set()
        worker = self.agent._background_threads.get(response.task.id)
        if worker is not None:
            worker.join(timeout=2)
        self.assertEqual(self.agent.get_task_response(response.task.id).task.status, STATE_TESTSPEC_REVIEW_REQUIRED)

    def test_given_reviewed_testspec_when_approved_then_patch_review_is_required(self):
        response = self._create_review_task()
        self.agent._generate_patch_for_record = self._fake_generate_patch_for_record

        approved = self.agent.approve_testspec(response.task.id, response.task.result["testspec"])

        self.assertIsNotNone(approved)
        self.assertEqual(approved.task.status, STATE_PATCH_REVIEW_REQUIRED)
        self.assertTrue(approved.task.result["patch"])
        self.assertEqual(approved.task.result["patch_guard"]["status"], "pass")
        self.assertTrue(approved.task.result["human_review"]["testspec_reviewed"])

    def test_given_task_when_cancelled_then_status_is_cancelled(self):
        response = self._create_review_task()

        cancelled = self.agent.cancel_task(response.task.id)

        self.assertIsNotNone(cancelled)
        self.assertEqual(cancelled.task.status, STATE_CANCELLED)
        self.assertEqual(self.agent.get_task_response(response.task.id).task.status, STATE_CANCELLED)

    def test_task_state_is_restored_after_orchestrator_restart(self):
        response = self._create_review_task()
        restored = AgentOrchestrator(
            catalog_service=self.catalog,
            workspace_root=self.workspace,
            state_db_path=self.workspace / "agent-state.sqlite3",
        )
        loaded = restored.get_task_response(response.task.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.task.status, STATE_TESTSPEC_REVIEW_REQUIRED)
        self.assertEqual(loaded.task.result["testspec"]["test_name"], "Lyra.Weapon.FireDamage")

    def test_ready_gate_requires_a_real_passing_test(self):
        record = AgentTaskRecord(
            id="ready-gate",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows"],
            context={},
        )
        record.patch_guard = {"status": "pass", "placeholder_assertions": []}
        record.execution = {
            "build": {"executed": True, "passed": True},
            "discovery": {"executed": True, "status": "found"},
            "test": {"executed": False, "passed": None, "status": "requires_runner", "execution_plan": {}},
        }
        self.assertFalse(self.agent._ready_for_catalog(record))
        record.execution["test"] = {"executed": True, "passed": True, "status": "passed"}
        self.assertTrue(self.agent._ready_for_catalog(record))

    def test_ready_gate_requires_every_requested_platform_to_be_verified(self):
        record = AgentTaskRecord(
            id="android-ready-gate",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows", "android"],
            context={},
        )
        record.patch_guard = {"status": "pass", "placeholder_assertions": []}
        record.execution = {
            "build": {"executed": True, "passed": True},
            "discovery": {"executed": True, "status": "found"},
            "test": {"executed": True, "passed": True, "status": "passed"},
        }

        self.assertFalse(self.agent._ready_for_catalog(record))
        record.execution["test"]["verified_platforms"] = ["windows", "android"]
        self.assertTrue(self.agent._ready_for_catalog(record))

    def test_draft_uses_reference_map_and_marks_unverified_platform(self):
        record = AgentTaskRecord(
            id="draft-metadata",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["android"],
            context={},
            testspec={"test_name": "Lyra.Fire", "target_behavior": "fire"},
            patch='+const FString LevelName = TEXT("L_ShooterTest_FireWeapon");',
            grounding={
                "similar_tests": [
                    {"map_name": "/ShooterTests/Maps/L_ShooterTest_FireWeapon"},
                ]
            },
            patch_guard={"status": "pass", "placeholder_assertions": []},
        )

        draft = self.agent._draft_from_record(record)

        self.assertEqual(draft.map_name, "/ShooterTests/Maps/L_ShooterTest_FireWeapon")
        self.assertEqual(draft.target_platforms, ["android"])
        self.assertIn("android-unverified", draft.tags)

    def test_approved_patch_without_execution_is_completed_unverified(self):
        record = AgentTaskRecord(
            id="dry-run-status",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows"],
            context={},
            status=STATE_PATCH_REVIEW_REQUIRED,
            testspec={
                "test_name": "Lyra.Jump",
                "target_behavior": "验证跳跃",
                "arrange": ["加载地图"],
                "act": ["跳跃"],
                "assert": ["角色进入离地状态"],
                "source_dependencies": ["ACharacter"],
            },
            patch="diff --git a/Test.cpp b/Test.cpp",
            patch_guard={"status": "pass", "placeholder_assertions": [], "errors": []},
            quality={"issues": []},
        )
        self.agent._records[record.id] = record
        workspace = SimpleNamespace(
            config_path=self.workspace / "lyra_paths.json",
            applied_files=["Test.cpp"],
            to_dict=lambda: {"path": str(self.workspace)},
        )
        self.agent._run_build = lambda *args, **kwargs: {"executed": False}
        self.agent._run_discovery = lambda *args, **kwargs: {"executed": False, "status": "not_run"}
        self.agent._run_test = lambda *args, **kwargs: {"executed": False, "status": "not_run"}
        self.agent._write_report = lambda current: str(self.workspace / "report.md")

        with patch(
            "LyraTestAgent.tools.execution_workspace.prepare_execution_workspace",
            return_value=workspace,
        ), patch("LyraTestAgent.tools.execution_workspace.mark_execution_workspace"):
            response = self.agent.approve_patch(record.id)

        self.assertEqual(response.task.status, STATE_COMPLETED_UNVERIFIED)
        self.assertEqual(response.task.result["quality"]["verification"]["level"], "static_validated")
        self.assertTrue(response.task.result["quality"]["issues"])

    def test_workspace_preflight_failure_keeps_patch_review_retryable(self):
        record = AgentTaskRecord(
            id="disk-preflight-failure",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows"],
            context={},
            status=STATE_PATCH_REVIEW_REQUIRED,
            patch="diff --git a/Test.cpp b/Test.cpp",
            patch_guard={"status": "pass", "errors": []},
        )
        self.agent._records[record.id] = record
        with patch(
            "LyraTestAgent.tools.execution_workspace.prepare_execution_workspace",
            side_effect=RuntimeError("Insufficient disk for isolated checkout"),
        ):
            with self.assertRaisesRegex(RuntimeError, "Insufficient disk"):
                self.agent.approve_patch(record.id, execute_build=True)
        self.assertEqual(record.status, STATE_PATCH_REVIEW_REQUIRED)
        self.assertFalse(record.human_review["patch_approved"])

    def test_failed_repair_does_not_stop_in_successful_patch_review(self):
        record = AgentTaskRecord(id="failed-repair", message="sensor", task_type="test_case_generation",
            target_platforms=["windows"], context={}, status=STATE_PATCH_REVIEW_REQUIRED,
            testspec={"test_name": "Sensor.Check", "act": ["measure"], "assert": ["reading increases"]},
            patch="old patch", patch_guard={"status": "pass", "errors": []})
        self.agent._records[record.id] = record
        workspace = SimpleNamespace(config_path=self.workspace / "lyra_paths.json", applied_files=["Test.cpp"],
                                    to_dict=lambda: {"path": str(self.workspace)})
        self.agent._run_build = lambda *a, **k: {"executed": True, "passed": False, "status": "failed"}
        self.agent._write_report = lambda current: str(self.workspace / "report.md")
        self.agent._repair_failed_execution = lambda *a, **k: {
            "repair_count": 1, "patch_text": "repaired patch", "repaired_patch": "repair1.patch",
            "final_execution": {"build": {"executed": True, "passed": False, "status": "failed"}}}
        with patch("LyraTestAgent.tools.execution_workspace.prepare_execution_workspace", return_value=workspace), \
             patch("LyraTestAgent.tools.execution_workspace.mark_execution_workspace"), \
             patch("LyraTestAgent.tools.patch_guard.patch_guard", return_value={"status": "pass", "errors": []}):
            response = self.agent.approve_patch(record.id, execute_build=True, execute_test=True)
        self.assertNotEqual(response.task.status, STATE_PATCH_REVIEW_REQUIRED)
        self.assertNotEqual(response.task.status, "COMPLETED")
        self.assertFalse(record.human_review["patch_approved"])
        self.assertEqual(record.artifacts["patch"], "repair1.patch")

    def test_approval_reuses_successful_evidence_only_for_identical_patch(self):
        import hashlib

        record = AgentTaskRecord(id="repair-receipt", message="sensor", task_type="test_case_generation",
            target_platforms=["windows"], context={}, status=STATE_PATCH_REVIEW_REQUIRED,
            testspec={"test_name": "Sensor.Check"}, patch="repaired patch", patch_guard={"status": "pass", "errors": []},
            execution={"patch_sha256": hashlib.sha256(b"repaired patch").hexdigest(),
                       "build": {"executed": True, "passed": True},
                       "discovery": {"executed": True, "status": "found"},
                       "test": {"executed": True, "passed": True, "status": "passed"}})
        self.agent._records[record.id] = record
        self.agent._write_report = lambda current: str(self.workspace / "report.md")
        with patch("LyraTestAgent.tools.execution_workspace.prepare_execution_workspace") as prepare:
            response = self.agent.approve_patch(record.id)
        self.assertEqual(response.task.status, "COMPLETED")
        prepare.assert_not_called()
        record.status = STATE_PATCH_REVIEW_REQUIRED
        record.patch = "another patch"
        with patch("LyraTestAgent.tools.execution_workspace.prepare_execution_workspace",
                   side_effect=RuntimeError("new workspace required")):
            with self.assertRaisesRegex(RuntimeError, "new workspace required"):
                self.agent.approve_patch(record.id)

    def test_port_failure_does_not_send_unchanged_test_to_model_repair(self):
        log = self.workspace / "port-conflict.log"
        log.write_text("LogAutomationTest: Error: Condition failed\n" * 40
                       + "LogAutomationController: Display: Test Started. Name={Check} Path={Sensor.Check}\n"
                       + "LogHttpListener: Error: HttpListener unable to bind to 127.0.0.1:8090\n", encoding="utf8")
        record = AgentTaskRecord(id="port-failure", message="sensor", task_type="test_case_generation",
            target_platforms=["windows"], context={}, testspec={"test_name": "Sensor.Check"}, patch="unchanged",
            execution={"build": {"passed": True}, "test": {"executed": True, "passed": False, "log_path": str(log)}})
        with patch.object(self.agent, "_repair_execution_with_model") as model, \
             patch("LyraTestAgent.tools.repair_from_log.repair_patch_from_log") as rule:
            result = self.agent._repair_failed_execution(record, execute_test=True, max_rounds=3)
        model.assert_not_called()
        rule.assert_not_called()
        self.assertEqual(result["patch_text"], "unchanged")
        self.assertEqual(result["repair_count"], 0)
        self.assertEqual(result["rounds"][0]["route"], "execution_environment")

    def test_transient_build_state_recovers_to_patch_review_after_restart(self):
        record = AgentTaskRecord(
            id="recover-build",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows"],
            context={},
            status=STATE_BUILDING,
            patch="diff",
        )
        self.agent._store.save(record.id, record.updated_at, dict(record.__dict__))
        restored = AgentOrchestrator(
            workspace_root=self.workspace,
            state_db_path=self.workspace / "agent-state.sqlite3",
        )
        response = restored.get_task_response(record.id)
        self.assertEqual(response.task.status, STATE_PATCH_REVIEW_REQUIRED)
        self.assertEqual(response.task.result["workflow_trace"][-1]["name"], "recover_after_restart")

    def test_exploration_records_real_compile_probe_and_honors_budget(self):
        record = AgentTaskRecord(
            id="compile-probe-budget",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows"],
            context={},
            implementation_plan={
                "schema_version": 3,
                "status": "draft",
                "mode": "exploratory_implementation",
                "planning_status": "exploration_required",
                "exploration": {
                    "status": "active",
                    "budget": {"max_compile_probes": 1, "max_runtime_probes": 1},
                    "attempts": [],
                },
            },
            execution={
                "build": {"executed": True, "passed": False, "errors": ["compile failed"]},
                "test": {"executed": False},
            },
        )
        exhausted = self.agent._record_exploration_probe_results(record)
        self.assertEqual(exhausted, {"compile_probe"})
        attempts = record.implementation_plan["exploration"]["attempts"]
        self.assertEqual([item["status"] for item in attempts], ["rejected", "exhausted"])

    def test_recovered_approved_testspec_can_resume_with_fresh_llm_secret(self):
        record = AgentTaskRecord(
            id="resume-code-generation",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows"],
            context={"llm": {"provider": "qwen", "api_key": ""}},
            status=STATE_TESTSPEC_APPROVED,
            approved_testspec={"test_name": "Lyra.Resume"},
        )
        self.agent._records[record.id] = record
        with patch.object(self.agent, "_generate_patch_for_record", return_value="resumed") as generate:
            response = self.agent.regenerate_patch(
                record.id,
                "retry",
                {"provider": "qwen", "api_key": "fresh-runtime-key"},
            )
        self.assertEqual(response, "resumed")
        self.assertEqual(record.context["llm"]["api_key"], "fresh-runtime-key")
        generate.assert_called_once_with(record, "retry")

    def test_exploration_required_task_can_resume(self):
        record = AgentTaskRecord(
            id="resume-exploration",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=["windows"],
            context={"llm": {}},
            status=STATE_EXPLORATION_REQUIRED,
            approved_testspec={"test_name": "Lyra.Exploration"},
        )
        self.agent._records[record.id] = record
        with patch.object(self.agent, "_generate_patch_for_record", return_value="resumed") as generate:
            response = self.agent.regenerate_patch(
                record.id,
                "try another grounded path",
                {"provider": "qwen", "api_key": "fresh-runtime-key"},
            )
        self.assertEqual(response, "resumed")
        generate.assert_called_once_with(record, "try another grounded path")

    def test_persisted_task_redacts_llm_api_key(self):
        record = AgentTaskRecord(
            id="secret-redaction",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=[],
            context={"llm": {"api_key": "must-not-persist", "model": "mock"}},
        )
        self.agent._store.save(record.id, record.updated_at, self.agent._persistable_record(record))
        restored = AgentOrchestrator(
            workspace_root=self.workspace,
            state_db_path=self.workspace / "agent-state.sqlite3",
        )
        self.assertEqual(restored._records[record.id].context["llm"]["api_key"], "")
        self.assertEqual(restored._records[record.id].context["llm"]["model"], "mock")

    def test_failed_planner_reports_only_the_actual_failed_tool(self):
        record = AgentTaskRecord(
            id="truthful-tools",
            message="fixture",
            task_type="test_case_generation",
            target_platforms=[],
            context={},
            status=STATE_FAILED,
        )
        for name in ("retrieve_similar_tests", "search_related_sources", "build_planner_context"):
            self.agent._trace_step(record, name, "completed", name)
        self.agent._trace_step(record, "failed", "failed", "planner schema invalid")

        response = self.agent._response(
            record,
            "planner schema invalid",
            self.agent._tool_calls("failed", until="generate_testspec"),
        )

        self.assertEqual(
            [call["status"] for call in response.tool_calls],
            ["completed", "completed", "completed", "failed"],
        )

    def _create_review_task(self):
        self.agent._generate_testspec_for_record = self._fake_generate_testspec_for_record
        return self.agent.run(
            AgentTaskRequest(
                message="Generate an Android and Windows fire weapon smoke test",
                target_platforms=["android", "windows"],
            )
        )

    def _fake_generate_testspec_for_record(self, record, user_feedback):
        record.testspec = self.agent._normalize_testspec(
            {
                "test_name": "Lyra.Weapon.FireDamage",
                "target_behavior": "Verify fire weapon damage.",
                "arrange": ["Spawn shooter and target."],
                "act": ["Fire weapon."],
                "assert": ["Target health is reduced."],
                "source_dependencies": ["ShooterTestsRuntime"],
                "similar_tests": ["fixture.fire"],
                "related_source_files": ["Source/LyraGame/Weapons/LyraWeaponInstance.cpp"],
            }
        )
        record.grounding = {
            "similar_tests": [{"id": "fixture.fire"}],
            "related_sources": [{"path": "Source/LyraGame/Weapons/LyraWeaponInstance.cpp"}],
        }
        record.status = STATE_TESTSPEC_REVIEW_REQUIRED
        record.summary = "测试规格已生成，需要人工审查后才能生成代码。"
        record.updated_at = self.agent._now()
        return self.agent._response(
            record,
            record.summary,
            self.agent._tool_calls("completed", until="generate_testspec"),
        )

    def _fake_generate_patch_for_record(self, record, user_feedback):
        record.status = STATE_PATCH_REVIEW_REQUIRED
        record.patch = "diff --git a/Generated/Test.cpp b/Generated/Test.cpp\n"
        record.patch_guard = {"status": "pass", "warnings": []}
        record.modified_files = ["Generated/Test.cpp"]
        record.summary = "CQTest 代码补丁已生成，写入文件前需要审查 PatchGuard 结果。"
        record.updated_at = self.agent._now()
        return self.agent._response(
            record,
            record.summary,
            self.agent._tool_calls("completed"),
        )


if __name__ == "__main__":
    unittest.main()
