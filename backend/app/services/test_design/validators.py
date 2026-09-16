from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Iterable

from app.services.test_design.schemas import (
    BlockRange,
    GameTestCase,
    IntegrationLogicalUnit,
    LogicalUnit,
    RequirementBlock,
    UnitPlan,
    ValidationReport,
)


WEAK_ASSERTIONS = re.compile(
    r"^(验证|检查|确认)?\s*(功能|系统|结果|行为|状态)?\s*(正常|正确|符合预期|无异常)\s*[。.!！]?$",
    re.IGNORECASE,
)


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
            if plan.block_roles.get(block_id) == "primary":
                errors.append(f"{unit.unit_id} 将 primary BLOCK {block_id} 错用为 support。")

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
) -> ValidationReport:
    errors: list[str] = []
    warnings: list[str] = []
    block_ids = {block.block_id for block in blocks}
    if isinstance(unit, LogicalUnit):
        allowed_refs = set(unit.primary_block_ids) | set(unit.support_block_ids)
    else:
        allowed_refs = set(unit.evidence_block_ids) | set(unit.support_block_ids)
    case_ids = [case.case_id for case in cases]
    duplicates = sorted(value for value, count in Counter(case_ids).items() if count > 1)
    if duplicates:
        errors.append("用例 ID 重复：" + "、".join(duplicates))

    for case in cases:
        prefix = case.case_id
        if case.source_unit_id != unit.unit_id:
            errors.append(f"{prefix} 的 source_unit_id 与当前 Unit 不一致。")
        refs = {ref.block_id for ref in case.requirement_refs}
        unknown = refs - block_ids
        outside = refs - allowed_refs
        if unknown:
            errors.append(f"{prefix} 引用了不存在的 BLOCK：{'、'.join(sorted(unknown))}")
        if outside:
            errors.append(f"{prefix} 引用了当前 Unit 上下文之外的 BLOCK：{'、'.join(sorted(outside))}")
        step_ids = [step.step_id for step in case.steps]
        if len(step_ids) != len(set(step_ids)):
            errors.append(f"{prefix} 的 step_id 重复。")
        expected_count = 0
        for step in case.steps:
            expected_count += len(step.expected)
            for expected in step.expected:
                if WEAK_ASSERTIONS.match(expected.strip()):
                    errors.append(f"{prefix}/{step.step_id} 包含空洞预期：{expected}")
            if step.expected and not step.evidence_refs:
                errors.append(f"{prefix}/{step.step_id} 有预期结果但没有 evidence_refs。")
            bad_refs = set(step.evidence_refs) - allowed_refs
            if bad_refs:
                errors.append(f"{prefix}/{step.step_id} 的 evidence_refs 越界：{'、'.join(sorted(bad_refs))}")
        oracle_ids = [oracle.oracle_id for oracle in case.oracles]
        if len(oracle_ids) != len(set(oracle_ids)):
            errors.append(f"{prefix} 的 oracle_id 重复。")
        for oracle in case.oracles:
            if oracle.checkpoint_after not in step_ids:
                errors.append(f"{prefix}/{oracle.oracle_id} 的 checkpoint_after 不存在。")
            if not oracle.evidence_refs:
                errors.append(f"{prefix}/{oracle.oracle_id} 没有需求证据。")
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

    return ValidationReport(
        valid=not errors,
        errors=_unique(errors),
        warnings=_unique(warnings),
        metrics={"case_count": len(cases), "oracle_count": sum(len(case.oracles) for case in cases)},
    )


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
