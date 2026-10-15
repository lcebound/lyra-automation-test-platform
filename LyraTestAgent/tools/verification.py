from __future__ import annotations

from typing import Any, Callable, Protocol

from LyraTestAgent.tools.implementation_spec import semantic_keys_for_text
from LyraTestAgent.tools.testspec import TestSpec


MUTATION_PROFILES: dict[str, dict[str, str]] = {
    "jump": {
        "id": "jump_input_ignored",
        "description": "忽略跳跃输入或阻止进入离地状态，测试应失败。",
    },
    "crouch": {
        "id": "crouch_state_not_applied",
        "description": "忽略蹲伏状态切换，测试应失败。",
    },
    "move_forward": {
        "id": "forward_input_zeroed",
        "description": "将向前移动输入置零，位置或移动状态断言应失败。",
    },
    "weapon_fire": {
        "id": "weapon_fire_input_ignored",
        "description": "忽略武器开火输入，交互时间、弹药或射击状态断言应失败。",
    },
    "ammo": {
        "id": "magazine_ammo_not_consumed",
        "description": "阻止弹匣弹药扣减，弹药变化断言应失败。",
    },
    "damage": {
        "id": "damage_application_skipped",
        "description": "跳过伤害应用，生命值变化断言应失败。",
    },
    "item_pickup": {
        "id": "pickup_not_added_to_inventory",
        "description": "拾取后不写入背包，拾取/装备断言应失败。",
    },
    "weapon_drop": {
        "id": "weapon_drop_not_removed",
        "description": "丢弃后仍保留当前武器，背包或装备断言应失败。",
    },
    "inventory": {
        "id": "inventory_update_suppressed",
        "description": "阻止背包或快捷栏更新，物品状态断言应失败。",
    },
    "gameplay_tag": {
        "id": "gameplay_tag_not_applied",
        "description": "跳过 GameplayTag 写入，标签断言应失败。",
    },
}


class MutationInjector(Protocol):
    def apply(self, profile: dict[str, Any], context: dict[str, Any]) -> Any: ...

    def restore(self, token: Any, context: dict[str, Any]) -> None: ...


def build_mutation_plan(testspec: TestSpec) -> dict[str, Any]:
    requested: list[str] = []
    for text in [testspec.target_behavior, *testspec.act, *testspec.assert_]:
        requested.extend(semantic_keys_for_text(text))
    forbidden = set(testspec.forbidden_behaviors)
    semantic_keys = [key for key in dict.fromkeys(requested) if key not in forbidden]
    requirement_texts = [
        *((f"ACT-{index}", text) for index, text in enumerate(testspec.act, 1)),
        *((f"ASSERT-{index}", text) for index, text in enumerate(testspec.assert_, 1)),
    ]
    profiles = []
    for key in semantic_keys:
        if key not in MUTATION_PROFILES:
            continue
        requirement_ids = [
            requirement_id
            for requirement_id, text in requirement_texts
            if key in semantic_keys_for_text(text)
        ]
        profiles.append({"semantic_key": key, "requirement_ids": requirement_ids, **MUTATION_PROFILES[key]})
    return {
        "status": "planned" if profiles else "not_applicable",
        "executed": False,
        "passed": None,
        "profiles": profiles,
        "required_evidence": "原始实现通过，相关 mutant 上同一测试失败，恢复后再次通过。",
    }


def execute_mutation_plan(
    plan: dict[str, Any],
    *,
    injector: MutationInjector,
    run_test: Callable[[], dict[str, Any]],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run baseline-pass -> mutant-fail -> restored-pass for every profile."""
    profiles = [dict(item) for item in plan.get("profiles", []) or [] if isinstance(item, dict)]
    if not profiles:
        return {**plan, "status": "not_applicable", "executed": False, "passed": None, "results": []}
    execution_context = dict(context or {})
    results: list[dict[str, Any]] = []
    requirement_outcomes: dict[str, list[bool]] = {}
    for profile in profiles:
        token: Any = None
        mutated: dict[str, Any] = {}
        restored: dict[str, Any] = {}
        error = ""
        applied = False
        try:
            token = injector.apply(profile, execution_context)
            applied = True
            mutated = dict(run_test() or {})
        except Exception as exc:
            error = f"inject_or_run_failed: {exc}"
        finally:
            if applied:
                try:
                    injector.restore(token, execution_context)
                except Exception as exc:
                    error = (error + "; " if error else "") + f"restore_failed: {exc}"
        if applied and not error:
            try:
                restored = dict(run_test() or {})
            except Exception as exc:
                error = f"restored_run_failed: {exc}"
        killed = mutated.get("executed") is True and mutated.get("passed") is False
        recovered = restored.get("executed") is True and restored.get("passed") is True and restored.get("status") == "passed"
        passed = bool(applied and not error and killed and recovered)
        requirement_ids = [str(item) for item in profile.get("requirement_ids", []) or []]
        for requirement_id in requirement_ids:
            requirement_outcomes.setdefault(requirement_id, []).append(passed)
        results.append({
            "profile_id": str(profile.get("id") or ""),
            "semantic_key": str(profile.get("semantic_key") or ""),
            "requirement_ids": requirement_ids,
            "applied": applied,
            "mutant_killed": killed,
            "restored_passed": recovered,
            "passed": passed,
            "mutated_test": mutated,
            "restored_test": restored,
            "error": error,
        })
    requirement_results = [
        {"requirement_id": requirement_id, "passed": bool(values) and all(values)}
        for requirement_id, values in sorted(requirement_outcomes.items())
    ]
    passed = bool(results) and all(item["passed"] for item in results)
    return {
        **plan,
        "status": "passed" if passed else "failed",
        "executed": True,
        "passed": passed,
        "results": results,
        "requirement_results": requirement_results,
    }


def assess_execution_verification(
    execution: dict[str, Any],
    requested_platforms: list[str] | None = None,
) -> dict[str, Any]:
    build = execution.get("build") if isinstance(execution.get("build"), dict) else {}
    discovery = execution.get("discovery") if isinstance(execution.get("discovery"), dict) else {}
    test = execution.get("test") if isinstance(execution.get("test"), dict) else {}
    mutation = execution.get("mutation") if isinstance(execution.get("mutation"), dict) else {}
    module_build = execution.get("target_module_build") if isinstance(execution.get("target_module_build"), dict) else {}
    scope = execution.get("build_scope") if isinstance(execution.get("build_scope"), dict) else {}
    scoped_build = (
        build.get("status") == "staged_editor_baseline" and build.get("passed") is True
        and module_build.get("executed") is True and module_build.get("passed") is True
        and scope.get("scope") == "target_module_plus_staged_baseline"
        and scope.get("target_module_passed") is True and scope.get("staged_baseline_passed") is True
        and bool(scope.get("target_module")) and module_build.get("module") == scope.get("target_module")
        and bool(scope.get("generated_file"))
    )

    level = "static_validated"
    blockers: list[str] = []
    if build.get("executed") is not True and not scoped_build:
        blockers.append("未执行隔离工作树编译。")
    elif build.get("passed") is not True:
        blockers.append("隔离工作树编译未通过。")
    else:
        level = "build_verified"
        if discovery.get("executed") is not True:
            blockers.append("未执行 Automation 发现。")
        elif discovery.get("status") != "found":
            blockers.append("Automation 发现未找到生成测试。")
        else:
            level = "discovered"
            if test.get("executed") is not True:
                blockers.append("未实际执行目标 Automation Test。")
            elif test.get("passed") is not True or test.get("status") != "passed":
                blockers.append("目标 Automation Test 未通过。")
            else:
                level = "runtime_verified"
                if mutation.get("executed") is not True:
                    blockers.append("尚未执行 mutation 验证。")
                elif mutation.get("passed") is not True:
                    blockers.append("mutation 验证未通过。")
                else:
                    level = "mutation_verified"

    requested = _normalize_platforms(requested_platforms or ["windows"])
    verified = _verified_platforms(test, level)
    unverified = [platform for platform in requested if platform not in verified]
    return {
        "level": level,
        "build_scope": "target_module_plus_staged_baseline" if scoped_build else "full_build" if build.get("executed") is True else "not_built",
        "runtime_verified": level in {"runtime_verified", "mutation_verified"},
        "mutation_verified": level == "mutation_verified",
        "requested_platforms": requested,
        "verified_platforms": verified,
        "unverified_platforms": unverified,
        "catalog_ready": level in {"runtime_verified", "mutation_verified"} and not unverified,
        "blockers": blockers,
    }


def _verified_platforms(test: dict[str, Any], level: str) -> list[str]:
    if level not in {"runtime_verified", "mutation_verified"}:
        return []
    explicit = test.get("verified_platforms")
    if isinstance(explicit, list) and explicit:
        return _normalize_platforms([str(item) for item in explicit])
    # Current editor and packaged runners are Win64 runners. Android must be
    # explicitly reported by a future device runner before it is considered verified.
    return ["windows"]


def _normalize_platforms(values: list[str]) -> list[str]:
    aliases = {
        "win64": "windows",
        "windows_server": "windows",
        "android_device": "android",
    }
    normalized: list[str] = []
    for value in values:
        platform = aliases.get(value.strip().lower(), value.strip().lower())
        if platform and platform not in normalized:
            normalized.append(platform)
    return normalized
