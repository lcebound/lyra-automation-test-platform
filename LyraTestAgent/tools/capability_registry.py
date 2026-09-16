from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BehaviorCapability:
    key: str
    label: str
    name_part: str
    match_terms: tuple[str, ...]
    target_fragment: str
    arrange: tuple[str, ...]
    act: tuple[str, ...]
    assert_: tuple[str, ...]
    source_keywords: tuple[str, ...]
    retrieval_terms: tuple[str, ...]
    preconditions: tuple[str, ...] = ()
    effects: tuple[str, ...] = ()
    resource_kinds: tuple[str, ...] = ()
    implementation_status: str = "supported"
    implementation_notes: tuple[str, ...] = ()
    api_terms: tuple[str, ...] = ()


_CAPABILITIES: tuple[BehaviorCapability, ...] = (
    BehaviorCapability(
        key="jump", label="跳跃", name_part="Jump", match_terms=("跳跃", "跳", "jump"),
        target_fragment="角色能够按要求完成跳跃并成功离地",
        arrange=("生成可移动且能够跳跃的 Lyra 玩家 Pawn。",),
        act=("触发跳跃输入并等待角色进入离地状态。",),
        assert_=("跳跃后角色进入 IsFalling 状态，并在下一次跳跃前重新落地。",),
        source_keywords=("jump", "character", "movement", "isfalling", "pawn"),
        retrieval_terms=("jump", "跳跃", "movement"),
        preconditions=("player_pawn_ready",), effects=("player_airborne",), resource_kinds=("player",),
    ),
    BehaviorCapability(
        key="crouch", label="蹲伏", name_part="Crouch", match_terms=("蹲", "蹲伏", "下蹲", "crouch"),
        target_fragment="角色处于蹲伏状态",
        arrange=("创建或加载支持玩家输入的 ShooterTests 测试地图。", "生成或获取可被输入驱动的 Lyra 玩家 Pawn。"),
        act=("触发蹲伏输入或调用参考 CQTest 中的蹲伏辅助流程。",),
        assert_=("角色进入并保持蹲伏状态。",),
        source_keywords=("crouch", "input_crouch", "hero", "pawn", "character", "movement"),
        retrieval_terms=("蹲伏", "crouch", "animation", "movement"),
        preconditions=("player_pawn_ready",), effects=("player_crouched",), resource_kinds=("player",),
    ),
    BehaviorCapability(
        key="move_forward", label="向前移动", name_part="ForwardMove",
        match_terms=("往前", "向前", "前进", "前移动", "forward", "move forward"),
        target_fragment="角色持续向前移动", arrange=("记录角色初始位置或输入前状态。",),
        act=("施加向前移动输入并推进测试帧。",),
        assert_=("角色产生向前移动或对应移动/动画状态被触发。",),
        source_keywords=("move", "movement", "input_move", "pawn", "character"),
        retrieval_terms=("向前", "forward", "movement", "移动"),
        preconditions=("player_pawn_ready",), effects=("player_position_changed",), resource_kinds=("player",),
    ),
    BehaviorCapability(
        key="movement", label="移动", name_part="Move",
        match_terms=("移动", "走", "行走", "奔跑", "move", "movement", "autorun"),
        target_fragment="角色移动输入流程能够执行", arrange=("准备可执行移动输入的玩家 Pawn。",),
        act=("执行用户描述的移动输入。",), assert_=("移动输入后角色状态或位置发生符合预期的变化。",),
        source_keywords=("move", "movement", "input_move", "pawn", "character"),
        retrieval_terms=("movement", "移动", "autorun"),
        preconditions=("player_pawn_ready",), effects=("player_position_changed",), resource_kinds=("player",),
    ),
    BehaviorCapability(
        key="weapon_fire", label="武器开火", name_part="WeaponFire",
        match_terms=("开火", "射击", "fire", "shoot"), target_fragment="角色能够触发武器开火流程",
        arrange=("为玩家准备可开火的武器或复用参考 CQTest 的武器测试地图。",),
        act=("在保持其他输入状态的同时触发武器开火输入。",),
        assert_=("武器开火流程被触发，且测试过程中没有 Error、Ensure 或 Crash。",),
        source_keywords=("weapon", "fire", "rangedweapon", "ability", "equipment"),
        retrieval_terms=("weapon", "fire", "shoot", "开火"),
        preconditions=("weapon_equipped",), effects=("weapon_fired",), resource_kinds=("weapon", "player"),
    ),
    BehaviorCapability(
        key="weapon_drop", label="丢弃武器", name_part="DropWeapon",
        match_terms=("丢弃", "丢掉", "丢枪", "扔掉", "扔枪", "放下武器", "drop weapon", "discard weapon"),
        target_fragment="玩家能够丢弃当前枪械并生成可拾取的世界物品",
        arrange=("为玩家准备并装备一把可丢弃的枪械。",),
        act=("通过 Lyra 装备/背包流程丢弃当前枪械。",),
        assert_=("丢弃后玩家不再持有该枪械，且世界中出现对应可拾取物。",),
        source_keywords=("drop", "discard", "equipment", "inventory", "weapon", "pickup"),
        retrieval_terms=("drop", "discard", "weapon", "equipment", "inventory", "pickup", "丢弃"),
        preconditions=("weapon_owned", "weapon_equipped"),
        effects=("weapon_not_owned", "world_pickup_available"), resource_kinds=("weapon", "inventory", "pickup"),
        implementation_status="partial",
        implementation_notes=(
            "Lyra 已有 UnequipItem/RemoveItemInstance 和 Pickup 原语，但没有已索引的“当前武器转为同一件世界 Pickup”测试实现。",
        ),
        api_terms=("UnequipItem", "RemoveItemInstance", "RemoveEntry", "WeaponPickup", "WorldCollectable"),
    ),
    BehaviorCapability(
        key="item_pickup", label="拾取物品", name_part="PickupItem",
        match_terms=(
            "捡起", "捡回来", "重新捡", "拾取", "pickup", "pick up", "pick it up",
            "pick weapon up", "collect item",
        ),
        target_fragment="玩家能够拾取目标物品并更新背包或装备状态",
        arrange=("准备可被玩家拾取的目标物品，并保留其身份或类型信息。",),
        act=("触发玩家与目标 Pickup 的拾取交互并等待状态同步。",),
        assert_=("Pickup 被消费，目标物品进入玩家背包或装备状态。",),
        source_keywords=("pickup", "inventory", "equipment", "item", "weapon", "interaction"),
        retrieval_terms=("pickup", "inventory", "equipment", "item", "拾取"),
        preconditions=("world_pickup_available",),
        effects=("world_pickup_consumed", "item_owned"), resource_kinds=("item", "inventory", "pickup"),
        api_terms=("AddPickupToInventory", "Pickup", "WeaponSpawner"),
    ),
    BehaviorCapability(
        key="damage", label="伤害", name_part="Damage",
        match_terms=("伤害", "扣血", "掉血", "生命值下降", "血量下降", "damage", "health"),
        target_fragment="目标生命值按预期变化", arrange=("创建带有生命组件的目标对象并记录初始生命值。",),
        act=("通过用户描述的伤害路径施加伤害。",), assert_=("目标生命值低于初始值。",),
        source_keywords=("damage", "health", "ability", "gameplay"),
        retrieval_terms=("damage", "health", "伤害", "生命值"),
        preconditions=("damage_target_ready",), effects=("target_health_reduced",), resource_kinds=("target",),
    ),
    BehaviorCapability(
        key="ammo", label="弹药", name_part="Ammo", match_terms=("弹药", "弹匣", "ammo", "magazine"),
        target_fragment="弹药或弹匣数量按预期变化", arrange=("读取并记录当前武器的初始弹药数量。",),
        act=("执行会消耗或补充弹药的用户动作。",), assert_=("动作后的弹药数量与预期变化一致。",),
        source_keywords=("ammo", "magazine", "weapon", "inventory"),
        retrieval_terms=("ammo", "magazine", "弹药", "弹匣"),
        preconditions=("weapon_owned",), effects=("ammo_state_observed",), resource_kinds=("weapon", "ammo"),
    ),
    BehaviorCapability(
        key="inventory", label="背包/装备", name_part="Inventory",
        match_terms=("背包", "库存", "装备", "物品", "inventory", "equipment", "item"),
        target_fragment="背包或装备状态符合用户请求", arrange=("创建背包或装备拥有者并准备用户请求的物品。",),
        act=("执行添加、装备、移除或查询物品状态的操作。",),
        assert_=("背包或装备状态符合预期，且不存在重复或陈旧状态。",),
        source_keywords=("inventory", "equipment", "item", "pickup", "pawn"),
        retrieval_terms=("inventory", "equipment", "pickup", "背包", "装备"),
        preconditions=("inventory_owner_ready",), effects=("inventory_state_changed",), resource_kinds=("inventory", "item"),
    ),
    BehaviorCapability(
        key="gameplay_tag", label="GameplayTag / Ability", name_part="GameplayTag",
        match_terms=("技能", "能力", "标签", "gameplaytag", "gameplay tag", "ability"),
        target_fragment="GameplayTag 或 Ability 状态符合用户请求",
        arrange=("参考现有 GAS 测试模式创建 AbilitySystem 拥有者。",),
        act=("应用或查询用户请求的 GameplayTag / Ability 状态。",),
        assert_=("预期的 GameplayTag 或 Ability 状态存在，且没有引入非预期标签。",),
        source_keywords=("ability", "tag", "gameplay"), retrieval_terms=("ability", "tag", "gameplay"),
        preconditions=("ability_system_ready",), effects=("gameplay_state_changed",), resource_kinds=("ability_system",),
    ),
)


class CapabilityRegistry:
    def __init__(self, capabilities: tuple[BehaviorCapability, ...] = _CAPABILITIES) -> None:
        keys = [capability.key for capability in capabilities]
        if len(keys) != len(set(keys)):
            raise ValueError("Capability keys must be unique")
        self._capabilities = capabilities
        self._by_key = {capability.key: capability for capability in capabilities}

    def all(self) -> tuple[BehaviorCapability, ...]:
        return self._capabilities

    def get(self, key: str) -> BehaviorCapability | None:
        return self._by_key.get(key)


DEFAULT_CAPABILITY_REGISTRY = CapabilityRegistry()
