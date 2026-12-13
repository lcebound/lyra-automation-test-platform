from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Iterable
from app.services.test_design.capability_catalog import CAPABILITIES
from app.services.test_design.observation_contracts import observation_errors
from app.services.test_design.source_literals import audit_literal

from app.services.test_design.schemas import (
    BlockRange,
    DerivedOracle,
    GameTestCase,
    GameDomainContext,
    IntegrationLogicalUnit,
    LogicalUnit,
    OrderedAction,
    RequirementReview,
    RequirementBlock,
    UnitPlan,
    ValidationReport,
)


WEAK_ASSERTIONS = re.compile(
    r"^(验证|检查|确认)?\s*(功能|系统|结果|行为|状态)?\s*(正常|正确|符合预期|无异常)\s*[。.!！]?$",
    re.IGNORECASE,
)


def validate_requirement_sources(
    review: RequirementReview, content: str, domain: GameDomainContext | None = None,
) -> ValidationReport:
    """Check citations, without inferring what the requirement means."""
    errors: list[str] = []
    lines = content.splitlines()
    for fact in review.facts:
        span = fact.source_span
        if span is None or span.start_line < 1 or span.end_line > len(lines):
            errors.append(f"{fact.fact_id} 缺少有效的原文行范围。")
    for question in review.questions:
        if not question.related_lines or any(line < 1 or line > len(lines) for line in question.related_lines):
            errors.append(f"{question.question_id} 缺少有效的原文问题来源。")
        valid_rules = {item.evidence_id for item in (domain.rules if domain else [])}
        if domain:
            valid_rules.update(item.evidence_id for group in domain.conflicts for item in group)
        if set(question.domain_rule_refs) - valid_rules:
            errors.append(f"{question.question_id} 引用了不存在的领域规则。")
    return ValidationReport(valid=not errors, errors=errors)

def validate_block_ranges(ranges: list[BlockRange], line_count: int) -> ValidationReport:
    errors: list[str] = []
    warnings: list[str] = []
    if line_count < 1:
        errors.append("最终需求没有可分块的内容。")
    if not ranges:
        errors.append("BLOCK 计划为空。")
        return ValidationReport(valid=False, errors=errors)

    ordered = sorted(ranges, key=lambda value: (value.start_line, value.end_line))
    expected_line = 1
    for index, block in enumerate(ordered, start=1):
        if block.end_line < block.start_line:
            errors.append(f"第 {index} 个 BLOCK 的结束行小于开始行。")
        if block.start_line < 1 or block.end_line > line_count:
            errors.append(f"第 {index} 个 BLOCK 越界：{block.start_line}-{block.end_line}，总行数 {line_count}。")
        if block.start_line > expected_line:
            errors.append(f"BLOCK 在第 {expected_line}-{block.start_line - 1} 行存在遗漏。")
        elif block.start_line < expected_line:
            errors.append(f"BLOCK 在第 {block.start_line}-{expected_line - 1} 行存在重叠。")
        expected_line = max(expected_line, block.end_line + 1)
    if expected_line <= line_count:
        errors.append(f"BLOCK 未覆盖第 {expected_line}-{line_count} 行。")
    return ValidationReport(
        valid=not errors,
        errors=errors,
        warnings=warnings,
        metrics={"line_count": line_count, "block_count": len(ranges)},
    )


def validate_blocks_against_content(blocks: list[RequirementBlock], content: str) -> ValidationReport:
    lines = content.splitlines()
    range_report = validate_block_ranges(
        [
            BlockRange(
                type=block.type,
                title=block.title,
                start_line=block.start_line,
                end_line=block.end_line,
                fact_ids=block.fact_ids,
            )
            for block in blocks
        ],
        len(lines),
    )
    errors = list(range_report.errors)
    for block in blocks:
        expected = "\n".join(lines[block.start_line - 1 : block.end_line])
        if block.text != expected:
            errors.append(f"{block.block_id} 正文不是从最终需求按行截取得到。")
    return ValidationReport(
        valid=not errors,
        errors=errors,
        warnings=range_report.warnings,
        metrics=range_report.metrics,
    )


def validate_unit_plan(plan: UnitPlan, blocks: list[RequirementBlock]) -> ValidationReport:
    errors: list[str] = []
    warnings: list[str] = list(plan.warnings)
    block_ids = {block.block_id for block in blocks}
    role_ids = set(plan.block_roles)
    missing_roles = sorted(block_ids - role_ids)
    unknown_roles = sorted(role_ids - block_ids)
    if missing_roles:
        errors.append("以下 BLOCK 没有角色登记：" + "、".join(missing_roles))
    if unknown_roles:
        errors.append("block_roles 引用了不存在的 BLOCK：" + "、".join(unknown_roles))

    lu_ids = [unit.unit_id for unit in plan.lus]
    ilu_ids = [unit.unit_id for unit in plan.ilus]
    duplicate_units = sorted(value for value, count in Counter(lu_ids + ilu_ids).items() if count > 1)
    if duplicate_units:
        errors.append("Unit ID 重复：" + "、".join(duplicate_units))
    valid_lu_ids = set(lu_ids)
    primary_owners: dict[str, list[str]] = defaultdict(list)
    referenced_support: set[str] = set()

    for unit in plan.lus:
        _validate_lu(unit, block_ids, errors)
        for block_id in unit.primary_block_ids:
            primary_owners[block_id].append(unit.unit_id)
            if plan.block_roles.get(block_id) != "primary":
                errors.append(f"{unit.unit_id} 将 {block_id} 作为 primary，但总账角色不是 primary。")
        for block_id in unit.support_block_ids:
            referenced_support.add(block_id)

    for block_id, role in plan.block_roles.items():
        owners = primary_owners.get(block_id, [])
        if role == "primary" and len(owners) != 1:
            errors.append(f"primary BLOCK {block_id} 必须唯一归属一个 LU，当前归属 {owners or '无'}。")
        if role == "support" and block_id not in referenced_support:
            warnings.append(f"support BLOCK {block_id} 尚未被 LU 引用。")

    for ilu in plan.ilus:
        _validate_ilu(ilu, valid_lu_ids, block_ids, plan, errors)
        referenced_support.update(ilu.support_block_ids)

    return ValidationReport(
        valid=not errors,
        errors=errors,
        warnings=_unique(warnings),
        metrics={"lu_count": len(plan.lus), "ilu_count": len(plan.ilus), "block_count": len(blocks)},
    )


def _validate_lu(unit: LogicalUnit, block_ids: set[str], errors: list[str]) -> None:
    unknown = (set(unit.primary_block_ids) | set(unit.support_block_ids)) - block_ids
    if unknown:
        errors.append(f"{unit.unit_id} 引用了不存在的 BLOCK：{'、'.join(sorted(unknown))}")
    overlap = set(unit.primary_block_ids) & set(unit.support_block_ids)
    if overlap:
        errors.append(f"{unit.unit_id} 的 primary/support 重叠：{'、'.join(sorted(overlap))}")


def _validate_ilu(
    unit: IntegrationLogicalUnit,
    valid_lu_ids: set[str],
    block_ids: set[str],
    plan: UnitPlan,
    errors: list[str],
) -> None:
    covered = set(unit.covered_lu_ids)
    if len(covered) < 2:
        errors.append(f"{unit.unit_id} 至少需要覆盖两个不同 LU。")
    unknown_lus = covered - valid_lu_ids
    if unknown_lus:
        errors.append(f"{unit.unit_id} 引用了不存在的 LU：{'、'.join(sorted(unknown_lus))}")
    unknown_blocks = (set(unit.evidence_block_ids) | set(unit.support_block_ids)) - block_ids
    if unknown_blocks:
        errors.append(f"{unit.unit_id} 引用了不存在的 BLOCK：{'、'.join(sorted(unknown_blocks))}")
    if unit.evidence_block_ids and all(plan.block_roles.get(value) == "support_only" for value in unit.evidence_block_ids):
        errors.append(f"{unit.unit_id} 的 evidence BLOCK 不能全部是 support_only。")
    for handoff in unit.handoffs:
        if handoff.from_lu_id not in covered or handoff.to_lu_id not in covered:
            errors.append(f"{unit.unit_id} 的 handoff 必须连接 covered_lu_ids 内的 LU。")
        if handoff.from_lu_id == handoff.to_lu_id:
            errors.append(f"{unit.unit_id} 的 handoff 不能自环。")


def validate_cases(
    cases: list[GameTestCase],
    unit: LogicalUnit | IntegrationLogicalUnit,
    blocks: list[RequirementBlock],
    implementation_ids: set[str] | None = None,
    required_forbidden: list[str] | None = None,
    allowed_forbidden: list[str] | None = None,
    ordered_actions: list[OrderedAction] | None = None,
    derived_oracles: list[DerivedOracle] | None = None,
    game_domain: GameDomainContext | None = None,
) -> ValidationReport:
    errors: list[str] = []
    warnings: list[str] = []
    block_ids = {block.block_id for block in blocks}
    if isinstance(unit, LogicalUnit):
        allowed_refs = set(unit.primary_block_ids) | set(unit.support_block_ids)
    else:
        allowed_refs = set(unit.evidence_block_ids) | set(unit.support_block_ids)
    allowed_implementation = implementation_ids or set()
    owner_ids = set(unit.primary_block_ids if isinstance(unit, LogicalUnit) else unit.evidence_block_ids)
    case_ids = [case.case_id for case in cases]
    duplicates = sorted(value for value, count in Counter(case_ids).items() if count > 1)
    if duplicates:
        errors.append("用例 ID 重复：" + "、".join(duplicates))

    for case in cases:
        prefix = case.case_id
        allowed_rules = {item.evidence_id: item for item in (game_domain.rules if game_domain else [])}
        unknown_rules = set(case.domain_rule_refs) - set(allowed_rules)
        if unknown_rules:
            errors.append(f"{prefix} 的 domain_rule_refs 无适用来源：{'、'.join(sorted(unknown_rules))}")
        expected_snapshots = [allowed_rules[ref].model_dump() for ref in dict.fromkeys(case.domain_rule_refs)
                              if ref in allowed_rules]
        if [item.model_dump() for item in case.domain_rule_evidence] != expected_snapshots:
            errors.append(f"{prefix} 的领域规则快照与本次检索证据不一致。")
        domain_texts = [allowed_rules[ref].text for ref in case.domain_rule_refs if ref in allowed_rules]
        errors.extend(observation_errors(case))
        if case.source_unit_id != unit.unit_id:
            errors.append(f"{prefix} 的 source_unit_id 与当前 Unit 不一致。")
        refs = {ref.block_id for ref in case.requirement_refs}
        unknown = refs - block_ids
        outside = refs - allowed_refs
        if unknown:
            errors.append(f"{prefix} 引用了不存在的 BLOCK：{'、'.join(sorted(unknown))}")
        if outside:
            errors.append(f"{prefix} 引用了当前 Unit 上下文之外的 BLOCK：{'、'.join(sorted(outside))}")
        for constraint in case.forbidden_behaviors:
            if not constraint.strip() or not any(
                constraint in block.text for block in blocks if block.block_id in refs
            ):
                errors.append(f"{prefix} 的测试实现禁止项没有所引用 BLOCK 的原文来源：{constraint}")
        for constraint in required_forbidden or []:
            if constraint not in case.forbidden_behaviors:
                errors.append(f"{prefix} 丢失需求禁止项：{constraint}")
        if allowed_forbidden is not None:
            invented = set(case.forbidden_behaviors) - set(allowed_forbidden)
            if invented:
                errors.append(f"{prefix} 添加了需求未声明的禁止项：{'、'.join(sorted(invented))}")
        if case.automation.eligibility == "eligible" and case.automation.recommended_runner == "manual":
            errors.append(f"{prefix} 声称 eligible，但 recommended_runner 为 manual。")
        if case.automation.eligibility == "manual" and case.automation.recommended_runner != "manual":
            errors.append(f"{prefix} 声称 manual，但推荐了自动化 Runner。")
        unknown_capabilities = set(case.automation.required_capabilities) - set(CAPABILITIES)
        if unknown_capabilities:
            errors.append(f"{prefix} required_capabilities 必须使用能力目录 ID：{'、'.join(sorted(unknown_capabilities))}；真实能力缺口应放入 missing_capabilities。")
        for ref in case.requirement_refs:
            block = next((item for item in blocks if item.block_id == ref.block_id), None)
            if block is not None:
                unknown_facts = set(ref.fact_ids) - set(block.fact_ids)
                if unknown_facts:
                    errors.append(f"{prefix}/{ref.block_id} 的 fact_ids 不存在：{'、'.join(sorted(unknown_facts))}")
        for precondition in case.preconditions:
            _validate_evidence_refs(errors, f"{prefix}/{precondition.id}", precondition.evidence_refs, allowed_refs)
            _validate_implementation_refs(errors, f"{prefix}/{precondition.id}", precondition.implementation_refs, allowed_implementation)
        step_ids = [step.step_id for step in case.steps]
        if len(step_ids) != len(set(step_ids)):
            errors.append(f"{prefix} 的 step_id 重复。")
        required_actions = [
            action for action in ordered_actions or []
            if any(
                block.block_id in owner_ids and block.block_id in refs
                and block.start_line <= action.source_line <= block.end_line
                for block in blocks
            )
        ]
        action_positions: dict[int, int] = {}
        required_orders = {action.order for action in required_actions}
        for position, step in enumerate(case.steps):
            if step.source_action_order is None:
                continue
            order = step.source_action_order
            if ordered_actions is not None and order not in required_orders:
                errors.append(f"{prefix}/{step.step_id} 的 source_action_order={order} 不属于本用例需求动作。")
            if order in action_positions:
                errors.append(f"{prefix} 的 source_action_order={order} 被多个步骤重复使用。")
            action_positions[order] = position
        for action in required_actions:
            position = action_positions.get(action.order)
            if position is None:
                errors.append(f"{prefix} 丢失有序动作 {action.order}：{action.text}")
            elif case.steps[position].repeat != action.repeat:
                errors.append(
                    f"{prefix}/{case.steps[position].step_id} 的 repeat 应为 {action.repeat}"
                    f"（有序动作 {action.order}：{action.text}）。"
                )
        present_orders = (sorted(action_positions) if ordered_actions is None else
                          [action.order for action in required_actions if action.order in action_positions])
        if any(action_positions[left] >= action_positions[right] for left, right in zip(present_orders, present_orders[1:])):
            errors.append(f"{prefix} 的有序动作步骤顺序与需求不一致。")
        expected_count = 0
        for step in case.steps:
            if step.until is not None:
                from app.services.test_design.observation_contracts import ORACLE_OPERATORS

                if step.until.operator not in ORACLE_OPERATORS:
                    errors.append(f"{prefix}/{step.step_id} 的 until.operator 不受支持。")
                _validate_evidence_refs(errors, f"{prefix}/{step.step_id}/until", step.until.evidence_refs, allowed_refs)
            expected_count += len(step.expected)
            for expected in step.expected:
                if WEAK_ASSERTIONS.match(expected.strip()):
                    errors.append(f"{prefix}/{step.step_id} 包含空洞预期：{expected}")
            if step.expected and not step.evidence_refs:
                errors.append(f"{prefix}/{step.step_id} 有预期结果但没有 evidence_refs。")
            _validate_evidence_refs(errors, f"{prefix}/{step.step_id}", step.evidence_refs, allowed_refs)
            _validate_implementation_refs(errors, f"{prefix}/{step.step_id}", step.implementation_refs, allowed_implementation)
            if step.repeat_evidence or step.repeat > 1:
                literal_errors, literal_warnings = audit_literal(
                    step.repeat, step.repeat_evidence,
                    [block.text for block in blocks if block.block_id in step.evidence_refs] + domain_texts,
                    f"{prefix}/{step.step_id}/repeat",
                )
                errors.extend(literal_errors)
                warnings.extend(literal_warnings)
        oracle_ids = [oracle.oracle_id for oracle in case.oracles]
        if len(oracle_ids) != len(set(oracle_ids)):
            errors.append(f"{prefix} 的 oracle_id 重复。")
        for oracle in case.oracles:
            if oracle.checkpoint_after not in step_ids:
                errors.append(f"{prefix}/{oracle.oracle_id} 的 checkpoint_after 不存在。")
            if oracle.operator.endswith("_baseline") and oracle.expected in (None, ""):
                errors.append(f"{prefix}/{oracle.oracle_id} 缺少动作前基线引用。")
            if not oracle.evidence_refs:
                errors.append(f"{prefix}/{oracle.oracle_id} 没有需求证据。")
            _validate_evidence_refs(errors, f"{prefix}/{oracle.oracle_id}", oracle.evidence_refs, allowed_refs)
            _validate_implementation_refs(errors, f"{prefix}/{oracle.oracle_id}", oracle.implementation_refs, allowed_implementation)
            literal_errors, literal_warnings = audit_literal(
                oracle.expected, oracle.literal_evidence,
                [block.text for block in blocks if block.block_id in oracle.evidence_refs] + domain_texts,
                f"{prefix}/{oracle.oracle_id}/expected",
            )
            errors.extend(literal_errors)
            warnings.extend(literal_warnings)
        if expected_count == 0 and not case.oracles:
            errors.append(f"{prefix} 没有可判断的预期结果或 oracle。")
        if case.case_type == "network":
            if case.environment.net_mode == "standalone" or case.environment.client_count < 2:
                errors.append(f"{prefix} 是 network 用例，但没有声明多人运行拓扑。")
            if case.environment.authority_expectation not in {"server", "both"}:
                warnings.append(f"{prefix} 是 network 用例，但没有服务端观察要求。")
        if case.case_type == "performance" and not any(
            token in str(oracle.expected).lower() for oracle in case.oracles for token in ("ms", "fps", "%", "mb")
        ):
            errors.append(f"{prefix} 是 performance 用例，但 oracle 缺少明确单位。")
        if isinstance(unit, IntegrationLogicalUnit):
            if case.case_type != "integration" and case.case_type != "network":
                warnings.append(f"{prefix} 来源于 ILU，case_type 建议为 integration 或 network。")
            if len(case.steps) < 2 or len([step for step in case.steps if step.expected]) < 2:
                errors.append(f"{prefix} 来源于 ILU，必须同时验证中间状态和最终闭环。")

    for derived in derived_oracles or []:
        source_owner_ids = {
            block.block_id for block in blocks
            if block.block_id in owner_ids
            and any(block.start_line <= line <= block.end_line for line in derived.source_lines)
        }
        if not source_owner_ids:
            continue
        matched_case = next((case for case in cases if any(
            oracle.operator == derived.operator
            and bool(set(oracle.evidence_refs) & source_owner_ids)
            and (derived.subject in oracle.subject or oracle.subject in derived.subject)
            and (
                derived.operator.endswith("_baseline")
                or str(oracle.expected).strip() == str(derived.expected).strip()
            )
            for oracle in case.oracles
        )), None)
        if matched_case is None:
            errors.append(f"需求结果 {derived.oracle_id} 未被用例 oracle 覆盖：{derived.subject} {derived.operator} {derived.expected}")
        elif derived.condition and not any(derived.condition in item.text for item in matched_case.preconditions):
            errors.append(f"{matched_case.case_id} 的 oracle {derived.oracle_id} 缺少条件前置：{derived.condition}")

    return ValidationReport(
        valid=not errors,
        errors=_unique(errors),
        warnings=_unique(warnings),
        metrics={"case_count": len(cases), "oracle_count": sum(len(case.oracles) for case in cases)},
    )


def _validate_evidence_refs(errors: list[str], location: str, refs: list[str], allowed: set[str]) -> None:
    unknown = set(refs) - allowed
    if unknown:
        errors.append(f"{location} 的 evidence_refs 越界：{'、'.join(sorted(unknown))}")


def _validate_implementation_refs(errors: list[str], location: str, refs: list[str], allowed: set[str]) -> None:
    unknown = set(refs) - allowed
    if unknown:
        errors.append(f"{location} 的 implementation_refs 无来源：{'、'.join(sorted(unknown))}")


def build_coverage(cases: Iterable[GameTestCase], blocks: list[RequirementBlock], plan: UnitPlan) -> dict:
    by_block: dict[str, list[str]] = {block.block_id: [] for block in blocks}
    risk_types: dict[str, set[str]] = {block.block_id: set() for block in blocks}
    for case in cases:
        for ref in case.requirement_refs:
            if ref.block_id in by_block:
                by_block[ref.block_id].append(case.case_id)
                risk_types[ref.block_id].add(case.case_type)
    uncovered_primary = [
        block_id
        for block_id, role in plan.block_roles.items()
        if role == "primary" and not by_block.get(block_id)
    ]
    return {
        "blocks": [
            {
                "block_id": block.block_id,
                "title": block.title,
                "role": plan.block_roles.get(block.block_id, "unknown"),
                "case_ids": by_block[block.block_id],
                "case_types": sorted(risk_types[block.block_id]),
            }
            for block in blocks
        ],
        "uncovered_primary_block_ids": uncovered_primary,
        "valid": not uncovered_primary,
    }


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))
