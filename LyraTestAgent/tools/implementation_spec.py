from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from functools import lru_cache

from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.execution_plan import strip_cpp_comments
from LyraTestAgent.tools.semantic_resolver import (
    SEMANTIC_TERMS,
    first_matching_term,
    forbidden_violations,
    negative_semantics,
    semantic_keys,
)
from LyraTestAgent.tools.test_ir import owning_test_class, parse_test_classes, matching_brace
from LyraTestAgent.tools.cpp_value_flow import (
    api_evidence, local_helper_bodies, reachable_helper_code, observation_code,
    assertion_expressions, observed_expression,
)


@dataclass(frozen=True)
class ApiBinding:
    owner: str
    method: str
    signature: str
    header: str
    access: str = "unknown"
    receiver_type: str = ""
    source_revision: str = ""
    evidence_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class RequirementBinding:
    requirement_id: str
    phase: str
    requirement: str
    semantic_keys: list[str]
    symbols: list[str]
    headers: list[str]
    functions: list[str]
    reference_file: str
    reference_method: str
    evidence: list[str]
    status: str
    binding_kind: str = "api"
    no_op_reason: str = ""
    api_bindings: list[ApiBinding] = field(default_factory=list)
    checkpoint_after: str = ""
    fixture_id: str = ""
    fixture_revision: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "requirement_id": self.requirement_id,
            "phase": self.phase,
            "requirement": self.requirement,
            "semantic_keys": self.semantic_keys,
            "symbols": self.symbols,
            "headers": self.headers,
            "functions": self.functions,
            "reference_file": self.reference_file,
            "reference_method": self.reference_method,
            "evidence": self.evidence,
            "status": self.status,
            "binding_kind": self.binding_kind,
            "no_op_reason": self.no_op_reason,
            "api_bindings": [item.to_dict() for item in self.api_bindings],
            "checkpoint_after": self.checkpoint_after,
            "fixture_id": self.fixture_id,
            "fixture_revision": self.fixture_revision,
        }


@dataclass(frozen=True)
class ImplementationSpec:
    status: str
    strategy: str
    reference_file: str
    reference_method: str
    bindings: list[RequirementBinding] = field(default_factory=list)
    forbidden_semantics: list[str] = field(default_factory=list)
    coverage: float = 0.0
    blockers: list[str] = field(default_factory=list)
    unrequested_semantics: list[str] = field(default_factory=list)
    references: list[dict[str, str]] = field(default_factory=list)
    generation_attempts: int = 0
    validation_feedback: list[str] = field(default_factory=list)
    semantic_review: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "strategy": self.strategy,
            "reference_file": self.reference_file,
            "reference_method": self.reference_method,
            "bindings": [binding.to_dict() for binding in self.bindings],
            "forbidden_semantics": self.forbidden_semantics,
            "coverage": self.coverage,
            "blockers": self.blockers,
            "unrequested_semantics": self.unrequested_semantics,
            "references": self.references,
            "generation_attempts": self.generation_attempts,
            "validation_feedback": self.validation_feedback,
            "semantic_review": self.semantic_review,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ImplementationSpec":
        bindings = [
            RequirementBinding(
                requirement_id=str(item.get("requirement_id") or ""),
                phase=str(item.get("phase") or ""),
                requirement=str(item.get("requirement") or ""),
                semantic_keys=[str(entry) for entry in item.get("semantic_keys", []) or []],
                symbols=[str(entry) for entry in item.get("symbols", []) or []],
                headers=[str(entry) for entry in item.get("headers", []) or []],
                functions=[str(entry) for entry in item.get("functions", []) or []],
                reference_file=str(item.get("reference_file") or ""),
                reference_method=str(item.get("reference_method") or ""),
                evidence=[str(entry) for entry in item.get("evidence", []) or []],
                status=str(item.get("status") or "unbound"),
                binding_kind=str(item.get("binding_kind") or "api"),
                no_op_reason=str(item.get("no_op_reason") or ""),
                checkpoint_after=str(item.get("checkpoint_after") or ""),
                fixture_id=str(item.get("fixture_id") or ""),
                fixture_revision=str(item.get("fixture_revision") or ""),
                api_bindings=[
                    ApiBinding(
                        owner=str(entry.get("owner") or ""),
                        method=str(entry.get("method") or ""),
                        signature=str(entry.get("signature") or ""),
                        header=str(entry.get("header") or ""),
                        access=str(entry.get("access") or "unknown"),
                        receiver_type=str(entry.get("receiver_type") or ""),
                        source_revision=str(entry.get("source_revision") or ""),
                        evidence_ids=[str(value) for value in entry.get("evidence_ids", []) or []],
                    )
                    for entry in item.get("api_bindings", []) or [] if isinstance(entry, dict)
                ],
            )
            for item in value.get("bindings", []) or []
            if isinstance(item, dict)
        ]
        return cls(
            status=str(value.get("status") or "blocked"),
            semantic_review=dict(value.get("semantic_review") or {}),
            strategy=str(value.get("strategy") or "none"),
            reference_file=str(value.get("reference_file") or ""),
            reference_method=str(value.get("reference_method") or ""),
            bindings=bindings,
            forbidden_semantics=[str(entry) for entry in value.get("forbidden_semantics", []) or []],
            coverage=float(value.get("coverage") or 0.0),
            blockers=[str(entry) for entry in value.get("blockers", []) or []],
            unrequested_semantics=[str(entry) for entry in value.get("unrequested_semantics", []) or []],
            references=[
                {str(key): str(entry_value) for key, entry_value in entry.items()}
                for entry in value.get("references", []) or []
                if isinstance(entry, dict)
            ],
            generation_attempts=int(value.get("generation_attempts") or 0),
            validation_feedback=[str(entry) for entry in value.get("validation_feedback", []) or []],
        )


def build_implementation_spec(
    testspec: TestSpec,
    project_root: Path,
    similar_tests: list[dict[str, Any]],
    related_sources: list[dict[str, Any]],
) -> ImplementationSpec:
    requirements = _requirements(testspec)
    forbidden = _forbidden_semantics(testspec)
    candidates = _reference_candidates(project_root, similar_tests)
    if not candidates:
        return ImplementationSpec(
            status="blocked",
            strategy="none",
            reference_file="",
            reference_method="",
            forbidden_semantics=forbidden,
            blockers=["没有可读取且包含目标 TEST_METHOD 的 CQTest 参考实现。"],
        )

    requested_semantics = {
        key for _, phase, requirement in requirements if phase in {"act", "assert"} for key in _positive_semantics(requirement)
    }
    supporting_semantics: set[str] = set()
    if requested_semantics & {"jump", "crouch", "move_forward"}:
        supporting_semantics.add("movement")
    if "item_pickup" in requested_semantics:
        supporting_semantics.add("inventory")
    behavioral_semantics = {"jump", "crouch", "move_forward", "movement", "weapon_fire", "ammo", "damage", "inventory"}
    evaluated: list[dict[str, Any]] = []
    for order, candidate in enumerate(candidates):
        candidate_bindings = _bind_requirements(requirements, candidate, related_sources)
        violations = _forbidden_violations(forbidden, candidate["method_body"] + "\n" + candidate.get("setup_text", ""))
        candidate_semantics = set(_positive_semantics(candidate["method_body"] + "\n" + candidate.get("setup_text", "")))
        extras = sorted((candidate_semantics - requested_semantics - supporting_semantics) & behavioral_semantics)
        evaluated.append(
            {
                "candidate": candidate,
                "bindings": candidate_bindings,
                "violations": violations,
                "extras": extras,
                "covered": sum(binding.status == "bound" for binding in candidate_bindings),
                "order": order,
            }
        )

    ranked = sorted(
        evaluated,
        key=lambda item: (item["covered"], -len(item["violations"]), -len(item["extras"]), -item["order"]),
        reverse=True,
    )
    primary = ranked[0]
    selected: list[dict[str, Any]] = []
    bindings: list[RequirementBinding] = []
    for binding_index in range(len(requirements)):
        options = [item for item in evaluated if item["bindings"][binding_index].status == "bound"]
        options.sort(
            key=lambda item: (
                len(item["violations"]),
                not bool(item["bindings"][binding_index].api_bindings
                         or item["bindings"][binding_index].binding_kind == "no_op"),
                len(item["extras"]),
                0 if item in selected else 1,
                0 if item["candidate"].get("cloneable") else 1,
                item["order"],
            )
        )
        chosen = options[0] if options else primary
        bindings.append(chosen["bindings"][binding_index])
        if options and chosen not in selected:
            selected.append(chosen)
    if not selected:
        selected = [primary]

    covered = sum(binding.status == "bound" for binding in bindings)
    coverage = covered / len(bindings) if bindings else 0.0
    violations = sorted({value for item in selected for value in item["violations"]})
    extras = sorted({value for item in selected for value in item["extras"]})
    reference = selected[0]["candidate"]
    blockers = [
        f"需求 {binding.requirement_id} 未绑定到参考实现：{binding.requirement}"
        for binding in bindings
        if binding.status != "bound"
    ]
    blockers.extend(f"参考实现包含用户禁止的语义：{key}" for key in violations)
    blockers.extend(f"参考实现包含用户未要求的动作语义：{key}" for key in extras)
    fully_covered = bool(bindings) and coverage == 1.0 and not blockers
    single_cloneable_reference = len(selected) == 1 and bool(reference.get("cloneable"))
    status = "executable" if fully_covered and single_cloneable_reference else "composable" if fully_covered else "draft"
    strategy = (
        "verified_reference_clone"
        if status == "executable"
        else "composed_references"
        if status == "composable"
        else "new_implementation_required"
    )
    return ImplementationSpec(
        status=status,
        strategy=strategy,
        reference_file=reference["file"],
        reference_method=reference["method"],
        bindings=bindings,
        forbidden_semantics=forbidden,
        coverage=coverage,
        blockers=blockers,
        unrequested_semantics=extras,
        references=[
            {
                "file": str(item["candidate"]["file"]),
                "method": str(item["candidate"]["method"]),
                "macro": str(item["candidate"].get("macro") or ""),
                "fixture": str(item["candidate"].get("fixture") or ""),
            }
            for item in selected
        ],
    )


def trace_markers(spec: ImplementationSpec) -> list[str]:
    return [
        f"LYRA_TRACE {binding.requirement_id} phase={binding.phase} semantics={','.join(binding.semantic_keys) or 'harness'}"
        for binding in spec.bindings
    ]


def review_generated_trace(patch_text: str, spec: ImplementationSpec) -> dict[str, Any]:
    added_text = "\n".join(
        line[1:] for line in patch_text.splitlines() if line.startswith("+") and not line.startswith("+++")
    )
    generated_method = _first_test_method(added_text)
    added_lines = added_text.splitlines()
    marker_occurrences: dict[str, list[int]] = {}
    for line_number, line in enumerate(added_lines, start=1):
        marker = re.search(r"LYRA_TRACE\s+([A-Z]+-\d+)\s", line)
        if marker:
            marker_occurrences.setdefault(marker.group(1), []).append(line_number)
    marker_locations = {requirement_id: locations[0] for requirement_id, locations in marker_occurrences.items()}
    missing = [binding.requirement_id for binding in spec.bindings if binding.requirement_id not in marker_locations]
    duplicate = [requirement_id for requirement_id, locations in marker_occurrences.items() if len(locations) != 1]
    method_start = added_text.find(generated_method) if generated_method else -1
    method_start_line = added_text.count("\n", 0, method_start) + 1 if method_start >= 0 else 0
    method_lines = generated_method.splitlines()
    method_end_line = method_start_line + len(method_lines) - 1 if method_start_line else 0
    trace_locations: dict[str, dict[str, Any]] = {}
    missing_evidence: list[str] = []
    distant_evidence: list[str] = []
    invalid_marker_locations: list[str] = []
    missing_oracles: list[str] = []
    semantic_binding_count = 0
    semantic_binding_evidence_count = 0
    oracle_binding_count = 0
    oracle_binding_evidence_count = 0
    binding_driven = spec.strategy == "llm_new_implementation"
    for binding in spec.bindings:
        marker_line = marker_locations.get(binding.requirement_id)
        marker_in_method = bool(
            marker_line and method_start_line <= marker_line <= method_end_line
        )
        if marker_in_method and marker_line:
            next_marker_line = min(
                (
                    location
                    for requirement, location in marker_locations.items()
                    if requirement != binding.requirement_id and location > marker_line
                ),
                default=method_end_line + 1,
            )
            segment_start = marker_line + 1
            segment_lines = method_lines[
                segment_start - method_start_line : next_marker_line - method_start_line
            ]
            evidence_lines = (
                [item for function in dict.fromkeys(binding.functions)
                 for item in api_evidence(added_text, binding.requirement_id, function, binding.phase, binding.checkpoint_after)]
                if binding_driven
                else _binding_evidence_lines(binding, segment_lines, segment_start)
            )
        else:
            evidence_lines = (
                [item for function in dict.fromkeys(binding.functions)
                 for item in api_evidence(added_text, binding.requirement_id, function, binding.phase, binding.checkpoint_after)]
                if binding_driven
                else _binding_evidence_lines(binding, method_lines, method_start_line)
            )
        required_evidence = list(dict.fromkeys(binding.functions if binding_driven else binding.semantic_keys))
        if required_evidence and len(evidence_lines) < len(required_evidence):
            missing_evidence.append(binding.requirement_id)
        if binding.phase in {"act", "assert"} and marker_line and not marker_in_method:
            invalid_marker_locations.append(binding.requirement_id)
        evidence_near_marker = not required_evidence
        if required_evidence:
            semantic_binding_count += 1
            evidence_near_marker = bool(
                marker_line
                and evidence_lines
                and all(marker_line <= int(item["line"]) < (next_marker_line if binding_driven and marker_in_method else marker_line + 13) for item in evidence_lines)
            )
            if evidence_near_marker:
                semantic_binding_evidence_count += 1
            else:
                distant_evidence.append(binding.requirement_id)
        oracle_evidence = True
        if binding.phase == "assert":
            oracle_binding_count += 1
            oracle_evidence = bool(
                marker_in_method
                and any(_is_assertion_evidence(line) for line in segment_lines)
            )
            if oracle_evidence:
                oracle_binding_evidence_count += 1
            else:
                missing_oracles.append(binding.requirement_id)
        trace_locations[binding.requirement_id] = {
            "marker_line": marker_line,
            "marker_in_method": marker_in_method,
            "evidence_lines": evidence_lines,
            "evidence_near_marker": evidence_near_marker,
            "oracle_evidence": oracle_evidence,
            "semantic_keys": binding.semantic_keys,
            "reference_file": binding.reference_file,
            "reference_method": binding.reference_method,
        }
    forbidden = _forbidden_violations(spec.forbidden_semantics, strip_cpp_comments(generated_method))
    semantic_trace_coverage = (
        semantic_binding_evidence_count / semantic_binding_count if semantic_binding_count else 1.0
    )
    oracle_coverage = oracle_binding_evidence_count / oracle_binding_count if oracle_binding_count else 1.0
    return {
        "status": "pass"
        if generated_method
        and not missing
        and not duplicate
        and not invalid_marker_locations
        and not missing_evidence
        and not distant_evidence
        and not missing_oracles
        and not forbidden
        and spec.coverage == 1.0
        else "fail",
        "coverage": spec.coverage,
        "semantic_trace_coverage": round(semantic_trace_coverage, 4),
        "oracle_coverage": round(oracle_coverage, 4),
        "missing_trace_ids": missing,
        "duplicate_trace_ids": duplicate,
        "invalid_marker_location_ids": invalid_marker_locations,
        "missing_code_evidence_ids": missing_evidence,
        "distant_code_evidence_ids": distant_evidence,
        "missing_oracle_evidence_ids": missing_oracles,
        "forbidden_semantics": forbidden,
        "reference_file": spec.reference_file,
        "reference_method": spec.reference_method,
        "generated_method_found": bool(generated_method),
        "trace_locations": trace_locations,
    }


def binding_evidence_lines(binding: RequirementBinding, method_text: str) -> list[dict[str, Any]]:
    return _binding_evidence_lines(binding, method_text.splitlines(), 1)


def _binding_api_evidence_lines(
    binding: RequirementBinding,
    method_lines: list[str],
    method_start_line: int,
) -> list[dict[str, Any]]:
    """Locate exact grounded API calls for LLM-generated bindings.

    This deliberately does not infer behavior from names: the binding was already
    checked against the source/API allowlist by the generator.
    """
    code_lines = [strip_cpp_comments(line) for line in method_lines]
    evidence: list[dict[str, Any]] = []
    for function in dict.fromkeys(binding.functions):
        for index, code_line in enumerate(code_lines):
            if re.search(r"\b" + re.escape(function) + r"\s*\(", code_line):
                evidence.append(
                    {
                        "semantic_key": "",
                        "api_function": function,
                        "line": method_start_line + index,
                        "code": method_lines[index].strip(),
                    }
                )
                break
    return evidence


def _is_assertion_evidence(code: str) -> bool:
    return bool(re.search(r"\b(?:ASSERT_THAT|TestTrue|TestFalse|TestEqual)\s*\(", code))


def _binding_evidence_lines(
    binding: RequirementBinding,
    method_lines: list[str],
    method_start_line: int,
) -> list[dict[str, Any]]:
    code_lines = [strip_cpp_comments(line) for line in method_lines]
    evidence: list[dict[str, Any]] = []
    for key in dict.fromkeys(binding.semantic_keys):
        patterns = list(SEMANTIC_TERMS.get(key, ()))
        matched_line = 0
        matched_text = ""
        preferred = _preferred_evidence_patterns(key, binding.phase)
        for preferred_pattern in preferred:
            for index, code_line in enumerate(code_lines):
                if index == 0 and "TEST_METHOD" in code_line:
                    continue
                if re.search(preferred_pattern, code_line, flags=re.I):
                    matched_line = method_start_line + index
                    matched_text = method_lines[index].strip()
                    break
            if matched_line:
                break
        for index, code_line in enumerate(code_lines) if not matched_line else []:
            if index == 0 and "TEST_METHOD" in code_line:
                continue
            lowered = code_line.lower()
            without_strings = re.sub(r'"(?:\\.|[^"\\])*"', '""', lowered)
            if any(pattern.lower().replace(" ", "") in without_strings.replace(" ", "") for pattern in patterns):
                matched_line = method_start_line + index
                matched_text = method_lines[index].strip()
                break
            if key == "damage" and re.search(r"health\s*<|<\s*(?:starting|initial).*health", lowered):
                matched_line = method_start_line + index
                matched_text = method_lines[index].strip()
                break
        if matched_line:
            evidence.append({"semantic_key": key, "line": matched_line, "code": matched_text})
    return evidence


def _preferred_evidence_patterns(key: str, phase: str) -> tuple[str, ...]:
    patterns: dict[tuple[str, str], tuple[str, ...]] = {
        ("weapon_fire", "act"): (r"\bFireForSeconds\s*\(", r"\bFireWeapon\s*\(", r"PerformAction\s*\([^\n]*Fire"),
        ("weapon_fire", "assert"): (r"ASSERT_THAT[^\n]*(?:Ammo|TimeSinceLastInteracted)" ,),
        ("ammo", "arrange"): (r"StartingMagazineAmmo\s*=", r"StartingAmmo\s*="),
        ("ammo", "act"): (r"GetMagazineAmmo\s*\([^)]*\)\s*<", r"CurrentMagazineAmmo\s*<", r"GetMagazineAmmo\s*\(", r"StartingMagazineAmmo"),
        ("ammo", "assert"): (r"ASSERT_THAT[^\n]*(?:Ammo|Magazine)[^\n]*<", r"ASSERT_THAT[^\n]*(?:Ammo|Magazine)"),
        ("jump", "act"): (r"->\s*Jump\s*\(", r"\.Jump\s*\("),
        ("jump", "assert"): (r"ASSERT_THAT[^\n]*IsFalling",),
        ("airborne", "assert"): (r"\bIsFalling\s*\(", r"\bMOVE_Falling\b"),
        ("grounded", "assert"): (r"\bIsMovingOnGround\s*\(", r"\bMOVE_Walking\b"),
        ("crouch", "act"): (r"Crouch\s*\(", r"InputCrouch\s*\("),
        ("move_forward", "act"): (
            r"MoveForward\s*\(",
            r"AddMovementInput\s*\(",
            r"InputActionType::MoveForward\b",
        ),
        ("horizontal_velocity", "assert"): (
            r"\bGetVelocity\s*\(", r"\bVelocity\b", r"\bSize(?:Squared)?2D\s*\(",
        ),
        ("horizontal_displacement", "assert"): (
            r"\bGetActorLocation\s*\(", r"\bDist(?:Squared)?2D\s*\(",
        ),
        ("damage", "assert"): (r"ASSERT_THAT[^\n]*Health[^\n]*<",),
    }
    return patterns.get((key, phase), ())


def preferred_evidence_patterns(key: str, phase: str) -> tuple[str, ...]:
    return _preferred_evidence_patterns(key, phase)


def _requirements(testspec: TestSpec) -> list[tuple[str, str, str]]:
    result: list[tuple[str, str, str]] = []
    for phase, values in (("arrange", testspec.arrange), ("act", testspec.act), ("assert", testspec.assert_)):
        for index, value in enumerate(values, start=1):
            result.append((f"{phase.upper()}-{index}", phase, value))
    return result


def requirements_for_testspec(testspec: TestSpec) -> list[tuple[str, str, str]]:
    return _requirements(testspec)


def design_contracts_for_testspec(testspec: TestSpec) -> dict[str, dict[str, Any]]:
    """Check that imported design contracts still describe this exact TestSpec version."""
    if not testspec.design_contracts:
        return {}
    requirements = {requirement_id: (phase, goal) for requirement_id, phase, goal in _requirements(testspec)}
    contracts: dict[str, dict[str, Any]] = {}
    for item in testspec.design_contracts:
        requirement_id = str(item.get("requirement_id") or "")
        if requirement_id in contracts or requirement_id not in requirements:
            raise ValueError(f"设计契约 ID 重复或不存在：{requirement_id}")
        phase, goal = requirements[requirement_id]
        if item.get("phase") != phase or item.get("goal") != goal:
            raise ValueError(f"设计契约与 TestSpec 不一致：{requirement_id}")
        if not str(item.get("source_id") or "").strip():
            raise ValueError(f"设计契约缺少来源 ID：{requirement_id}")
        repeat = item.get("repeat", 1)
        if phase == "act" and (type(repeat) is not int or repeat < 1):
            raise ValueError(f"设计动作次数无效：{requirement_id}")
        if phase == "assert" and str(item.get("checkpoint_after") or "") not in {
            key for key, (value_phase, _) in requirements.items() if value_phase == "act"
        }:
            raise ValueError(f"设计断言缺少有效动作 checkpoint：{requirement_id}")
        if item.get("source_kind") == "oracle" and not str(item.get("operator") or ""):
            raise ValueError(f"设计 Oracle 缺少算子：{requirement_id}")
        contracts[requirement_id] = item
    if set(contracts) != set(requirements):
        raise ValueError(f"设计契约未覆盖全部 TestSpec 条目：{sorted(set(requirements) - set(contracts))}")
    return contracts


def execution_sequence_for_testspec(testspec: TestSpec) -> list[dict[str, Any]]:
    contracts = design_contracts_for_testspec(testspec)
    requirements = _requirements(testspec)
    if not contracts:
        return execution_sequence_for_requirements(requirements)
    by_action: dict[str, list[tuple[str, str, str]]] = {
        requirement_id: [] for requirement_id, phase, _ in requirements if phase == "act"
    }
    for requirement in requirements:
        if requirement[1] == "assert":
            by_action[contracts[requirement[0]]["checkpoint_after"]].append(requirement)
    ordered = [item for item in requirements if item[1] == "arrange"]
    for action in (item for item in requirements if item[1] == "act"):
        ordered.append(action)
        ordered.extend(by_action[action[0]])
    return [{
        "requirement_id": requirement_id, "phase": phase, "text": goal,
        "semantic_keys": _positive_semantics(goal),
        "checkpoint_after": str(contracts[requirement_id].get("checkpoint_after") or ""),
    } for requirement_id, phase, goal in ordered]


def execution_sequence_for_requirements(
    requirements: list[tuple[str, str, str]],
) -> list[dict[str, Any]]:
    """Interleave state assertions after the action whose semantics they observe."""
    arrange = [item for item in requirements if item[1] == "arrange"]
    actions = [item for item in requirements if item[1] == "act"]
    assertions = [item for item in requirements if item[1] == "assert"]
    assigned: dict[str, list[tuple[str, str, str]]] = {item[0]: [] for item in actions}
    trailing: list[tuple[str, str, str]] = []
    for assertion in assertions:
        assertion_keys = set(_positive_semantics(assertion[2]))
        ranked = sorted(
            (
                (len(assertion_keys & set(_positive_semantics(action[2]))), index, action)
                for index, action in enumerate(actions)
            ),
            reverse=True,
        )
        # When multiple actions share the same amount of semantic evidence, the
        # assertion normally observes the latest matching transition.  Preferring
        # the earlier action can move a later-state assertion (for example a
        # crouched-state check) ahead of the action that creates that state.
        if ranked and ranked[0][0] > 0:
            assigned[ranked[0][2][0]].append(assertion)
        else:
            trailing.append(assertion)
    ordered = [*arrange]
    checkpoint_by_assertion = {
        assertion[0]: action_id
        for action_id, attached in assigned.items()
        for assertion in attached
    }
    for action in actions:
        ordered.append(action)
        ordered.extend(assigned[action[0]])
    ordered.extend(trailing)
    return [
        {
            "requirement_id": requirement_id,
            "phase": phase,
            "text": text,
            "semantic_keys": _positive_semantics(text),
            "checkpoint_after": checkpoint_by_assertion.get(requirement_id, ""),
        }
        for requirement_id, phase, text in ordered
    ]


def semantic_keys_for_text(text: str) -> list[str]:
    return _positive_semantics(text)


_ASSERTION_OBSERVATION_SEMANTICS = {
    "airborne",
    "grounded",
    "horizontal_velocity",
    "horizontal_displacement",
}


def semantic_keys_for_requirement(text: str, phase: str) -> list[str]:
    """Return the concrete code evidence required for one TestSpec item.

    An assertion can mention the action that created a state, such as "during a
    jump, horizontal displacement increases". Its code must prove the observed
    displacement; it should not have to invoke Jump again.
    """
    keys = _positive_semantics(text)
    if phase == "assert":
        observations = [key for key in keys if key in _ASSERTION_OBSERVATION_SEMANTICS]
        if observations:
            return observations
    return keys


def count_for_text(text: str) -> int | None:
    return _extract_count(text)


def first_test_method(text: str) -> str:
    return _first_test_method(text)


def _bind_requirements(
    requirements: list[tuple[str, str, str]],
    reference: dict[str, Any],
    related_sources: list[dict[str, Any]],
) -> list[RequirementBinding]:
    body = reference["method_body"]
    class_text = reference["class_text"]
    type_context = str(reference.get("support_text") or "") + "\n" + class_text
    setup_text = str(reference.get("setup_text") or "")
    helpers = _reference_helpers(type_context)
    reference_sources = [source for source in related_sources
                         if source.get("origin") != "reference_file_local"
                         or source.get("header") == reference.get("file")]
    bindings: list[RequirementBinding] = []
    for requirement_id, phase, requirement in requirements:
        searchable_text = reachable_helper_code(setup_text, helpers) if phase == "arrange" else body + ("\n" + setup_text if phase == "act" else "")
        searchable = searchable_text.lower()
        keys = _positive_semantics(requirement)
        negative_keys = _negative_semantics(requirement)
        count = _extract_count(requirement)
        evidence: list[str] = []
        missing: list[str] = []
        for key in keys:
            term = first_matching_term(searchable_text, key)
            if term:
                evidence.append(f"semantic:{key}:{term}")
            else:
                missing.append(key)
        if phase == "assert" and keys:
            for key in keys:
                if key not in missing and not _has_assertion_oracle(body, key):
                    missing.append(f"oracle:{key}")
            if not _assertion_matches_requested_change(body, requirement):
                missing.append("oracle:requested_state_change")
        if count is not None and count > 1:
            count_patterns = (
                rf"(?:<|<=|==)\s*{count}\b",
                rf"\b{count}\s*(?:times|次|下)",
                rf"Repeat\w*\s*\(\s*{count}\b",
            )
            if any(re.search(pattern, searchable, flags=re.I) for pattern in count_patterns):
                evidence.append(f"count:{count}")
            else:
                missing.append(f"count:{count}")
        if negative_keys:
            violations = _forbidden_violations(negative_keys, body)
            if violations:
                missing.extend(f"forbidden:{key}" for key in violations)
            else:
                evidence.extend(f"forbidden_absent:{key}" for key in negative_keys)
        if not keys and count is None and not negative_keys:
            if phase == "arrange" and any(token in searchable for token in ("before_each", "map", "world", "spawn")):
                evidence.append("harness:arrange")
            elif phase == "assert" and any(token in requirement.lower() for token in ("error", "ensure", "crash", "日志")):
                evidence.append("harness:no_fatal_log")
            else:
                missing.append("unclassified_requirement")
        active_code = setup_text if phase == "arrange" else body
        active_code = reachable_helper_code(active_code, helpers)
        sources = _source_bindings(keys, reference_sources, active_code, phase=phase,
                                   type_context=type_context, requirement=requirement)
        api_bindings = [
            ApiBinding(
                owner=item["symbol"], method=function.split("(", 1)[0].strip().split()[-1],
                signature=function, header=item["header"],
                access=item.get("access_by_function", {}).get(function, "unknown"),
                receiver_type=item["symbol"], source_revision=item.get("source_revision", ""),
            )
            for item in sources for function in item["functions"] if function.strip()
        ][:12]
        source_functions = [item.signature for item in api_bindings]
        explicit_no_op = phase == "arrange" and not source_functions and "harness:arrange" in evidence
        bindings.append(
            RequirementBinding(
                requirement_id=requirement_id,
                phase=phase,
                requirement=requirement,
                semantic_keys=keys,
                symbols=[item["symbol"] for item in sources],
                headers=[item["header"] for item in sources],
                functions=source_functions,
                reference_file=reference["file"],
                reference_method=reference["method"],
                evidence=evidence,
                status="bound" if not missing else "unbound",
                binding_kind="no_op" if explicit_no_op else "api",
                no_op_reason="参考夹具已完成该准备步骤。" if explicit_no_op else "",
                api_bindings=api_bindings,
            )
        )
    return bindings


def _source_bindings(
    keys: list[str], related_sources: list[dict[str, Any]], active_code: str = "",
    *, phase: str = "act", type_context: str = "",
    requirement: str = "",
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    terms = {term.lower() for key in keys for term in SEMANTIC_TERMS[key]}
    helpers = _reference_helpers(type_context)
    code = observation_code(active_code)
    expressions = assertion_expressions(code)
    for source in related_sources:
        callable_values = source.get("callable_functions") if "callable_functions" in source else source.get("functions", [])
        functions = [str(value) for value in callable_values or []
                     if _reference_call_has_owner(str(value), str(source.get("symbol") or ""),
                                                  code, type_context, related_sources)]
        if phase == "act":
            role_map = source.get("capabilities") or {}
            if role_map:
                allowed = {function for key in keys for function in (role_map.get(key) or {}).get("act", [])}
                functions = [function for function in functions if function in allowed]
            else:
                functions = [function for function in functions
                             if any(term.isascii() and term.replace(" ", "") in function.lower()
                                    for term in terms)]
        elif phase == "assert":
            role_map = source.get("capabilities") or {}
            if role_map:
                allowed = {function for key in keys for function in (role_map.get(key) or {}).get("assert", [])}
                functions = [function for function in functions if function in allowed]
            # A mixed predicate may mention ammo while observing a timer, or
            # mention damage while only checking permission. Bind the resource
            # being asserted, rather than borrowing its neighboring condition.
            lowered = requirement.lower()
            if any(term in lowered for term in ("生命", "血", "health")):
                functions = [function for function in functions if "health" in function.lower()]
            elif any(term in lowered for term in ("弹药", "弹匣", "ammo", "magazine")):
                if role_map:
                    resource_functions = set((role_map.get("ammo") or {}).get("assert", []))
                    functions = [function for function in functions if function in resource_functions]
                else:
                    functions = [function for function in functions if any(term in function.lower() for term in ("ammo", "magazine"))]
            functions = [function for function in functions if any(
                (set(keys) & set(_positive_semantics(expression)) or any(
                    re.search(pattern, "ASSERT_THAT(" + expression + ")", re.I)
                    for key in keys for pattern in _preferred_evidence_patterns(key, "assert")
                )) and any(observed_expression(operand, [function], set(), helpers, set())
                           for operand in _requested_observation_operands(expression, requirement))
                for position, expression in expressions
            )]
        focused = " ".join(
            [str(source.get("symbol") or ""), str(source.get("header") or ""), *functions]
        ).lower()
        if (not terms or any(term in focused for term in terms) or phase == "assert"
                or set(keys) & set(source.get("capabilities") or {})):
            symbol = str(source.get("symbol") or "")
            header = str(source.get("header") or "")
            if symbol and header and functions:
                selected.append({
                    "symbol": symbol, "header": header, "functions": functions,
                    "access_by_function": {
                        str(detail.get("name")): str(detail.get("access") or "unknown")
                        for detail in source.get("function_details", []) or [] if isinstance(detail, dict)
                    },
                    "source_revision": str(source.get("source_revision") or ""),
                })
    return selected[:4]


def _reference_call_has_owner(
    function: str, owner: str, code: str, type_context: str, sources: list[dict[str, Any]],
) -> bool:
    """Accept a supported receiver declaration, never guess an owner by name alone."""
    types = _reference_receiver_types(type_context)
    parents = {str(source.get("symbol") or ""): str(source.get("parent") or "") for source in sources}

    def compatible(receiver: str) -> bool:
        seen = set()
        while receiver and receiver not in seen:
            if receiver == owner:
                return True
            seen.add(receiver)
            receiver = parents.get(receiver, "")
        return False

    pattern = r"\b([A-Za-z_]\w*)\s*(->|::|\.)\s*" + re.escape(function) + r"\s*(?:<[^;{}()]+>)?\s*\("
    for match in re.finditer(pattern, code):
        receiver, operator = match.groups()
        if compatible(receiver if operator == "::" else types.get(receiver, "")):
            return True
    return False


@lru_cache(maxsize=64)
def _reference_helpers(context: str) -> dict[str, str]:
    return local_helper_bodies(context)


@lru_cache(maxsize=64)
def _reference_receiver_types(type_context: str) -> dict[str, str]:
    context = observation_code(type_context)
    types: dict[str, str] = {}
    for pattern in (
        r"\b([A-Za-z_]\w*)\s*[*&]\s*([A-Za-z_]\w*)",
        r"\bT(?:ObjectPtr|WeakObjectPtr|UniquePtr|SharedPtr|StrongObjectPtr)\s*<\s*([A-Za-z_]\w*)\s*>\s*([A-Za-z_]\w*)",
    ):
        for match in re.finditer(pattern, context):
            declared, variable = match.groups()
            if variable in types and types[variable] != declared:
                types[variable] = ""  # Ambiguous/shadowed receiver.
            else:
                types[variable] = declared
    return types


def _reference_candidates(project_root: Path, similar_tests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for test in similar_tests:
        implementation = test.get("implementation")
        if not isinstance(implementation, dict):
            continue
        relative = str(implementation.get("file") or "")
        method = str(implementation.get("run_filter") or "")
        path = project_root / relative
        if not relative or not method or not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        method_body = _extract_method(text, method)
        if method_body:
            method_match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method) + r"\s*\)", text)
            classes = parse_test_classes(text)
            class_info = owning_test_class(classes, method_match.start() if method_match else 0)
            first_class = min((int(item.get("start") or 0) for item in classes), default=0)
            candidates.append(
                {
                    "file": relative,
                    "method": method,
                    "method_body": method_body,
                    "class_text": str(class_info.get("class_text") or text),
                    "support_text": text[:first_class],
                    "setup_text": str(class_info.get("setup_text") or ""),
                    "macro": str(class_info.get("macro") or ""),
                    "fixture": str(class_info.get("base_fixture") or class_info.get("class_name") or ""),
                    "cloneable": bool(class_info.get("cloneable")),
                }
            )
    return candidates


def _extract_method(text: str, method: str) -> str:
    match = re.search(r"\bTEST_METHOD\s*\(\s*" + re.escape(method) + r"\s*\)\s*\{", text)
    if not match:
        return ""
    open_index = text.find("{", match.start())
    close_index = _matching_brace(text, open_index)
    return text[match.start() : close_index + 1] if close_index >= 0 else ""


def _first_test_method(text: str) -> str:
    match = re.search(r"\bTEST_METHOD\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*\{", text)
    return _extract_method(text, match.group(1)) if match else ""


def _matching_brace(text: str, open_index: int) -> int:
    return matching_brace(text, open_index)


def _positive_semantics(text: str) -> list[str]:
    return semantic_keys(text)


def _forbidden_semantics(testspec: TestSpec) -> list[str]:
    if testspec.forbidden_behaviors:
        return list(dict.fromkeys(testspec.forbidden_behaviors))
    # Negative state assertions such as "item is not in inventory" describe the
    # expected oracle, not a globally forbidden capability. Only infer fallback
    # prohibitions from the behavior summary and action requirements.
    text = " ".join([testspec.target_behavior, *testspec.act])
    return list(dict.fromkeys(negative_semantics(text)))


def _negative_semantics(text: str) -> list[str]:
    return negative_semantics(text)


def _forbidden_violations(forbidden: list[str], text: str) -> list[str]:
    return forbidden_violations(forbidden, text)


def _has_assertion_oracle(method_body: str, key: str) -> bool:
    code = observation_code(method_body)
    for _, expression in assertion_expressions(code):
        if first_matching_term(expression, key):
            return True
        if key == "damage" and re.search(r"Health\s*<|<\s*(?:Starting|Initial).*Health", expression, flags=re.I):
            return True
    preferred = _preferred_evidence_patterns(key, "assert")
    return any(re.search(pattern, code, flags=re.I) for pattern in preferred)


def _assertion_matches_requested_change(body: str, requirement: str) -> bool:
    """Permission checks cannot stand in for an observed resource decrease."""
    lowered = requirement.lower()
    decreasing = any(term in lowered for term in ("下降", "减少", "小于", "decrease", "reduced", "less than"))
    if not decreasing:
        return True
    resource = (r"[A-Za-z_]*health[A-Za-z_]*" if any(term in lowered for term in ("生命", "血", "health"))
                else r"[A-Za-z_]*(?:ammo|magazine)[A-Za-z_]*" if any(term in lowered for term in ("弹药", "弹匣", "ammo", "magazine"))
                else "")
    if not resource:
        return True
    for _, expression in assertion_expressions(observation_code(body)):
        # Require a comparison of the actual resource, not an assertion message
        # or a CanCauseDamage permission predicate. Unsupported forms stay gaps.
        if re.search(resource + r"\s*(?:\([^;]*?\))?\s*<(?![<=])", expression, re.I):
            return True
    return False


def _requested_observation_operands(expression: str, requirement: str) -> list[str]:
    """Tie a decreasing resource to its own comparison operand, not a neighbor."""
    lowered = requirement.lower()
    if not any(term in lowered for term in ("下降", "减少", "小于", "decrease", "reduced", "less than")):
        return [expression]
    resource = (r"[A-Za-z_]*health[A-Za-z_]*" if any(term in lowered for term in ("生命", "血", "health"))
                else r"[A-Za-z_]*(?:ammo|magazine)[A-Za-z_]*" if any(term in lowered for term in ("弹药", "弹匣", "ammo", "magazine"))
                else "")
    if not resource:
        return [expression]
    return [match.group(1) for match in re.finditer(
        r"(" + resource + r"\s*(?:\([^;<>]*?\))?)\s*<(?![<=])", expression, re.I,
    )]


def _extract_count(text: str) -> int | None:
    digit = re.search(r"(\d+)\s*(?:次|下|遍|times?)", text, flags=re.I)
    if digit:
        return int(digit.group(1))
    chinese = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    match = re.search(r"([一二两三四五六七八九十])\s*(?:次|下|遍)", text)
    return chinese.get(match.group(1)) if match else None
