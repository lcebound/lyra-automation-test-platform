from __future__ import annotations

from typing import Any

import re

from app.services.test_design.schemas import AutomationDecision, GameTestCase, TestKnowledgeContext
from app.services.test_design.capability_catalog import CAPABILITIES, LEGACY_ALIASES, RUNNER_CAPABILITIES


class AutomationRouter:
    """Evidence-constrained runner selection; this is deliberately not an LLM classifier."""

    def __init__(self, capability_registry: dict[str, Any] | None = None) -> None:
        self.capabilities = RUNNER_CAPABILITIES if capability_registry is None else capability_registry

    def route(
        self,
        case: GameTestCase,
        knowledge: TestKnowledgeContext | None = None,
    ) -> AutomationDecision:
        required = set(case.automation.required_capabilities)
        env = case.environment
        if not case.oracles:
            return self._decision(case, "manual", 0.98, required, set(), set(), "缺少机器可观察 oracle。")
        if case.automation.eligibility == "blocked":
            return self._decision(
                case, "blocked", 1.0, required, set(), required,
                case.automation.reason or "用例声明存在阻塞。",
            )
        if case.automation.eligibility == "manual":
            return self._decision(case, "manual", 1.0, required, set(), set(), "用例声明为人工执行；需要人工更新资格后才能路由。")
        if not required:
            return self._decision(case, "manual", 0.0, required, set(), set(), "尚未声明动作、观测和夹具所需能力，自动化可行性未评估。")

        if case.case_type == "performance":
            return self._match(case, "performance", required, "性能用例需要采集窗口和性能执行驱动。", knowledge)
        if env.net_mode in {"client_server", "dedicated_server"} or case.case_type == "network":
            return self._match(case, "gauntlet", required | {"multi_client"}, "多人或 Dedicated Server 拓扑优先使用 Gauntlet。", knowledge)
        recommended = case.automation.recommended_runner
        if recommended in {"replay_bridge", "gauntlet", "performance"}:
            return self._match(case, recommended, required, "采用用例建议的执行驱动，并由能力目录校验。", knowledge)
        if case.steps and case.oracles:
            return self._match(case, "cqtest", required, "步骤和 oracle 可映射为 CQTest 候选。", knowledge)
        return self._decision(case, "manual", 0.8, required, set(), set(), "当前无法建立可靠自动化观察路径。")

    def _match(
        self,
        case: GameTestCase,
        runner: str,
        required: set[str],
        reason: str,
        knowledge: TestKnowledgeContext | None,
    ) -> AutomationDecision:
        available = set(self.capabilities.get(runner, set()))
        missing: set[str] = set(case.automation.missing_capabilities)
        matched_evidence: set[str] = set()
        for requirement in required:
            categories = self._canonical_capabilities(requirement)
            if not categories or not categories.issubset(available):
                missing.add(requirement)
                continue
            matched_evidence.update(f"runner:{runner}:{category}" for category in categories)
            matched_evidence.update(self._knowledge_evidence(requirement, categories, knowledge))
        if missing:
            return self._decision(
                case,
                "blocked",
                0.95,
                required,
                matched_evidence,
                missing,
                f"{reason} 缺少能力：{'、'.join(sorted(missing))}。",
            )
        evidence_note = ""
        knowledge_refs = sorted(value for value in matched_evidence if value.startswith("TK-"))
        if knowledge_refs:
            evidence_note = f" 已匹配历史 TestIR：{'、'.join(knowledge_refs)}。"
        return self._decision(case, runner, 0.72 if knowledge_refs else 0.55, required, matched_evidence, set(), reason + evidence_note + " 当前仅为 Runner 候选，尚未验证 API 绑定与运行环境。")

    @staticmethod
    def _decision(
        case: GameTestCase,
        decision: str,
        confidence: float,
        required: set[str],
        matched_evidence: set[str],
        missing: set[str] | None,
        reason: str,
    ) -> AutomationDecision:
        missing_values = sorted(missing or set()) if decision == "blocked" else []
        return AutomationDecision(
            case_id=case.case_id,
            decision=decision,  # type: ignore[arg-type]
            confidence=confidence,
            required_capabilities=sorted(required),
            matched_evidence=sorted(matched_evidence),
            missing_capabilities=missing_values,
            required_environment=case.environment.model_dump(),
            reason=reason,
            human_confirmation_required=decision in {"blocked", "manual"},
            readiness="blocked" if decision == "blocked" else "candidate" if decision not in {"manual"} else "unassessed",
        )

    @staticmethod
    def _canonical_capabilities(requirement: str) -> set[str]:
        value = requirement.strip().lower()
        if value in CAPABILITIES:
            return {value}
        if value in LEGACY_ALIASES:
            return set(LEGACY_ALIASES[value])
        # Older manually authored cases used natural-language labels. Keep their
        # routing compatibility; new model output is validated against exact IDs.
        # Never infer support for an unknown machine ID merely from substrings.
        if re.fullmatch(r"[a-z0-9_]+", value):
            return set()
        categories: set[str] = set()
        rules = {
            "component_fixture": r"出生|玩家|pawn|world|角色|初始化|准备|加载",
            "weapon": r"武器|weapon|开火|射击|fire|弹药|ammo|magazine",
            "inventory": r"背包|物品|inventory|item",
            "input_action": r"触发|使用|操作|输入|开火|射击|fire|按下",
            "state_oracle": r"读取|记录|识别|确认|判定|检查|状态|弹药|ammo|基线|比较",
            "test_lifecycle": r"独立.*会话|重新启动|重启|重复|清理|隔离|session|lifecycle",
            "movement": r"移动|位移|movement|move",
            "damage": r"伤害|damage",
            "health": r"生命|血量|health",
            "gameplay_tag": r"gameplay.?tag|标签",
            "multi_client": r"多客户端|多人|multi.?client",
            "dedicated_server": r"专用服务器|dedicated.?server",
            "long_running": r"长稳|长时间|long.?running",
            "fps": r"fps|帧率",
            "frame_time": r"帧时间|frame.?time",
            "memory": r"内存|memory",
        }
        for category, pattern in rules.items():
            if re.search(pattern, value, re.IGNORECASE):
                categories.add(category)
        return categories

    @staticmethod
    def _knowledge_evidence(
        requirement: str,
        categories: set[str],
        knowledge: TestKnowledgeContext | None,
    ) -> set[str]:
        if knowledge is None:
            return set()
        values: set[str] = set()
        for item in knowledge.evidence:
            material = " ".join(
                [
                    *item.semantic_terms,
                    *item.setup_patterns,
                    *item.action_patterns,
                    *item.oracle_patterns,
                ]
            ).lower()
            supports = False
            if "weapon" in categories and re.search(r"weapon|fire|ammo|magazine", material):
                supports = True
            if "input_action" in categories and re.search(r"fireforseconds|input|action|press|move", material):
                supports = True
            if "state_oracle" in categories and re.search(r"getmagazineammo|assert|starting|state|health", material):
                supports = True
            if "component_fixture" in categories and re.search(r"pawn|world|ready|setup|hasweapon", material):
                supports = True
            if "test_lifecycle" in categories and item.authority == "test_ir":
                supports = True
            if "inventory" in categories and re.search(r"inventory|item", material):
                supports = True
            if supports:
                return {f"{item.evidence_id}:{item.source_name or item.run_filter}"}
        return values
