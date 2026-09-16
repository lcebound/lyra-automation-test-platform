from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.database import Database
from app.services.test_design.orchestrator import TestDesignOrchestrator as DesignOrchestrator
from app.services.test_design.automation_router import AutomationRouter
from app.services.test_design.question_policy import RequirementQuestionPolicy
from app.services.test_design.semantic_compiler import RequirementSemanticCompiler
from app.services.test_design.schemas import (
    AutomationTaskCreate,
    GameTestCase,
    GenerationPolicy,
    ConfirmationQuestion,
    RequirementReview,
    TestKnowledgeContext as KnowledgeContext,
    TestKnowledgeEvidence as KnowledgeEvidence,
    TestDesignJobCreate as DesignJobCreate,
)
from app.services.test_design.validators import validate_block_ranges
from app.services.test_design.schemas import BlockRange
from app.services.agent.orchestrator import AgentOrchestrator as LyraAgentOrchestrator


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
        return {
            "cases": [
                {
                    "schema_version": 1,
                    "case_id": "temporary",
                    "source_unit_id": unit.unit_id,
                    "title": unit.title + "测试",
                    "objective": unit.summary if hasattr(unit, "summary") else unit.flow_goal,
                    "requirement_refs": [{"block_id": value, "fact_ids": []} for value in block_ids],
                    "preconditions": [],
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
                    ],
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
                        "required_capabilities": [],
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
        self.assertEqual(dispositions, {"AUTO_RESOLVED_DERIVED"})
        self.assertEqual(
            terminal["result"]["semantic_requirement"]["derived_oracles"][0]["operator"],
            "less_than_baseline",
        )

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
