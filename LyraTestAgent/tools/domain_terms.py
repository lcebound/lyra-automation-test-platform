from __future__ import annotations


DOMAIN_SYNONYMS = {
    "开火": ["fire", "shoot", "weapon"],
    "射击": ["fire", "shoot", "weapon"],
    "武器": ["weapon", "equipment"],
    "枪械": ["weapon", "equipment"],
    "丢弃": ["drop", "discard", "unequip", "weapon", "equipment", "inventory"],
    "丢掉": ["drop", "discard", "unequip", "weapon"],
    "丢枪": ["drop", "discard", "unequip", "weapon"],
    "扔掉": ["drop", "discard", "unequip", "weapon"],
    "捡起": ["pickup", "pick up", "inventory", "equipment", "item"],
    "拾取": ["pickup", "pick up", "inventory", "equipment", "item"],
    "捡回来": ["pickup", "pick up", "inventory", "equipment", "item"],
    "伤害": ["damage", "health"],
    "血量": ["health", "damage"],
    "生命值": ["health", "damage"],
    "弹药": ["ammo", "magazine", "inventory", "weapon"],
    "弹匣": ["ammo", "magazine", "inventory", "weapon"],
    "技能": ["ability", "gameplay"],
    "能力": ["ability", "gameplay"],
    "标签": ["tag", "gameplay"],
    "背包": ["inventory", "item"],
    "库存": ["inventory", "item"],
    "装备": ["equipment", "inventory", "weapon"],
    "组件": ["component"],
    "移动": ["movement", "move", "pawn"],
    "走": ["movement", "move", "pawn"],
    "往前": ["forward", "movement", "move", "pawn"],
    "向前": ["forward", "movement", "move", "pawn"],
    "蹲": ["crouch", "movement", "pawn"],
    "蹲伏": ["crouch", "movement", "pawn"],
    "跳": ["jump", "movement", "pawn"],
    "跳跃": ["jump", "pawn"],
}


def expand_query(query: str) -> str:
    terms = [query]
    lowered = query.lower()
    for source, expansions in DOMAIN_SYNONYMS.items():
        if source in query or source.lower() in lowered:
            terms.extend(expansions)
    return " ".join(dict.fromkeys(terms))
