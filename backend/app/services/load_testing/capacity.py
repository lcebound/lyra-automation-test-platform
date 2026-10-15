from __future__ import annotations

from typing import Any

from app.services.load_testing.schemas import LoadScenarioDefinition
from app.services.load_testing.diagnosis import diagnose_capacity


SERVER_EVIDENCE_METRICS = {
    "cpu_percent",
    "game_thread_ms",
    "tick_ms",
    "db_pool_utilization_percent",
    "packet_loss_percent",
    "memory_mb",
    "connections",
}


def evaluate_phase(
    metrics: dict[str, Any], definition: LoadScenarioDefinition, *,
    require_server_action_outcomes: bool = True, require_full_window_availability: bool = True,
    require_combat_shots: bool = True,
) -> dict[str, Any]:
    slo = definition.slo
    reasons: list[str] = []
    target_users = int(metrics.get("target_users") or 0)
    achievement = float(metrics.get("target_achievement_rate") or 0)
    availability = float(metrics.get("behavior_availability_rate") or 0)
    action_evidence = int(metrics.get("action_evidence_count") or 0)
    action_success_rate = metrics.get("action_success_rate")
    action_rate_per_user = float(metrics.get("action_rate_per_active_user_second") or 0)
    p95 = metrics.get("p95_startup_latency_ms")
    p99 = metrics.get("p99_startup_latency_ms")
    node_metrics = metrics.get("node_metrics") or {}
    autonomous_bots = int(
        _summary_value(node_metrics, "autonomous_behavior_bot_count", "maximum") or 0
    )
    confirmed_shots = int(
        _summary_value(node_metrics, "confirmed_shot_count", "total") or 0
    )
    required_connect_rate = max(slo.connect_success_rate, slo.minimum_target_achievement_rate)
    if target_users > 0 and achievement < required_connect_rate:
        reasons.append(
            f"actual users reached {achievement:.1%}, below {required_connect_rate:.1%}"
        )
    if require_full_window_availability and target_users > 0 and availability < slo.minimum_target_achievement_rate:
        reasons.append(
            f"behavior availability {availability:.2%} is below {slo.minimum_target_achievement_rate:.2%}"
        )
    if target_users > 0 and definition.executor == "unreal_headless" and action_evidence <= 0:
        reasons.append("no ReplayBridge replay_step evidence was observed")
    if require_server_action_outcomes and target_users > 0 and definition.executor == "unreal_headless" and (
        action_success_rate is None or not metrics.get("action_outcomes_complete")
    ):
        reasons.append("action success rate is unavailable without explicit attempt and success counters")
    if action_success_rate is not None and float(action_success_rate) < slo.action_success_rate:
        reasons.append(
            f"action success rate {float(action_success_rate):.2%} is below {slo.action_success_rate:.2%}"
        )
    if (
        target_users > 0
        and action_rate_per_user < slo.minimum_action_rate_per_active_user_second
    ):
        reasons.append(
            f"confirmed action rate {action_rate_per_user:.4f}/active-user-second is below "
            f"{slo.minimum_action_rate_per_active_user_second:.4f}"
        )
    if require_combat_shots and autonomous_bots > 0 and confirmed_shots <= 0:
        reasons.append("autonomous combat bots produced no confirmed shot evidence")
    if slo.p95_latency_ms is not None and p95 is not None and float(p95) > slo.p95_latency_ms:
        reasons.append(f"startup P95 {float(p95):.2f} ms exceeds {slo.p95_latency_ms:.2f} ms")
    if slo.p99_latency_ms is not None and p99 is not None and float(p99) > slo.p99_latency_ms:
        reasons.append(f"startup P99 {float(p99):.2f} ms exceeds {slo.p99_latency_ms:.2f} ms")
    return {"passed": not reasons, "reasons": reasons}


def build_capacity_report(
    definition: LoadScenarioDefinition,
    phase_results: list[dict[str, Any]],
    *,
    execution_source: str,
) -> dict[str, Any]:
    points: list[dict[str, Any]] = []
    safe_capacity = 0
    limit_capacity: int | None = None
    limit_has_evidence = False
    evidence_gaps: list[str] = []
    phase_starts: dict[str, int] = {}
    phase_durations: dict[str, float] = {}
    previous_target = 0
    for phase in definition.phases:
        phase_starts[phase.name] = previous_target if phase.start_users is None else phase.start_users
        phase_durations[phase.name] = float(phase.duration_seconds)
        previous_target = phase.target_users
    for result in phase_results:
        metrics = result.get("metrics") or {}
        evaluation = result.get("evaluation") or evaluate_phase(metrics, definition)
        target = int(metrics.get("target_users") or result.get("target_users") or 0)
        start_users = int(result.get("start_users", phase_starts.get(str(result.get("name")), target)))
        observed_seconds = float(metrics.get("sampled_seconds") or result.get("duration_seconds") or phase_durations.get(str(result.get("name")), 0))
        capacity_eligible = (
            target > 0 and start_users == target
            and observed_seconds >= definition.safety.minimum_capacity_hold_seconds
        )
        server_metrics = metrics.get("server_metrics") or {}
        expected_rooms = _summary_value(server_metrics, "rooms_expected", "maximum")
        sampled_rooms = _summary_value(server_metrics, "rooms_sampled", "minimum")
        server_evidence = any(
            isinstance(server_metrics.get(key), dict) for key in SERVER_EVIDENCE_METRICS
        )
        window_coverage = metrics.get("server_evidence_coverage_rate")
        server_evidence_complete = server_evidence and (
            expected_rooms is None
            or (sampled_rooms is not None and sampled_rooms >= expected_rooms)
        ) and (window_coverage is None or float(window_coverage) >= 1.0)
        point = {
            "phase": result.get("name"),
            "start_users": start_users,
            "target_users": target,
            "capacity_eligible": capacity_eligible,
            "observed_seconds": round(observed_seconds, 3),
            "actual_users": int(metrics.get("max_active_users") or 0),
            "observed_action_rate_per_second": round(float(metrics.get("observed_action_rate_per_second") or 0), 4),
            "action_rate_per_active_user_second": round(
                float(metrics.get("action_rate_per_active_user_second") or 0), 6
            ),
            "behavior_availability_rate": round(float(metrics.get("behavior_availability_rate") or 0), 6),
            "action_success_rate": metrics.get("action_success_rate"),
            "action_outcomes_complete": bool(metrics.get("action_outcomes_complete")),
            "action_evidence_count": int(metrics.get("action_evidence_count") or 0),
            "p95_startup_latency_ms": metrics.get("p95_startup_latency_ms"),
            "p99_startup_latency_ms": metrics.get("p99_startup_latency_ms"),
            "passed": bool(evaluation.get("passed")),
            "reasons": evaluation.get("reasons") or [],
            "server_resource_evidence": server_evidence,
            "server_resource_evidence_complete": server_evidence_complete,
            "autonomous_behavior_bots": int(
                _summary_value(
                    metrics.get("node_metrics") or {},
                    "autonomous_behavior_bot_count",
                    "maximum",
                )
                or 0
            ),
            "confirmed_shot_count": int(
                _summary_value(
                    metrics.get("node_metrics") or {},
                    "confirmed_shot_count",
                    "total",
                )
                or 0
            ),
            "target_damage_observed_count": int(
                _summary_value(
                    metrics.get("node_metrics") or {},
                    "target_damage_observed_count",
                    "total",
                )
                or 0
            ),
            "target_elimination_observed_count": int(
                _summary_value(
                    metrics.get("node_metrics") or {},
                    "target_elimination_observed_count",
                    "total",
                )
                or 0
            ),
        }
        point["behavior_evidence"] = (
            point["action_evidence_count"] > 0
            and point["actual_users"] >= target * definition.slo.minimum_target_achievement_rate
        ) if target > 0 else True
        points.append(point)
        if capacity_eligible and point["passed"] and point["behavior_evidence"] and (
            execution_source != "real" or point["action_outcomes_complete"]
        ):
            safe_capacity = max(safe_capacity, target)
        elif (
            capacity_eligible and limit_capacity is None
            and point["behavior_evidence"] and point["action_outcomes_complete"]
        ):
            limit_capacity = target
            limit_has_evidence = True
        if target > 0 and not point["behavior_evidence"]:
            evidence_gaps.append(f"{point['phase']}: insufficient confirmed BotClient behavior")
        if target > 0 and execution_source == "real" and not point["action_outcomes_complete"]:
            evidence_gaps.append(f"{point['phase']}: server action attempt/success counters unavailable")

    positive_points = [point for point in points if point["target_users"] > 0]
    eligible_points = [point for point in positive_points if point["capacity_eligible"]]
    safe_points = [
        point for point in eligible_points
        if point["passed"] and point["behavior_evidence"]
        and (execution_source != "real" or point["action_outcomes_complete"])
    ]
    behavior_evidence = bool(safe_points)
    official = execution_source == "real" and behavior_evidence
    if positive_points and not eligible_points:
        evidence_gaps.append(
            f"no steady hold phase of at least {definition.safety.minimum_capacity_hold_seconds:g} seconds"
        )
    if limit_capacity is not None and not limit_has_evidence:
        evidence_gaps.append("limit point: no behavior success/failure evidence")
    has_server_resources = any(point["server_resource_evidence"] for point in positive_points)
    complete_server_resources = bool(positive_points) and all(
        point["server_resource_evidence_complete"] for point in positive_points
    )
    if not has_server_resources:
        evidence_gaps.append("server resource metrics unavailable")
    elif not complete_server_resources:
        evidence_gaps.append("server resource metrics are incomplete for one or more rooms/windows")
    confidence = "none"
    if official:
        confidence = (
            "high"
            if complete_server_resources
            and (limit_capacity is None or limit_has_evidence)
            else "medium"
        )
    recommended = (
        max(1, int(safe_capacity * definition.safety.reserve_factor)) if official else 0
    )
    return {
        "official": official,
        "execution_source": execution_source,
        "behavior_evidence": behavior_evidence,
        "confidence": confidence,
        "evidence_gaps": list(dict.fromkeys(evidence_gaps)),
        "safe_capacity": safe_capacity if official else None,
        "recommended_capacity": recommended if official else None,
        "limit_capacity": (
            limit_capacity if execution_source == "real" and limit_has_evidence else None
        ),
        "reserve_factor": definition.safety.reserve_factor,
        "behavior_mode": definition.behavior_mode,
        "topology": {
            **definition.topology.model_dump(mode="json"),
            "headless_capacity_per_room": definition.topology.headless_capacity_per_room,
            "total_headless_capacity": definition.topology.total_headless_capacity,
            "maximum_game_actors_per_room": (
                definition.topology.total_game_actors_per_room
            ),
            "maximum_game_actors_total": (
                definition.topology.room_count
                * definition.topology.total_game_actors_per_room
            ),
            "native_bot_total": (
                definition.topology.room_count * definition.topology.native_bots_per_room
            ),
            "safe_headless_capacity_per_room": (
                (safe_capacity + definition.topology.room_count - 1)
                // definition.topology.room_count
                if official and safe_capacity > 0
                else None
            ),
        },
        "points": points,
        "bottleneck_diagnosis": diagnose_capacity(phase_results),
        "passed": official and safe_capacity > 0 and limit_capacity is None and all(
            point["passed"] for point in positive_points
        ),
        "message": (
            "Capacity result is based on real BotClient behavior confirmed by ReplayBridge."
            if official
            else (
                "Real run did not satisfy steady hold and verified action SLO requirements."
                if execution_source == "real"
                else "Simulated BotClient data is for workflow validation only and is not an official capacity result."
            )
        ),
    }


def _summary_value(
    metrics: dict[str, Any], key: str, statistic: str
) -> float | None:
    summary = metrics.get(key)
    if isinstance(summary, dict) and isinstance(summary.get(statistic), (int, float)):
        return float(summary[statistic])
    return None
