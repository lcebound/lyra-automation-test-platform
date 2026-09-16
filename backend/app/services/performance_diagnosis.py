from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Component:
    key: str
    label: str
    value_ms: float


class PerformanceDiagnosisService:
    """Explain a normal performance run without depending on fault injection.

    This first-level diagnosis deliberately stays within the evidence present in
    the standard performance summary. It identifies the limiting frame channel,
    reports common frame/memory/thermal/network observations, and clearly marks
    cases where a trace is required for a deeper root cause.
    """

    COMPONENTS = (
        ("game_thread_ms", "Game Thread"),
        ("render_thread_ms", "Render Thread"),
        ("rhi_thread_ms", "RHI Thread"),
        ("gpu_ms", "GPU"),
    )

    def analyze(self, run: dict[str, Any], target_fps: float = 60.0) -> dict[str, Any]:
        target_fps = max(1.0, min(float(target_fps or 60.0), 240.0))
        budget_ms = 1000.0 / target_fps
        summary = run.get("performance_summary") or {}
        standard = summary.get("standard_summary") or {}
        metrics = standard.get("metrics") or summary.get("metrics") or summary
        quality = str(standard.get("data_quality") or summary.get("data_quality") or "unavailable")
        sample_count = self._number(metrics.get("sample_count"))
        frame_avg = self._number(metrics.get("avg_frame_time_ms"))
        frame_p95 = self._number(metrics.get("p95_frame_time_ms"))

        if sample_count <= 0 or frame_avg <= 0:
            return {
                "schema_version": 1,
                "run_id": run.get("id", ""),
                "status": "insufficient_data",
                "headline": "没有足够的逐帧性能数据",
                "target_fps": target_fps,
                "frame_budget_ms": round(budget_ms, 3),
                "data_quality": quality,
                "bottleneck": self._unknown_bottleneck("缺少 Frame Time 或线程/GPU 数据。"),
                "metrics": metrics,
                "analyses": [],
                "recommendations": ["使用 CSV Profiler 或包含 frame 通道的 Unreal Insights 重新运行。"],
                "limitations": ["当前运行不能用于瓶颈判断。"],
            }

        analyses: list[dict[str, Any]] = []
        recommendations: list[str] = []
        limitations: list[str] = []
        bottleneck = self._bottleneck(metrics, frame_avg, budget_ms, sample_count, quality)

        avg_fps = self._number(metrics.get("avg_fps"))
        low_fps = self._optional_number(metrics.get("one_percent_low_fps"))
        p99 = self._optional_number(metrics.get("p99_frame_time_ms"))
        budget_ratio = frame_p95 / budget_ms if frame_p95 > 0 else frame_avg / budget_ms
        if budget_ratio <= 1.0 and bottleneck["type"] != "unknown":
            bottleneck = self._no_bottleneck(bottleneck.get("components") or [])
        frame_status = "good" if budget_ratio <= 1.0 else "warning" if budget_ratio <= 1.25 else "critical"
        frame_detail = f"P95 {frame_p95:.2f} ms，目标预算 {budget_ms:.2f} ms。" if frame_p95 else (
            f"平均帧耗时 {frame_avg:.2f} ms，目标预算 {budget_ms:.2f} ms。"
        )
        analyses.append(self._analysis("frame_rate", "帧率与帧时间", frame_status, frame_detail, {
            "avg_fps": avg_fps or round(1000.0 / frame_avg, 2),
            "one_percent_low_fps": low_fps,
            "p95_frame_time_ms": frame_p95 or None,
            "p99_frame_time_ms": p99,
            "budget_ms": round(budget_ms, 3),
        }))

        hitch_50 = int(self._number(metrics.get("hitch_over_50ms_count") or metrics.get("hitch_count")))
        hitch_100 = int(self._number(metrics.get("hitch_over_100ms_count")))
        hitch_status = "critical" if hitch_100 else "warning" if hitch_50 else "good"
        analyses.append(self._analysis(
            "hitches", "卡顿与长帧", hitch_status,
            f">50 ms 长帧 {hitch_50} 次，其中 >100 ms {hitch_100} 次。",
            {"over_50ms": hitch_50, "over_100ms": hitch_100},
        ))
        if hitch_50:
            recommendations.append("打开长帧对应的 Insights 区间，检查同步加载、GC、任务等待和驱动阻塞。")

        memory = self._optional_number(metrics.get("memory_mb"))
        memory_peak = self._optional_number(metrics.get("memory_peak_mb"))
        memory_delta = self._optional_number(metrics.get("memory_delta_mb"))
        memory_status = "unavailable" if memory is None else (
            "critical" if memory_delta is not None and memory_delta >= 256 else
            "warning" if memory_delta is not None and memory_delta >= 64 else "good"
        )
        memory_detail = "未采集到进程内存。" if memory is None else (
            f"平均 {memory:.1f} MB，峰值 {memory_peak:.1f} MB，区间变化 {memory_delta:+.1f} MB。"
            if memory_peak is not None and memory_delta is not None else f"平均 {memory:.1f} MB。"
        )
        analyses.append(self._analysis("memory", "内存趋势", memory_status, memory_detail, {
            "average_mb": memory, "peak_mb": memory_peak, "delta_mb": memory_delta,
        }))
        if memory_delta is not None and memory_delta >= 64:
            recommendations.append("延长场景并重复关键动作，确认内存增长是否在动作结束后仍不回落。")

        temperature = self._first_number(
            metrics.get("gpu_temperature_c"), metrics.get("cpu_temperature_c"), metrics.get("temperature_c")
        )
        thermal_status = self._optional_number(metrics.get("thermal_status"))
        thermal_level = "unavailable" if temperature is None and thermal_status is None else (
            "critical" if (thermal_status or 0) >= 4 or (temperature or 0) >= 85 else
            "warning" if (thermal_status or 0) >= 2 or (temperature or 0) >= 75 else "good"
        )
        thermal_detail = "当前采集源不提供温度。" if temperature is None and thermal_status is None else (
            f"代表温度 {temperature:.1f}°C，热状态 {int(thermal_status) if thermal_status is not None else '未知'}。"
        )
        analyses.append(self._analysis("thermal", "温度与降频风险", thermal_level, thermal_detail, {
            "temperature_c": temperature, "thermal_status": thermal_status,
        }))

        cpu = self._optional_number(metrics.get("cpu_percent"))
        cpu_status = "unavailable" if cpu is None else "warning" if cpu >= 85 else "good"
        analyses.append(self._analysis(
            "cpu", "进程 CPU", cpu_status,
            "未采集到进程 CPU。" if cpu is None else f"采集区间平均 CPU 使用率 {cpu:.1f}%。",
            {"cpu_percent": cpu},
        ))

        ping = self._optional_number(metrics.get("ping_ms"))
        packet_loss = self._optional_number(metrics.get("packet_loss_percent"))
        network_available = (ping is not None and ping > 0) or (packet_loss is not None and packet_loss > 0)
        network_status = "unavailable" if not network_available else (
            "critical" if (packet_loss or 0) >= 5 or (ping or 0) >= 200 else
            "warning" if (packet_loss or 0) >= 1 or (ping or 0) >= 100 else "good"
        )
        analyses.append(self._analysis(
            "network", "网络状态", network_status,
            "当前场景没有网络指标。" if not network_available else
            f"平均延迟 {ping or 0:.1f} ms，最大丢包 {packet_loss or 0:.1f}%。",
            {"ping_ms": ping, "packet_loss_percent": packet_loss},
        ))

        comparison = summary.get("baseline_comparison") or {}
        if comparison:
            regressions = comparison.get("regressions") or comparison.get("failures") or []
            analyses.append(self._analysis(
                "regression", "历史基线比较", "critical" if regressions else "good",
                "发现性能回归。" if regressions else "未发现超过阈值的历史回归。",
                {"baseline_run_id": comparison.get("baseline_run_id"), "regressions": regressions},
            ))

        if bottleneck["type"] not in {"unknown", "none"}:
            recommendations.insert(0, bottleneck["recommendation"])
        if quality in {"synthetic", "estimated", "unavailable"}:
            limitations.append(f"数据质量为 {quality}，瓶颈结论仅供参考。")
        if not any(self._number(metrics.get(key)) > 0 for key, _ in self.COMPONENTS):
            limitations.append("缺少 Game/Render/RHI/GPU 分通道耗时，无法定位限制端。")
        limitations.append("该结论定位到线程或 GPU 层级；精确函数、资产或渲染 Pass 仍需 Unreal Insights。")

        critical = [item for item in analyses if item["status"] == "critical"]
        warnings = [item for item in analyses if item["status"] == "warning"]
        status = "critical" if critical else "warning" if warnings else "healthy"
        headline = bottleneck["headline"] if bottleneck["type"] not in {"unknown", "none"} else (
            "性能超过目标，但限制端数据不足" if budget_ratio > 1 else "当前性能满足目标"
        )
        return {
            "schema_version": 1,
            "run_id": run.get("id", ""),
            "case_id": run.get("case_id", ""),
            "case_name": run.get("case_name", ""),
            "target_platform": run.get("target_platform", ""),
            "device_id": run.get("device_id", ""),
            "status": status,
            "headline": headline,
            "target_fps": target_fps,
            "frame_budget_ms": round(budget_ms, 3),
            "data_quality": quality,
            "bottleneck": bottleneck,
            "metrics": metrics,
            "analyses": analyses,
            "recommendations": self._unique(recommendations),
            "limitations": self._unique(limitations),
            "artifacts": standard.get("artifacts") or summary.get("artifacts") or {},
        }

    def _bottleneck(
        self, metrics: dict[str, Any], frame_ms: float, budget_ms: float, sample_count: float, quality: str
    ) -> dict[str, Any]:
        components = [
            Component(key, label, self._number(metrics.get(key)))
            for key, label in self.COMPONENTS
            if self._number(metrics.get(key)) > 0
        ]
        if not components:
            return self._unknown_bottleneck("采集结果没有线程或 GPU 分通道耗时。")
        components.sort(key=lambda item: item.value_ms, reverse=True)
        top = components[0]
        second = components[1] if len(components) > 1 else None
        near_frame = top.value_ms >= frame_ms * 0.72
        close_pair = bool(second and second.value_ms >= top.value_ms * 0.9 and second.value_ms >= frame_ms * 0.65)
        if close_pair:
            bottleneck_type = "mixed"
            label = f"{top.label} + {second.label}"
            headline = f"主要限制集中在 {label}"
            reason = f"两条通道耗时接近（{top.value_ms:.2f} / {second.value_ms:.2f} ms），属于混合或流水线相互等待。"
            recommendation = "打开 Insights 同一帧区间，对照线程等待与 GPU 时间线，确认真正的关键路径。"
        else:
            bottleneck_type = top.key.removesuffix("_ms")
            label = top.label
            headline = f"主要瓶颈：{label}"
            reason = f"{label} 平均 {top.value_ms:.2f} ms，是已采集通道中的最大耗时。"
            recommendation = self._component_recommendation(top.key)
        confidence_points = int(sample_count >= 120) + int(quality == "direct") + int(near_frame) + int(len(components) >= 3)
        confidence = "high" if confidence_points >= 4 else "medium" if confidence_points >= 2 else "low"
        severity = "critical" if top.value_ms > budget_ms * 1.25 else "warning" if top.value_ms > budget_ms else "info"
        return {
            "type": bottleneck_type,
            "label": label,
            "headline": headline,
            "confidence": confidence,
            "severity": severity,
            "reason": reason,
            "recommendation": recommendation,
            "components": [
                {"key": item.key, "label": item.label, "value_ms": round(item.value_ms, 3),
                 "budget_ratio": round(item.value_ms / budget_ms, 3)}
                for item in components
            ],
        }

    @staticmethod
    def _component_recommendation(key: str) -> str:
        return {
            "game_thread_ms": "打开 Insights Game Thread，优先检查 Tick、Gameplay Ability、AI、蓝图和同步加载。",
            "render_thread_ms": "打开 Insights Render Thread，检查场景提交、Draw Call、材质更新和资源创建。",
            "rhi_thread_ms": "检查 RHI 提交、资源上传、Present/驱动等待，并保留 GPU Trace。",
            "gpu_ms": "使用 GPU Visualizer 或 Insights GPU Track，检查阴影、后处理、分辨率和高成本 Pass。",
        }.get(key, "打开 Unreal Insights 对异常区间做进一步分析。")

    @staticmethod
    def _unknown_bottleneck(reason: str) -> dict[str, Any]:
        return {
            "type": "unknown", "label": "数据不足", "headline": "暂时无法判断主要瓶颈",
            "confidence": "low", "severity": "info", "reason": reason,
            "recommendation": "使用 CSV Profiler 或 Unreal Insights 采集分通道耗时。", "components": [],
        }

    @staticmethod
    def _no_bottleneck(components: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "type": "none", "label": "未发现", "headline": "当前没有明显瓶颈",
            "confidence": "high", "severity": "info",
            "reason": "P95 帧时间没有超过当前性能目标。",
            "recommendation": "保持当前场景和设备配置，后续通过历史趋势观察是否发生回归。",
            "components": components,
        }

    @staticmethod
    def _analysis(key: str, title: str, status: str, summary: str, evidence: dict[str, Any]) -> dict[str, Any]:
        return {"key": key, "title": title, "status": status, "summary": summary, "evidence": evidence}

    @staticmethod
    def _number(value: Any) -> float:
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0

    @classmethod
    def _optional_number(cls, value: Any) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _first_number(cls, *values: Any) -> float | None:
        for value in values:
            number = cls._optional_number(value)
            if number is not None and number > 0:
                return number
        return None

    @staticmethod
    def _unique(values: list[str]) -> list[str]:
        return list(dict.fromkeys(value for value in values if value))
