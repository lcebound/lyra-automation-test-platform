from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.api_capabilities import select_allowed_api_sources
from LyraTestAgent.tools.implementation_spec import (
    ImplementationSpec,
    build_implementation_spec,
    requirements_for_testspec,
)
from LyraTestAgent.tools.plan_verifier import verify_execution_plan
from LyraTestAgent.tools.requirement_contract import RequirementContract, compile_requirement_contracts
from LyraTestAgent.tools.test_ir import parse_test_classes
from LyraTestAgent.tools.testspec import TestSpec
from LyraTestAgent.tools.verified_capabilities import load_matching_capabilities


GROUNDED_MODE = "grounded_implementation"
EXPLORATORY_MODE = "exploratory_implementation"
PLAN_READY = "ready"
PLAN_EXPLORATION_REQUIRED = "exploration_required"
PLAN_CAPABILITY_GAP = "capability_gap"


@dataclass(frozen=True)
class CapabilityEvidence:
    evidence_id: str
    requirement_id: str
    kind: str
    level: str
    source: str
    symbol: str = ""
    function: str = ""
    role: str = ""
    confidence: float = 0.0
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class CapabilityCandidate:
    candidate_id: str
    requirement_id: str
    role: str
    symbol: str
    function: str
    header: str
    evidence_ids: list[str] = field(default_factory=list)
    confidence: float = 0.0
    status: str = "hypothesis"

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class ExecutionNode:
    node_id: str
    requirement_id: str
    operator: str
    role: str
    goal: str
    symbol: str = ""
    function: str = ""
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    candidate_ids: list[str] = field(default_factory=list)
    asset_ids: list[str] = field(default_factory=list)
    status: str = "unresolved"
    requirement_ids: list[str] = field(default_factory=list)
    preconditions: list[str] = field(default_factory=list)
    effects: list[str] = field(default_factory=list)
    oracle: dict[str, Any] = field(default_factory=dict)
    binding_kind: str = "api"
    no_op_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class ExecutionEdge:
    source: str
    target: str
    relation: str

    def to_dict(self) -> dict[str, str]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class EvidenceGap:
    gap_id: str
    requirement_id: str
    kind: str
    message: str
    candidate_ids: list[str] = field(default_factory=list)
    status: str = "open"

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class ImplementationPlan:
    """Versioned plan. Legacy fields remain readable by persisted tasks/callers."""

    status: str
    summary: str
    reference_files: list[str] = field(default_factory=list)
    api_bindings: list[dict[str, str]] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    required_gates: list[str] = field(default_factory=list)
    implementation_spec: dict[str, Any] = field(default_factory=dict)
    schema_version: int = 4
    mode: str = EXPLORATORY_MODE
    planning_status: str = PLAN_EXPLORATION_REQUIRED
    generation_strategy: str = "exploratory_synthesis"
    confidence: float = 0.0
    requirements: list[dict[str, Any]] = field(default_factory=list)
    execution_graph: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    capability_candidates: list[dict[str, Any]] = field(default_factory=list)
    unresolved_gaps: list[dict[str, Any]] = field(default_factory=list)
    exploration: dict[str, Any] = field(default_factory=dict)
    constraints: dict[str, Any] = field(default_factory=dict)
    plan_verification: dict[str, Any] = field(default_factory=dict)
    capability_assets: dict[str, Any] = field(default_factory=dict)
    fixture_selection: dict[str, Any] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.planning_status == PLAN_READY

    @property
    def requires_synthesis(self) -> bool:
        return self.generation_strategy != "verified_reference_clone"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "mode": self.mode,
            "planning_status": self.planning_status,
            "generation_strategy": self.generation_strategy,
            "confidence": self.confidence,
            "status": self.status,
            "summary": self.summary,
            "reference_files": self.reference_files,
            "api_bindings": self.api_bindings,
            "blockers": self.blockers,
            "required_gates": self.required_gates,
            "implementation_spec": self.implementation_spec,
            "requirements": self.requirements,
            "execution_graph": self.execution_graph,
            "evidence": self.evidence,
            "capability_candidates": self.capability_candidates,
            "unresolved_gaps": self.unresolved_gaps,
            "exploration": self.exploration,
            "constraints": self.constraints,
            "plan_verification": self.plan_verification,
            "capability_assets": self.capability_assets,
            "fixture_selection": self.fixture_selection,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ImplementationPlan":
        legacy_status = str(value.get("status") or "draft")
        inferred = PLAN_READY if legacy_status == "executable" else (
            PLAN_CAPABILITY_GAP if legacy_status == "blocked" else PLAN_EXPLORATION_REQUIRED
        )
        return cls(
            schema_version=int(value.get("schema_version") or 1),
            mode=str(value.get("mode") or (GROUNDED_MODE if legacy_status == "executable" else EXPLORATORY_MODE)),
            planning_status=str(value.get("planning_status") or inferred),
            generation_strategy=str(value.get("generation_strategy") or "verified_reference_clone"),
            confidence=float(value.get("confidence") or 0.0),
            status=legacy_status,
            summary=str(value.get("summary") or ""),
            reference_files=[str(item) for item in value.get("reference_files", []) or []],
            api_bindings=[dict(item) for item in value.get("api_bindings", []) or [] if isinstance(item, dict)],
            blockers=[str(item) for item in value.get("blockers", []) or []],
            required_gates=[str(item) for item in value.get("required_gates", []) or []],
            implementation_spec=dict(value.get("implementation_spec") or {}),
            requirements=[dict(item) for item in value.get("requirements", []) or [] if isinstance(item, dict)],
            execution_graph=dict(value.get("execution_graph") or {}),
            evidence=[dict(item) for item in value.get("evidence", []) or [] if isinstance(item, dict)],
            capability_candidates=[dict(item) for item in value.get("capability_candidates", []) or [] if isinstance(item, dict)],
            unresolved_gaps=[dict(item) for item in value.get("unresolved_gaps", []) or [] if isinstance(item, dict)],
            exploration=dict(value.get("exploration") or {}),
            constraints=dict(value.get("constraints") or {}),
            plan_verification=dict(value.get("plan_verification") or {}),
            capability_assets=dict(value.get("capability_assets") or {}),
            fixture_selection=dict(value.get("fixture_selection") or {}),
        )


def build_implementation_plan(
    testspec: TestSpec,
    project_root: Path,
    similar_tests: list[dict[str, Any]],
    related_sources: list[dict[str, Any]],
    capability_asset_search: dict[str, Any] | None = None,
) -> ImplementationPlan:
    from LyraTestAgent.tools.capability_assets import compose_capability_assets
    from LyraTestAgent.tools.reference_dependencies import reference_api_sources
    from LyraTestAgent.tools.fixture_library import select_fixture, apply_fixture_bindings

    contracts = compile_requirement_contracts(testspec)
    fixture_selection = select_fixture(testspec)
    asset_composition = compose_capability_assets(
        [item.to_dict() for item in contracts],
        [item for item in (capability_asset_search or {}).get("candidates", []) if item.get("role") != "fixture"],
    ) if capability_asset_search is not None else {}
    if capability_asset_search is not None:
        asset_composition["reference_dependencies"] = list(capability_asset_search.get("reference_dependencies") or [])
    reference = _best_reference(project_root, similar_tests)
    dependencies = reference_api_sources(project_root, similar_tests)
    indexed_dependencies = [source for source in dependencies if source.get("origin") != "reference_file_local"]
    allowed_sources, hints = select_allowed_api_sources(
        [*related_sources, *indexed_dependencies],
        [(item.requirement_id, item.phase, item.goal) for item in contracts],
        indexed_limit=max(12, len(related_sources) + len(indexed_dependencies)),
    )
    for source in dependencies:
        if (fixture_selection.get("status") != "selected"
                and source.get("origin") == "reference_file_local" and not any(
            item["symbol"] == source["symbol"] for item in allowed_sources
        )):
            allowed_sources.append(source)
    legacy_spec = build_implementation_spec(testspec, project_root, similar_tests, allowed_sources)
    legacy_spec = apply_fixture_bindings(legacy_spec, fixture_selection, requirements_for_testspec(testspec))
    evidence, candidates = _capability_evidence(contracts, allowed_sources, hints, legacy_spec)
    evidence.extend(_fixture_evidence(fixture_selection))
    _merge_verified_capabilities(contracts, allowed_sources, evidence, candidates)
    nodes, edges, gaps = _execution_graph(contracts, legacy_spec, candidates, evidence, bool(reference))
    asset_ids_by_requirement: dict[str, list[str]] = {}
    for asset in asset_composition.get("candidates", []):
        for requirement_id in asset.get("matched_requirements", []):
            asset_ids_by_requirement.setdefault(str(requirement_id), []).append(str(asset["asset_id"]))
    nodes = [
        replace(node, asset_ids=asset_ids_by_requirement.get(node.requirement_id, []))
        if node.operator != "oracle" else node
        for node in nodes
    ]
    graph = {"nodes": [item.to_dict() for item in nodes], "edges": [item.to_dict() for item in edges]}
    plan_verification = verify_execution_plan([item.to_dict() for item in contracts], graph, [item.to_dict() for item in evidence])
    confidence = plan_verification.coverage
    all_resolved = plan_verification.ready
    has_candidates = any(item.status in {"source_verified", "reference_verified"} for item in candidates)

    if all_resolved:
        mode = GROUNDED_MODE
        planning_status = PLAN_READY
        generation_strategy = "grounded_synthesis"
        summary = (
            "已形成单步或组合式证据执行图，可进入代码生成。"
            if generation_strategy == "grounded_synthesis"
            else "已形成有源码和参考实现支撑的证据执行图。"
        )
        blockers: list[str] = []
    elif has_candidates or reference or related_sources:
        mode = EXPLORATORY_MODE
        planning_status = PLAN_EXPLORATION_REQUIRED
        generation_strategy = "exploratory_synthesis"
        summary = "现有证据尚未闭合，进入探索模式补齐调用、观测或断言路径。"
        blockers = [gap.message for gap in gaps]
    else:
        mode = EXPLORATORY_MODE
        planning_status = PLAN_CAPABILITY_GAP
        generation_strategy = "none"
        summary = "没有找到可探索的源码、API 或参考测试证据。"
        blockers = [gap.message for gap in gaps] or ["源码与参考测试均未提供候选能力。"]

    if fixture_selection["status"] != "selected":
        planning_status = PLAN_CAPABILITY_GAP
        generation_strategy = "none"
        summary = "预定义夹具不可用：" + fixture_selection["reason"]
        blockers.insert(0, summary)
        gaps.append(EvidenceGap(gap_id="GAP-FIXTURE", requirement_id="", kind="fixture_contract", message=summary))

    reference_files = list(dict.fromkeys(
        [str(item.get("file") or "") for item in legacy_spec.references if item.get("file")]
        or ([str(reference["file"])] if reference else [])
    ))
    legacy_status = (
        "executable"
        if planning_status == PLAN_READY and generation_strategy == "verified_reference_clone"
        else "draft"
        if planning_status != PLAN_CAPABILITY_GAP
        else "blocked"
    )
    return ImplementationPlan(
        status=legacy_status,
        summary=summary,
        reference_files=reference_files,
        api_bindings=_api_bindings(testspec, allowed_sources),
        blockers=blockers,
        required_gates=_required_gates(),
        implementation_spec=legacy_spec.to_dict(),
        mode=mode,
        planning_status=planning_status,
        generation_strategy=generation_strategy,
        confidence=confidence,
        requirements=[item.to_dict() for item in contracts],
        execution_graph=graph,
        evidence=[item.to_dict() for item in evidence],
        capability_candidates=[item.to_dict() for item in candidates],
        unresolved_gaps=[item.to_dict() for item in gaps],
        constraints={
            "execution_mode": testspec.execution_mode,
            "forbidden_behaviors": list(testspec.forbidden_behaviors),
            "target_module": testspec.target_module,
        },
        plan_verification={**plan_verification.to_dict(), **(
            {"status": "fail", "valid": False,
             "issues": [*plan_verification.to_dict()["issues"], {"code": "fixture_contract_missing", "message": summary}]}
            if fixture_selection["status"] != "selected" else {}
        )},
        capability_assets=asset_composition,
        fixture_selection=fixture_selection,
    )


def promote_plan_with_bindings(
    plan: ImplementationPlan | dict[str, Any],
    implementation_spec: ImplementationSpec,
) -> ImplementationPlan:
    """Promote exploration output after generated bindings pass API validation."""
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    from LyraTestAgent.tools.fixture_library import load_fixture

    if current.fixture_selection:
        load_fixture(current.fixture_selection)
        covered = current.fixture_selection.get("covered_requirements", {})
        for binding in implementation_spec.bindings:
            if binding.requirement_id in covered or binding.binding_kind == "fixture":
                if (binding.binding_kind != "fixture" or binding.requirement_id not in covered
                        or binding.phase != "arrange" or binding.functions or binding.api_bindings
                        or binding.fixture_id != current.fixture_selection["fixture_id"]
                        or binding.fixture_revision != current.fixture_selection["revision"]):
                    raise ValueError("Generated bindings do not match the predefined fixture contract")
    by_requirement = {item.requirement_id: item for item in implementation_spec.bindings}
    evidence = [dict(item) for item in current.evidence]
    for binding in implementation_spec.bindings:
        if binding and _binding_is_resolved(binding):
            atomic = binding.api_bindings if binding.binding_kind != "no_op" else []
            for item in atomic:
                symbol, function, header = item.owner, item.signature, item.header
                evidence_id = _stable_id("generated_binding", binding.requirement_id, symbol, function)
                evidence.append(CapabilityEvidence(
                    evidence_id=evidence_id,
                    requirement_id=binding.requirement_id,
                    kind="explicit_no_op" if binding.binding_kind == "no_op" else "validated_generated_binding",
                    level="source_verified",
                    source=header,
                    symbol=symbol,
                    function=function,
                    role=_role(binding.phase),
                    confidence=0.85,
                    detail=(
                        binding.no_op_reason
                        if binding.binding_kind == "no_op"
                        else "候选代码已通过 API allowlist、Trace 和绑定使用校验。"
                    ),
                ).to_dict())
    contracts = [RequirementContract.from_dict(item) for item in current.requirements]
    evidence_objects = [
        CapabilityEvidence(
            evidence_id=str(item.get("evidence_id") or ""),
            requirement_id=str(item.get("requirement_id") or ""),
            kind=str(item.get("kind") or ""),
            level=str(item.get("level") or "hypothesis"),
            source=str(item.get("source") or ""),
            symbol=str(item.get("symbol") or ""),
            function=str(item.get("function") or ""),
            role=str(item.get("role") or ""),
            confidence=float(item.get("confidence") or 0.0),
            detail=str(item.get("detail") or ""),
        )
        for item in evidence
    ]
    candidate_objects = [
        CapabilityCandidate(
            candidate_id=str(item.get("candidate_id") or ""),
            requirement_id=str(item.get("requirement_id") or ""),
            role=str(item.get("role") or ""),
            symbol=str(item.get("symbol") or ""),
            function=str(item.get("function") or ""),
            header=str(item.get("header") or ""),
            evidence_ids=[str(value) for value in item.get("evidence_ids", []) or []],
            confidence=float(item.get("confidence") or 0.0),
            status=str(item.get("status") or "hypothesis"),
        )
        for item in current.capability_candidates
    ]
    node_objects, edge_objects, gap_objects = _execution_graph(
        contracts,
        implementation_spec,
        candidate_objects,
        evidence_objects,
        bool(current.reference_files),
    )
    graph = {
        "nodes": [item.to_dict() for item in node_objects],
        "edges": [item.to_dict() for item in edge_objects],
    }
    verification = verify_execution_plan(current.requirements, graph, evidence)
    unresolved_ids = {
        str(item.get("requirement_id") or "")
        for item in current.requirements
        if str(item.get("requirement_id") or "") not in set(verification.resolved_requirements)
    }
    gaps = [item.to_dict() for item in gap_objects]
    ready = verification.ready and implementation_spec.status == "executable"
    exploration = dict(current.exploration)
    exploration.update({"status": "promoted" if ready else "partial", "resolved_requirements": sorted(set(by_requirement) - unresolved_ids)})
    return replace(
        current,
        status="executable" if ready else "draft",
        mode=GROUNDED_MODE if ready else EXPLORATORY_MODE,
        planning_status=PLAN_READY if ready else PLAN_EXPLORATION_REQUIRED,
        generation_strategy="grounded_synthesis" if ready else "exploratory_synthesis",
        confidence=verification.coverage,
        summary="探索候选已通过 API 与代码绑定校验，已提升为证据约束实现。" if ready else "探索只解决了部分需求。",
        blockers=[str(gap.get("message") or "") for gap in gaps if gap.get("status") == "open"],
        implementation_spec=implementation_spec.to_dict(),
        execution_graph=graph,
        evidence=evidence,
        unresolved_gaps=gaps,
        exploration=exploration,
        plan_verification=verification.to_dict(),
    )


def upgrade_plan_evidence(
    plan: ImplementationPlan | dict[str, Any],
    *,
    level: str,
    source: str = "",
    verified_requirement_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> ImplementationPlan:
    """Upgrade validated bindings after real compile/runtime gates pass."""
    if level not in {"compile_verified", "runtime_verified", "mutation_verified", "regression_verified"}:
        raise ValueError(f"Unsupported evidence level: {level}")
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    scoped_ids = None if verified_requirement_ids is None else {str(value) for value in verified_requirement_ids}
    if level != "compile_verified" and scoped_ids is None:
        # A whole test pass is not proof that every requirement participated.
        scoped_ids = set()
    rank = {
        "hypothesis": 0,
        "source_verified": 1,
        "reference_verified": 2,
        "compile_verified": 3,
        "runtime_verified": 4,
        "mutation_verified": 5,
        "regression_verified": 6,
    }
    evidence: list[dict[str, Any]] = []
    upgraded_ids: set[str] = set()
    for raw in current.evidence:
        item = dict(raw)
        requirement_id = str(item.get("requirement_id") or "")
        in_scope = scoped_ids is None or requirement_id in scoped_ids
        if in_scope and item.get("kind") in {"validated_generated_binding", "reference_implementation"}:
            previous = str(item.get("level") or "hypothesis")
            if rank.get(level, 0) >= rank.get(previous, 0):
                item["level"] = level
                item["confidence"] = 1.0 if level in {"mutation_verified", "regression_verified"} else max(0.95, float(item.get("confidence") or 0.0))
                if source:
                    item["verification_source"] = source
                upgraded_ids.add(requirement_id)
        evidence.append(item)
    exploration = dict(current.exploration)
    if exploration:
        exploration["verification_level"] = level
        exploration["verified_requirement_ids"] = sorted(upgraded_ids)
        if level in {"mutation_verified", "regression_verified"}:
            exploration["status"] = "verified"
    requirement_ids = {
        str(item.get("requirement_id") or "")
        for item in current.requirements
        if str(item.get("requirement_id") or "")
    }
    verified_ratio = len(upgraded_ids & requirement_ids) / len(requirement_ids) if requirement_ids else 0.0
    return replace(
        current,
        confidence=(
            1.0
            if requirement_ids and upgraded_ids >= requirement_ids and level in {"mutation_verified", "regression_verified"}
            else max(current.confidence, round(verified_ratio, 4))
        ),
        evidence=evidence,
        exploration=exploration,
    )


def _capability_evidence(
    contracts: list[RequirementContract],
    sources: list[dict[str, Any]],
    hints: list[dict[str, Any]],
    legacy_spec: ImplementationSpec,
) -> tuple[list[CapabilityEvidence], list[CapabilityCandidate]]:
    evidence: list[CapabilityEvidence] = []
    candidates: list[CapabilityCandidate] = []
    hints_by_id = {str(item.get("requirement_id") or ""): item for item in hints}
    source_by_symbol = {str(item.get("symbol") or ""): item for item in sources}
    binding_by_id = {item.requirement_id: item for item in legacy_spec.bindings}
    for contract in contracts:
        binding = binding_by_id.get(contract.requirement_id)
        if (binding and binding.status == "bound" and binding.binding_kind != "fixture"
                and (binding.api_bindings or binding.binding_kind == "no_op")):
            evidence_id = _stable_id("reference", contract.requirement_id, binding.reference_file, binding.reference_method)
            evidence.append(CapabilityEvidence(
                evidence_id=evidence_id,
                requirement_id=contract.requirement_id,
                kind="reference_implementation",
                level="reference_verified",
                source=binding.reference_file,
                role=_role(contract.phase),
                confidence=0.95,
                detail=binding.reference_method,
            ))
            candidates.append(CapabilityCandidate(
                candidate_id=_stable_id("candidate", contract.requirement_id, binding.reference_file),
                requirement_id=contract.requirement_id,
                role=_role(contract.phase),
                symbol=binding.api_bindings[0].owner if binding.api_bindings else "",
                function=binding.api_bindings[0].signature if binding.api_bindings else "",
                header=binding.api_bindings[0].header if binding.api_bindings else "",
                evidence_ids=[evidence_id],
                confidence=0.95,
                status="reference_verified",
            ))
            # Execution nodes verify an exact owner/function/role tuple. Generic
            # method evidence cannot establish that tuple for a typed binding.
            for atomic in binding.api_bindings:
                declaration = source_by_symbol.get(atomic.owner, {})
                if (atomic.method not in declaration.get("functions", [])
                        or atomic.header != declaration.get("header")
                        or atomic.access in {"private", "protected"}):
                    continue
                atomic_id = _stable_id("reference_api", contract.requirement_id,
                                       binding.reference_file, atomic.owner, atomic.signature)
                evidence.append(CapabilityEvidence(
                    evidence_id=atomic_id, requirement_id=contract.requirement_id,
                    kind="reference_api_call", level="reference_verified",
                    source=binding.reference_file, symbol=atomic.owner,
                    function=atomic.signature, role=_role(contract.phase),
                    confidence=0.95, detail=binding.reference_method,
                ))
                candidates.append(CapabilityCandidate(
                    candidate_id=_stable_id("candidate", contract.requirement_id, atomic.owner, atomic.signature),
                    requirement_id=contract.requirement_id, role=_role(contract.phase),
                    symbol=atomic.owner, function=atomic.signature, header=atomic.header,
                    evidence_ids=[atomic_id], confidence=0.95, status="reference_verified",
                ))
        for hinted in hints_by_id.get(contract.requirement_id, {}).get("candidates", []) or []:
            symbol = str(hinted.get("symbol") or "")
            source = source_by_symbol.get(symbol, {})
            for function_value in hinted.get("functions", []) or []:
                function = str(function_value)
                # Accessors are useful dependencies, but must not outrank a
                # declared command when selecting a gameplay action hypothesis.
                confidence = 0.65 if (contract.phase == "act"
                    and "primary_functions" in hinted and function not in hinted["primary_functions"]) else 0.9
                evidence_id = _stable_id("source", contract.requirement_id, symbol, function)
                evidence.append(CapabilityEvidence(
                    evidence_id=evidence_id,
                    requirement_id=contract.requirement_id,
                    kind="source_declaration",
                    level="source_verified",
                    source=str(source.get("header") or hinted.get("include") or ""),
                    symbol=symbol,
                    function=function,
                    role=_role(contract.phase),
                    confidence=confidence,
                    detail="API catalog capability matched and declaration is present.",
                ))
                candidates.append(CapabilityCandidate(
                    candidate_id=_stable_id("candidate", contract.requirement_id, symbol, function),
                    requirement_id=contract.requirement_id,
                    role=_role(contract.phase),
                    symbol=symbol,
                    function=function,
                    header=str(source.get("header") or hinted.get("include") or ""),
                    evidence_ids=[evidence_id],
                    confidence=confidence,
                    status="source_verified",
                ))
        # Requirement-focused retrieval supplies hypotheses for unseen behaviors;
        # its semantic effect remains untrusted until exploration validates usage.
        for source in sources:
            retrieval = source.get("retrieval") if isinstance(source.get("retrieval"), dict) else {}
            if contract.requirement_id not in {str(item) for item in retrieval.get("matched_requirements", []) or []}:
                continue
            for function_value in list(source.get("functions", []) or [])[:12]:
                symbol, function = str(source.get("symbol") or ""), str(function_value)
                candidate_id = _stable_id("candidate", contract.requirement_id, symbol, function)
                if any(item.candidate_id == candidate_id for item in candidates):
                    continue
                evidence_id = _stable_id("source", contract.requirement_id, symbol, function)
                evidence.append(CapabilityEvidence(
                    evidence_id=evidence_id,
                    requirement_id=contract.requirement_id,
                    kind="source_declaration",
                    level="source_verified",
                    source=str(source.get("header") or ""),
                    symbol=symbol,
                    function=function,
                    role=_role(contract.phase),
                    confidence=0.65,
                    detail="Requirement-focused source candidate; behavior effect requires exploration.",
                ))
                candidates.append(CapabilityCandidate(
                    candidate_id=candidate_id,
                    requirement_id=contract.requirement_id,
                    role=_role(contract.phase),
                    symbol=symbol,
                    function=function,
                    header=str(source.get("header") or ""),
                    evidence_ids=[evidence_id],
                    confidence=0.65,
                    status="source_verified",
                ))
    deduped_candidates = _limit_candidates_per_requirement(_dedupe_candidates(candidates), limit=12)
    used_evidence = {evidence_id for item in deduped_candidates for evidence_id in item.evidence_ids}
    deduped_evidence = [item for item in _dedupe_evidence(evidence) if item.evidence_id in used_evidence]
    return deduped_evidence, deduped_candidates


def _merge_verified_capabilities(
    contracts: list[RequirementContract],
    allowed_sources: list[dict[str, Any]],
    evidence: list[CapabilityEvidence],
    candidates: list[CapabilityCandidate],
) -> None:
    matches = load_matching_capabilities(contracts)
    current_sources = {
        (str(source.get("symbol") or ""), str(function)): str(source.get("header") or source.get("include") or "")
        for source in allowed_sources
        for function in source.get("functions", []) or []
    }
    for contract in contracts:
        for entry in matches.get(contract.requirement_id, []):
            symbol = str(entry.get("symbol") or "")
            function = str(entry.get("function") or "")
            current_header = current_sources.get((symbol, function), "")
            revalidated = bool(current_header)
            evidence_id = _stable_id("verified_registry", contract.requirement_id, symbol, function)
            evidence.append(CapabilityEvidence(
                evidence_id=evidence_id,
                requirement_id=contract.requirement_id,
                kind="verified_capability_registry",
                level=str(entry.get("verification_level") or "mutation_verified") if revalidated else "hypothesis",
                source=";".join(str(item) for item in entry.get("evidence_sources", []) or []),
                symbol=symbol,
                function=function,
                role=str(entry.get("role") or _role(contract.phase)),
                confidence=(
                    min(1.0, float(entry.get("confidence") or 1.0) * float(entry.get("similarity") or 0.0))
                    if revalidated
                    else 0.0
                ),
                detail=(
                    f"复用故障注入验证能力；当前源码已重新确认声明，相似度 {entry.get('similarity', 0)}。"
                    if revalidated
                    else "历史能力在当前源码候选中找不到相同 owner/function，只保留为待验证假设。"
                ),
            ))
            candidates.append(CapabilityCandidate(
                candidate_id=_stable_id("candidate", contract.requirement_id, symbol, function),
                requirement_id=contract.requirement_id,
                role=str(entry.get("role") or _role(contract.phase)),
                symbol=symbol,
                function=function,
                header=current_header,
                evidence_ids=[evidence_id],
                confidence=(min(1.0, 0.8 + 0.2 * float(entry.get("similarity") or 0.0)) if revalidated else 0.0),
                status="reference_verified" if revalidated else "hypothesis",
            ))


def _execution_graph(
    contracts: list[RequirementContract],
    legacy_spec: ImplementationSpec,
    candidates: list[CapabilityCandidate],
    evidence: list[CapabilityEvidence],
    has_reference: bool,
) -> tuple[list[ExecutionNode], list[ExecutionEdge], list[EvidenceGap]]:
    binding_by_id = {item.requirement_id: item for item in legacy_spec.bindings}
    evidence_by_id = {item.evidence_id: item for item in evidence}
    candidate_by_requirement: dict[str, list[CapabilityCandidate]] = {}
    for candidate in candidates:
        candidate_by_requirement.setdefault(candidate.requirement_id, []).append(candidate)
    by_action: dict[str, list[str]] = {
        item.requirement_id: [] for item in contracts if item.phase == "act"
    }
    trailing: list[str] = []
    for item in contracts:
        if item.phase == "assert":
            (by_action[item.checkpoint_after] if item.checkpoint_after in by_action else trailing).append(item.requirement_id)
    order = [item.requirement_id for item in contracts if item.phase == "arrange"]
    for item in contracts:
        if item.phase == "act":
            order.append(item.requirement_id)
            order.extend(by_action[item.requirement_id])
    order.extend(trailing)
    order_index = {requirement_id: index for index, requirement_id in enumerate(order)}
    ordered_contracts = sorted(contracts, key=lambda item: order_index.get(item.requirement_id, len(order_index)))
    nodes: list[ExecutionNode] = []
    edges: list[ExecutionEdge] = []
    gaps: list[EvidenceGap] = []
    first_by_requirement: dict[str, str] = {}
    terminal_by_requirement: dict[str, str] = {}
    previous_terminal = ""
    for contract in ordered_contracts:
        binding = binding_by_id.get(contract.requirement_id)
        values = sorted(candidate_by_requirement.get(contract.requirement_id, []), key=lambda item: item.confidence, reverse=True)
        selected = values[0] if values else None
        registry_verified = bool(
            selected
            and selected.confidence >= 0.95
            and any(
                evidence_by_id.get(evidence_id)
                and evidence_by_id[evidence_id].level in {"mutation_verified", "regression_verified"}
                for evidence_id in selected.evidence_ids
            )
        )
        binding_resolved = bool(binding and _binding_is_resolved(binding))
        bound = binding_resolved or registry_verified
        operator_type = {"arrange": "setup", "act": "command", "assert": "observer"}[contract.phase]
        operator_nodes: list[ExecutionNode] = []
        if binding_resolved and binding and binding.binding_kind in {"no_op", "fixture"}:
            operator_nodes.append(ExecutionNode(
                node_id=f"OP-{contract.requirement_id}-SETUP-1",
                requirement_id=contract.requirement_id,
                requirement_ids=[contract.requirement_id],
                operator="setup",
                role="setup",
                goal=contract.goal,
                inputs=[contract.checkpoint_after] if contract.checkpoint_after else [],
                effects=[f"prepared:{contract.requirement_id}"],
                evidence_ids=[item.evidence_id for item in evidence if item.requirement_id == contract.requirement_id],
                status="resolved",
                binding_kind=binding.binding_kind,
                symbol=binding.fixture_id,
                function=binding.fixture_revision,
                no_op_reason=binding.no_op_reason,
            ))
        else:
            atomic = list(binding.api_bindings) if binding_resolved and binding else []
            pairs = [(item.owner, item.signature) for item in atomic] if atomic else (
                [(selected.symbol, selected.function)] if selected and selected.function else [("", "")]
            )
            for index, (symbol, function) in enumerate(pairs, 1):
                matching_candidates = [
                    item for item in values if item.symbol == symbol and item.function == function
                ]
                pair_evidence_items = [item for item in evidence if (
                    item.requirement_id == contract.requirement_id
                    and item.symbol == symbol and item.function == function
                    and item.role == _role(contract.phase)
                )]
                evidence_ids = list(dict.fromkeys([
                    *[evidence_id for item in matching_candidates for evidence_id in item.evidence_ids],
                    *[item.evidence_id for item in pair_evidence_items],
                ]))
                pair_evidence = any(
                    item.level in {"source_verified", "reference_verified", "mutation_verified", "regression_verified"}
                    for item in pair_evidence_items
                )
                operator_nodes.append(ExecutionNode(
                    node_id=f"OP-{contract.requirement_id}-{operator_type.upper()}-{index}",
                    requirement_id=contract.requirement_id,
                    requirement_ids=[contract.requirement_id],
                    operator=operator_type,
                    role=_role(contract.phase),
                    goal=contract.goal,
                    symbol=symbol,
                    function=function,
                    inputs=[contract.checkpoint_after] if contract.checkpoint_after and index == 1 else [],
                    outputs=[f"value:{contract.requirement_id}:{index}"] if contract.phase == "assert" else [],
                    preconditions=[f"after:{contract.checkpoint_after}"] if contract.checkpoint_after and index == 1 else [],
                    effects=[f"invoked:{symbol}.{function}"] if function else [],
                    evidence_ids=evidence_ids,
                    candidate_ids=[item.candidate_id for item in values[:12]],
                    status="resolved" if bound and bool(symbol and function) and pair_evidence else "unresolved",
                ))
        requirement_nodes = list(operator_nodes)
        for index in range(1, len(operator_nodes)):
            edges.append(ExecutionEdge(operator_nodes[index - 1].node_id, operator_nodes[index].node_id, "sequence"))
        if contract.phase == "assert":
            oracle_node = ExecutionNode(
                node_id=f"OP-{contract.requirement_id}-ORACLE-1",
                requirement_id=contract.requirement_id,
                requirement_ids=[contract.requirement_id],
                operator="oracle",
                role="oracle",
                goal=contract.goal,
                inputs=[output for node in operator_nodes for output in node.outputs],
                oracle={"operator": contract.operator, "expected": contract.expected},
                status="resolved" if contract.operator and operator_nodes and all(node.status == "resolved" for node in operator_nodes) else "unresolved",
                binding_kind="oracle",
            )
            for observer in operator_nodes:
                edges.append(ExecutionEdge(observer.node_id, oracle_node.node_id, "data"))
            requirement_nodes.append(oracle_node)
        nodes.extend(requirement_nodes)
        if requirement_nodes:
            first_by_requirement[contract.requirement_id] = requirement_nodes[0].node_id
            terminal_by_requirement[contract.requirement_id] = requirement_nodes[-1].node_id
            if previous_terminal:
                edges.append(ExecutionEdge(previous_terminal, requirement_nodes[0].node_id, "sequence"))
            previous_terminal = requirement_nodes[-1].node_id
        if not bound or any(node.status != "resolved" for node in operator_nodes):
            kind = {"arrange": "setup_path", "act": "command_path", "assert": "observer_oracle_path"}[contract.phase]
            gaps.append(EvidenceGap(
                gap_id=f"GAP-{len(gaps) + 1}",
                requirement_id=contract.requirement_id,
                kind=kind,
                message=f"需求 {contract.requirement_id} 尚无完整的{_gap_label(contract.phase)}证据：{contract.goal}",
                candidate_ids=[item.candidate_id for item in values[:12]],
            ))
    for item in contracts:
        source = terminal_by_requirement.get(item.checkpoint_after, "")
        target = first_by_requirement.get(item.requirement_id, "")
        if source and target and not any(edge.source == source and edge.target == target for edge in edges):
            edges.append(ExecutionEdge(source, target, "observes_after"))
    return nodes, edges, gaps


def _binding_is_resolved(binding: Any) -> bool:
    if not binding or str(getattr(binding, "status", "")) != "bound":
        return False
    kind = str(getattr(binding, "binding_kind", "api") or "api")
    if kind == "fixture":
        return (binding.phase == "arrange" and bool(binding.fixture_id and binding.fixture_revision)
                and not binding.functions and not binding.api_bindings)
    if kind == "no_op":
        return (
            str(getattr(binding, "phase", "")) == "arrange"
            and bool(str(getattr(binding, "no_op_reason", "") or "").strip())
            and not list(getattr(binding, "functions", []) or [])
        )
    atomic = list(getattr(binding, "api_bindings", []) or [])
    return bool(atomic) and all(
        item.owner and item.signature and item.header and item.access not in {"private", "protected"}
        for item in atomic
    )


def _fixture_evidence(selection: dict[str, Any]) -> list[CapabilityEvidence]:
    if selection.get("status") != "selected":
        return []
    return [CapabilityEvidence(
        evidence_id=_stable_id("fixture", rid, selection["revision"]), requirement_id=rid,
        kind="predefined_fixture", level="template_defined", source="config/fixtures.json",
        symbol=selection["fixture_id"], function=selection["revision"], role="setup", confidence=1.0,
        detail=json.dumps(selection, ensure_ascii=False),
    ) for rid in selection.get("covered_requirements", {})]


def _best_reference(project_root: Path, similar_tests: list[dict[str, Any]]) -> dict[str, Any] | None:
    for test in similar_tests:
        implementation = test.get("implementation")
        if not isinstance(implementation, dict) or not implementation.get("file"):
            continue
        path = project_root / str(implementation["file"])
        if not path.exists():
            continue
        classes = parse_test_classes(path.read_text(encoding="utf-8", errors="ignore"))
        return {
            "file": implementation["file"],
            "method": str(implementation.get("run_filter") or ""),
            "test_class": bool(classes),
            "cloneable": any(bool(item.get("cloneable")) for item in classes),
        }
    return None


def _api_bindings(testspec: TestSpec, related_sources: list[dict[str, Any]]) -> list[dict[str, str]]:
    requested = set(testspec.source_dependencies)
    bindings: list[dict[str, str]] = []
    for source in related_sources:
        symbol = str(source.get("symbol") or "")
        if requested and symbol not in requested:
            continue
        header = str(source.get("header") or source.get("file") or "")
        if symbol and header:
            bindings.append({"symbol": symbol, "header": header})
    return bindings[:12]


def _required_gates() -> list[str]:
    return [
        "所有项目 API 均有源码或已验证参考证据",
        "动作调用位于对应需求 Trace 内",
        "观测值真实进入断言表达式",
        "PatchGuard 通过",
        "NoPlaceholderGuard 通过",
        "需求—代码追踪覆盖率 100%",
        "ShooterTestsRuntime 隔离编译通过",
        "Automation List 能发现测试入口",
        "目标 Automation Test 实际执行并由日志明确报告 Success",
    ]


def _role(phase: str) -> str:
    return {"arrange": "setup", "act": "command", "assert": "observer"}.get(phase, "support")


def _gap_label(phase: str) -> str:
    return {"arrange": "环境准备", "act": "动作调用", "assert": "观测与断言"}.get(phase, "实现")


def _stable_id(*values: str) -> str:
    digest = hashlib.sha1("\x1f".join(str(value) for value in values).encode("utf-8")).hexdigest()[:12]
    return f"EV-{digest}"


def _dedupe_evidence(values: list[CapabilityEvidence]) -> list[CapabilityEvidence]:
    return list({item.evidence_id: item for item in values}.values())


def _dedupe_candidates(values: list[CapabilityCandidate]) -> list[CapabilityCandidate]:
    return list({item.candidate_id: item for item in values}.values())


def _limit_candidates_per_requirement(
    values: list[CapabilityCandidate],
    *,
    limit: int,
) -> list[CapabilityCandidate]:
    grouped: dict[str, list[CapabilityCandidate]] = {}
    for item in values:
        grouped.setdefault(item.requirement_id, []).append(item)
    result: list[CapabilityCandidate] = []
    for items in grouped.values():
        items.sort(key=lambda item: (item.confidence, bool(item.function), item.symbol, item.function), reverse=True)
        result.extend(items[:limit])
    return result
