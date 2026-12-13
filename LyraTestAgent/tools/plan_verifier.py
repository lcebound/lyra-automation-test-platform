from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PlanIssue:
    code: str
    message: str
    requirement_id: str = ""
    node_id: str = ""

    def to_dict(self) -> dict[str, str]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class PlanVerification:
    status: str
    coverage: float
    issues: list[PlanIssue] = field(default_factory=list)
    resolved_requirements: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return self.status == "pass"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "valid": self.ready,
            "coverage": self.coverage,
            "issues": [issue.to_dict() for issue in self.issues],
            "resolved_requirements": self.resolved_requirements,
        }


def verify_execution_plan(
    requirements: list[dict[str, Any]],
    graph: dict[str, Any],
    evidence: list[dict[str, Any]] | None = None,
) -> PlanVerification:
    """Validate plan structure without asking a model to judge its own output."""
    nodes = [dict(item) for item in graph.get("nodes", []) or [] if isinstance(item, dict)]
    evidence_by_id = {
        str(item.get("evidence_id") or ""): item for item in evidence or [] if isinstance(item, dict)
    }
    edges = [dict(item) for item in graph.get("edges", []) or [] if isinstance(item, dict)]
    issues: list[PlanIssue] = []
    by_id: dict[str, dict[str, Any]] = {}
    for node in nodes:
        node_id = str(node.get("node_id") or "")
        if not node_id:
            issues.append(PlanIssue("node_id_missing", "Operator 节点缺少 node_id。"))
        elif node_id in by_id:
            issues.append(PlanIssue("node_id_duplicate", f"Operator 节点重复：{node_id}", node_id=node_id))
        else:
            by_id[node_id] = node

    for edge in edges:
        source, target = str(edge.get("source") or ""), str(edge.get("target") or "")
        if source not in by_id or target not in by_id:
            issues.append(PlanIssue("dangling_edge", f"边引用不存在的节点：{source} -> {target}"))
    if _has_cycle(by_id, edges):
        issues.append(PlanIssue("cycle", "执行计划包含未声明为有界循环的环。"))

    nodes_by_requirement: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        requirement_ids = node.get("requirement_ids") or [node.get("requirement_id")]
        for requirement_id in requirement_ids:
            if requirement_id:
                nodes_by_requirement.setdefault(str(requirement_id), []).append(node)

    resolved: list[str] = []
    relations = {
        (str(edge.get("source") or ""), str(edge.get("target") or ""), str(edge.get("relation") or ""))
        for edge in edges
    }
    for requirement in requirements:
        requirement_id = str(requirement.get("requirement_id") or "")
        phase = str(requirement.get("phase") or "")
        requirement_nodes = nodes_by_requirement.get(requirement_id, [])
        requirement_issues: list[PlanIssue] = []
        if phase == "arrange":
            setup = [node for node in requirement_nodes if node.get("operator") == "setup"]
            valid = any(_resolved(node) and _valid_setup(node, evidence_by_id) for node in setup)
            if not valid:
                requirement_issues.append(PlanIssue(
                    "setup_missing",
                    "准备需求没有已解析 setup API，也没有带原因的显式 no-op。",
                    requirement_id,
                ))
        elif phase == "act":
            commands = [node for node in requirement_nodes if node.get("operator") == "command"]
            valid = bool(commands) and all(_resolved(node) and _has_api(node, evidence_by_id) for node in commands)
            if not valid:
                requirement_issues.append(PlanIssue(
                    "command_missing",
                    "动作需求必须至少包含一个具有 owner/function 的已解析 command operator。",
                    requirement_id,
                ))
        elif phase == "assert":
            observers = [node for node in requirement_nodes if node.get("operator") == "observer"]
            oracles = [node for node in requirement_nodes if node.get("operator") == "oracle"]
            valid_observer = bool(observers) and all(_resolved(node) and _has_api(node, evidence_by_id) for node in observers)
            valid_oracle = bool(oracles) and all(_resolved(node) and bool(node.get("oracle")) for node in oracles)
            data_link = any(
                (str(observer.get("node_id")), str(oracle.get("node_id")), "data") in relations
                for observer in observers
                for oracle in oracles
            )
            if not valid_observer:
                requirement_issues.append(PlanIssue(
                    "observer_missing",
                    "断言需求必须包含具有 owner/function 的已解析 observer operator。",
                    requirement_id,
                ))
            if not valid_oracle:
                requirement_issues.append(PlanIssue(
                    "oracle_missing",
                    "断言需求必须包含显式 oracle。",
                    requirement_id,
                ))
            if not data_link:
                requirement_issues.append(PlanIssue(
                    "observer_oracle_disconnected",
                    "observer 输出没有通过 data 边连接到 oracle。",
                    requirement_id,
                ))
        else:
            requirement_issues.append(PlanIssue("phase_unknown", f"未知 requirement phase：{phase}", requirement_id))
        if not requirement_issues:
            resolved.append(requirement_id)
        issues.extend(requirement_issues)

    total = len(requirements)
    coverage = round(len(resolved) / total, 4) if total else 0.0
    return PlanVerification(
        status="pass" if total and len(resolved) == total and not issues else "fail",
        coverage=coverage,
        issues=issues,
        resolved_requirements=resolved,
    )


def _resolved(node: dict[str, Any]) -> bool:
    return str(node.get("status") or "") == "resolved"


def _has_api(node: dict[str, Any], evidence_by_id: dict[str, dict[str, Any]]) -> bool:
    symbol = str(node.get("symbol") or "").strip()
    function = str(node.get("function") or "").strip()
    if not symbol or not function:
        return False
    return any(
        (item := evidence_by_id.get(str(evidence_id)))
        and item.get("symbol") == symbol and item.get("function") == function
        and item.get("role") == node.get("role")
        and item.get("level") in {"source_verified", "reference_verified", "mutation_verified", "regression_verified"}
        for evidence_id in node.get("evidence_ids", []) or []
    )


def _valid_setup(node: dict[str, Any], evidence_by_id: dict[str, dict[str, Any]]) -> bool:
    if node.get("binding_kind") == "fixture":
        import json
        from LyraTestAgent.tools.fixture_library import load_fixture

        for evidence_id in node.get("evidence_ids", []):
            evidence = evidence_by_id.get(evidence_id, {})
            if (evidence.get("kind") != "predefined_fixture" or evidence.get("level") != "template_defined"
                    or evidence.get("requirement_id") != node.get("requirement_id")):
                continue
            try:
                selection = json.loads(evidence.get("detail", ""))
                load_fixture(selection)
            except (ValueError, KeyError, TypeError):
                continue
            if (node.get("symbol") == selection["fixture_id"] and node.get("function") == selection["revision"]
                    and node.get("requirement_id") in selection["covered_requirements"]):
                return True
        return False
    if str(node.get("binding_kind") or "api") == "no_op":
        return bool(str(node.get("no_op_reason") or "").strip()) and not str(node.get("function") or "").strip()
    return _has_api(node, evidence_by_id)


def _has_cycle(nodes: dict[str, dict[str, Any]], edges: list[dict[str, Any]]) -> bool:
    outgoing: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    indegree = {node_id: 0 for node_id in nodes}
    for edge in edges:
        source, target = str(edge.get("source") or ""), str(edge.get("target") or "")
        if source not in nodes or target not in nodes:
            continue
        outgoing[source].append(target)
        indegree[target] += 1
    queue = [node_id for node_id, degree in indegree.items() if degree == 0]
    visited = 0
    while queue:
        current = queue.pop()
        visited += 1
        for target in outgoing[current]:
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    return visited != len(nodes)
