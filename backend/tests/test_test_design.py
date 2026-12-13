from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.database import Database
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue
from app.services.execution_queue import ExecutionCancelled, ExecutionContext
from app.services.test_design.orchestrator import TestDesignOrchestrator as DesignOrchestrator
from app.services.test_design.automation_router import AutomationRouter
from app.services.test_design.llm_gateway import TestDesignLlmGateway
from app.services.test_design.question_policy import RequirementQuestionPolicy
from app.services.test_design.semantic_compiler import RequirementSemanticCompiler
from app.services.test_design.simple_plan import simple_requirement_plan
from app.services.test_design.testspec_adapter import TestSpecAdapter
from app.services.test_design.schemas import (
    AutomationDecision,
    AutomationTaskCreate,
    GameTestCase,
    GenerationPolicy,
    LogicalUnit,
    RequirementBlock,
    ConfirmationQuestion,
    RequirementReview,
    TestKnowledgeContext as KnowledgeContext,
    TestKnowledgeEvidence as KnowledgeEvidence,
    TestDesignJobCreate as DesignJobCreate,
    TestDesignCaseUpdate as DesignCaseUpdate,
    UnitPlan,
)
from app.services.test_design.validators import validate_block_ranges, validate_cases, validate_unit_plan
from app.services.test_design.schemas import BlockRange
from app.services.agent.orchestrator import AgentOrchestrator as LyraAgentOrchestrator
from LyraTestAgent.tools.testspec import TestSpec as AgentTestSpec
from LyraTestAgent.tools.requirement_contract import compile_requirement_contracts


class FixtureGateway:
    def review_requirement(self, **kwargs):
        return {
            "facts": [
                {
                    "fact_id": "ignored",
                    "text": "玩家可拾取并装备武器",
                    "source_document_id": "ignored",
                    "source_span": {"start_line": 1, "end_line": 2},
                    "source_type": "original",
                    "status": "confirmed",
                    "tags": ["weapon"],
                }
            ],
            "questions": [],
            "warnings": [],
        }

    def build_blocks(self, **kwargs):
        return {
            "blocks": [
                {"type": "FLOW", "title": "拾取装备", "start_line": 1, "end_line": 2, "fact_ids": ["RF-001"]},
                {"type": "RULE", "title": "开火扣弹", "start_line": 3, "end_line": 4, "fact_ids": []},
            ]
        }

    def build_units(self, **kwargs):
        return {
            "block_roles": {"B-001": "primary", "B-002": "primary"},
            "lus": [
                {
                    "unit_id": "pickup",
                    "unit_type": "LU",
                    "title": "拾取并装备",
                    "summary": "验证拾取与装备状态",
                    "primary_block_ids": ["B-001"],
                    "support_block_ids": [],
                    "risk_tags": ["state_transition"],
                    "test_focus": ["主路径"],
                    "excluded_focus": [],
                },
                {
                    "unit_id": "fire",
                    "unit_type": "LU",
                    "title": "开火扣弹",
                    "summary": "验证开火后的弹药变化",
                    "primary_block_ids": ["B-002"],
                    "support_block_ids": [],
                    "risk_tags": ["inventory_consistency"],
                    "test_focus": ["主路径"],
                    "excluded_focus": [],
                },
            ],
            "ilus": [
                {
                    "unit_id": "flow",
                    "unit_type": "ILU",
                    "title": "拾取装备开火闭环",
                    "covered_lu_ids": ["pickup", "fire"],
                    "evidence_block_ids": ["B-001", "B-002"],
                    "support_block_ids": [],
                    "flow_goal": "验证武器实例从拾取到开火的状态传递",
                    "flow_outline": ["拾取并装备", "使用当前武器开火"],
                    "handoffs": [
                        {
                            "from_lu_id": "pickup",
                            "to_lu_id": "fire",
                            "artifact": "weapon_instance",
                            "expected_invariant": "装备实例与开火实例一致",
                        }
                    ],
                    "excluded_atomic_focus": [],
                }
            ],
            "warnings": [],
        }

    def generate_cases(self, **kwargs):
        unit = kwargs["unit"]
        blocks = kwargs["blocks"]
        block_ids = [block.block_id for block in blocks]
        is_ilu = unit.unit_type == "ILU"
        semantic = kwargs.get("semantic_requirement")
        steps = [
            {
                "step_id": "STEP-1",
                "action": "执行前序动作",
                "expected": ["记录到需求声明的中间状态"],
                "evidence_refs": [block_ids[0]],
            }
        ]
        if is_ilu:
            steps.append(
                {
                    "step_id": "STEP-2",
                    "action": "执行后序动作",
                    "expected": ["前序对象被后序动作消费"],
                    "evidence_refs": [block_ids[-1]],
                }
            )
        derived_oracles = []
        derived_preconditions = []
        for derived in semantic.derived_oracles if semantic is not None else []:
            owner = next((
                block for block in blocks
                if block.block_id in (unit.primary_block_ids if not is_ilu else unit.evidence_block_ids)
                and any(block.start_line <= line <= block.end_line for line in derived.source_lines)
            ), None)
            if owner is None:
                continue
            derived_oracles.append({
                "oracle_id": f"O-DERIVED-{len(derived_oracles) + 1}",
                "subject": derived.subject, "operator": derived.operator,
                "expected": derived.expected if derived.expected is not None else derived.baseline,
                "checkpoint_after": steps[-1]["step_id"], "evidence_refs": [owner.block_id],
            })
            if derived.condition:
                derived_preconditions.append({
                    "id": f"P-DERIVED-{len(derived_preconditions) + 1}",
                    "text": derived.condition, "evidence_refs": [owner.block_id],
                })
        return {
            "cases": [
                {
                    "schema_version": 1,
                    "case_id": "temporary",
                    "source_unit_id": unit.unit_id,
                    "title": unit.title + "测试",
                    "objective": unit.summary if hasattr(unit, "summary") else unit.flow_goal,
                    "requirement_refs": [{"block_id": value, "fact_ids": []} for value in block_ids],
                    "preconditions": derived_preconditions,
                    "steps": steps,
                    "oracles": [
                        {
                            "oracle_id": "ORACLE-1",
                            "subject": "weapon.state",
                            "operator": "equals",
                            "expected": "requirement_expected_state",
                            "checkpoint_after": steps[-1]["step_id"],
                            "evidence_refs": [block_ids[-1]],
                        }
                    ] + derived_oracles,
                    "priority": "P1",
                    "case_type": "integration" if is_ilu else "functional",
                    "target_platforms": kwargs["target_platforms"],
                    "environment": {
                        "map_name": "",
                        "experience": "",
                        "game_feature_plugins": [],
                        "net_mode": "standalone",
                        "client_count": 1,
                        "authority_expectation": "client",
                    },
                    "test_data": [],
                    "cleanup": [],
                    "automation": {
                        "eligibility": "eligible",
                        "recommended_runner": "cqtest",
                        "confidence": 0.7,
                    "required_capabilities": ["state_oracle", "input_action", "component_fixture"],
                        "missing_capabilities": [],
                        "reason": "有步骤和状态 oracle",
                    },
                    "review_status": "draft",
                    "version": 1,
                }
            ]
        }

    def review_cases(self, **kwargs):
        return {"issues": [], "summary": "fixture review passed"}


class StaticKnowledgeService:
    def retrieve(self, requirement_text, **kwargs):
        return KnowledgeContext(
            query=requirement_text,
            evidence=[
                KnowledgeEvidence(
                    evidence_id="TK-001",
                    source_case_id="legacy-fire-case",
                    source_name="B_Test_AgentGeneratedFireWeapon_ConsumesAmmo",
                    run_filter="B_Test_AgentGeneratedFireWeapon_ConsumesAmmo",
                    confidence=0.92,
                    semantic_terms=["weapon_fire", "ammo"],
                    setup_patterns=["HasWeaponAndAmmo", "IsPlayerReadyForInput"],
                    action_patterns=["FireForSeconds"],
                    oracle_patterns=["GetMagazineAmmo() < StartingMagazineAmmo"],
                )
            ],
        )


class OverQuestioningGateway(FixtureGateway):
    def review_requirement(self, **kwargs):
        return {
            "facts": [{"text": "玩家使用当前装备武器开火", "source_span": {"start_line": 2, "end_line": 2}}],
            "questions": [
                {
                    "question": "判定开火成功需要满足哪些条件？",
                    "reason": "否则无法确定测试执行条件",
                    "related_lines": [2, 3],
                    "blocking": True,
                },
                {
                    "question": "每次开火成功后，当前武器弹药应减少多少？",
                    "reason": "否则无法确定弹药数值断言",
                    "related_lines": [3],
                    "blocking": True,
                },
            ],
            "warnings": [],
        }

    def build_blocks(self, **kwargs):
        return {"blocks": [{"type": "FLOW", "title": "装备开火扣弹", "start_line": 1, "end_line": 3, "fact_ids": ["RF-001"]}]}

    def build_units(self, **kwargs):
        return {
            "block_roles": {"B-001": "primary"},
            "lus": [{
                "unit_id": "fire",
                "unit_type": "LU",
                "title": "装备武器开火",
                "summary": "验证当前武器开火后弹药减少",
                "primary_block_ids": ["B-001"],
                "support_block_ids": [],
                "risk_tags": [],
                "test_focus": ["弹药关系断言"],
                "excluded_focus": [],
            }],
            "ilus": [],
            "warnings": [],
        }


class FakeAgentOrchestrator:
    def __init__(self):
        self.imported = None

    def import_testspec(self, request, testspec):
        self.imported = (request, testspec)
        return SimpleNamespace(task=SimpleNamespace(id="agent-child-001"), model_dump=lambda: {"task": {"id": "agent-child-001"}})

    def get_task_response(self, task_id):
        return None


class TestDesignTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict("os.environ", {"LYRA_WORKER_TOKEN": "test-design-shared-worker-token-32-characters"})
        environment.start()
        self.addCleanup(environment.stop)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database.for_sqlite(Path(self.temp_dir.name) / "test-design.sqlite3")
        self.agent = FakeAgentOrchestrator()
        self.service = DesignOrchestrator(
            database=self.database,
            agent_orchestrator=self.agent,
            llm_gateway=FixtureGateway(),
            knowledge_service=StaticKnowledgeService(),
        )

    def tearDown(self):
        self.service.close()
        self.database.engine.dispose()
        self.temp_dir.cleanup()

    def test_block_validator_fails_closed_on_gap_and_overlap(self):
        report = validate_block_ranges(
            [
                BlockRange(type="RULE", title="a", start_line=1, end_line=2),
                BlockRange(type="RULE", title="b", start_line=2, end_line=3),
                BlockRange(type="RULE", title="c", start_line=5, end_line=5),
            ],
            5,
        )
        self.assertFalse(report.valid)
        self.assertTrue(any("重叠" in error for error in report.errors))
        self.assertTrue(any("遗漏" in error for error in report.errors))

    def test_custom_token_budget_is_stored_for_design_job(self):
        job = self.service.create_job(DesignJobCreate(
            title="budget", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            generation_policy=GenerationPolicy(token_budget=12000), llm={"provider": "fixture"},
        ))
        terminal = self._wait(job.id)
        self.assertEqual(terminal["generation_policy"]["token_budget"], 12000)
        self.assertEqual(terminal["result"]["llm_usage"]["limit"], 12000)
        self.assertTrue(any(item["status"] == "validated" for item in terminal["checkpoints"]))

    def test_atomic_requirement_uses_model_block_and_unit_planners(self):
        calls = []
        class AtomicGateway(FixtureGateway):
            def review_requirement(self, **kwargs):
                return {"facts": [{"text": kwargs["content"], "source_span": {"start_line": 1, "end_line": 1}}], "questions": []}

            def build_blocks(self, **kwargs):
                calls.append("blocks")
                return OverQuestioningGateway().build_blocks(**kwargs)

            def build_units(self, **kwargs):
                calls.append("units")
                return OverQuestioningGateway().build_units(**kwargs)

        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=AtomicGateway(), knowledge_service=StaticKnowledgeService(),
        )
        job = service.create_job(DesignJobCreate(
            title="atomic", content="玩家初始装备武器。\n玩家使用当前装备武器开火。\n开火成功后，当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        terminal = self._wait(job.id, service=service)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
        self.assertEqual(len(service.cases(job.id)), 1)
        for step in ("blocks", "units"):
            checkpoint = next(item for item in terminal["checkpoints"] if item["step_name"] == step)
            self.assertEqual(checkpoint["payload"]["planning_mode"], "model")
        self.assertEqual(calls, ["blocks", "units"])
        self.assertEqual(terminal["result"]["interpretation_mode"], "model_first_domain_v2")

    def test_model_reads_negation_and_paraphrase_without_the_legacy_parser(self):
        seen = []
        class SourceGateway(OverQuestioningGateway):
            def review_requirement(self, **kwargs):
                seen.append(("review", kwargs["content"]))
                self_test.assertNotIn("semantic_requirement", kwargs)
                return {"facts": [{"text": kwargs["content"], "source_span": {"start_line": 1, "end_line": 1}}], "questions": []}

            def build_blocks(self, **kwargs):
                seen.append(("blocks", kwargs["content"]))
                return {"blocks": [{"type": "RULE", "title": "验证产品规则", "start_line": 1, "end_line": 1, "fact_ids": ["RF-001"]}]}

            def generate_cases(self, **kwargs):
                self_test.assertNotIn("semantic_requirement", kwargs)
                batch = super().generate_cases(**kwargs)
                # A controlled writer result tests routing/validation, not LLM quality.
                batch["cases"][0]["steps"][0]["action"] = "尝试开火"
                batch["cases"][0]["oracles"][0].update(subject="生成子弹", operator="equals", expected=False)
                return batch

        self_test = self
        for content in ("空弹时不能开火", "射击以后，弹匣里的子弹会变少", "人物腾空五回，再压低身形"):
            with self.subTest(content=content):
                compiler = SimpleNamespace(compile=lambda _: self.fail("legacy parser must not run"))
                service = DesignOrchestrator(database=self.database, agent_orchestrator=self.agent,
                                             llm_gateway=SourceGateway(), knowledge_service=StaticKnowledgeService(),
                                             semantic_compiler=compiler)
                job = service.create_job(DesignJobCreate(title="model first", content=content, llm={"provider": "fixture"}))
                terminal = self._wait(job.id, service=service)
                self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
                self.assertEqual(terminal["result"]["semantic_requirement"]["forbidden_behaviors"], [])
                case_value = service.cases(job.id)[0]["case"]
                self.assertEqual(case_value["forbidden_behaviors"], [])
                # Editing must not resurrect a persisted, incorrect legacy label either.
                service.store.update_job(job.id, result={**terminal["result"], "semantic_requirement": {
                    "forbidden_behaviors": ["不能开火"], "ordered_actions": [], "derived_oracles": []}})
                updated = service.update_case(case_value["case_id"], DesignCaseUpdate(
                    case=GameTestCase.model_validate(case_value), reason="验证旧解析标签不会限制编辑"))
                self.assertEqual(updated["case"]["forbidden_behaviors"], [])
                service.close()
                self.assertIn(("review", content), seen)
                self.assertIn(("blocks", content), seen)

    def test_reviewer_repairs_one_case_then_reviews_saved_version(self):
        class RepairGateway(FixtureGateway):
            def review_cases(self, **kwargs):
                target = kwargs["cases"][0]
                if target.title.endswith("已修复"):
                    return {"issues": [], "summary": "passed"}
                return {"issues": [{
                    "issue_id": "RI-001", "case_id": target.case_id, "issue_type": "weak_oracle",
                    "severity": "warning", "message": "oracle must be clarified", "evidence_refs": ["B-001"],
                }], "summary": "repair"}

            def repair_case(self, **kwargs):
                case = kwargs["case"].model_dump()
                case["title"] += "已修复"
                return {"case": case}

        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=RepairGateway(), knowledge_service=StaticKnowledgeService(),
        )
        job = service.create_job(DesignJobCreate(
            title="repair", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        terminal = self._wait(job.id, service=service)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
        self.assertEqual(terminal["result"]["review"]["issues"], [])
        self.assertEqual(terminal["result"]["review_repairs"][0]["status"], "saved")
        cases = service.cases(job.id)
        self.assertEqual(sum(item["case"]["version"] == 2 for item in cases), 1)
        self.assertEqual(sum(item["case"]["version"] == 1 for item in cases), 2)
        self.assertTrue(all(item["case"]["review_status"] == "ai_reviewed" for item in cases))

    def test_invalid_reviewer_repair_preserves_original_draft(self):
        class InvalidRepairGateway(FixtureGateway):
            def review_cases(self, **kwargs):
                return {"issues": [{
                    "issue_id": "RI-001", "case_id": kwargs["cases"][0].case_id,
                    "issue_type": "weak_oracle", "severity": "error", "message": "weak",
                    "evidence_refs": ["B-001"],
                }]}

            def repair_case(self, **kwargs):
                case = kwargs["case"].model_dump()
                case["oracles"][0]["evidence_refs"] = ["UNKNOWN-BLOCK"]
                return {"case": case}

        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=InvalidRepairGateway(), knowledge_service=StaticKnowledgeService(),
        )
        job = service.create_job(DesignJobCreate(
            title="invalid-repair", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        terminal = self._wait(job.id, service=service)
        self.assertEqual(terminal["result"]["review_repairs"][0]["status"], "rejected")
        self.assertTrue(any(item["case"]["review_status"] == "needs_revision" for item in service.cases(job.id)))
        self.assertTrue(all(item["case"]["version"] == 1 for item in service.cases(job.id)))

    def test_stale_case_edit_cannot_overwrite_reviewer_repair(self):
        job = self.service.create_job(DesignJobCreate(
            title="version", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        self._wait(job.id)
        original = GameTestCase.model_validate(self.service.cases(job.id)[0]["case"])
        self.service.update_case(original.case_id, DesignCaseUpdate(case=original, reason="first edit"))
        with self.assertRaisesRegex(ValueError, "版本已变化"):
            self.service.update_case(original.case_id, DesignCaseUpdate(case=original, reason="stale edit"))

    def test_expired_task_deadline_rejects_next_stage_and_model_call(self):
        from app.services.test_design.orchestrator import DeadlineExceededError

        self.service._deadlines["expired"] = time.monotonic() - 1
        with patch.object(self.service.store, "cancel_requested", return_value=False):
            with self.assertRaises(DeadlineExceededError):
                self.service._check_cancel("expired")
        with patch("app.services.test_design.llm_gateway.chat_json") as chat:
            with self.assertRaisesRegex(TimeoutError, "最大运行时长"):
                TestDesignLlmGateway()._call(
                    role="deadline_probe", config={"provider": "fixture", "_deadline_monotonic": time.monotonic() - 1},
                    system_prompt="reply with JSON", payload={}, temperature=0.0,
                )
            chat.assert_not_called()

    def test_primary_owner_can_be_supporting_evidence_for_other_unit(self):
        blocks = [
            RequirementBlock(block_id=f"B-{index:03d}", document_version_id="v1", type="RULE",
                             title="rule", start_line=index, end_line=index, text="rule", text_digest="digest")
            for index in (1, 2)
        ]
        plan = UnitPlan.model_validate({
            "block_roles": {"B-001": "primary", "B-002": "primary"},
            "lus": [
                {"unit_id": "LU-001", "title": "one", "summary": "one", "primary_block_ids": ["B-001"]},
                {"unit_id": "LU-002", "title": "two", "summary": "two", "primary_block_ids": ["B-002"],
                 "support_block_ids": ["B-001"]},
            ],
        })
        self.assertTrue(validate_unit_plan(plan, blocks).valid)

    def test_writer_cannot_assign_approval_or_version(self):
        unit = LogicalUnit(unit_id="LU-001", title="unit", summary="unit", primary_block_ids=["B-001"])
        block = RequirementBlock(
            block_id="B-001", document_version_id="v1", type="RULE", title="rule",
            start_line=1, end_line=1, text="state changes", text_digest="digest",
        )
        generated = FixtureGateway().generate_cases(unit=unit, blocks=[block], target_platforms=["windows"])
        generated["cases"][0].update({
            "case_id": "forged", "review_status": "human_approved", "version": 99,
            "target_platforms": ["android"],
        })
        generated["cases"][0]["automation"].update({
            "eligibility": "eligible", "recommended_runner": "manual",
        })
        generated["cases"][0]["oracles"][0].update({"operator": "equals_baseline", "expected": None})
        with patch("app.services.test_design.llm_gateway.chat_json", return_value=generated):
            response = TestDesignLlmGateway().generate_cases(
                unit=unit, blocks=[block], target_platforms=["windows"], strategy="single",
                specialist="functional", config={"provider": "fixture"},
            )
        case = response["cases"][0]
        self.assertEqual((case["case_id"], case["review_status"], case["version"]), ("TEMP-001", "draft", 1))
        self.assertEqual(case["target_platforms"], ["windows"])
        self.assertEqual(case["automation"]["eligibility"], "manual")
        self.assertEqual(case["automation"]["recommended_runner"], "manual")
        self.assertEqual(case["oracles"][0]["expected"], "weapon.state@before_action")

    def test_semantic_compiler_turns_decrease_into_relational_oracle(self):
        semantic = RequirementSemanticCompiler().compile(
            "玩家初始装备武器。\n玩家使用当前装备武器开火。\n开火成功后，当前武器弹药减少。"
        )
        self.assertEqual(semantic.preconditions, ["玩家初始装备武器"])
        self.assertIn("玩家使用当前装备武器开火", semantic.actions)
        self.assertEqual(len(semantic.derived_oracles), 1)
        oracle = semantic.derived_oracles[0]
        self.assertEqual(oracle.subject, "当前武器弹药")
        self.assertEqual(oracle.operator, "less_than_baseline")
        self.assertEqual(oracle.baseline, "当前武器弹药@before_action")

    def test_adapter_preserves_oracle_identity_and_checkpoint(self):
        case = GameTestCase.model_validate({
            "case_id": "GTC-typed", "source_unit_id": "LU-001", "title": "换弹",
            "objective": "验证换弹后弹匣", "requirement_refs": [{"block_id": "B-001"}],
            "steps": [
                {"step_id": "S1", "action": "装备武器", "expected": ["装备成功"], "evidence_refs": ["B-001"]},
                {"step_id": "S2", "action": "执行换弹", "repeat": 2, "expected": [], "evidence_refs": ["B-001"]},
            ],
            "oracles": [{"oracle_id": "O1", "subject": "弹匣数量", "operator": "equals",
                         "expected": 30, "checkpoint_after": "S2", "evidence_refs": ["B-001"]}],
            "forbidden_behaviors": ["不得直接改写弹药"], "review_status": "human_approved",
        })
        decision = AutomationDecision(case_id=case.case_id, decision="cqtest", confidence=0.5, required_capabilities=["weapon"])
        imported = TestSpecAdapter().adapt(case, decision)
        spec = AgentTestSpec.from_dict(imported)
        contracts = compile_requirement_contracts(spec)
        oracle = next(item for item in contracts if item.source_id == "O1")
        action = next(item for item in contracts if item.source_id == "S2")
        self.assertEqual((oracle.operator, oracle.expected, oracle.checkpoint_after), ("equals", 30, "ACT-2"))
        self.assertNotIn("count", oracle.constraints)
        self.assertEqual(action.constraints["count"], 2)
        self.assertEqual(oracle.requirement_refs, ["B-001"])
        self.assertEqual(spec.forbidden_behaviors, ["不得直接改写弹药"])

    def test_semantic_compiler_keeps_order_repetition_and_forbidden_separate(self):
        semantic = RequirementSemanticCompiler().compile(
            "玩家已装备武器后先跳跃两次，再成功开火。\n不得直接修改弹药值代替开火。"
        )
        self.assertEqual([item.repeat for item in semantic.ordered_actions], [2, 1])
        self.assertEqual([item.order for item in semantic.ordered_actions], [1, 2])
        self.assertIn("玩家已装备武器", semantic.preconditions)
        self.assertEqual(semantic.forbidden_behaviors, ["不得直接修改弹药值代替开火"])
        self.assertNotIn("不得直接修改弹药值代替开火", semantic.actions)

    def test_compact_ordered_requirement_skips_model_planning(self):
        content = "玩家先跳跃两次，再成功开火。验证两次跳跃均发生，开火后弹匣弹药减少。"
        semantic = RequirementSemanticCompiler().compile(content)
        plan = simple_requirement_plan(content, RequirementReview(), semantic)
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(len(plan[0].blocks), 1)
        self.assertEqual(plan[1].lus[0].primary_block_ids, ["B-001"])
        self.assertEqual([item.repeat for item in semantic.ordered_actions], [2, 1])

    def test_ordered_action_validation_and_compiled_repeat_contract(self):
        content = "玩家先跳跃两次，再成功开火。"
        semantic = RequirementSemanticCompiler().compile(content)
        block = RequirementBlock(
            block_id="B-001", document_version_id="v1", type="RULE", title="跳跃后开火",
            start_line=1, end_line=1, text=content, text_digest="digest",
        )
        unit = LogicalUnit(
            unit_id="LU-001", title="跳跃后开火", summary=content, primary_block_ids=["B-001"],
        )
        case = GameTestCase.model_validate({
            "case_id": "GTC-order", "source_unit_id": "LU-001", "title": "跳跃后开火",
            "objective": content, "requirement_refs": [{"block_id": "B-001"}],
            "steps": [
                {"step_id": "S1", "action": "跳跃", "repeat": 2, "source_action_order": 1,
                 "expected": ["每次跳跃均发生"], "evidence_refs": ["B-001"]},
                {"step_id": "S2", "action": "开火", "source_action_order": 2,
                 "expected": ["开火成功"], "evidence_refs": ["B-001"]},
            ],
            "review_status": "human_approved",
        })
        self.assertTrue(validate_cases([case], unit, [block], ordered_actions=semantic.ordered_actions).valid)
        imported = TestSpecAdapter().adapt(
            case, AutomationDecision(case_id=case.case_id, decision="cqtest", confidence=0.5),
        )
        contracts = compile_requirement_contracts(AgentTestSpec.from_dict(imported))
        actions = [item for item in contracts if item.phase == "act"]
        self.assertEqual(
            [(item.constraints["source_action_order"], item.constraints["count"]) for item in actions],
            [(1, 2), (2, 1)],
        )
        variants = [
            ([case.steps[0].model_copy(update={"source_action_order": None}), case.steps[1]], "丢失有序动作"),
            ([case.steps[0].model_copy(update={"repeat": 1}), case.steps[1]], "repeat 应为 2"),
            (list(reversed(case.steps)), "步骤顺序"),
            ([case.steps[0], case.steps[1].model_copy(update={"source_action_order": 1})], "重复使用"),
        ]
        for steps, message in variants:
            with self.subTest(message=message):
                report = validate_cases(
                    [case.model_copy(update={"steps": steps})], unit, [block],
                    ordered_actions=semantic.ordered_actions,
                )
                self.assertFalse(report.valid)
                self.assertTrue(any(message in error for error in report.errors), report.errors)

    def test_compound_number_rule_maps_each_subject_to_its_oracle(self):
        semantic = RequirementSemanticCompiler().compile("弹匣 10、备用 50 时换弹后各为 30。")
        self.assertEqual(semantic.preconditions, ["弹匣为10", "备用为50"])
        self.assertEqual(semantic.actions, ["换弹"])
        self.assertEqual([(item.subject, item.operator, item.expected) for item in semantic.derived_oracles], [
            ("弹匣", "equals", "30"), ("备用", "equals", "30"),
        ])
        self.assertFalse(semantic.unsupported_clauses)
        self.assertIsNotNone(simple_requirement_plan("弹匣 10、备用 50 时换弹后各为 30。", RequirementReview(), semantic))

    def test_ambiguous_compound_number_rule_stays_unsupported(self):
        semantic = RequirementSemanticCompiler().compile("弹匣 10、备用 50 时换弹后一个为 30。")
        self.assertFalse(semantic.derived_oracles)
        self.assertTrue(semantic.unsupported_clauses)

    def test_conditional_inability_is_a_precondition_not_a_forbidden_action(self):
        semantic = RequirementSemanticCompiler().compile("不能开火时显示提示。")
        self.assertEqual(semantic.preconditions, ["不能开火"])
        self.assertEqual(semantic.actions, [])
        self.assertEqual(semantic.forbidden_behaviors, [])
        self.assertEqual((semantic.derived_oracles[0].subject, semantic.derived_oracles[0].expected), ("提示", "显示"))
        self.assertEqual(semantic.derived_oracles[0].condition, "不能开火")
        conditional_state = RequirementSemanticCompiler().compile("不能开火时弹药不变。")
        self.assertEqual(conditional_state.derived_oracles[0].subject, "弹药")
        self.assertEqual(conditional_state.derived_oracles[0].operator, "equals_baseline")
        uncertain = RequirementSemanticCompiler().compile("不能开火时应给出合理反馈。")
        self.assertFalse(uncertain.forbidden_behaviors)
        self.assertTrue(uncertain.unsupported_clauses)

    def test_semantic_regression_matrix_keeps_condition_rule_and_uncertainty_distinct(self):
        scenarios = [
            ("不能开火时显示提示。", "conditional", [("提示", "equals", "显示")]),
            ("如果不能开火，则显示提示。", "conditional", [("提示", "equals", "显示")]),
            ("不允许开火时弹出提示。", "conditional", [("提示", "equals", "弹出")]),
            ("无法换弹时弹匣保持不变。", "conditional", [("弹匣", "equals_baseline", None)]),
            ("不得直接修改弹药值代替开火。", "forbidden", []),
            ("弹匣 10、备用 50 时换弹后各为 30。", "numeric", [("弹匣", "equals", "30"), ("备用", "equals", "30")]),
            ("弹匣为10、备用为50时，换弹后弹匣为30、备用为30。", "numeric", [("弹匣", "equals", "30"), ("备用", "equals", "30")]),
            ("弹匣 10、备用 50 时换弹后一个为 30。", "unsupported", []),
        ]
        for content, kind, expected_oracles in scenarios:
            with self.subTest(content=content):
                semantic = RequirementSemanticCompiler().compile(content)
                self.assertEqual(
                    [(item.subject, item.operator, item.expected) for item in semantic.derived_oracles],
                    expected_oracles,
                )
                if kind == "conditional":
                    self.assertTrue(semantic.preconditions)
                    self.assertFalse(semantic.forbidden_behaviors)
                    self.assertFalse(semantic.actions)
                elif kind == "forbidden":
                    self.assertTrue(semantic.forbidden_behaviors)
                    self.assertFalse(semantic.derived_oracles)
                elif kind == "numeric":
                    self.assertEqual(semantic.actions, ["换弹"])
                    self.assertFalse(semantic.unsupported_clauses)
                else:
                    self.assertTrue(semantic.unsupported_clauses)
                    self.assertFalse(semantic.forbidden_behaviors)

    def test_compiled_result_requires_matching_case_oracle_and_condition(self):
        content = "不能开火时显示提示。\n弹匣 10、备用 50 时换弹后各为 30。"
        semantic = RequirementSemanticCompiler().compile(content)
        block = RequirementBlock(
            block_id="B-001", document_version_id="v1", type="RULE", title="状态与换弹",
            start_line=1, end_line=2, text=content, text_digest="digest",
        )
        unit = LogicalUnit(
            unit_id="LU-001", title="状态与换弹", summary=content, primary_block_ids=["B-001"],
        )
        case = GameTestCase.model_validate({
            "case_id": "GTC-compound", "source_unit_id": "LU-001", "title": "状态与换弹",
            "objective": content, "requirement_refs": [{"block_id": "B-001"}],
            "preconditions": [{"id": "P1", "text": "不能开火", "evidence_refs": ["B-001"]}],
            "steps": [{"step_id": "S1", "action": "换弹", "evidence_refs": ["B-001"]}],
            "oracles": [
                {"oracle_id": "O1", "subject": "提示", "operator": "equals", "expected": "显示",
                 "checkpoint_after": "S1", "evidence_refs": ["B-001"]},
                {"oracle_id": "O2", "subject": "弹匣", "operator": "equals", "expected": 30,
                 "checkpoint_after": "S1", "evidence_refs": ["B-001"]},
                {"oracle_id": "O3", "subject": "备用", "operator": "equals", "expected": 30,
                 "checkpoint_after": "S1", "evidence_refs": ["B-001"]},
            ],
        })
        report = validate_cases([case], unit, [block], derived_oracles=semantic.derived_oracles)
        self.assertTrue(report.valid, report.errors)

        missing_result = case.model_copy(update={"oracles": case.oracles[:2]})
        report = validate_cases([missing_result], unit, [block], derived_oracles=semantic.derived_oracles)
        self.assertTrue(any("备用" in error and "未被" in error for error in report.errors), report.errors)

        missing_condition = case.model_copy(update={"preconditions": []})
        report = validate_cases([missing_condition], unit, [block], derived_oracles=semantic.derived_oracles)
        self.assertTrue(any("缺少条件前置" in error for error in report.errors), report.errors)

        wrong_evidence = case.model_copy(update={
            "oracles": [case.oracles[0].model_copy(update={"evidence_refs": ["OTHER"]}), *case.oracles[1:]],
        })
        report = validate_cases([wrong_evidence], unit, [block], derived_oracles=semantic.derived_oracles)
        self.assertTrue(any("提示" in error and "未被" in error for error in report.errors), report.errors)

    def test_question_policy_only_blocks_product_decisions(self):
        semantic = RequirementSemanticCompiler().compile(
            "玩家使用当前装备武器开火。\n开火成功后，当前武器弹药减少。"
        )
        review = RequirementReview(
            questions=[
                ConfirmationQuestion(
                    question_id="Q-001",
                    question="判定开火成功需要满足哪些条件？",
                    related_lines=[1, 2],
                ),
                ConfirmationQuestion(
                    question_id="Q-002",
                    question="每次开火成功后，当前武器弹药应减少多少？",
                    related_lines=[2],
                ),
                ConfirmationQuestion(
                    question_id="Q-003",
                    question="弹药为 0 时是否允许开火？",
                    gap_type="product_decision",
                ),
            ]
        )
        resolved = RequirementQuestionPolicy().resolve(
            review, semantic, StaticKnowledgeService().retrieve("开火弹药")
        )
        self.assertEqual([item.blocking for item in resolved.questions], [False, False, True])
        self.assertEqual(
            [item.disposition for item in resolved.resolutions],
            ["AUTO_RESOLVED_DERIVED", "AUTO_RESOLVED_DERIVED", "BLOCKING_PRODUCT_DECISION"],
        )

    def test_automation_router_maps_natural_language_capabilities_to_testir(self):
        case = GameTestCase.model_validate({
            "case_id": "GTC-route-001",
            "source_unit_id": "LU-001",
            "title": "开火扣弹",
            "objective": "验证开火后弹药减少",
            "requirement_refs": [{"block_id": "B-001"}],
            "steps": [{"step_id": "S1", "action": "触发当前装备武器开火", "evidence_refs": ["B-001"]}],
            "oracles": [{
                "oracle_id": "O1",
                "subject": "当前武器弹药",
                "operator": "less_than_baseline",
                "expected": "开火前弹药",
                "checkpoint_after": "S1",
                "evidence_refs": ["B-001"],
            }],
            "automation": {
                "eligibility": "partial",
                "recommended_runner": "manual",
                "required_capabilities": [
                    "使玩家出生", "确认开火成功", "触发当前装备武器开火",
                    "识别玩家当前装备武器", "读取当前武器弹药", "重新启动独立测试会话",
                ],
            },
        })
        decision = AutomationRouter().route(case, StaticKnowledgeService().retrieve("开火弹药"))
        self.assertEqual(decision.decision, "cqtest")
        self.assertFalse(decision.missing_capabilities)
        self.assertTrue(any(value.startswith("TK-001") for value in decision.matched_evidence))

    def test_unknown_oracle_and_precondition_references_are_rejected(self):
        block = RequirementBlock(
            block_id="B-001", document_version_id="v1", type="RULE", title="rule",
            start_line=1, end_line=1, text="rule", text_digest="digest", fact_ids=["RF-001"],
        )
        unit = LogicalUnit(unit_id="LU-001", title="unit", summary="unit", primary_block_ids=["B-001"])
        case = GameTestCase.model_validate({
            "case_id": "GTC-ref", "source_unit_id": "LU-001", "title": "case", "objective": "check",
            "requirement_refs": [{"block_id": "B-001", "fact_ids": ["RF-unknown"]}],
            "preconditions": [{"id": "P1", "text": "setup", "evidence_refs": ["TK-001"]}],
            "steps": [{"step_id": "S1", "action": "act", "expected": ["changed"], "evidence_refs": ["B-001"]}],
            "oracles": [{"oracle_id": "O1", "subject": "state", "operator": "equals", "expected": 1,
                         "checkpoint_after": "S1", "evidence_refs": ["DO-001"]}],
        })
        report = validate_cases([case], unit, [block])
        self.assertFalse(report.valid)
        self.assertTrue(any("RF-unknown" in error for error in report.errors))
        self.assertTrue(any("TK-001" in error for error in report.errors))
        self.assertTrue(any("DO-001" in error for error in report.errors))

    def test_empty_capabilities_do_not_become_automation_candidate(self):
        case = GameTestCase.model_validate({
            "case_id": "GTC-empty", "source_unit_id": "LU-001", "title": "case", "objective": "check",
            "requirement_refs": [{"block_id": "B-001"}],
            "steps": [{"step_id": "S1", "action": "act"}],
            "oracles": [{"oracle_id": "O1", "subject": "state", "operator": "equals", "expected": 1,
                         "checkpoint_after": "S1", "evidence_refs": ["B-001"]}],
        })
        decision = AutomationRouter().route(case)
        self.assertEqual(decision.decision, "manual")
        self.assertEqual(decision.readiness, "unassessed")

    def test_writer_cannot_invent_forbidden_rules_or_claim_manual_eligible(self):
        block = RequirementBlock(
            block_id="B-001", document_version_id="v1", type="RULE", title="rule",
            start_line=1, end_line=1, text="开火后弹药减少", text_digest="digest",
        )
        unit = LogicalUnit(unit_id="LU-001", title="fire", summary="fire", primary_block_ids=["B-001"])
        case = GameTestCase.model_validate({
            "case_id": "GTC-invalid", "source_unit_id": "LU-001", "title": "fire", "objective": "ammo",
            "requirement_refs": [{"block_id": "B-001"}],
            "steps": [{"step_id": "S1", "action": "fire", "expected": ["ammo decreases"], "evidence_refs": ["B-001"]}],
            "oracles": [{"oracle_id": "O1", "subject": "ammo", "operator": "less_than_baseline",
                         "expected": "before", "checkpoint_after": "S1", "evidence_refs": ["B-001"]}],
            "forbidden_behaviors": ["不得切换武器"],
            "automation": {"eligibility": "eligible", "recommended_runner": "manual"},
        })
        report = validate_cases([case], unit, [block], allowed_forbidden=[])
        self.assertFalse(report.valid)
        self.assertTrue(any("未声明的禁止项" in error for error in report.errors))
        self.assertTrue(any("eligible" in error and "manual" in error for error in report.errors))
        without_baseline = case.model_copy(update={
            "oracles": [case.oracles[0].model_copy(update={"expected": None})],
        })
        baseline_report = validate_cases([without_baseline], unit, [block])
        self.assertTrue(any("缺少动作前基线" in error for error in baseline_report.errors))

    def test_unit_failure_preserves_completed_unit_cases(self):
        class FailingUnitGateway(FixtureGateway):
            fail = True

            def generate_cases(self, **kwargs):
                if self.fail and kwargs["unit"].unit_id == "LU-002":
                    raise ValueError("injected unit failure")
                return super().generate_cases(**kwargs)

        gateway = FailingUnitGateway()
        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=gateway, knowledge_service=StaticKnowledgeService(),
        )
        job = service.create_job(DesignJobCreate(
            title="partial", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        terminal = self._wait(job.id, service=service)
        self.assertEqual(terminal["status"], "PARTIAL_SUCCESS", terminal)
        self.assertIn("LU-002", terminal["result"]["unit_failures"])
        self.assertEqual(len(service.cases(job.id)), 2)
        saved_ids = {item["case"]["case_id"] for item in service.cases(job.id)}
        gateway.fail = False
        service.retry_partial(job.id, {"provider": "fixture"})
        retried = self._wait(job.id, service=service)
        self.assertEqual(retried["status"], "WAITING_CASE_REVIEW", retried)
        self.assertEqual(len(service.cases(job.id)), 3)
        self.assertTrue(saved_ids.issubset({item["case"]["case_id"] for item in service.cases(job.id)}))

    def test_cancel_during_model_response_does_not_publish_cases(self):
        entered = threading.Event()
        release = threading.Event()

        class WaitingGateway(FixtureGateway):
            def generate_cases(self, **kwargs):
                entered.set()
                release.wait(5)
                return super().generate_cases(**kwargs)

        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=WaitingGateway(), knowledge_service=StaticKnowledgeService(),
        )
        job = service.create_job(DesignJobCreate(
            title="cancel", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        try:
            self.assertTrue(entered.wait(3), "Writer 未启动")
            service.cancel(job.id)
        finally:
            release.set()
        self.assertTrue(service.wait_for_idle(job.id, 5))
        self.assertEqual(service.get_job(job.id)["status"], "CANCELLED")
        self.assertEqual(service.cases(job.id), [])

    def test_source_only_testspec_is_reviewable(self):
        agent = LyraAgentOrchestrator.__new__(LyraAgentOrchestrator)
        agent._validate_testspec({
            "test_name": "Lyra.Generated.SourceOnly", "target_behavior": "check",
            "arrange": ["setup"], "act": ["act"], "assert": ["assert"],
            "source_dependencies": ["UTestComponent"], "related_source_files": ["Source/TestComponent.h"],
            "similar_tests": [],
        })

    def test_reviewer_error_requires_recorded_human_override(self):
        class ErrorReviewGateway(OverQuestioningGateway):
            def review_cases(self, **kwargs):
                return {"issues": [{
                    "issue_id": "RI-001", "case_id": kwargs["cases"][0].case_id,
                    "issue_type": "fact_drift", "severity": "error", "message": "expected state lacks source",
                    "evidence_refs": ["B-001"],
                }], "summary": "needs review"}

        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=ErrorReviewGateway(), knowledge_service=StaticKnowledgeService(),
        )
        job = service.create_job(DesignJobCreate(
            title="review", content="玩家初始装备武器。\n玩家使用当前装备武器开火。\n开火成功后，当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        terminal = self._wait(job.id, service=service)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW")
        case = service.cases(job.id)[0]["case"]
        self.assertEqual(case["review_status"], "needs_revision")
        with self.assertRaisesRegex(ValueError, "覆盖理由"):
            service.batch_review([case["case_id"]], "approve")
        approved = service.batch_review([case["case_id"]], "approve", comment="已核对需求原文第 3 行")
        self.assertEqual(approved[0]["case"]["review_status"], "human_approved")

    def test_global_weak_oracle_warning_requires_revision_and_explicit_override(self):
        class WarningReviewGateway(OverQuestioningGateway):
            def review_cases(self, **kwargs):
                return {"issues": [{"issue_id": "RI-001", "case_id": "", "issue_type": "weak_oracle",
                    "severity": "warning", "message": "missing observable evidence", "evidence_refs": ["B-001"]}]}

        service = DesignOrchestrator(database=self.database, agent_orchestrator=self.agent,
            llm_gateway=WarningReviewGateway(), knowledge_service=StaticKnowledgeService())
        job = service.create_job(DesignJobCreate(title="warning", content="玩家初始装备武器。\n玩家使用当前装备武器开火。\n开火成功后，当前武器弹药减少。",
            llm={"provider": "fixture"}))
        self._wait(job.id, service=service)
        cases = service.cases(job.id)
        self.assertTrue(all(c["case"]["review_status"] == "needs_revision" for c in cases))
        with self.assertRaisesRegex(ValueError, "覆盖理由"):
            service.batch_review([cases[0]["case"]["case_id"]], "approve")

    def test_restart_recovers_saved_cases_as_unreviewed_partial_result(self):
        job = self.service.create_job(DesignJobCreate(
            title="restart", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        terminal = self._wait(job.id)
        result = dict(terminal["result"])
        result.pop("review", None)
        self.service.store.update_job(job.id, status="REVIEWING_CASES", result=result)
        recovered_service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=FixtureGateway(), knowledge_service=StaticKnowledgeService(),
        )
        recovered = recovered_service.get_job(job.id)
        self.assertEqual(recovered["status"], "PARTIAL_SUCCESS")
        self.assertTrue(recovered["result"]["review_error"])
        self.assertEqual(len(recovered_service.cases(job.id)), 3)
        self.assertTrue(all(item["case"]["review_status"] == "draft" for item in recovered_service.cases(job.id)))

    def test_restart_recovers_unit_plan_even_when_no_cases_were_saved(self):
        job = self.service.create_job(DesignJobCreate(
            title="restart-empty", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        self._wait(job.id)
        self.service.store.replace_cases(job.id, [], {}, {})
        self.service.store.update_job(job.id, status="GENERATING_CASES")
        recovered_service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=FixtureGateway(), knowledge_service=StaticKnowledgeService(),
        )
        recovered = recovered_service.get_job(job.id)
        self.assertEqual(recovered["status"], "PARTIAL_SUCCESS")
        self.assertEqual(set(recovered["result"]["unit_failures"]), {unit.unit_id for unit in self.service.store.units(job.id)})
        recovered_service.retry_partial(job.id, {"provider": "fixture"})
        retried = self._wait(job.id, service=recovered_service)
        self.assertEqual(retried["status"], "WAITING_CASE_REVIEW", retried)
        self.assertEqual(len(recovered_service.cases(job.id)), 3)

    def test_persistent_queue_dispatches_design_job_without_local_thread(self):
        queue = PersistentExecutionQueue(self.database)
        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=FixtureGateway(), knowledge_service=StaticKnowledgeService(),
            job_queue=queue,
        )
        job = service.create_job(DesignJobCreate(
            title="queued", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture", "api_key": "process-only"},
        ))
        self.assertEqual(service.cases(job.id), [])
        self.assertNotIn("api_key", str(service.get_job(job.id)))
        worker = ExecutionWorker(queue)
        worker.register("test_design_generation", service.execute_queue_job)
        self.assertTrue(worker.run_once())
        terminal = service.get_job(job.id)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
        self.assertEqual(len(service.cases(job.id)), 3)
        queued = queue.get_by_key(terminal["result"]["queue_job_key"])
        self.assertEqual(queued["status"], "passed")
        self.assertNotIn("api_key", str(queued["payload"]))
        before_ids = {item["case"]["case_id"] for item in service.cases(job.id)}
        self.assertFalse(service.store.replace_unit_cases(
            job.id, "LU-001", [], {}, {},
            queue_lease=(queued["id"], "expired-worker", int(queued["fencing_token"])),
        ))
        self.assertEqual({item["case"]["case_id"] for item in service.cases(job.id)}, before_ids)

    def test_cancel_during_final_routing_preserves_cancelled_status(self):
        queue = PersistentExecutionQueue(self.database)
        service = DesignOrchestrator(database=self.database, job_queue=queue,
                                    llm_gateway=FixtureGateway(), knowledge_service=StaticKnowledgeService())
        job = service.create_job(DesignJobCreate(title="cancel-final-write",
            content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"}))
        original = service.store.set_automation_decision
        cancelled = []

        def cancel_at_routing(case_id, decision, **kwargs):
            if not cancelled:
                cancelled.append(True)
                service.cancel(job.id)
            return original(case_id, decision, **kwargs)

        worker = ExecutionWorker(queue)
        worker.register("test_design_generation", service.execute_queue_job)
        with patch.object(service.store, "set_automation_decision", side_effect=cancel_at_routing):
            worker.run_once()
        terminal = service.get_job(job.id)
        self.assertEqual(terminal["status"], "CANCELLED")
        self.assertEqual(queue.get_by_key(terminal["result"]["queue_job_key"])["status"], "canceled")
        service.store.update_job(job.id, status="FAILED", error="late failure")
        self.assertEqual(service.get_job(job.id)["status"], "CANCELLED")

    def test_expired_worker_cannot_publish_task_status(self):
        queue = PersistentExecutionQueue(self.database)
        service = DesignOrchestrator(database=self.database, job_queue=queue, llm_gateway=FixtureGateway())
        job = service.create_job(DesignJobCreate(title="lease", content="开火后弹药减少", llm={"provider": "fixture"}))
        claimed = queue.claim("old-worker", {"test_design_generation"})
        service._queue_contexts[job.id] = ExecutionContext(queue, claimed["id"], "old-worker", claimed["fencing_token"])
        with self.database.connect() as connection:
            connection.execute("UPDATE execution_jobs SET lease_expires_at = ? WHERE id = ?",
                               ("2000-01-01T00:00:00+00:00", claimed["id"]))
        with self.assertRaises(ExecutionCancelled):
            service._update_job(job.id, status="WAITING_CASE_REVIEW")
        with self.assertRaises(ExecutionCancelled):
            service._checkpoint(job.id, "late-result", {"ok": True})
        self.assertEqual(service.get_job(job.id)["status"], "CREATED")

    @patch.dict("os.environ", {"LYRA_WORKER_MODE": "external"})
    def test_fresh_worker_uses_encrypted_llm_credentials(self):
        class CredentialGateway(FixtureGateway):
            def review_requirement(inner, **kwargs):
                self.assertEqual(kwargs["config"]["api_key"], "temporary-private-key")
                return super().review_requirement(**kwargs)

        queue = PersistentExecutionQueue(self.database)
        api = DesignOrchestrator(database=self.database, job_queue=queue, llm_gateway=FixtureGateway())
        job = api.create_job(DesignJobCreate(title="external-credentials",
            content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture", "api_key": "temporary-private-key"}))
        self.assertNotIn(job.id, api._llm_configs)
        restarted = DesignOrchestrator(database=self.database, job_queue=queue,
                                      llm_gateway=CredentialGateway(), knowledge_service=StaticKnowledgeService())
        worker = ExecutionWorker(queue)
        worker.register("test_design_generation", restarted.execute_queue_job)
        worker.run_once()
        self.assertEqual(restarted.get_job(job.id)["status"], "WAITING_CASE_REVIEW")
        self.assertNotIn("temporary-private-key", str(restarted.get_job(job.id)))

    def test_failed_generation_marks_execution_job_failed(self):
        class FailingGateway(FixtureGateway):
            def review_requirement(self, **kwargs):
                raise ValueError("fixture pipeline failure")

        queue = PersistentExecutionQueue(self.database)
        service = DesignOrchestrator(database=self.database, job_queue=queue, llm_gateway=FailingGateway())
        job = service.create_job(DesignJobCreate(title="fail", content="开火后弹药减少", llm={"provider": "fixture"}))
        worker = ExecutionWorker(queue)
        worker.register("test_design_generation", service.execute_queue_job)
        worker.run_once()
        terminal = service.get_job(job.id)
        self.assertEqual(terminal["status"], "FAILED")
        queued = queue.get_by_key(terminal["result"]["queue_job_key"])
        self.assertEqual(queued["status"], "failed")
        self.assertIn("fixture pipeline failure", queued["error"])

    def test_queue_reclaims_interrupted_job_from_saved_units(self):
        queue = PersistentExecutionQueue(self.database)
        service = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=FixtureGateway(), knowledge_service=StaticKnowledgeService(),
            job_queue=queue,
        )
        job = service.create_job(DesignJobCreate(
            title="reclaim", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        first_worker = ExecutionWorker(queue)
        first_worker.register("test_design_generation", service.execute_queue_job)
        self.assertTrue(first_worker.run_once())
        saved_ids = {item["case"]["case_id"] for item in service.cases(job.id) if item["case"]["source_unit_id"] != "LU-002"}
        self.assertTrue(service.store.replace_unit_cases(job.id, "LU-002", [], {}, {}))
        service.store.update_job(job.id, status="GENERATING_CASES")
        queue.enqueue(
            "test_design_generation", {"design_job_id": job.id, "action": "retry_partial"},
            job_key=f"test-design:{job.id}:recovered", target_platform="logical", target_id=job.id,
        )
        restarted = DesignOrchestrator(
            database=self.database, agent_orchestrator=self.agent,
            llm_gateway=FixtureGateway(), knowledge_service=StaticKnowledgeService(),
            job_queue=queue,
        )
        worker = ExecutionWorker(queue)
        worker.register("test_design_generation", restarted.execute_queue_job)
        self.assertTrue(worker.run_once())
        terminal = restarted.get_job(job.id)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
        self.assertEqual(len(restarted.cases(job.id)), 3)
        self.assertTrue(saved_ids.issubset({item["case"]["case_id"] for item in restarted.cases(job.id)}))

    def test_queue_resume_reuses_requirement_version_and_validated_blocks(self):
        class NoRepeatGateway(FixtureGateway):
            def review_requirement(self, **kwargs):
                raise AssertionError("validated requirement review must be reused")

            def build_blocks(self, **kwargs):
                raise AssertionError("validated BLOCKs must be reused")

        queue = PersistentExecutionQueue(self.database)
        initial = DesignOrchestrator(
            database=self.database, llm_gateway=FixtureGateway(),
            knowledge_service=StaticKnowledgeService(), job_queue=queue,
        )
        job = initial.create_job(DesignJobCreate(
            title="block-reuse", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            llm={"provider": "fixture"},
        ))
        first_worker = ExecutionWorker(queue)
        first_worker.register("test_design_generation", initial.execute_queue_job)
        self.assertTrue(first_worker.run_once())
        version_before = initial.store.latest_requirement_version(job.id)["id"]
        initial.store.replace_cases(job.id, [], {}, {})
        initial.store.replace_units(job.id, [], {})
        initial.store.update_job(job.id, status="BUILDING_UNITS")
        queue.enqueue(
            "test_design_generation", {"design_job_id": job.id, "action": "initial"},
            job_key=f"test-design:{job.id}:resume-blocks", target_platform="logical", target_id=job.id,
        )
        resumed = DesignOrchestrator(
            database=self.database, llm_gateway=NoRepeatGateway(),
            knowledge_service=StaticKnowledgeService(), job_queue=queue,
        )
        worker = ExecutionWorker(queue)
        worker.register("test_design_generation", resumed.execute_queue_job)
        self.assertTrue(worker.run_once())
        terminal = resumed.get_job(job.id)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
        self.assertEqual(resumed.store.latest_requirement_version(job.id)["id"], version_before)
        self.assertEqual(
            [item for item in terminal["checkpoints"] if item["step_name"] == "blocks"][-1]["payload"]["planning_mode"],
            "reused",
        )

    def test_execution_metrics_keep_build_discovery_and_runtime_separate(self):
        record = SimpleNamespace(quality={})
        LyraAgentOrchestrator._record_execution_stage_metrics(
            record,
            {"command": ["Build.bat", "LyraEditor", "Win64"], "executed": True, "passed": True},
            {"executed": True, "status": "found"},
            {"executed": True, "status": "failed", "passed": False},
        )
        self.assertEqual(record.quality["pipeline_stage_outcomes"], {
            "platform": "windows", "build": "passed", "discovery": "passed", "runtime": "failed",
        })

    def test_over_questioning_reviewer_does_not_block_executable_requirement(self):
        service = DesignOrchestrator(
            database=self.database,
            agent_orchestrator=self.agent,
            llm_gateway=OverQuestioningGateway(),
            knowledge_service=StaticKnowledgeService(),
        )
        job = service.create_job(
            DesignJobCreate(
                title="开火扣弹",
                content="玩家初始装备武器。\n玩家使用当前装备武器开火。\n开火成功后，当前武器弹药减少。",
                llm={"provider": "fixture"},
            )
        )
        terminal = self._wait(job.id, service=service)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
        questions = terminal["result"]["requirement_review"]["questions"]
        self.assertFalse(any(item["blocking"] for item in questions))
        dispositions = {
            item["disposition"] for item in terminal["result"]["requirement_review"]["resolutions"]
        }
        self.assertEqual(dispositions, {"AUTO_RESOLVED_REFERENCE", "NON_BLOCKING_ASSUMPTION"})
        self.assertEqual(terminal["result"]["semantic_requirement"]["derived_oracles"], [])

    def test_lyra_import_normalization_keeps_design_trace(self):
        agent = LyraAgentOrchestrator.__new__(LyraAgentOrchestrator)
        value = {
            "test_name": "Lyra.Generated.Trace",
            "target_behavior": "验证链路",
            "arrange": ["准备"],
            "act": ["执行"],
            "assert": ["观察状态"],
            "source_case_id": "GTC-trace-001",
            "requirement_refs": [{"block_id": "B-001", "fact_ids": []}],
            "environment": {"net_mode": "standalone"},
            "oracle_contracts": [{"oracle_id": "O-1"}],
            "requested_platforms": ["windows"],
            "recommended_runner": "cqtest",
            "design_version": 2,
        }
        normalized = agent._normalize_testspec(value)
        agent._validate_testspec(normalized)
        self.assertEqual(normalized["source_case_id"], "GTC-trace-001")
        self.assertEqual(normalized["requirement_refs"], value["requirement_refs"])
        self.assertEqual(normalized["design_version"], 2)

    def test_requirement_to_approved_case_and_imported_testspec(self):
        job = self.service.create_job(
            DesignJobCreate(
                title="武器流程",
                content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
                target_platforms=["windows", "android"],
                generation_policy=GenerationPolicy(strategy="multi_agent", max_concurrency=2),
                llm={"provider": "fixture"},
            )
        )
        terminal = self._wait(job.id)
        self.assertEqual(terminal["status"], "WAITING_CASE_REVIEW", terminal)
        self.assertEqual(terminal["result"]["counts"], {
            "blocks": 2,
            "lus": 2,
            "ilus": 1,
            "cases": 3,
            "automation_candidates": 3,
        })
        self.assertTrue(terminal["result"]["coverage"]["valid"])
        cases = self.service.cases(job.id)
        self.assertEqual(len(cases), 3)
        case_id = cases[0]["case"]["case_id"]
        self.service.batch_review([item["case"]["case_id"] for item in cases], "approve")
        self.assertEqual(self.service.get_job(job.id)["status"], "CASE_DESIGN_COMPLETED")

        response = self.service.create_automation_task(case_id, AutomationTaskCreate(llm={"provider": "fixture"}))
        self.assertEqual(response["task"]["id"], "agent-child-001")
        imported = self.agent.imported[1]
        self.assertEqual(imported["source_case_id"], case_id)
        self.assertTrue(imported["requirement_refs"])
        self.assertEqual(imported["recommended_runner"], "cqtest")

    def _approved_generation_case(self):
        self.service.agent_orchestrator = LyraAgentOrchestrator(database=self.database, workspace_root=Path(self.temp_dir.name))
        job = self.service.create_job(DesignJobCreate(
            title="Generation flow", content="玩家拾取武器。\n武器成为当前装备。\n玩家使用当前武器开火。\n开火后当前武器弹药减少。",
            target_platforms=["windows"], llm={"provider": "fixture"},
        ))
        self._wait(job.id)
        case_id = self.service.cases(job.id)[0]["case"]["case_id"]
        self.service.batch_review([case_id], "approve")
        return job.id, case_id

    def test_same_reviewed_case_reuses_task_but_edits_require_new_approval_and_task(self):
        job_id, case_id = self._approved_generation_case()
        request = AutomationTaskCreate(llm={"provider": "fixture", "model": "fixture"})
        first = self.service.create_automation_task(case_id, request)
        self.assertEqual(first["task"]["id"], self.service.create_automation_task(case_id, request)["task"]["id"])
        old_spec = first["task"]["result"]["testspec"]
        current = GameTestCase.model_validate(self.service.store.case(case_id)["case"])
        changed = current.model_copy(update={"title": "Changed title"})
        self.service.update_case(case_id, DesignCaseUpdate(case=changed, reason="Update title"))
        self.assertFalse(self.service.store.case(case_id)["automation_task_id"])
        self.assertEqual(self.service.get_job(job_id)["status"], "WAITING_CASE_REVIEW")
        with self.assertRaisesRegex(ValueError, "人工批准"):
            self.service.create_automation_task(case_id, request)
        agent = self.service.agent_orchestrator
        with self.assertRaisesRegex(ValueError, "源用例"):
            agent.generation_jobs.submit(first["task"]["id"], "approve_testspec", {"edited_testspec": old_spec})
        self.service.batch_review([case_id], "approve")
        second = self.service.create_automation_task(case_id, request)
        self.assertNotEqual(first["task"]["id"], second["task"]["id"])
        self.assertGreater(second["task"]["result"]["testspec"]["design_version"], old_spec["design_version"])
        self.assertEqual(agent.get_task_response(first["task"]["id"]).task.result["testspec"], old_spec)

    def test_model_profile_change_creates_new_implementation_task(self):
        _, case_id = self._approved_generation_case()
        first = self.service.create_automation_task(case_id, AutomationTaskCreate(llm={"provider": "fixture", "model": "first"}))
        second = self.service.create_automation_task(case_id, AutomationTaskCreate(llm={"provider": "fixture", "model": "second"}))
        self.assertNotEqual(first["task"]["id"], second["task"]["id"])

    def test_imported_design_cannot_be_reinterpreted_or_have_oracles_removed(self):
        _, case_id = self._approved_generation_case()
        imported = self.service.create_automation_task(case_id, AutomationTaskCreate())
        task_id = imported["task"]["id"]
        spec = imported["task"]["result"]["testspec"]
        agent = self.service.agent_orchestrator
        with self.assertRaisesRegex(RuntimeError, "源用例"):
            agent.regenerate_testspec(task_id, "Change the expectation")
        edited = dict(spec)
        edited["design_contracts"] = []
        edited["oracle_contracts"] = []
        with self.assertRaisesRegex(RuntimeError, "实现阶段"):
            agent.approve_testspec(task_id, edited)
        self.assertEqual(agent.get_task_response(task_id).task.result["testspec"], spec)

    def _wait(self, job_id: str, *, service=None) -> dict:
        service = service or self.service
        for _ in range(100):
            value = service.get_job(job_id)
            if value["status"] not in {
                "CREATED",
                "REQUIREMENT_REVIEWING",
                "FINALIZING_REQUIREMENT",
                "BUILDING_BLOCKS",
                "BUILDING_UNITS",
                "GENERATING_CASES",
                "REVIEWING_CASES",
                "ROUTING_AUTOMATION",
            }:
                self.assertTrue(service.wait_for_idle(job_id))
                return value
            time.sleep(0.02)
        self.fail("test design job did not reach a terminal/review state")


if __name__ == "__main__":
    unittest.main()
