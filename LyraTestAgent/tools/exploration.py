from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from LyraTestAgent.tools.implementation_plan import (
    EXPLORATORY_MODE,
    PLAN_CAPABILITY_GAP,
    PLAN_EXPLORATION_REQUIRED,
    ImplementationPlan,
)


@dataclass(frozen=True)
class ExplorationBudget:
    max_hypotheses: int = 24
    max_source_inspections: int = 24
    max_generation_attempts: int = 3
    max_compile_probes: int = 2
    max_runtime_probes: int = 1

    def to_dict(self) -> dict[str, int]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class ExplorationSession:
    session_id: str
    status: str
    started_at: str
    budget: dict[str, int]
    gaps: list[dict[str, Any]] = field(default_factory=list)
    hypotheses: list[dict[str, Any]] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    stop_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def begin_exploration(
    plan: ImplementationPlan | dict[str, Any],
    *,
    session_id: str,
    budget: ExplorationBudget | None = None,
    previous: dict[str, Any] | None = None,
) -> ImplementationPlan:
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    configured = budget or ExplorationBudget()
    candidates = {str(item.get("candidate_id") or ""): item for item in current.capability_candidates}
    hypotheses_by_gap: list[list[dict[str, Any]]] = []
    for gap in current.unresolved_gaps:
        if str(gap.get("status") or "open") != "open":
            continue
        gap_hypotheses: list[dict[str, Any]] = []
        for candidate_id in gap.get("candidate_ids", []) or []:
            candidate = candidates.get(str(candidate_id))
            if not candidate:
                continue
            gap_hypotheses.append(
                {
                    "hypothesis_id": "",
                    "gap_id": str(gap.get("gap_id") or ""),
                    "requirement_id": str(gap.get("requirement_id") or ""),
                    "candidate_id": str(candidate_id),
                    "symbol": str(candidate.get("symbol") or ""),
                    "function": str(candidate.get("function") or ""),
                    "source": str(candidate.get("header") or ""),
                    "evidence_level": str(candidate.get("status") or "hypothesis"),
                    "confidence": float(candidate.get("confidence") or 0.0),
                    "status": "pending",
                }
            )
        gap_hypotheses.sort(key=lambda item: float(item.get("confidence") or 0.0), reverse=True)
        if gap_hypotheses:
            hypotheses_by_gap.append(gap_hypotheses)
    # Round-robin allocation prevents the first broad requirement from consuming
    # the entire exploration budget while later observer/oracle gaps get no shot.
    hypotheses: list[dict[str, Any]] = []
    depth = 0
    while len(hypotheses) < configured.max_hypotheses:
        added = False
        for group in hypotheses_by_gap:
            if depth < len(group) and len(hypotheses) < configured.max_hypotheses:
                hypotheses.append(group[depth])
                added = True
        if not added:
            break
        depth += 1
    hypotheses = [{**item, "hypothesis_id": f"HYP-{index}"} for index, item in enumerate(hypotheses, 1)]
    previous_hypotheses = {
        (str(item.get("gap_id") or ""), str(item.get("candidate_id") or "")): dict(item)
        for item in (previous or {}).get("hypotheses", []) or []
        if isinstance(item, dict)
    }
    hypotheses = [
        {
            **item,
            **{
                key: value
                for key, value in previous_hypotheses.get(
                    (str(item.get("gap_id") or ""), str(item.get("candidate_id") or "")),
                    {},
                ).items()
                if key in {"status", "last_error", "inspection", "attempt_count"}
            },
        }
        for item in hypotheses
    ]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for hypothesis in hypotheses:
        grouped.setdefault(str(hypothesis.get("gap_id") or ""), []).append(hypothesis)
    previous_batches = {
        str(item.get("batch_id") or ""): dict(item)
        for item in (previous or {}).get("batches", []) or []
        if isinstance(item, dict)
    }
    batches: list[dict[str, Any]] = []
    for index in range(configured.max_generation_attempts):
        selected = [items[min(index, len(items) - 1)] for items in grouped.values() if items]
        if not selected:
            break
        batch_id = f"BATCH-{index + 1}"
        old = previous_batches.get(batch_id, {})
        batches.append({
            "batch_id": batch_id,
            "hypothesis_ids": [str(item.get("hypothesis_id") or "") for item in selected],
            "candidate_ids": [str(item.get("candidate_id") or "") for item in selected],
            "status": str(old.get("status") or "pending"),
            "attempt_count": int(old.get("attempt_count") or 0),
            "last_error": str(old.get("last_error") or ""),
        })
    no_hypotheses = not hypotheses
    session = ExplorationSession(
        session_id=session_id,
        status="capability_gap" if no_hypotheses else "active",
        started_at=datetime.now(timezone.utc).isoformat(),
        budget=configured.to_dict(),
        gaps=[dict(item) for item in current.unresolved_gaps],
        hypotheses=hypotheses,
        attempts=[dict(item) for item in (previous or {}).get("attempts", []) or [] if isinstance(item, dict)],
        next_actions=(
            []
            if no_hypotheses
            else [
                "让实现模型在已验证源码候选中组合调用路径",
                "校验每个成员调用的所有者、签名和 Trace 归属",
                "使用编译与运行结果提升或淘汰候选证据",
            ]
        ),
        stop_reason="没有任何源码或参考候选可供探索。" if no_hypotheses else "",
    )
    session_value = session.to_dict()
    session_value["batches"] = batches
    session_value["active_batch_id"] = ""
    return replace(
        current,
        status="blocked" if no_hypotheses else "draft",
        mode=EXPLORATORY_MODE,
        planning_status=PLAN_CAPABILITY_GAP if no_hypotheses else PLAN_EXPLORATION_REQUIRED,
        summary="探索模式没有可验证候选，已确认能力缺口。" if no_hypotheses else "已建立有预算的探索会话，等待验证候选实现路径。",
        exploration=session_value,
    )


def record_exploration_attempt(
    plan: ImplementationPlan | dict[str, Any],
    *,
    stage: str,
    status: str,
    summary: str,
    diagnostics: dict[str, Any] | None = None,
    artifacts: list[str] | None = None,
) -> ImplementationPlan:
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    exploration = dict(current.exploration)
    attempts = [dict(item) for item in exploration.get("attempts", []) or []]
    attempts.append(
        {
            "attempt": len(attempts) + 1,
            "stage": stage,
            "status": status,
            "summary": summary,
            "diagnostics": dict(diagnostics or {}),
            "artifacts": list(artifacts or []),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    )
    exploration["attempts"] = attempts
    exploration["status"] = "active" if status not in {"exhausted", "capability_gap"} else status
    if status in {"exhausted", "capability_gap"}:
        exploration["stop_reason"] = summary
    return replace(current, exploration=exploration)


def exploration_budget_exhausted(plan: ImplementationPlan | dict[str, Any], stage: str) -> bool:
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    exploration = current.exploration
    budget = exploration.get("budget") if isinstance(exploration.get("budget"), dict) else {}
    attempts = exploration.get("attempts") if isinstance(exploration.get("attempts"), list) else []
    stage_count = sum(str(item.get("stage") or "") == stage for item in attempts if isinstance(item, dict))
    limit_key = {
        "generation": "max_generation_attempts",
        "compile_probe": "max_compile_probes",
        "runtime_probe": "max_runtime_probes",
    }.get(stage, "max_generation_attempts")
    return stage_count >= max(1, int(budget.get(limit_key) or 1))


def pending_exploration_batches(plan: ImplementationPlan | dict[str, Any]) -> list[dict[str, Any]]:
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    return [
        dict(item)
        for item in current.exploration.get("batches", []) or []
        if isinstance(item, dict) and str(item.get("status") or "pending") in {"pending", "active"}
    ]


def activate_exploration_batch(
    plan: ImplementationPlan | dict[str, Any],
    batch_id: str,
) -> ImplementationPlan:
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    exploration = dict(current.exploration)
    batches: list[dict[str, Any]] = []
    selected_candidates: list[str] = []
    for raw in exploration.get("batches", []) or []:
        batch = dict(raw)
        if str(batch.get("batch_id") or "") == batch_id:
            batch["status"] = "active"
            batch["attempt_count"] = int(batch.get("attempt_count") or 0) + 1
            selected_candidates = [str(item) for item in batch.get("candidate_ids", []) or []]
        batches.append(batch)
    exploration["batches"] = batches
    exploration["active_batch_id"] = batch_id
    exploration["active_candidate_ids"] = selected_candidates
    return replace(current, exploration=exploration)


def finish_exploration_batch(
    plan: ImplementationPlan | dict[str, Any],
    batch_id: str,
    *,
    status: str,
    error: str = "",
) -> ImplementationPlan:
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    exploration = dict(current.exploration)
    active_hypotheses: set[str] = set()
    batches: list[dict[str, Any]] = []
    for raw in exploration.get("batches", []) or []:
        batch = dict(raw)
        if str(batch.get("batch_id") or "") == batch_id:
            batch["status"] = status
            batch["last_error"] = error
            active_hypotheses.update(str(item) for item in batch.get("hypothesis_ids", []) or [])
        batches.append(batch)
    hypotheses = []
    hypothesis_status = "accepted" if status == "validated" else "rejected"
    for raw in exploration.get("hypotheses", []) or []:
        hypothesis = dict(raw)
        if str(hypothesis.get("hypothesis_id") or "") in active_hypotheses:
            hypothesis["status"] = hypothesis_status
            hypothesis["attempt_count"] = int(hypothesis.get("attempt_count") or 0) + 1
            hypothesis["last_error"] = error
        hypotheses.append(hypothesis)
    exploration["batches"] = batches
    exploration["hypotheses"] = hypotheses
    exploration["active_batch_id"] = ""
    exploration["active_candidate_ids"] = []
    return replace(current, exploration=exploration)


def persist_exploration(plan: ImplementationPlan | dict[str, Any], directory: Path) -> str:
    current = plan if isinstance(plan, ImplementationPlan) else ImplementationPlan.from_dict(plan)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "exploration.json"
    handle, temporary_name = tempfile.mkstemp(prefix=".exploration-", suffix=".json", dir=str(directory))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(current.exploration, stream, ensure_ascii=False, indent=2, default=str)
        Path(temporary_name).replace(target)
    finally:
        temporary = Path(temporary_name)
        if temporary.exists():
            temporary.unlink()
    return str(target)
