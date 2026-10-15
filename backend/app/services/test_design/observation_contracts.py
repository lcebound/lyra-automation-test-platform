"""Semantic checks reusable at design and implementation boundaries."""
from __future__ import annotations

import re

from app.services.test_design.schemas import GameTestCase


ORACLE_OPERATORS = frozenset({
    "equals", "not_equals", "greater_than", "greater_than_or_equal", "less_than",
    "less_than_or_equal", "equals_baseline", "greater_than_baseline", "less_than_baseline",
    "contains", "not_contains", "satisfies",
})
EXECUTION_PROHIBITION = re.compile(r"^(?:不得|禁止|严禁|不允许|must\s+not\b|do\s+not\b|never\b)", re.IGNORECASE)


def observation_errors(case: GameTestCase) -> list[str]:
    errors = []
    oracle_by_id = {oracle.oracle_id: oracle for oracle in case.oracles}
    for step in case.steps:
        if step.expected_oracle_refs and len(step.expected_oracle_refs) != len(step.expected):
            errors.append(f"{case.case_id}/{step.step_id} 预期与 Oracle 覆盖映射长度不一致。")
        for references in step.expected_oracle_refs:
            for oracle_id in references:
                oracle = oracle_by_id.get(oracle_id)
                if oracle is None or oracle.checkpoint_after != step.step_id:
                    errors.append(f"{case.case_id}/{step.step_id} 覆盖映射引用了不存在或属于其他步骤的 Oracle：{oracle_id}")
    for item in case.preconditions:
        if EXECUTION_PROHIBITION.match(item.text.strip()) or item.text.strip() in case.forbidden_behaviors:
            errors.append(f"{case.case_id}/{item.id} 将执行禁止项放入前置状态，应仅保留在 forbidden_behaviors。")
    for oracle in case.oracles:
        location = f"{case.case_id}/{oracle.oracle_id}"
        value = oracle.expected
        if oracle.operator not in ORACLE_OPERATORS:
            errors.append(f"{location} 使用未登记的 oracle 算子：{oracle.operator}")
        if oracle.operator.endswith("_baseline"):
            if not isinstance(value, str) or not value.strip() or re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value.strip()):
                errors.append(f"{location} 基线断言必须引用动作前观测对象，不能使用固定值或空值。")
        if EXECUTION_PROHIBITION.match(str(value).strip()) or str(value).strip() in case.forbidden_behaviors:
            errors.append(f"{location} 将执行禁止项当作状态断言，应保留约束并选择实际可观测状态。")
    return errors
