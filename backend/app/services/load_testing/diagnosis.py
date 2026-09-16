from __future__ import annotations

from typing import Any


SERVER_EVIDENCE_METRICS = {
    "cpu_percent",
    "game_thread_ms",
    "tick_ms",
    "db_pool_utilization_percent",
    "packet_loss_percent",
    "memory_mb",
    "connections",
}


def diagnose_capacity(phase_results: list[dict[str, Any]]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    evidence_available = False
    for result in phase_results:
        phase = str(result.get("name") or "unknown")
        metrics = result.get("metrics") or {}
        server = metrics.get("server_metrics") or {}
        achievement = float(metrics.get("target_achievement_rate") or 0)
        evidence_available = evidence_available or any(
            _maximum(server, key) is not None for key in SERVER_EVIDENCE_METRICS
        )
        server_cpu = _maximum(server, "cpu_percent")
        game_thread = _maximum(server, "game_thread_ms")
        tick = _maximum(server, "tick_ms")
        db_pool = _maximum(server, "db_pool_utilization_percent")
        packet_loss = _maximum(server, "packet_loss_percent")
        if server_cpu is not None and server_cpu >= 85:
            evidence = [f"Server CPU max={server_cpu:.1f}%"]
            worst_room = _worst_room(server, "cpu_percent")
            if worst_room is not None:
                evidence.append(f"worst room={worst_room[0]} ({worst_room[1]:.1f}%)")
            candidates.append(_candidate("server_cpu", "服务端计算资源接近饱和", phase, "high", evidence))
        if (game_thread is not None and game_thread >= 30) or (tick is not None and tick >= 30):
            values = []
            if game_thread is not None:
                values.append(f"Game Thread max={game_thread:.2f} ms")
            if tick is not None:
                values.append(f"Tick max={tick:.2f} ms")
            worst_room = _worst_room(
                server,
                "game_thread_ms" if game_thread is not None and game_thread >= 30 else "tick_ms",
            )
            if worst_room is not None:
                values.append(f"worst room={worst_room[0]} ({worst_room[1]:.2f} ms)")
            candidates.append(_candidate("game_thread", "Game Thread/Tick 可能成为主限制", phase, "high", values))
        if db_pool is not None and db_pool >= 90:
            candidates.append(_candidate("database_pool", "数据库连接池接近耗尽", phase, "high", [f"DB pool max={db_pool:.1f}%"]))
        if packet_loss is not None and packet_loss >= 1:
            candidates.append(_candidate("network", "服务链路出现网络丢包", phase, "medium", [f"packet loss max={packet_loss:.2f}%"]))
        if achievement < 0.95:
            candidates.append(
                _candidate(
                    "load_delivery_shortfall",
                    "实际行为玩家数未达到目标，现有证据不足以唯一归因",
                    phase,
                    "low",
                    [
                        f"target achievement={achievement:.1%}",
                        "客户端资源不参与本项目的容量归因",
                    ],
                )
            )
    candidates = _deduplicate(candidates)
    if candidates:
        return {"status": "suspected", "primary": candidates[0], "candidates": candidates}
    if evidence_available:
        return {"status": "none", "primary": None, "candidates": [], "message": "当前采集证据未显示明确瓶颈。"}
    return {
        "status": "unknown",
        "primary": None,
        "candidates": [],
        "message": "缺少服务端资源指标，不能进行瓶颈归因。",
    }


def _maximum(metrics: dict[str, Any], key: str) -> float | None:
    value = metrics.get(key)
    if isinstance(value, dict) and isinstance(value.get("maximum"), (int, float)):
        return float(value["maximum"])
    return None


def _worst_room(metrics: dict[str, Any], key: str) -> tuple[str, float] | None:
    candidates: list[tuple[str, float]] = []
    for room in metrics.get("per_room") or []:
        if not isinstance(room, dict):
            continue
        value = _maximum(room.get("metrics") or {}, key)
        if value is not None:
            candidates.append((str(room.get("room_id") or "unknown"), value))
    return max(candidates, key=lambda item: item[1]) if candidates else None


def _candidate(kind: str, headline: str, phase: str, confidence: str, evidence: list[str]) -> dict[str, Any]:
    return {"type": kind, "headline": headline, "phase": phase, "confidence": confidence, "evidence": evidence}


def _deduplicate(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output = []
    seen = set()
    for candidate in candidates:
        if candidate["type"] in seen:
            continue
        seen.add(candidate["type"])
        output.append(candidate)
    return output
