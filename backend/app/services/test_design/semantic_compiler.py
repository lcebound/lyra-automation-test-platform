from __future__ import annotations

import re

from app.services.test_design.schemas import DerivedOracle, SemanticRequirement


class RequirementSemanticCompiler:
    """Compile testable contracts that are explicit in requirement wording.

    This layer deliberately handles only lossless transformations. For example,
    "ammo decreases" becomes an after-value < before-value oracle; it does not
    invent the exact decrement.
    """

    _PRECONDITION_MARKERS = ("初始", "前置", "已装备", "已进入", "拥有", "存在", "处于")
    _ACTION_MARKERS = (
        "使用", "点击", "按下", "触发", "执行", "开火", "射击", "拾取", "装备",
        "移动", "跳跃", "下蹲", "交互", "进入", "退出", "释放",
    )
    _POSTCONDITION_MARKERS = (
        "减少", "下降", "降低", "增加", "上升", "提高", "不变", "保持",
        "成为", "进入", "移除", "消失", "等于", "不少于", "不小于", "至少",
        "不超过", "不大于", "至多",
    )

    def compile(self, content: str) -> SemanticRequirement:
        preconditions: list[str] = []
        actions: list[str] = []
        guards: list[str] = []
        oracles: list[DerivedOracle] = []

        for line_number, raw_line in enumerate(content.splitlines(), start=1):
            line = raw_line.strip().strip("-*").strip()
            if not line:
                continue
            clauses = [value.strip() for value in re.split(r"[。；;]", line) if value.strip()]
            for clause in clauses:
                guard = self._guard_phrase(clause)
                if guard:
                    guards.append(guard)
                derived = self._derive_oracle(clause, line_number, len(oracles) + 1)
                if derived:
                    oracles.append(derived)
                if any(marker in clause for marker in self._PRECONDITION_MARKERS) and not derived:
                    preconditions.append(clause)
                if self._is_action_clause(clause, derived is not None):
                    actions.append(clause)

        return SemanticRequirement(
            preconditions=list(dict.fromkeys(preconditions)),
            actions=list(dict.fromkeys(actions)),
            guard_phrases=list(dict.fromkeys(guards)),
            derived_oracles=oracles,
        )

    @staticmethod
    def _guard_phrase(clause: str) -> str:
        match = re.search(r"([^，,]{1,40}?(?:成功|完成|生效))后[，,]?", clause)
        return match.group(1) if match else ""

    def _is_action_clause(self, clause: str, has_oracle: bool) -> bool:
        if any(marker in clause for marker in self._PRECONDITION_MARKERS):
            return False
        if has_oracle and re.search(r"(?:成功|完成|生效)后", clause):
            return False
        if has_oracle and any(marker in clause for marker in self._POSTCONDITION_MARKERS):
            return False
        return any(marker in clause for marker in self._ACTION_MARKERS)

    def _derive_oracle(self, clause: str, line_number: int, index: int) -> DerivedOracle | None:
        normalized = re.sub(r"^.*?(?:成功|完成|生效)后[，,]?", "", clause).strip()
        rules: list[tuple[str, str, str]] = [
            (r"(?P<subject>.+?)(?:不超过|不大于|至多)\s*(?P<value>-?\d+(?:\.\d+)?)", "less_than_or_equal", "value"),
            (r"(?P<subject>.+?)(?:不少于|不小于|至少)\s*(?P<value>-?\d+(?:\.\d+)?)", "greater_than_or_equal", "value"),
            (r"(?P<subject>.+?)(?:保持不变|不变)", "equals_baseline", "baseline"),
            (r"(?P<subject>.+?)(?:减少|下降|降低)", "less_than_baseline", "baseline"),
            (r"(?P<subject>.+?)(?:增加|上升|提高)", "greater_than_baseline", "baseline"),
            (r"(?P<subject>.+?)(?:进入)\s*(?P<value>.+)", "contains", "value"),
            (r"(?P<subject>.+?)(?:等于|成为)\s*(?P<value>.+)", "equals", "value"),
        ]
        for pattern, operator, expected_kind in rules:
            match = re.search(pattern, normalized)
            if not match:
                continue
            subject = self._clean_subject(match.group("subject"))
            if not subject:
                continue
            value = match.groupdict().get("value")
            expected: object = value.strip(" ，,") if value else None
            baseline = f"{subject}@before_action" if expected_kind == "baseline" else ""
            return DerivedOracle(
                oracle_id=f"DO-{index:03d}",
                source_text=clause,
                subject=subject,
                operator=operator,
                expected=expected,
                baseline=baseline,
                source_lines=[line_number],
            )
        return None

    @staticmethod
    def _clean_subject(value: str) -> str:
        result = value.strip(" ，,")
        result = re.sub(r"^(则|那么|此时|之后|随后)", "", result).strip()
        return result[-80:]
