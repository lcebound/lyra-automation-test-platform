from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from LyraTestAgent.tools.implementation_spec import (
    count_for_text, design_contracts_for_testspec, execution_sequence_for_testspec,
)
from LyraTestAgent.tools.testspec import TestSpec


@dataclass(frozen=True)
class RequirementContract:
    """A behavior-neutral requirement consumed by the implementation planner.

    ``goal`` deliberately preserves the user's wording.  Capability discovery may
    use semantic search, but correctness gates must be backed by API/source/runtime
    evidence rather than by a fixed behavior keyword list.
    """

    requirement_id: str
    phase: str
    intent: str
    subject: str
    goal: str
    operator: str = ""
    expected: Any = None
    checkpoint_after: str = ""
    source_id: str = ""
    source_kind: str = ""
    requirement_refs: list[str] = field(default_factory=list)
    implementation_refs: list[str] = field(default_factory=list)
    constraints: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requirement_id": self.requirement_id,
            "phase": self.phase,
            "intent": self.intent,
            "subject": self.subject,
            "goal": self.goal,
            "operator": self.operator,
            "expected": self.expected,
            "checkpoint_after": self.checkpoint_after,
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "requirement_refs": self.requirement_refs,
            "implementation_refs": self.implementation_refs,
            "constraints": self.constraints,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RequirementContract":
        return cls(
            requirement_id=str(value.get("requirement_id") or ""),
            phase=str(value.get("phase") or ""),
            intent=str(value.get("intent") or ""),
            subject=str(value.get("subject") or "test_subject"),
            goal=str(value.get("goal") or value.get("text") or ""),
            operator=str(value.get("operator") or ""),
            expected=value.get("expected"),
            checkpoint_after=str(value.get("checkpoint_after") or ""),
            source_id=str(value.get("source_id") or ""),
            source_kind=str(value.get("source_kind") or ""),
            requirement_refs=[str(item) for item in value.get("requirement_refs", []) or []],
            implementation_refs=[str(item) for item in value.get("implementation_refs", []) or []],
            constraints=dict(value.get("constraints") or {}),
        )


def compile_requirement_contracts(testspec: TestSpec) -> list[RequirementContract]:
    requirements = [
        *((f"ARRANGE-{index}", "arrange", text) for index, text in enumerate(testspec.arrange, 1)),
        *((f"ACT-{index}", "act", text) for index, text in enumerate(testspec.act, 1)),
        *((f"ASSERT-{index}", "assert", text) for index, text in enumerate(testspec.assert_, 1)),
    ]
    sequence = {
        str(item["requirement_id"]): item
        for item in execution_sequence_for_testspec(testspec)
    }
    design_contracts = design_contracts_for_testspec(testspec)
    subject = testspec.source_dependencies[0] if testspec.source_dependencies else "test_subject"
    return [
        _compile_contract(requirement_id, phase, text, subject, sequence.get(requirement_id, {}), design_contracts.get(requirement_id))
        for requirement_id, phase, text in requirements
    ]


def _compile_contract(
    requirement_id: str,
    phase: str,
    text: str,
    subject: str,
    sequence_item: dict[str, Any],
    design_contract: dict[str, Any] | None = None,
) -> RequirementContract:
    operator, expected = _oracle(text) if phase == "assert" else ("", None)
    if design_contract is not None and phase == "assert":
        operator = str(design_contract.get("operator") or "satisfies")
        expected = design_contract.get("expected")
    count = count_for_text(text) if design_contract is None else design_contract.get("repeat") if phase == "act" else None
    constraints: dict[str, Any] = {}
    if count is not None:
        constraints["count"] = int(count)
    if design_contract is not None and phase == "act" and design_contract.get("source_action_order") is not None:
        constraints["source_action_order"] = int(design_contract["source_action_order"])
    timeout = _number_before(text, ("秒", "seconds", "second")) if design_contract is None else design_contract.get("timeout_seconds")
    if timeout is not None:
        constraints["timeout_seconds"] = float(timeout)
    return RequirementContract(
        requirement_id=requirement_id,
        phase=phase,
        intent={"arrange": "setup", "act": "invoke", "assert": "observe"}[phase],
        subject=str(design_contract.get("subject") or subject) if design_contract else subject,
        goal=text,
        operator=operator,
        expected=expected,
        checkpoint_after=str(sequence_item.get("checkpoint_after") or ""),
        source_id=str(design_contract.get("source_id") or "") if design_contract else "",
        source_kind=str(design_contract.get("source_kind") or "") if design_contract else "",
        requirement_refs=[str(item) for item in design_contract.get("evidence_refs", []) or []] if design_contract else [],
        implementation_refs=[str(item) for item in design_contract.get("implementation_refs", []) or []] if design_contract else [],
        constraints=constraints,
    )


def _oracle(text: str) -> tuple[str, Any]:
    lowered = text.lower()
    number = _first_number(text)
    if any(value in lowered for value in ("不小于", "至少", ">=", "greater than or equal")):
        return "greater_than_or_equal", number
    if any(value in lowered for value in ("大于", "超过", ">", "greater than")):
        return "greater_than", number
    if any(value in lowered for value in ("不大于", "至多", "<=", "less than or equal")):
        return "less_than_or_equal", number
    if any(value in lowered for value in ("小于", "低于", "<", "less than")):
        return "less_than", number
    if any(value in lowered for value in ("增加", "上升", "变大", "increase")):
        return "increases", number
    if any(value in lowered for value in ("减少", "下降", "变小", "decrease")):
        return "decreases", number
    if any(value in lowered for value in ("不包含", "不存在", "without", "not contain")):
        return "not_contains", False
    if any(value in lowered for value in ("包含", "存在", "contains", "has ")):
        return "contains", True
    if any(value in lowered for value in ("为假", "false", "未进入", "没有进入")):
        return "equals", False
    if any(value in lowered for value in ("为真", "true", "进入", "处于", "保持")):
        return "equals", True if number is None else number
    return "satisfies", number


def _first_number(text: str) -> float | int | None:
    match = re.search(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)", text)
    if not match:
        return None
    value = float(match.group(1))
    return int(value) if value.is_integer() else value


def _number_before(text: str, units: tuple[str, ...]) -> float | int | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:" + "|".join(re.escape(unit) for unit in units) + r")", text, re.I)
    if not match:
        return None
    value = float(match.group(1))
    return int(value) if value.is_integer() else value
