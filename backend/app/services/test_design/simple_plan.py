from __future__ import annotations

from app.services.test_design.schemas import (
    BlockPlan,
    BlockRange,
    LogicalUnit,
    RequirementReview,
    SemanticRequirement,
    UnitPlan,
)


def simple_requirement_plan(
    content: str, review: RequirementReview, semantic: SemanticRequirement
) -> tuple[BlockPlan, UnitPlan] | None:
    """Use one BLOCK and Unit when a compact requirement needs no decomposition.

    The writer still has to supply test actions and assertions, and the normal
    validators still check its output. Larger or unparsed requirements go through
    the model planner; ordered actions stay explicit in the semantic contract.
    """
    lines = content.splitlines()
    if (
        not 1 <= len(lines) <= 3
        or any(not line.strip() for line in lines)
        or len(content) > 360
        or len(review.facts) > 4
        or len(semantic.actions) > 2
        or len(semantic.derived_oracles) > 4
        or len(semantic.ordered_actions) > 2
        or not (semantic.actions or semantic.derived_oracles)
        or semantic.unsupported_clauses
    ):
        return None
    title = (semantic.actions or [lines[0].strip()])[0][:80]
    fact_ids = [fact.fact_id for fact in review.facts if fact.status == "confirmed"]
    return (
        BlockPlan(blocks=[BlockRange(
            type="RULE", title=title, start_line=1, end_line=len(lines), fact_ids=fact_ids,
        )]),
        UnitPlan(
            block_roles={"B-001": "primary"},
            lus=[LogicalUnit(
                unit_id="LU-001", title=title, summary=content,
                primary_block_ids=["B-001"], test_focus=["验证需求规则"],
            )],
        ),
    )
