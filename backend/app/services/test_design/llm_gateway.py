from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from app.services.test_design.block_service import numbered_content
from app.services.test_design.schemas import (
    GameTestCase,
    IntegrationLogicalUnit,
    LogicalUnit,
    RequirementBlock,
    SemanticRequirement,
    TestKnowledgeContext,
)
from app.services.telemetry import runtime_metrics


PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from LyraTestAgent.tools.llm_client import chat_json  # noqa: E402


BASE_RULES = """只输出一个合法 JSON object，不要 Markdown 或解释。不得添加需求中不存在的产品事实。
精确数值、枚举、文案和否定约束必须引用输入中的 BLOCK。源码实现不能作为产品预期。"""


class TestDesignLlmGateway:
    """Typed role gateway. Roles share contracts, not free-form conversations."""

    def review_requirement(
        self,
        *,
        content: str,
        document_id: str,
        semantic_requirement: SemanticRequirement,
        test_knowledge: TestKnowledgeContext,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        return self._call(
            role="requirement_reviewer",
            config=config,
            system_prompt=BASE_RULES
            + """
你是 RequirementReviewer。提取明确事实，只提出会改变产品行为或期望结果、且无法从原文推出的问题。
不要询问测试实现、前置夹具、接口、等待方式或已有测试已证明的操作方式。“成功后”通常是动作后的条件表述，不要额外追问成功定义。
若需求说“减少/增加/不变”，关系断言已经足够可执行；除非原文明确要求精确变化量，否则不要追问具体数值。
TestKnowledge 只能帮助理解如何准备、执行和观测，绝不能作为新产品事实。
输出 {"facts":[{"fact_id":"RF-001","text":"...","source_document_id":"...","source_span":{"start_line":1,"end_line":1},"source_type":"original","status":"confirmed","tags":[]}],"questions":[{"question_id":"Q-001","question":"...","reason":"...","related_lines":[1],"blocking":true,"gap_type":"product_decision|test_setup|action_execution|oracle_precision|implementation_detail|unknown"}],"warnings":[]}。
宁缺毋滥；不得重写或补全需求。blocking 只是候选标记，后续策略层会独立裁决。""",
            payload={
                "document_id": document_id,
                "numbered_requirement": numbered_content(content),
                "semantic_requirement": semantic_requirement.model_dump(),
                "test_knowledge": test_knowledge.model_dump(),
            },
            temperature=0.0,
        )

    def build_blocks(
        self,
        *,
        content: str,
        facts: list[dict[str, Any]],
        config: dict[str, Any],
        validation_errors: list[str] | None = None,
    ) -> dict[str, Any]:
        return self._call(
            role="block_builder",
            config=config,
            system_prompt=BASE_RULES
            + """
你是 BlockBuilder。只规划连续行范围，正文由代码回填。必须从第 1 行连续覆盖到最后一行，无遗漏、重叠或越界。
按语义完整性合并相邻行，不要逐句过度切分。输出 {"blocks":[{"type":"SECTION|TABLE|FLOW|RULE|APPENDIX","title":"...","start_line":1,"end_line":3,"fact_ids":["RF-001"]}]}。""",
            payload={
                "numbered_requirement": numbered_content(content),
                "line_count": len(content.splitlines()),
                "facts": facts,
                "previous_validation_errors": validation_errors or [],
            },
            temperature=0.0,
        )

    def build_units(
        self,
        *,
        blocks: list[RequirementBlock],
        config: dict[str, Any],
        validation_errors: list[str] | None = None,
    ) -> dict[str, Any]:
        return self._call(
            role="unit_architect",
            config=config,
            system_prompt=BASE_RULES
            + """
你是 UnitArchitect。把可独立形成 Arrange/Act/Assert 的规则组织为 LU，把至少两个 LU 之间真实的对象、状态、数据或权限传递组织为 ILU。没有真实跨单元链路时 ilus 必须为空。
每个 primary BLOCK 只能归属一个 LU；support 可以复用；背景块标为 support_only。
ILU 必须包含至少两个 covered_lu_ids、两阶段 flow_outline 和至少一个 handoff。
输出字段严格为 block_roles、lus、ilus、warnings；LU/ILU 对象必须符合给定样例结构。""",
            payload={
                "blocks": [block.model_dump() for block in blocks],
                "schemas": {
                    "lu": LogicalUnit.model_json_schema(),
                    "ilu": IntegrationLogicalUnit.model_json_schema(),
                },
                "previous_validation_errors": validation_errors or [],
            },
            temperature=0.0,
        )

    def generate_cases(
        self,
        *,
        unit: LogicalUnit | IntegrationLogicalUnit,
        blocks: list[RequirementBlock],
        target_platforms: list[str],
        strategy: str,
        specialist: str,
        config: dict[str, Any],
        semantic_requirement: SemanticRequirement | None = None,
        test_knowledge: TestKnowledgeContext | None = None,
        validation_errors: list[str] | None = None,
    ) -> dict[str, Any]:
        unit_kind = "跨 LU 集成链路" if isinstance(unit, IntegrationLogicalUnit) else "独立逻辑单元"
        specialist_rules = {
            "functional": "覆盖主路径、边界、异常、状态转换、清理和可重复执行。",
            "integration": "覆盖 handoff 中的对象身份/状态传递、中间 checkpoint、失败恢复与最终闭环。",
            "network": "只在需求证据包含多人、复制或 Authority 时生成 network 用例，并声明拓扑和双端观察。",
            "performance": "只在需求明确性能、时延、帧率、内存或长稳目标时生成，并保留阈值单位和来源。",
        }.get(specialist, "")
        return self._call(
            role=f"{specialist}_case_writer" if strategy == "multi_agent" else "case_generator",
            config=config,
            system_prompt=BASE_RULES
            + f"""
你是 GameTestCase Writer，当前处理{unit_kind}。{specialist_rules}
Writer 的产品预期只能引用输入 UnitContext 中的 BLOCK。每条步骤的 expected 必须有 evidence_refs；oracle 必须绑定 checkpoint_after 和 evidence_refs。
SemanticRequirement 是需求原文的无损编译，可用于构造前后值关系 oracle。TestKnowledge 只可用于选择 setup/action/observation 做法，不得把历史实现中的具体数值、地图或旧行为提升为产品预期。
不要用“功能正常”“结果正确”等空断言。自动化字段只是建议，不得声称已经可运行。
输出 {{"cases":[...]}}，每个 case 严格符合输入 GameTestCase JSON Schema。case_id 可先临时编号，但 source_unit_id 必须等于当前 unit_id。""",
            payload={
                "unit": unit.model_dump(),
                "blocks": [block.model_dump() for block in blocks],
                "target_platforms": target_platforms,
                "schema": GameTestCase.model_json_schema(),
                "generation_strategy": strategy,
                "semantic_requirement": semantic_requirement.model_dump() if semantic_requirement else {},
                "test_knowledge": test_knowledge.model_dump() if test_knowledge else {},
                "previous_validation_errors": validation_errors or [],
            },
            temperature=0.1,
        )

    def review_cases(
        self,
        *,
        blocks: list[RequirementBlock],
        cases: list[GameTestCase],
        coverage: dict[str, Any],
        config: dict[str, Any],
    ) -> dict[str, Any]:
        return self._call(
            role="case_reviewer",
            config=config,
            system_prompt=BASE_RULES
            + """
你是独立 CaseReviewer。只报告 fact_drift、missing_coverage、duplicate、low_value、unexecutable_step、weak_oracle、environment_gap、automation_misclassification。
不直接修改或删除用例。输出 {"issues":[{"issue_id":"RI-001","case_id":"GTC-001","issue_type":"weak_oracle","severity":"warning|error","message":"...","evidence_refs":["B-001"]}],"summary":"..."}。""",
            payload={
                "blocks": [block.model_dump() for block in blocks],
                "cases": [case.model_dump() for case in cases],
                "coverage": coverage,
            },
            temperature=0.0,
        )

    def _call(
        self,
        *,
        role: str,
        config: dict[str, Any],
        system_prompt: str,
        payload: dict[str, Any],
        temperature: float,
    ) -> dict[str, Any]:
        stage_config = self._stage_config(config, role)
        started = time.perf_counter()
        outcome = "ok"
        try:
            response = chat_json(
                config=stage_config,
                system_prompt=system_prompt,
                user_prompt=json.dumps({"role": role, "input": payload}, ensure_ascii=False, indent=2),
                temperature=temperature,
                timeout_seconds=int(stage_config.get("timeout_seconds") or 120),
            )
        except Exception:
            outcome = "error"
            raise
        finally:
            provider = str(stage_config.get("provider") or "unknown").strip().lower()[:32]
            runtime_metrics.increment(
                "lyra_llm_calls_total", provider=provider, role=role, outcome=outcome
            )
            runtime_metrics.observe(
                "lyra_llm_call_duration_seconds",
                time.perf_counter() - started,
                provider=provider,
                role=role,
                outcome=outcome,
            )
        if not isinstance(response, dict):
            raise ValueError(f"{role} 没有返回 JSON object。")
        return response

    @staticmethod
    def _stage_config(config: dict[str, Any], role: str) -> dict[str, Any]:
        result = dict(config)
        stage_configs = config.get("stages")
        if isinstance(stage_configs, dict) and isinstance(stage_configs.get(role), dict):
            result.update(stage_configs[role])
        return result
