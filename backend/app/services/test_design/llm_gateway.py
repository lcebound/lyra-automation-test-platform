from __future__ import annotations

import json
import copy
import sys
import time
from pathlib import Path
from typing import Any

from app.services.test_design.block_service import numbered_content
from app.services.test_design.capability_catalog import CAPABILITIES, model_catalog
from app.services.test_design.observation_contracts import ORACLE_OPERATORS
from app.services.test_design.schemas import (
    GameTestCase,
    IntegrationLogicalUnit,
    LogicalUnit,
    RequirementBlock,
    ReviewIssue,
    SemanticRequirement,
    TestKnowledgeContext,
)
from app.services.telemetry import runtime_metrics


PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from LyraTestAgent.tools.llm_client import LlmConfigurationError, chat_json  # noqa: E402


BASE_RULES = """只输出一个合法 JSON object，不要 Markdown 或解释。不得添加需求中不存在的产品事实。
精确数值、枚举、文案和否定约束必须引用输入中的 BLOCK。源码实现不能作为产品预期。"""

CASE_CONTRACT_RULES = """
用例契约边界：
1. 综合判断步骤 expected 与其 checkpoint_after 绑定的 oracle。明确的数值/状态已经由该 checkpoint 的 oracle 表达时，步骤不需要逐字重复该值；不要为措辞重复性报告 weak_oracle。
2. forbidden_behaviors 中的测试实现禁止项约束后续代码路径，不代表产品系统承诺会拒绝该 API。原文只禁止测试绕过结算/用输入代替实际动作时，保留禁止项并验证真实结果即可；不得添加“尝试禁止动作并期待系统拒绝”的产品断言或动作。
3. 产品规则规定的失败/拒绝结果仍须按原文测试；不能擅自把产品负面规则改写为实现约束。任何事件、标签、日志或权限行为的具体期望都需要产品事实来源。
4. 若同一用例缺少某个可观测结果或 checkpoint，应报告该 case_id 的问题以便局部修复；跨用例的覆盖缺口才使用空 case_id。审查证据不得引用不存在的 BLOCK。
5. 以下值类型要求仅适用于 oracles[].expected，不适用于 steps[].expected。步骤可以用自然语言描述预期，按第1条结合对应 checkpoint 的 oracle 判断。oracle 的 operator=equals 时，expected 应是观测对象的值（数值、布尔值、枚举或需求原文规定的文本），不能填“观察到实际变化、符合预期”等判定过程。重复动作要逐次验证真实完成或验证完成计数；步骤 repeat 和输入发送次数不能充当动作完成的证据。
6. 需求规定 A 完成后再执行 B 时，在 A 后设置真实完成 checkpoint 并让 B 在通过 checkpoint 后执行即可证明顺序；除非需求规定时间数值，不要强制发明时间戳或产品事件名。未通过完成断言就执行 B 的设计必须修复。
7. steps[].expected_oracle_refs 与 expected 按位置对应：某条描述完全由同一步的 Oracle 覆盖时填写对应 Oracle ID 列表；不能完全覆盖则填空列表。评审必须核对语义、值和检查点，不能用仅有关联的 Oracle 覆盖额外预期。该映射允许共享一次真实断言，描述和来源必须保留。
"""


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
同一动作的正常、边界和异常分支应归在同一个 LU；静态容量、阈值和共同前置条件作为 support，不要单独建 LU。ILU 只用于后一个独立动作消费前一个 LU 在运行时产生的对象或状态；共享参数或重复同一动作不构成 handoff。
每个 primary BLOCK 只能归属一个 LU；其他 LU 可以把该 BLOCK 列为 support，复用其条件但不取得主规则所有权；背景块标为 support_only。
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
        response = self._call(
            role=f"{specialist}_case_writer" if strategy == "multi_agent" else "case_generator",
            config=config,
            system_prompt=BASE_RULES + CASE_CONTRACT_RULES
            + f"""
你是 GameTestCase Writer，当前处理{unit_kind}。{specialist_rules}
Writer 的产品预期只能引用输入 UnitContext 中的 BLOCK。每条步骤的 expected 必须有 evidence_refs；oracle 必须绑定 checkpoint_after 和 evidence_refs。使用 equals_baseline/less_than_baseline/greater_than_baseline 时，expected 填入具体观测对象的动作前基线引用（例如“弹药@before_action”），不能留空或发明固定数值。前置条件、步骤和 oracle 的 evidence_refs 只放 BLOCK ID；implementation_refs 只放 TestKnowledge 的 evidence_id。两种证据不可互换。
requirement_refs 项只包含 {{"block_id":"输入 BLOCK ID","fact_ids":["该 BLOCK 的事实 ID"]}}，不能复制 BLOCK 的正文、标题、行号或类型。固定数值相等用 equals，不能使用 equals_baseline 比较固定常量。
例如：{{"preconditions":[{{"id":"P1","text":"准备对象","evidence_refs":["B-001"],"implementation_refs":["TK-001"]}}],"steps":[{{"step_id":"S1","action":"执行动作","expected":["状态变化"],"evidence_refs":["B-001"],"implementation_refs":["TK-001"]}}],"oracles":[{{"oracle_id":"O1","subject":"状态","operator":"equals","expected":"需求指定值","checkpoint_after":"S1","evidence_refs":["B-001"]}}]}}。实际 ID 必须来自本次输入，不可照抄示例。
SemanticRequirement 只是有限的确定性解析提示；unsupported_clauses 尚未被解释，不得把它们当作已覆盖。若 ordered_actions 的 source_line 落在当前 Unit 的主 BLOCK 内，每个有序动作必须对应一个步骤：source_action_order 填该动作的 order，repeat 填该动作的 repeat，并依 order 排列。重复动作写成一个 repeat>1 的步骤，不要拆成多个 repeat=1 的步骤；该步骤的 expected 要说明每次动作的可观察结果。其他步骤不填 source_action_order。不要把期望数值当作重复次数。TestKnowledge 只可用于选择 setup/action/observation 做法，不得把历史实现中的具体数值、地图或旧行为提升为产品预期。forbidden_behaviors 只能逐字复制当前 Unit 的 SemanticRequirement.forbidden_behaviors；普通失败预期和边界结果用 oracle 表达，不要改写成额外禁止项。
不要用“功能正常”“结果正确”等空断言。自动化字段只是建议，不得声称已经可运行。
automation.required_capabilities 只能选择 capability_catalog 的精确 ID，不能发明同义名称；目录缺少的真实能力填 missing_capabilities 并明确阻塞原因。目录能力只是 Runner 候选，项目 API 仍需后续验证。
执行禁止项只进入 forbidden_behaviors，不得伪装成前置状态或 not_equals 等游戏状态断言。过程结果必须给出真实可观测的计数、事件或状态，而不是把目标句子作为字符串比较。
禁止项由后续代码审查验证实现路径；不要为证明禁止项发明产品日志、事件或标签名称。没有需求证据的观测值、日志格式或标签字符串不得作为产品 oracle。
action 描述单次操作，次数只由 repeat 表达；数值 expected 使用数值类型，布尔状态使用布尔类型，字符串只用于确实为字符串的产品状态。
输出 {{"cases":[...]}}，每个 case 严格符合输入 WriterCase JSON Schema。case_id、source_unit_id、版本、审查状态和目标平台由服务端填写。""",
            payload={
                "unit": unit.model_dump(),
                "blocks": [block.model_dump() for block in blocks],
                "allowed_requirement_ids": [block.block_id for block in blocks],
                "allowed_implementation_ids": [item.evidence_id for item in test_knowledge.evidence] if test_knowledge else [],
                "target_platforms": target_platforms,
                "schema": self._writer_case_schema(),
                "capability_catalog": model_catalog(),
                "generation_strategy": strategy,
                "semantic_requirement": semantic_requirement.model_dump() if semantic_requirement else {},
                "test_knowledge": test_knowledge.model_dump() if test_knowledge else {},
                "previous_validation_errors": validation_errors or [],
            },
            temperature=0.1,
        )
        cases = response.get("cases")
        if isinstance(cases, list):
            server_fields = {"schema_version", "case_id", "source_unit_id", "review_status", "version", "target_platforms"}
            normalized = []
            for index, item in enumerate(cases, start=1):
                if not isinstance(item, dict):
                    normalized.append(item)
                    continue
                draft = {key: value for key, value in item.items() if key not in server_fields}
                if "automation" in draft:
                    draft["automation"] = self._normalize_automation(draft["automation"])
                if "oracles" in draft:
                    draft["oracles"] = self._normalize_baseline_oracles(draft["oracles"])
                draft.update({
                    "schema_version": 1, "case_id": f"TEMP-{index:03d}",
                    "source_unit_id": unit.unit_id, "review_status": "draft", "version": 1,
                    "target_platforms": target_platforms,
                })
                normalized.append(draft)
            response["cases"] = normalized
        return response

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
            system_prompt=BASE_RULES + CASE_CONTRACT_RULES
            + """
你是独立 CaseReviewer。只报告 fact_drift、missing_coverage、duplicate、low_value、unexecutable_step、weak_oracle、environment_gap、automation_misclassification。
若需求仅规定“增加/减少/不变”，前后基线关系断言已足够；不要要求需求未给出的精确增减量，也不要把该缺失报为 weak_oracle。
在动作前读取或记录基线是合法的测试观测步骤；只要后续 Oracle 使用该基线，就不要仅因它不是游戏交互而报 unexecutable_step。实现 API 是否存在由后续能力绑定验证。
不直接修改或删除用例。输出 {"issues":[{"issue_id":"RI-001","case_id":"GTC-001","issue_type":"weak_oracle","severity":"warning|error","message":"...","evidence_refs":["B-001"]}],"summary":"..."}。""",
            payload={
                "blocks": [block.model_dump() for block in blocks],
                "cases": [case.model_dump() for case in cases],
                "checkpoint_view": [
                    {"case_id": case.case_id, "steps": [
                        {"step_id": step.step_id, "repeat": step.repeat,
                         "expected_role": "natural_language_description",
                         "checkpoint_oracles": [oracle.model_dump() for oracle in case.oracles
                                                if oracle.checkpoint_after == step.step_id]}
                        for step in case.steps]}
                    for case in cases
                ],
                "coverage": coverage,
            },
            temperature=0.0,
        )

    def repair_case(
        self,
        *,
        case: GameTestCase,
        issues: list[ReviewIssue],
        blocks: list[RequirementBlock],
        test_knowledge: TestKnowledgeContext,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        response = self._call(
            role="case_repair",
            config=config,
            system_prompt=BASE_RULES + CASE_CONTRACT_RULES + """
你是 CaseRepair。只修复列出的 Reviewer 问题，保留这条用例的测试目标、需求来源和其他正确内容。
仅使用提供的 BLOCK 作为产品预期证据；TestKnowledge 只提供实现线索。
不得新增其他用例、移除需求禁止项或丢失步骤的 source_action_order 与 repeat。输出 {"case":{...}}，case 遵循 WriterCase Schema。
禁止项只留在 forbidden_behaviors，不能当作前置状态或字符串 oracle；修复后的状态断言需要实际观测对象。动作文本描述单次操作，次数由 repeat 表达。
禁止项由后续代码审查验证实现路径；不要新增需求未定义的日志、事件或 GameplayTag 来证明没有绕过流程。
required_capabilities 只选择 capability_catalog 中的精确 ID；真实能力缺口保留在 missing_capabilities，不能通过改名或移除来隐藏。
case_id、source_unit_id、版本、审查状态和目标平台由服务端填写。""",
            payload={
                "case": case.model_dump(),
                "issues": [issue.model_dump() for issue in issues],
                "blocks": [block.model_dump() for block in blocks],
                "test_knowledge": test_knowledge.model_dump(),
                "schema": self._writer_case_schema(),
                "capability_catalog": model_catalog(),
            },
            temperature=0.0,
        )
        item = response.get("case")
        if isinstance(item, dict):
            server_fields = {"schema_version", "case_id", "source_unit_id", "review_status", "version", "target_platforms"}
            draft = {key: value for key, value in item.items() if key not in server_fields}
            if "automation" in draft:
                draft["automation"] = self._normalize_automation(draft["automation"])
            if "oracles" in draft:
                draft["oracles"] = self._normalize_baseline_oracles(draft["oracles"])
            response["case"] = {
                **draft,
                "schema_version": 1, "case_id": case.case_id,
                "source_unit_id": case.source_unit_id, "review_status": "draft",
                "version": case.version, "target_platforms": case.target_platforms,
            }
        return response

    @staticmethod
    def _normalize_automation(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        result = dict(value)
        if result.get("recommended_runner") == "manual" and result.get("eligibility") == "eligible":
            result["eligibility"] = "manual"
            result["reason"] = (str(result.get("reason") or "") + " 未提供自动化 Runner，按人工执行处理。").strip()
        elif result.get("eligibility") == "manual" and result.get("recommended_runner") not in {None, "manual"}:
            result["recommended_runner"] = "manual"
            result["reason"] = (str(result.get("reason") or "") + " 用例声明人工执行，未采用自动化 Runner 建议。").strip()
        return result

    @staticmethod
    def _normalize_baseline_oracles(value: Any) -> Any:
        if not isinstance(value, list):
            return value
        normalized = []
        for item in value:
            if not isinstance(item, dict):
                normalized.append(item)
                continue
            oracle = dict(item)
            if str(oracle.get("operator") or "").endswith("_baseline") and oracle.get("expected") in (None, ""):
                oracle["expected"] = f"{oracle.get('subject') or 'state'}@before_action"
            normalized.append(oracle)
        return normalized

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
        user_prompt = json.dumps({"role": role, "input": payload}, ensure_ascii=False, indent=2)
        budget = stage_config.get("_token_budget")
        record_call = stage_config.get("_record_llm_call")
        reservation = None
        response_meta: dict[str, Any] = {}
        started = time.perf_counter()
        outcome = "ok"
        error_category = ""
        try:
            timeout_seconds = int(stage_config.get("timeout_seconds") or 120)
            deadline = stage_config.get("_deadline_monotonic")
            if deadline is not None:
                remaining = float(deadline) - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("测试设计任务已达到最大运行时长。")
                timeout_seconds = max(1, min(timeout_seconds, int(remaining)))
            if budget is not None and not stage_config.get("mock_response"):
                try:
                    requested_output = int(stage_config.get("max_tokens") or 16384)
                except (TypeError, ValueError) as exc:
                    raise LlmConfigurationError("max_tokens 必须是正整数。") from exc
                if not 1 <= requested_output <= 65536:
                    raise LlmConfigurationError("max_tokens 必须在 1 到 65536 之间。")
                reservation = budget.reserve(system_prompt + "\n" + user_prompt, requested_output)
                stage_config["max_tokens"] = reservation.max_output_tokens
            response = chat_json(
                config=stage_config,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                timeout_seconds=timeout_seconds,
                on_response=response_meta.update,
            )
            if not isinstance(response, dict):
                raise ValueError(f"{role} 没有返回 JSON object。")
        except Exception as exc:
            outcome = "error"
            error_category = type(exc).__name__
            raise
        finally:
            charged = budget.settle(reservation, response_meta.get("usage")) if reservation is not None else 0
            if callable(record_call):
                record_call({
                    "role": role, "model": str(stage_config.get("model") or "")[:128],
                    "provider": str(stage_config.get("provider") or "")[:32],
                    "duration_seconds": round(time.perf_counter() - started, 3),
                    "status": "succeeded" if outcome == "ok" else "failed",
                    "error_category": error_category,
                    "estimated_tokens": reservation.estimated_tokens if reservation is not None else 0,
                    "charged_tokens": charged,
                    **response_meta,
                })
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
        return response

    @staticmethod
    def _writer_case_schema() -> dict[str, Any]:
        schema = copy.deepcopy(GameTestCase.model_json_schema())
        server_fields = {"schema_version", "case_id", "source_unit_id", "review_status", "version", "target_platforms"}
        for field in server_fields:
            schema.get("properties", {}).pop(field, None)
        schema["required"] = [field for field in schema.get("required", []) if field not in server_fields]
        schema["$defs"]["AutomationInfo"]["properties"]["required_capabilities"]["items"] = {
            "type": "string", "enum": sorted(CAPABILITIES),
        }
        schema["$defs"]["TestOracle"]["properties"]["operator"]["enum"] = sorted(ORACLE_OPERATORS)
        return schema

    @staticmethod
    def _stage_config(config: dict[str, Any], role: str) -> dict[str, Any]:
        result = dict(config)
        stage_configs = config.get("stages")
        if isinstance(stage_configs, dict) and isinstance(stage_configs.get(role), dict):
            result.update({
                key: value for key, value in stage_configs[role].items()
                if isinstance(key, str) and not key.startswith("_")
            })
        return result
