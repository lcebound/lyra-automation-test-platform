from __future__ import annotations

import re
from collections.abc import Iterable


SEMANTIC_TERMS: dict[str, tuple[str, ...]] = {
    "jump": ("jump", "isfalling", "跳跃", "跳"),
    "crouch": ("crouch", "iscrouched", "iscrouching", "蹲伏", "蹲", "下蹲"),
    "move_forward": (
        "moveforward", "move forward", "addmovementinput", "inputactiontype::moveforward",
        "向前", "往前", "前进",
    ),
    "movement": ("movement", "move", "移动", "行走"),
    "airborne": ("isfalling", "move_falling", "in air", "airborne", "离开地面", "空中"),
    "horizontal_velocity": (
        "getvelocity", "size2d", "sizesquared2d", "horizontal velocity", "水平速度",
    ),
    "horizontal_displacement": (
        "getactorlocation", "distsquared2d", "dist2d", "horizontal displacement", "水平位移", "位移增加",
    ),
    "grounded": ("ismovingonground", "on ground", "grounded", "landed", "落地", "站立", "着地"),
    "capsule": ("capsuleheight", "capsule half height", "capsule", "胶囊体", "胶囊高度"),
    "weapon_fire": ("weaponfire", "fireweapon", "fireactions", "ia_weapon_fire", "fire", "shoot", "开火", "射击"),
    "weapon_drop": (
        "dropweapon", "discardweapon", "unequipitem", "removeitem", "丢弃武器", "丢弃", "丢掉", "丢枪", "扔掉",
    ),
    "item_pickup": ("pickup", "pickuprifle", "pick up", "collectitem", "拾取", "捡起"),
    "ammo": ("ammo", "magazine", "弹药", "弹匣"),
    "damage": (
        "damage", "damages", "loseshealth", "loses health", "health decrease", "health reduced",
        "伤害", "扣血", "掉血", "生命值下降",
    ),
    "inventory": ("inventory", "equipment", "equipweapon", "背包", "物品栏", "装备"),
    "gameplay_tag": ("gameplaytag", "gameplay tag", "abilitysystem", "标签"),
}

NEGATION_PREFIXES = (
    "不", "不能", "无法", "不可", "未能", "不允许", "不要", "无需", "不需要", "禁止",
    "not ", "without ", "do not ", "does not ", "must not ",
)
_ASCII = re.compile(r"^[a-z0-9_ :.-]+$")


def semantic_keys(text: str) -> list[str]:
    negative = set(negative_semantics(text))
    result = [
        key
        for key, terms in SEMANTIC_TERMS.items()
        if key not in negative and any(_contains_term(text, term) for term in terms)
    ]
    if "move_forward" in result and "movement" in result:
        result.remove("movement")
    return result


def negative_semantics(text: str) -> list[str]:
    lowered = text.lower()
    result: list[str] = []
    for key, terms in SEMANTIC_TERMS.items():
        for term in terms:
            for match in _term_matches(text, term):
                prefix = lowered[max(0, match.start() - 16) : match.start()]
                if any(_ends_with_negation(prefix, marker) for marker in NEGATION_PREFIXES):
                    result.append(key)
                    break
            if key in result:
                break
    return result


def forbidden_violations(forbidden: Iterable[str], text: str) -> list[str]:
    keys = set(semantic_keys(text))
    violations = [key for key in forbidden if key in keys]
    if "damage" in forbidden and "damage" not in violations:
        for line in text.splitlines():
            compact = re.sub(r"\s+", "", line.lower())
            if re.search(
                r"(?:current|target|remote)?health<|health[^;]{0,160}<(?:starting|initial)[^;]{0,80}health",
                compact,
            ):
                violations.append("damage")
                break
    return violations


def contains_semantic(text: str, key: str) -> bool:
    return any(_contains_term(text, term) for term in SEMANTIC_TERMS.get(key, ()))


def first_matching_term(text: str, key: str) -> str:
    return next((term for term in SEMANTIC_TERMS.get(key, ()) if _contains_term(text, term)), "")


def is_placeholder_test(text: str) -> bool:
    return bool(
        re.search(r"\bTODO\b|待实现|ASSERT_THAT\s*\(\s*IsTrue\s*\(\s*false|\bcheck\s*\(\s*false", text, re.I)
    )


def _contains_term(text: str, term: str) -> bool:
    return next(_term_matches(text, term), None) is not None


def _term_matches(text: str, term: str):
    if not term:
        return iter(())
    if _ASCII.match(term.lower()):
        compact_term = re.sub(r"\s+", r"\\s+", re.escape(term))
        # ASCII terms must end on identifier boundaries. This prevents `shoot`
        # from matching `ShooterTests` while still matching `FireWeapon` through
        # the explicit structural term `fireweapon` above.
        pattern = rf"(?<![A-Za-z0-9_]){compact_term}(?![A-Za-z0-9_])"
        if term.replace(" ", "") in {
            "moveforward", "addmovementinput", "inputactiontype::moveforward",
            "weaponfire", "fireweapon", "fireactions", "ia_weapon_fire",
            "dropweapon", "discardweapon", "unequipitem", "removeitem", "pickuprifle",
            "collectitem", "loseshealth", "gameplaytag", "abilitysystem", "isfalling",
            "equipweapon",
            "iscrouched", "iscrouching", "ismovingonground", "capsuleheight", "getactorlocation",
            "getvelocity", "size2d", "sizesquared2d", "distsquared2d", "dist2d", "move_falling",
        }:
            pattern = re.escape(term).replace(r"\ ", r"\s+")
            return re.finditer(pattern, text, flags=re.I)
        if re.fullmatch(r"[A-Za-z0-9]+", term):
            camel = term[:1].upper() + term[1:]
            pattern = (
                pattern
                + rf"|(?<![A-Za-z0-9_]){re.escape(camel)}(?![a-z0-9])"
                + rf"|(?<=[a-z0-9]){re.escape(camel)}(?![a-z0-9])"
            )
            return re.finditer(pattern, text)
        return re.finditer(pattern, text, flags=re.I)
    return re.finditer(re.escape(term), text, flags=re.I)


def _ends_with_negation(prefix: str, marker: str) -> bool:
    normalized = marker.strip().lower()
    if not normalized:
        return False
    bridge = r"(?:再|重新|自动|去|进行|造成|产生|验证|检查|包含|触发|涉及|发生|计算|cause|verify|check|trigger|apply|\s)*"
    return bool(re.search(re.escape(normalized) + bridge + r"$", prefix))
