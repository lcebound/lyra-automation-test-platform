from __future__ import annotations

import re

from app.services.test_design.schemas import (
    ConfirmationQuestion,
    QuestionResolution,
    RequirementReview,
    SemanticRequirement,
    TestKnowledgeContext,
)


class RequirementQuestionPolicy:
    """Turn LLM questions into auditable decisions; the model cannot self-block."""

    _PRODUCT_DECISION_PATTERNS = (
        r"是否允许", r"是否应该", r"是.+还是", r"哪一种", r"哪个", r"何时",
        r"失败时", r"取消时", r"中断时", r"冲突时", r"优先级", r"上限", r"下限",
        r"如何变化", r"最终应(?:为|该是)", r"应该(?:为|是)多少",
    )
    _IMPLEMENTATION_PATTERNS = (
        r"接口", r"API", r"函数", r"类名", r"代码", r"测试框架", r"自动化方式",
        r"如何调用", r"如何模拟", r"如何注入", r"等待多久", r"超时",
    )

    def resolve(
        self,
        review: RequirementReview,
        semantic: SemanticRequirement,
        knowledge: TestKnowledgeContext,
    ) -> RequirementReview:
        questions: list[ConfirmationQuestion] = []
        resolutions: list[QuestionResolution] = []
        for question in review.questions:
            resolution, gap_type = self._resolve_one(question, semantic, knowledge)
            questions.append(
                question.model_copy(
                    update={
                        "blocking": resolution.disposition == "BLOCKING_PRODUCT_DECISION",
                        "gap_type": gap_type,
                    }
                )
            )
            resolutions.append(resolution)

        auto_count = sum(value.disposition.startswith("AUTO_RESOLVED") for value in resolutions)
        warnings = list(review.warnings)
        if auto_count:
            warnings.append(f"问题策略已用需求语义或历史 TestIR 自动消解 {auto_count} 个非产品问题。")
        return review.model_copy(update={"questions": questions, "resolutions": resolutions, "warnings": warnings})

    def _resolve_one(
        self,
        question: ConfirmationQuestion,
        semantic: SemanticRequirement,
        knowledge: TestKnowledgeContext,
    ) -> tuple[QuestionResolution, str]:
        text = f"{question.question} {question.reason}".strip()
        related_oracles = self._related_oracles(question, semantic)

        # Product ambiguities may mention initial state, APIs or timeouts. Those
        # words must not dismiss a missing rule or a conflict as implementation detail.
        if question.gap_type == "product_decision" or question.domain_rule_refs:
            return (
                QuestionResolution(
                    question_id=question.question_id, disposition="BLOCKING_PRODUCT_DECISION",
                    reason="该缺口或规则冲突会改变产品预期，必须由需求方确认。",
                    evidence_refs=question.domain_rule_refs,
                ),
                "product_decision",
            )

        if self._asks_relational_precision(text) and related_oracles:
            oracle = related_oracles[0]
            return (
                QuestionResolution(
                    question_id=question.question_id,
                    disposition="AUTO_RESOLVED_DERIVED",
                    reason=(
                        f"需求只声明“{oracle.source_text}”，可无损编译为前后值关系断言；"
                        "精确变化量不是运行该测试所必需的产品事实。"
                    ),
                    evidence_refs=[f"REQ-L{line}" for line in oracle.source_lines],
                    derived_contract=oracle.model_dump(),
                    confidence=oracle.confidence,
                ),
                "oracle_precision",
            )

        if self._asks_success_definition(text) and (related_oracles or semantic.derived_oracles):
            oracle = (related_oracles or semantic.derived_oracles)[0]
            references = [f"REQ-L{line}" for line in oracle.source_lines]
            references.extend(self._knowledge_refs(knowledge, require_oracle=True)[:2])
            return (
                QuestionResolution(
                    question_id=question.question_id,
                    disposition="AUTO_RESOLVED_DERIVED",
                    reason=(
                        "“成功后”是动作后的条件表述，不需要再发明一个独立成功定义；"
                        f"执行动作并等待/观测需求给出的后置条件“{oracle.source_text}”即可形成闭环。"
                    ),
                    evidence_refs=list(dict.fromkeys(references)),
                    derived_contract=oracle.model_dump(),
                    confidence=0.95,
                ),
                "action_execution",
            )

        if self._asks_setup_or_execution(text):
            refs = self._knowledge_refs(knowledge)
            if refs:
                return (
                    QuestionResolution(
                        question_id=question.question_id,
                        disposition="AUTO_RESOLVED_REFERENCE",
                        reason="该问题描述的是测试准备或动作执行方法，已由相似用例的 TestIR 提供候选做法，不属于产品事实确认。",
                        evidence_refs=refs[:3],
                        confidence=max((item.confidence for item in knowledge.evidence), default=0.7),
                    ),
                    "test_setup" if self._asks_setup(text) else "action_execution",
                )

        if any(re.search(pattern, text, re.IGNORECASE) for pattern in self._IMPLEMENTATION_PATTERNS):
            return (
                QuestionResolution(
                    question_id=question.question_id,
                    disposition="DISMISSED_LOW_VALUE",
                    reason="这是实现或自动化细节，应在能力检索和代码生成阶段解决，不能要求需求方补充。",
                    evidence_refs=self._knowledge_refs(knowledge)[:3],
                    confidence=0.95,
                ),
                "implementation_detail",
            )

        if question.gap_type == "product_decision" or any(
            re.search(pattern, text) for pattern in self._PRODUCT_DECISION_PATTERNS
        ):
            return (
                QuestionResolution(
                    question_id=question.question_id,
                    disposition="BLOCKING_PRODUCT_DECISION",
                    reason="该答案会改变产品行为或期望结果，且不能由需求原文、关系断言或历史测试做法安全推出。",
                    confidence=1.0,
                ),
                "product_decision",
            )

        return (
            QuestionResolution(
                question_id=question.question_id,
                disposition="NON_BLOCKING_ASSUMPTION",
                reason="未识别为必须由产品决定的缺口；保留审计记录，但不阻塞生成主路径用例。",
                confidence=0.7,
            ),
            question.gap_type,
        )

    @staticmethod
    def _asks_relational_precision(text: str) -> bool:
        return bool(re.search(r"(?:减少|下降|增加|变化).{0,10}(?:多少|几|具体|精确|数值|数量)", text))

    @staticmethod
    def _asks_success_definition(text: str) -> bool:
        return bool(
            re.search(
                r"(?:如何|怎么).{0,12}(?:判定|判断|算|视为)?.{0,8}成功|"
                r"(?:判定|判断).{0,12}成功|成功.{0,12}(?:哪些条件|什么条件|如何判定|怎么判定)|成功条件",
                text,
            )
        )

    @staticmethod
    def _asks_setup(text: str) -> bool:
        return bool(re.search(r"前置|初始|准备|如何进入|如何获得|需要满足哪些条件", text))

    def _asks_setup_or_execution(self, text: str) -> bool:
        return self._asks_setup(text) or bool(re.search(r"如何(?:执行|触发|操作)|怎么(?:执行|触发|操作)", text))

    @staticmethod
    def _related_oracles(question: ConfirmationQuestion, semantic: SemanticRequirement):
        by_line = [
            oracle for oracle in semantic.derived_oracles
            if set(question.related_lines) & set(oracle.source_lines)
        ]
        if by_line:
            return by_line
        text = question.question
        return [
            oracle for oracle in semantic.derived_oracles
            if oracle.subject in text or any(token in text for token in re.findall(r"[\u4e00-\u9fff]{2,}", oracle.subject))
        ]

    @staticmethod
    def _knowledge_refs(knowledge: TestKnowledgeContext, *, require_oracle: bool = False) -> list[str]:
        return [
            item.evidence_id for item in knowledge.evidence
            if not require_oracle or item.oracle_patterns
        ]
