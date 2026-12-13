from __future__ import annotations

import re

from app.services.test_design.schemas import DerivedOracle, OrderedAction, SemanticRequirement


class RequirementSemanticCompiler:
    """Legacy/offline diagnostic parser; the design pipeline does not call it.

    This layer handles only narrow transformations and must not govern model output. For example,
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
        ordered_actions: list[OrderedAction] = []
        forbidden: list[str] = []
        unsupported: list[str] = []

        for line_number, raw_line in enumerate(content.splitlines(), start=1):
            line = raw_line.strip().strip("-*").strip()
            if not line:
                continue
            clauses = [value.strip() for value in re.split(r"[。；;]", line) if value.strip()]
            for clause in clauses:
                conditional = self._conditional_observation(clause, line_number, len(oracles) + 1)
                if conditional:
                    condition, oracle = conditional
                    preconditions.append(condition)
                    oracles.append(oracle)
                    continue
                compound = self._compound_numeric_transition(clause, line_number, len(oracles) + 1)
                if compound:
                    conditions, action, results = compound
                    preconditions.extend(conditions)
                    actions.append(action)
                    ordered_actions.append(OrderedAction(
                        text=action, repeat=self._repeat_count(action), source_line=line_number,
                        order=len(ordered_actions) + 1,
                    ))
                    oracles.extend(results)
                    continue
                if re.search(r"(?:不能|无法|不可|未能|不允许).{0,40}(?:时|则|就|的情况下).{1,40}", clause):
                    unsupported.append(f"L{line_number}: {clause}")
                    continue
                forbidden_match = re.search(r"(?:不得|禁止|严禁|不允许|不可|不能).+", clause)
                if forbidden_match:
                    forbidden.append(forbidden_match.group(0).strip(" ，,"))
                    clause = clause[:forbidden_match.start()].strip(" ，,")
                    if not clause:
                        continue
                temporal = list(re.finditer(r"(?:先|然后|随后|再)", clause))
                if len(temporal) >= 2:
                    prefix = clause[:temporal[0].start()].strip(" ，,后")
                    if prefix:
                        preconditions.append(prefix)
                    for index, marker in enumerate(temporal):
                        end = temporal[index + 1].start() if index + 1 < len(temporal) else len(clause)
                        action = clause[marker.end():end].strip(" ，,")
                        if not action or not any(token in action for token in self._ACTION_MARKERS):
                            unsupported.append(f"L{line_number}: {action or clause}")
                            continue
                        repeat = self._repeat_count(action)
                        actions.append(action)
                        ordered_actions.append(OrderedAction(
                            text=action, repeat=repeat, source_line=line_number, order=len(ordered_actions) + 1,
                        ))
                    continue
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
                if not derived and not any(marker in clause for marker in self._PRECONDITION_MARKERS) and not self._is_action_clause(clause, False):
                    unsupported.append(f"L{line_number}: {clause}")

        return SemanticRequirement(
            preconditions=list(dict.fromkeys(preconditions)),
            actions=list(dict.fromkeys(actions)),
            guard_phrases=list(dict.fromkeys(guards)),
            derived_oracles=oracles,
            ordered_actions=ordered_actions,
            forbidden_behaviors=list(dict.fromkeys(forbidden)),
            unsupported_clauses=list(dict.fromkeys(unsupported)),
        )

    def _conditional_observation(self, clause: str, line_number: int, index: int) -> tuple[str, DerivedOracle] | None:
        match = re.fullmatch(
            r"(?P<condition>.*?(?:不能|无法|不可|未能|不允许|失败)[^，,]{0,35}?)"
            r"(?:时|的时候|的情况下|[，,]?(?:则|就))[，,]?"
            r"(?P<result>.+)",
            clause,
        )
        if not match:
            return None
        condition = re.sub(r"^(?:如果|当)", "", match.group("condition")).strip()
        result = re.sub(r"^(?:应|需要|会|则|就)", "", match.group("result")).strip()
        visible = re.fullmatch(r"(?P<verb>显示|出现|弹出)(?P<subject>[^，,]{1,40})", result)
        if visible:
            return condition, DerivedOracle(
                oracle_id=f"DO-{index:03d}", source_text=clause,
                subject=visible.group("subject").strip(), operator="equals", expected=visible.group("verb"),
                condition=condition, source_lines=[line_number],
            )
        oracle = self._derive_oracle(result, line_number, index)
        if oracle:
            return condition, oracle.model_copy(update={"source_text": clause, "condition": condition})
        return None

    @staticmethod
    def _compound_numeric_transition(
        clause: str, line_number: int, index: int,
    ) -> tuple[list[str], str, list[DerivedOracle]] | None:
        match = re.fullmatch(
            r"(?P<before>.+?)(?:时|的情况下)[，,]?(?P<action>.+?)后[，,]?(?P<after>.+)",
            clause,
        )
        if not match:
            return None
        before = RequirementSemanticCompiler._numeric_pairs(match.group("before"))
        if not 2 <= len(before) <= 4:
            return None
        action = match.group("action").strip(" ，,")
        if not any(token in action for token in RequirementSemanticCompiler._ACTION_MARKERS + ("换弹", "装填")):
            return None
        after_text = match.group("after").strip(" ，,")
        common = re.fullmatch(r"(?:各|均|分别)(?:为|变为|等于)\s*(-?\d+(?:\.\d+)?)", after_text)
        if common:
            after = [(subject, common.group(1)) for subject, _ in before]
        else:
            after = RequirementSemanticCompiler._numeric_pairs(after_text)
            if len(after) != len(before) or [subject for subject, _ in after] != [subject for subject, _ in before]:
                return None
        conditions = [f"{subject}为{value}" for subject, value in before]
        oracles = [
            DerivedOracle(
                oracle_id=f"DO-{index + offset:03d}", source_text=clause,
                subject=subject, operator="equals", expected=value,
                source_lines=[line_number],
            )
            for offset, (subject, value) in enumerate(after)
        ]
        return conditions, action, oracles

    @staticmethod
    def _numeric_pairs(text: str) -> list[tuple[str, str]]:
        parts = re.split(r"[、，,]", text)
        pairs: list[tuple[str, str]] = []
        for part in parts:
            match = re.fullmatch(r"\s*(?P<subject>[^\d\s]+?)\s*(?:为|等于|是)?\s*(?P<value>-?\d+(?:\.\d+)?)\s*", part)
            if not match:
                return []
            pairs.append((match.group("subject").strip(), match.group("value")))
        return pairs

    @staticmethod
    def _repeat_count(text: str) -> int:
        match = re.search(r"([1-9]\d*|[一二两三四五六七八九十])(?:次|遍|下)", text)
        if not match:
            return 1
        chinese = "一二三四五六七八九十"
        if match.group(1) == "两":
            return 2
        return chinese.index(match.group(1)) + 1 if match.group(1) in chinese else int(match.group(1))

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
        comparison = re.fullmatch(
            r"(?P<subject>.+?)(?:相较于|相比于|相比|比|较)(?P<reference>[^，,]+?)"
            r"(?:有所)?(?P<change>减少|下降|降低|增加|上升|提高)", normalized,
        )
        if comparison:
            # A different object or a fixed threshold is not a before-action
            # baseline. Leave those unsupported rather than inventing a relation.
            if not re.search(r"前|基线|原先|原来|之前", comparison.group("reference")):
                return None
            subject = self._clean_subject(re.sub(r"^.*?后[，,]?", "", comparison.group("subject")))
            return DerivedOracle(
                oracle_id=f"DO-{index:03d}", source_text=clause, subject=subject,
                operator="less_than_baseline" if comparison.group("change") in {"减少", "下降", "降低"} else "greater_than_baseline",
                baseline=f"{subject}@before_action", source_lines=[line_number],
            )
        if re.search(r"\d+[^。；;]*[，、,][^。；;]*\d+", normalized):
            return None
        rules: list[tuple[str, str, str]] = [
            (r"(?P<subject>.+?)(?:不超过|不大于|至多)\s*(?P<value>-?\d+(?:\.\d+)?)", "less_than_or_equal", "value"),
            (r"(?P<subject>.+?)(?:不少于|不小于|至少)\s*(?P<value>-?\d+(?:\.\d+)?)", "greater_than_or_equal", "value"),
            (r"(?P<subject>.+?)(?:保持不变|不变)", "equals_baseline", "baseline"),
            (r"(?P<subject>.+?)(?:减少|下降|降低)", "less_than_baseline", "baseline"),
            (r"(?P<subject>.+?)(?:增加|上升|提高)", "greater_than_baseline", "baseline"),
            (r"(?P<subject>.+?)(?:等于|成为)\s*(?P<value>.+)", "equals", "value"),
            (r"(?P<subject>.+?)(?:变为)\s*(?P<value>.+)", "equals", "value"),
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
