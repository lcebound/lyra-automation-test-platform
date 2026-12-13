"""Audit model-supplied literal citations without interpreting requirements.

These checks never infer actions, conditions, prohibited behavior or case
boundaries. Unsupported number spellings remain semantic-review warnings.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any


_ARABIC = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?(?![A-Za-z0-9_])")
_CHINESE = re.compile(r"[零〇一二两三四五六七八九十百千万]+")
_DIGITS = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
_ENGLISH = dict(zip(("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), range(11)))


def literal_numbers(text: str) -> set[Decimal]:
    values = {Decimal(match.group()) for match in _ARABIC.finditer(text)}
    for match in _CHINESE.finditer(text):
        token = match.group()
        # A numeral inside a word (e.g. 一致/一旦) is not a literal number.
        if match.end() < len(text) and text[match.end()] not in "次回下发个人枚秒毫分钟米厘帧点% ":
            continue
        if not any(char in "十百千万" for char in token):
            if len(token) > 1 and not any(char in "零〇" for char in token):
                # 两三回 is approximate; do not turn it into twenty-three.
                continue
            values.add(Decimal("".join(str(_DIGITS[char]) for char in token)))
            continue
        if re.search(r"[百千万][一二两三四五六七八九]$", token):
            # Colloquial 一百二 may mean 120; do not force a value of 102.
            continue
        total = section = number = 0
        for char in token:
            if char in _DIGITS:
                number = _DIGITS[char]
            elif char == "万":
                total += (section + number) * 10000
                section = number = 0
            else:
                section += (number or 1) * {"十": 10, "百": 100, "千": 1000}[char]
                number = 0
        values.add(Decimal(total + section + number))
    values.update(Decimal(_ENGLISH[word]) for word in re.findall(r"\b(?:" + "|".join(_ENGLISH) + r")\b", text.lower()))
    return values


def audit_literal(value: Any, quote: str, source_texts: list[str], location: str) -> tuple[list[str], list[str]]:
    """A quote must be verbatim in one cited block; recognized numbers must match.

    Empty quotes are allowed for inferred results, e.g. zero shots for inability
    to fire. Their semantic validity belongs to the independent reviewer.
    """
    errors: list[str] = []
    warnings: list[str] = []
    number = Decimal(str(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if number is not None and not number.is_finite():
        return [f"{location} 数值必须有限。"], warnings
    if not quote:
        if number is not None:
            warnings.append(f"{location} 数值没有字面证据，需结合原文进行语义审查。")
        return errors, warnings
    if not any(quote in text for text in source_texts):
        return [f"{location} 字面证据不是所引用 BLOCK 中的原文：{quote}"], warnings
    if number is not None:
        numbers = literal_numbers(quote)
        if len(numbers) > 1:
            errors.append(f"{location} 字面证据包含多个数值，请引用对应值的最小原文片段。")
        elif numbers and number not in numbers:
            errors.append(f"{location} 数值 {value} 与字面证据 {quote!r} 不一致。")
        elif not numbers:
            warnings.append(f"{location} 无法机械核对该数值表达，需语义审查。")
    elif isinstance(value, str) and value.strip() not in quote:
        errors.append(f"{location} 文本值与声明的字面证据不一致。")
    return errors, warnings
