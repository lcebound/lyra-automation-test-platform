from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Callable

from app.services.test_design.schemas import (
    ConfirmationQuestion, GameDomainContext, GameRuleDocument, GameRuleEvidence,
    GameScope, RequirementReview,
)


DEFAULT_RULE_PATH = Path(__file__).resolve().parents[4] / "LyraTestAgent/config/game_rules.jsonl"


class GameDomainService:
    """Retrieve approved product information; never extract product truth from code."""

    def __init__(self, rule_path: Path | None = None, *, ranker: Callable | None = None):
        self.rule_path = rule_path or DEFAULT_RULE_PATH
        self.ranker = ranker

    def retrieve(
        self, query: str, scope: GameScope, documents: list[GameRuleDocument], *, limit: int = 8,
    ) -> GameDomainContext:
        result = GameDomainContext(scope=scope)
        if not scope.game_id or not scope.version:
            result.warnings.append("未指定游戏及版本，未加载领域规则；缺失的产品预期须确认，不得凭游戏常识补全。")
            return result
        records = list(documents)
        if self.rule_path.exists():
            try:
                lines = self.rule_path.read_text(encoding="utf-8-sig").splitlines()
            except OSError:
                result.warnings.append("游戏规则库无法读取；本次仅检索随需求提交的规则。")
                lines = []
            for number, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                try:
                    records.append(GameRuleDocument.model_validate(json.loads(line)))
                except ValueError:
                    result.warnings.append(f"游戏规则索引第 {number} 行无效，已隔离。")
        eligible = [doc for doc in records if (
            doc.status == "approved" and doc.game_id == scope.game_id
            and (scope.version in doc.versions or "*" in doc.versions)
            and ("*" in doc.modes or (scope.mode and scope.mode in doc.modes))
        )]
        # Dedupe identical records, but retain contradicting revisions as separate evidence.
        unique = {json.dumps(doc.model_dump(), sort_keys=True, ensure_ascii=False): doc for doc in eligible}
        eligible = [unique[key] for key in sorted(unique)]
        if not eligible:
            result.warnings.append("没有适用且已批准的玩法规则；检索为空不代表游戏没有相关规则。")
            return result
        texts = [f"{doc.title}\n{doc.text}" for doc in eligible]
        try:
            if self.ranker is None:
                from LyraTestAgent.tools.hybrid_search import rank_documents_with_index
                ranker = rank_documents_with_index
            else:
                ranker = self.ranker
            ranked = ranker(query, texts, kind="game_rules")
        except (ImportError, RuntimeError, OSError, ValueError) as exc:
            result.warnings.append(f"领域规则检索不可用（{type(exc).__name__}）；未以任意规则填充结果。")
            return result
        groups: dict[str, list[GameRuleEvidence]] = defaultdict(list)
        for doc in eligible:
            raw = json.dumps(doc.model_dump(), sort_keys=True, ensure_ascii=False).encode("utf-8")
            digest = hashlib.sha256(raw).hexdigest()
            groups[doc.rule_key].append(GameRuleEvidence(
                **doc.model_dump(), evidence_id=f"GR-{digest[:20]}", content_digest=digest,
            ))
        selected_keys: list[str] = []
        for position, metadata in ranked:
            key = eligible[position].rule_key
            if key not in selected_keys:
                selected_keys.append(key)
            if metadata.get("fallback_reason"):
                warning = f"领域规则检索降级：{metadata['fallback_reason']}"
                if warning not in result.warnings:
                    result.warnings.append(warning)
            if len(selected_keys) >= limit:
                break
        budget = 16000
        for key in selected_keys:
            candidates = groups[key]
            if len({item.text.strip() for item in candidates}) > 1:
                result.conflicts.append(candidates)
            else:
                cost = len(candidates[0].text)
                if cost <= budget:
                    result.rules.append(candidates[0])
                    budget -= cost
                else:
                    result.warnings.append(f"规则 {key} 超出上下文预算，未作为可引用证据。")
        result.retrieval = {"kind": "game_rules", "eligible_count": len(eligible),
                            "selected_rule_keys": selected_keys,
                            "modes": sorted({str(meta.get("mode", "")) for _, meta in ranked})}
        if not selected_keys:
            result.warnings.append("没有达到相关性门槛的玩法规则；由需求审查判断是否存在必须确认的产品缺口。")
        return result


def add_conflict_questions(review: RequirementReview, domain: GameDomainContext) -> RequirementReview:
    questions = list(review.questions)
    for index, candidates in enumerate(domain.conflicts, 1):
        questions.append(ConfirmationQuestion(
            question_id=f"DOMAIN-CONFLICT-{index}",
            question=f"规则「{candidates[0].title}」存在冲突，请确认本需求适用的行为及预期结果。",
            reason="；".join(f"{item.source}@{item.revision}: {item.text}" for item in candidates),
            related_lines=[1], gap_type="product_decision", blocking=True,
            domain_rule_refs=[item.evidence_id for item in candidates],
        ))
    return review.model_copy(update={"questions": questions, "warnings": [*review.warnings, *domain.warnings]})


def bind_domain_evidence(case, domain: GameDomainContext):
    """Server fills immutable snapshots; model-supplied snapshots are never trusted."""
    by_id = {item.evidence_id: item for item in domain.rules}
    return case.model_copy(update={"domain_rule_evidence": [
        by_id[ref] for ref in dict.fromkeys(case.domain_rule_refs) if ref in by_id
    ]})
