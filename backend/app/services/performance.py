from __future__ import annotations

import random
import re
from app.services.device_access import subprocess
import time
import csv
import math
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from app.services.adb import AdbService
from app.services.android_performance_providers import AndroidPerformanceProviderRegistry


@dataclass
class PerformanceSample:
    timestamp: str
    platform: str
    source: str
    fps: float
    frame_time_ms: float
    cpu_percent: float
    memory_mb: float
    temperature_c: float
    game_thread_ms: float = 0.0
    render_thread_ms: float = 0.0
    rhi_thread_ms: float = 0.0
    gpu_ms: float = 0.0
    post_processing_ms: float = 0.0
    # Kept for compatibility with previously persisted CSV/report payloads.
    after_render_ms: float = 0.0
    render_command_thread_ms: float = 0.0
    draw_calls: int = 0
    triangles: int = 0
    cpu_temperature_c: float = 0.0
    gpu_temperature_c: float = 0.0
    battery_temperature_c: float = 0.0
    thermal_status: int | None = None


class PerformanceCollector:
    TRACE_CHANNELS = "cpu,frame,counters,bookmark,log"
    GPU_TRACE_CHANNELS = "cpu,gpu,frame,counters,bookmark,log"

    def __init__(self) -> None:
        self.android_providers = AndroidPerformanceProviderRegistry()

    def capture_demo_samples(self, seconds: int = 15) -> list[PerformanceSample]:
        count = max(3, min(seconds, 30))
        samples: list[PerformanceSample] = []
        for index in range(count):
            samples.append(
                PerformanceSample(
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    platform="demo",
                    source="synthetic",
                    fps=round(random.uniform(52, 60), 2),
                    frame_time_ms=round(random.uniform(16.2, 19.2), 2),
                    cpu_percent=round(random.uniform(28, 63), 2),
                    memory_mb=round(random.uniform(1450, 1900), 2),
                    temperature_c=round(random.uniform(35, 43), 2),
                )
            )
        from app.services.performance_delivery import emit_samples
        return emit_samples(samples)

    def capture_android_snapshot(
        self,
        adb_service: AdbService,
        device_id: str,
        package_name: str,
    ) -> list[PerformanceSample]:
        if adb_service.is_demo_device(device_id):
            return self.capture_demo_samples(5)

        capabilities = self.android_providers.probe(adb_service, device_id, package_name)
        process_capability = next(
            (item for item in capabilities if item["name"] == "application_process"), None
        )
        if not process_capability or not process_capability["available"]:
            return []
        frame_time_ms = self._android_frame_time_ms(adb_service, device_id, package_name)
        fps = round(1000.0 / frame_time_ms, 2) if frame_time_ms > 0 else 0.0
        temperatures = self._android_temperatures(adb_service, device_id)
        sample = PerformanceSample(
                timestamp=datetime.now(timezone.utc).isoformat(),
                platform="android",
                source="adb:SurfaceFlinger/gfxinfo/meminfo/top/thermal",
                fps=fps,
                frame_time_ms=round(frame_time_ms, 2),
                cpu_percent=self._android_cpu_percent(adb_service, device_id, package_name),
                memory_mb=self._android_memory_mb(adb_service, device_id, package_name),
                temperature_c=temperatures["cpu_temperature_c"],
                cpu_temperature_c=temperatures["cpu_temperature_c"],
                gpu_temperature_c=temperatures["gpu_temperature_c"],
                battery_temperature_c=temperatures["battery_temperature_c"],
                thermal_status=temperatures["thermal_status"],
            )
        sample.provider_capabilities = capabilities
        sample.environment = self._android_environment(adb_service, device_id)
        from app.services.performance_delivery import emit_samples
        return emit_samples([sample])

    def reset_android_frame_stats(
        self,
        adb_service: AdbService,
        device_id: str,
        package_name: str,
    ) -> None:
        if adb_service.is_demo_device(device_id):
            return
        subprocess.run(
            [adb_service.adb_path, "-s", device_id, "shell", "dumpsys", "gfxinfo", package_name, "reset"],
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    def capture_windows_process_snapshot(
        self,
        process_name: str,
        platform: str,
        sample_seconds: float = 1.5,
    ) -> list[PerformanceSample]:
        first = self._windows_process_cpu_seconds(process_name)
        time.sleep(sample_seconds)
        second = self._windows_process_cpu_seconds(process_name)
        if not second:
            return []

        same_process = first and first["pid"] == second["pid"]
        cpu_delta = max(0.0, second["cpu_seconds"] - (first if same_process else second)["cpu_seconds"])
        logical_processors = max(1, self._logical_processor_count())
        cpu_percent = (cpu_delta / sample_seconds / logical_processors) * 100.0
        from app.services.performance_delivery import emit_samples
        return emit_samples([
            PerformanceSample(
                timestamp=datetime.now(timezone.utc).isoformat(),
                platform=platform,
                source=f"windows:Get-Process/{process_name}/{second['pid']}",
                fps=0.0,
                frame_time_ms=0.0,
                cpu_percent=round(cpu_percent, 2),
                memory_mb=round(second["memory_mb"], 2),
                temperature_c=0.0,
            )
        ])

    def start_unreal_trace_server(self, engine_root: Path, store_dir: Path) -> str:
        server = engine_root / "Engine" / "Binaries" / "Win64" / "UnrealTraceServer.exe"
        if not server.exists():
            return f"UnrealTraceServer not found: {server}"
        store_dir.mkdir(parents=True, exist_ok=True)
        completed = subprocess.run(
            [str(server), "fork", "--storedir", str(store_dir), "--recport", "1981", "--port", "1989"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
            check=False,
        )
        tail = " ".join(completed.stdout.splitlines()[-4:]).strip()
        return tail or f"UnrealTraceServer started with store {store_dir}"

    def prepare_android_unreal_insights(self, adb_service: AdbService, device_id: str) -> str:
        if adb_service.is_demo_device(device_id):
            return "demo device: skip adb reverse for Unreal Insights"
        completed = subprocess.run(
            [adb_service.adb_path, "-s", device_id, "reverse", "tcp:1981", "tcp:1981"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=8,
            check=False,
        )
        return completed.stdout.strip() or "adb reverse tcp:1981 tcp:1981"

    def unreal_insights_args(self, include_gpu: bool = False) -> list[str]:
        return [
            f"-trace={self.unreal_trace_channels(include_gpu)}",
            "-tracehost=127.0.0.1",
        ]

    def unreal_trace_channels(self, include_gpu: bool = False) -> str:
        return self.GPU_TRACE_CHANNELS if include_gpu else self.TRACE_CHANNELS

    def list_unreal_trace_files(self, store_dir: Path) -> dict[str, float]:
        if not store_dir.exists():
            return {}
        return {
            str(path): path.stat().st_mtime
            for path in store_dir.rglob("*.utrace")
            if path.is_file()
        }

    def new_unreal_trace_files(self, store_dir: Path, before: dict[str, float]) -> list[Path]:
        after = self.list_unreal_trace_files(store_dir)
        paths = [
            Path(path)
            for path, mtime in after.items()
            if path not in before or mtime > before[path]
        ]
        paths.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        return paths

    def samples_from_unreal_traces(
        self,
        platform: str,
        trace_files: list[str | Path],
        engine_root: Path | None = None,
        export_root: Path | None = None,
    ) -> list[PerformanceSample]:
        if not trace_files:
            return []
        paths = [Path(trace_file) for trace_file in trace_files]
        metrics = self.analyze_unreal_trace(engine_root, paths[0], export_root) if engine_root else {}
        source = "unreal-insights:" + ";".join(str(path) for path in paths)
        timing_rows: list[dict] = []
        trace_export_dir = metrics.get("trace_export_dir")
        if trace_export_dir:
            trace_export_path = Path(trace_export_dir)
            timing_rows = self._trace_timing_rows(
                trace_export_path / "TimingEvents.csv",
                trace_export_path / "Counter_AutomationPlatformGameThreadTimeMs.csv",
                trace_export_path / "Counter_AutomationPlatformRenderThreadTimeMs.csv",
            )
        if timing_rows:
            captured_at = datetime.now(timezone.utc).isoformat()
            samples = [
                PerformanceSample(
                    timestamp=captured_at,
                    platform=platform,
                    source=source,
                    fps=round(1000.0 / row["frame_time_ms"], 3),
                    frame_time_ms=row["frame_time_ms"],
                    cpu_percent=0.0,
                    memory_mb=0.0,
                    temperature_c=0.0,
                    game_thread_ms=row["game_thread_ms"],
                    render_thread_ms=row["render_thread_ms"],
                    gpu_ms=row["gpu_ms"],
                    post_processing_ms=row["post_processing_ms"],
                )
                for row in timing_rows
            ]
            first = samples[0]
            first.cpu_percent = float(metrics.get("avg_cpu_percent", 0.0))
            first.memory_mb = float(metrics.get("avg_memory_mb", 0.0))
            first.memory_peak_mb = metrics.get("memory_peak_mb")
            first.memory_delta_mb = metrics.get("memory_delta_mb")
            first.trace_frame_count = len(samples)
            first.trace_duration_seconds = float(metrics.get("trace_duration_seconds", 0) or 0)
            first.trace_analysis_source = metrics.get("trace_analysis_source", "")
            first.trace_export_dir = str(trace_export_dir)
            from app.services.performance_delivery import emit_samples
            return emit_samples(samples)

        sample = PerformanceSample(
            timestamp=datetime.now(timezone.utc).isoformat(),
            platform=platform,
            source=source,
            fps=float(metrics.get("avg_fps", 0.0)),
            frame_time_ms=float(metrics.get("avg_frame_time_ms", 0.0)),
            cpu_percent=float(metrics.get("avg_cpu_percent", 0.0)),
            memory_mb=float(metrics.get("avg_memory_mb", 0.0)),
            temperature_c=0.0,
        )
        sample.trace_frame_count = int(metrics.get("trace_frame_count", 0) or 0)
        sample.trace_duration_seconds = float(metrics.get("trace_duration_seconds", 0) or 0)
        sample.trace_analysis_source = metrics.get("trace_analysis_source", "")
        sample.trace_export_dir = metrics.get("trace_export_dir", "")
        from app.services.performance_delivery import emit_samples
        return emit_samples([sample])

    def samples_from_csv_profiler(
        self,
        platform: str,
        upload_dir: Path,
        prefer_stat_unit: bool = False,
        engine_root: Path | None = None,
    ) -> list[PerformanceSample]:
        csv_files = self.find_csv_profiler_files(upload_dir)
        if not csv_files:
            return []

        csv_file = self._preferred_csv_file(csv_files, platform)
        metrics, rows = self._csv_profile_data(csv_file, prefer_stat_unit=prefer_stat_unit)
        if not metrics:
            return []

        if engine_root:
            report_outputs = self.generate_perf_report(engine_root, csv_file, upload_dir)
            metrics.update(report_outputs)

        samples = [
            PerformanceSample(
                timestamp=datetime.now(timezone.utc).isoformat(),
                platform=platform,
                source=f"csv-profiler:{csv_file}",
                fps=round(1000.0 / row["frame_time_ms"], 3),
                frame_time_ms=row["frame_time_ms"],
                cpu_percent=row["cpu_percent"],
                memory_mb=row["memory_mb"],
                temperature_c=row["temperature_c"],
                game_thread_ms=row["game_thread_ms"],
                render_thread_ms=row["render_thread_ms"],
                gpu_ms=row["gpu_ms"],
                post_processing_ms=row["post_processing_ms"],
                after_render_ms=row["after_render_ms"],
                render_command_thread_ms=row["render_command_thread_ms"],
            )
            for row in rows
        ]
        first = samples[0]
        first.csv_file = str(csv_file)
        first.csv_frame_column = metrics.get("frame_column", "")
        first.csv_sample_count = len(samples)
        first.avg_server_tick_ms = float(metrics.get("avg_server_tick_ms", 0.0))
        first.perf_report_dir = metrics.get("perf_report_dir", "")
        first.perf_report_files = metrics.get("perf_report_files", [])
        from app.services.performance_delivery import emit_samples
        return emit_samples(samples)

    def find_csv_profiler_files(self, upload_dir: Path) -> list[Path]:
        if not upload_dir.exists():
            return []
        csv_files = [
            path
            for path in upload_dir.rglob("*.csv")
            if path.is_file() and not path.name.lower().startswith("counter_")
        ]
        csv_files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        return csv_files

    @staticmethod
    def _preferred_csv_file(csv_files: list[Path], platform: str) -> Path:
        if platform == "windows_server":
            server_files = [
                path
                for path in csv_files
                if "server" in path.name.lower() or any(part.lower() == "server" for part in path.parts)
            ]
            if server_files:
                return server_files[0]
        return csv_files[0]

    def metrics_from_csv_profiler(self, csv_file: Path, prefer_stat_unit: bool = False) -> dict:
        metrics, _ = self._csv_profile_data(csv_file, prefer_stat_unit)
        return metrics

    def _csv_profile_data(self, csv_file: Path, prefer_stat_unit: bool = False) -> tuple[dict, list[dict]]:
        if not csv_file.exists():
            return {}, []

        with csv_file.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                return {}, []
            frame_column = self._pick_csv_column(
                reader.fieldnames,
                ["FrameTime_StatUnit", "frametime_statunit"] if prefer_stat_unit else [],
                ["FrameTime", "frametime", "Frame", "DeltaTime", "delta_time"],
            )
            game_thread_column = self._pick_csv_column(reader.fieldnames, [], ["GameThreadTime", "gamethreadtime"])
            render_thread_column = self._pick_csv_column(
                reader.fieldnames,
                [],
                [
                    "RenderThreadTime",
                    "renderthreadtime",
                    "RenderingThreadTime",
                    "RenderCommandThreadTime",
                    "RenderCommandTime",
                ],
            )
            gpu_column = self._pick_csv_column(reader.fieldnames, [], ["GPUFrameTime", "GPUTime", "GPU", "RHIThreadTime"])
            post_processing_column = self._pick_csv_column(
                reader.fieldnames,
                [],
                ["PostProcessingTime", "PostProcessing", "AfterRenderTime", "AfterRender"],
            )
            server_tick_column = self._pick_csv_column(
                reader.fieldnames,
                [],
                ["ServerTickTime", "ServerTick", "TickTime", "FrameTime_Server"],
            )
            cpu_column = self._pick_csv_column(reader.fieldnames, [], ["CPUUsage_Process", "CPUUsage", "ProcessCPU"])
            memory_column = self._pick_csv_column(reader.fieldnames, [], ["PhysicalUsedMB", "MemoryUsedMB", "MemUsedMB"])
            temp_column = self._pick_csv_column(reader.fieldnames, [], ["AndroidCPU/CPUTemp", "CPUTemp"])
            if not frame_column:
                return {}, []

            frame_times = []
            game_thread_times = []
            render_thread_times = []
            gpu_times = []
            post_processing_times = []
            server_tick_times = []
            cpu_values = []
            memories = []
            temperatures = []
            rows = []
            for row in reader:
                frame_time = self._float(row.get(frame_column))
                normalized_frame = self._normalize_frame_time_ms(frame_time) if frame_time > 0 else 0.0
                if not 0 < normalized_frame < 1000:
                    continue
                frame_times.append(normalized_frame)
                game_value = 0.0
                render_value = 0.0
                gpu_value = 0.0
                post_processing_value = 0.0
                server_value = 0.0
                cpu_value = 0.0
                memory_value = 0.0
                temperature_value = 0.0
                if game_thread_column:
                    value = self._float(row.get(game_thread_column))
                    if value > 0:
                        game_value = self._normalize_frame_time_ms(value)
                        game_thread_times.append(game_value)
                if render_thread_column:
                    value = self._float(row.get(render_thread_column))
                    if value > 0:
                        render_value = self._normalize_frame_time_ms(value)
                        render_thread_times.append(render_value)
                if gpu_column:
                    value = self._float(row.get(gpu_column))
                    if value > 0:
                        gpu_value = self._normalize_frame_time_ms(value)
                        gpu_times.append(gpu_value)
                if post_processing_column:
                    value = self._float(row.get(post_processing_column))
                    if value > 0:
                        post_processing_value = self._normalize_frame_time_ms(value)
                        post_processing_times.append(post_processing_value)
                if server_tick_column:
                    value = self._float(row.get(server_tick_column))
                    if value > 0:
                        server_value = self._normalize_frame_time_ms(value)
                        server_tick_times.append(server_value)
                if cpu_column:
                    value = self._float(row.get(cpu_column))
                    if value > 0:
                        cpu_value = value
                        cpu_values.append(cpu_value)
                if memory_column:
                    value = self._float(row.get(memory_column))
                    if value > 0:
                        memory_value = value
                        memories.append(memory_value)
                if temp_column:
                    value = self._float(row.get(temp_column))
                    if value > 0:
                        temperature_value = value
                        temperatures.append(temperature_value)
                rows.append({
                    "frame_time_ms": normalized_frame,
                    "game_thread_ms": game_value,
                    "render_thread_ms": render_value,
                    "gpu_ms": gpu_value,
                    "post_processing_ms": post_processing_value,
                    "after_render_ms": post_processing_value,
                    "render_command_thread_ms": render_value,
                    "server_tick_ms": server_value,
                    "cpu_percent": cpu_value,
                    "memory_mb": memory_value,
                    "temperature_c": temperature_value,
                })

        frame_times = [value for value in frame_times if 0 < value < 1000]
        if not frame_times:
            return {}, []
        avg_frame_time = mean(frame_times)
        return {
            "avg_frame_time_ms": round(avg_frame_time, 2),
            "avg_fps": round(1000.0 / avg_frame_time, 2) if avg_frame_time > 0 else 0.0,
            "avg_cpu_percent": round(mean(cpu_values), 2) if cpu_values else 0.0,
            "avg_memory_mb": round(mean(memories), 2) if memories else 0.0,
            "avg_temperature_c": round(mean(temperatures), 2) if temperatures else 0.0,
            "avg_game_thread_time_ms": round(mean(game_thread_times), 2) if game_thread_times else 0.0,
            "avg_render_thread_time_ms": round(mean(render_thread_times), 2) if render_thread_times else 0.0,
            "avg_gpu_time_ms": round(mean(gpu_times), 2) if gpu_times else 0.0,
            "avg_post_processing_time_ms": (
                round(mean(post_processing_times), 2) if post_processing_times else 0.0
            ),
            "avg_server_tick_ms": round(mean(server_tick_times), 2) if server_tick_times else 0.0,
            "p95_frame_time_ms": round(self._percentile(frame_times, 95), 2),
            "p99_frame_time_ms": round(self._percentile(frame_times, 99), 2),
            "p50_frame_time_ms": round(self._percentile(frame_times, 50), 2),
            "one_percent_low_fps": self._one_percent_low_fps(frame_times),
            "memory_peak_mb": round(max(memories), 2) if memories else None,
            "memory_delta_mb": round(memories[-1] - memories[0], 2) if len(memories) > 1 else None,
            "hitch_count": sum(1 for value in frame_times if value >= 50.0),
            "hitch_over_100ms_count": sum(1 for value in frame_times if value >= 100.0),
            "sample_count": len(frame_times),
            "frame_column": frame_column,
        }, rows

    def generate_perf_report(self, engine_root: Path, csv_file: Path, output_dir: Path) -> dict:
        tool = engine_root / "Engine" / "Binaries" / "DotNET" / "CsvTools" / "PerfReportTool.exe"
        if not tool.exists() or not csv_file.exists():
            return {}
        output_dir.mkdir(parents=True, exist_ok=True)
        before = {str(path) for path in output_dir.rglob("*") if path.is_file()}
        subprocess.run(
            [str(tool), "-csv", str(csv_file), "-o", str(output_dir)],
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )
        after = [path for path in output_dir.rglob("*") if path.is_file() and str(path) not in before]
        report_files = [
            str(path)
            for path in after
            if path.suffix.lower() in {".html", ".xml", ".xlsx", ".png", ".csv"}
        ]
        return {
            "perf_report_dir": str(output_dir),
            "perf_report_files": report_files,
        }

    def analyze_unreal_trace(
        self,
        engine_root: Path,
        trace_file: Path,
        export_root: Path | None = None,
    ) -> dict:
        insights = engine_root / "Engine" / "Binaries" / "Win64" / "UnrealInsights.exe"
        if not insights.exists() or not trace_file.exists():
            return {}

        export_dir = export_root or trace_file.parent / "ExportedSummaries"
        export_dir = export_dir / trace_file.stem
        export_dir.mkdir(parents=True, exist_ok=True)

        # A response file lets one UnrealInsights process execute all exports after
        # analysis. This keeps the complete metric set without paying process startup
        # once per CSV/counter (the old path started Insights up to seven times).
        metrics: dict = {}
        timing_events = export_dir / "TimingEvents.csv"
        timer_stats = export_dir / "TimerStats.csv"
        counters = export_dir / "Counters.csv"
        cpu_values = export_dir / "Counter_CPUTimePct.csv"
        cpu_frame_values = export_dir / "Counter_CPUTimePctFrame.csv"
        automation_cpu_values = export_dir / "Counter_AutomationPlatformCPUPercent.csv"
        game_thread_values = export_dir / "Counter_AutomationPlatformGameThreadTimeMs.csv"
        render_thread_values = export_dir / "Counter_AutomationPlatformRenderThreadTimeMs.csv"
        process_cpu_values = export_dir / "Counter_ProcessCPUTotalUsage.csv"
        memory_values = export_dir / "Counter_WorkingSetSizeLLM.csv"
        process_memory_values = export_dir / "Counter_ProcessUsedPhysical.csv"
        platform_memory_values = export_dir / "Counter_PlatformUsedPhysical.csv"
        response_file = export_dir / "InsightsExport.rsp"
        response_file.write_text(
            "\n".join(
                [
                    (
                        f"TimingInsights.ExportTimingEvents {timing_events} "
                        "-columns=ThreadId,ThreadName,TimerId,TimerName,StartTime,EndTime,Duration,Depth "
                        "-threads=GameThread,RenderThread*,GPU*"
                    ),
                    f"TimingInsights.ExportTimerStatistics {timer_stats}",
                    f"TimingInsights.ExportCounters {counters}",
                    f"TimingInsights.ExportCounterValues {cpu_values} -counter=STAT_CPUTimePct",
                    (
                        f"TimingInsights.ExportCounterValues {cpu_frame_values} "
                        '-counter="STAT_CPUTimePct (1/frame)"'
                    ),
                    (
                        f"TimingInsights.ExportCounterValues {automation_cpu_values} "
                        "-counter=AutomationPlatform/CPUPercent"
                    ),
                    (
                        f"TimingInsights.ExportCounterValues {game_thread_values} "
                        "-counter=AutomationPlatform/GameThreadTimeMs"
                    ),
                    (
                        f"TimingInsights.ExportCounterValues {render_thread_values} "
                        "-counter=AutomationPlatform/RenderThreadTimeMs"
                    ),
                    (
                        f"TimingInsights.ExportCounterValues {process_cpu_values} "
                        '-counter="PC / CPU / Total Usage"'
                    ),
                    (
                        f"TimingInsights.ExportCounterValues {memory_values} "
                        "-counter=STAT_WorkingSetSizeLLM"
                    ),
                    (
                        f"TimingInsights.ExportCounterValues {process_memory_values} "
                        '-counter="PC / Memory / Used Physical (Main Process)"'
                    ),
                    (
                        f"TimingInsights.ExportCounterValues {platform_memory_values} "
                        "-counter=PlatformMemory/UsedPhysical"
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        timing_log = export_dir / "InsightsExport.log"
        self._run_unreal_insights_export(
            insights,
            trace_file,
            timing_log,
            f"@={response_file}",
            export_dir,
        )
        timing_rows = self._trace_timing_rows(
            timing_events,
            game_thread_values,
            render_thread_values,
        )
        if timing_rows:
            frame_times = [row["frame_time_ms"] for row in timing_rows]
            game_times = [row["game_thread_ms"] for row in timing_rows if row["game_thread_ms"] > 0]
            render_times = [row["render_thread_ms"] for row in timing_rows if row["render_thread_ms"] > 0]
            gpu_times = [row["gpu_ms"] for row in timing_rows if row["gpu_ms"] > 0]
            post_processing_times = [
                row["post_processing_ms"]
                for row in timing_rows
                if row["post_processing_ms"] > 0
            ]
            avg_frame_time = mean(frame_times)
            metrics.update({
                "avg_frame_time_ms": round(avg_frame_time, 2),
                "avg_fps": round(1000.0 / avg_frame_time, 2),
                "avg_game_thread_time_ms": round(mean(game_times), 2) if game_times else 0.0,
                "avg_render_thread_time_ms": round(mean(render_times), 2) if render_times else 0.0,
                "avg_gpu_time_ms": round(mean(gpu_times), 2) if gpu_times else 0.0,
                "avg_post_processing_time_ms": (
                    round(mean(post_processing_times), 2) if post_processing_times else 0.0
                ),
                "p50_frame_time_ms": round(self._percentile(frame_times, 50), 2),
                "p95_frame_time_ms": round(self._percentile(frame_times, 95), 2),
                "p99_frame_time_ms": round(self._percentile(frame_times, 99), 2),
                "one_percent_low_fps": self._one_percent_low_fps(frame_times),
                "trace_frame_count": len(timing_rows),
                "trace_duration_seconds": round(
                    max(row["end_time"] for row in timing_rows)
                    - min(row["start_time"] for row in timing_rows),
                    3,
                ),
                "hitch_count": sum(value >= 50.0 for value in frame_times),
                "hitch_over_100ms_count": sum(value >= 100.0 for value in frame_times),
            })
        timer_metrics = self._metrics_from_timer_stats(timer_stats, timing_log)
        if not metrics.get("trace_duration_seconds") and timer_metrics.get("trace_duration_seconds"):
            metrics["trace_duration_seconds"] = timer_metrics["trace_duration_seconds"]
        cpu_samples = (
            self._counter_values(automation_cpu_values)
            or self._counter_values(cpu_values)
            or self._counter_values(cpu_frame_values)
            or self._counter_values(process_cpu_values)
        )
        if cpu_samples:
            metrics["avg_cpu_percent"] = round(mean(cpu_samples), 2)
        memory_samples = (
            self._counter_values(memory_values)
            or self._counter_values(process_memory_values)
            or self._counter_values(platform_memory_values)
        )
        if memory_samples:
            memory_mb = [value / 1024 / 1024 for value in memory_samples]
            metrics["avg_memory_mb"] = round(mean(memory_mb), 2)
            metrics["memory_peak_mb"] = round(max(memory_mb), 2)
            metrics["memory_delta_mb"] = round(memory_mb[-1] - memory_mb[0], 2)
        metrics["trace_export_dir"] = str(export_dir)
        metrics["trace_analysis_source"] = "UnrealInsights.ResponseFileSingleProcess"

        return metrics

    def _run_unreal_insights_export(
        self,
        insights: Path,
        trace_file: Path,
        log_path: Path,
        command: str,
        cwd: Path,
    ) -> None:
        arguments = [
            f'-OpenTraceFile="{trace_file}"',
            f'-ABSLOG="{log_path}"',
            "-AutoQuit",
            "-NoUI",
            "-InsightsTest",
            f'-ExecOnAnalysisCompleteCmd="{command}"',
            "-log",
        ]
        script = (
            "$arguments = @("
            + ",".join(self._ps_quote(argument) for argument in arguments)
            + "); "
            "$process = Start-Process "
            f"-FilePath {self._ps_quote(str(insights))} "
            "-ArgumentList $arguments "
            f"-WorkingDirectory {self._ps_quote(str(cwd))} "
            "-PassThru -WindowStyle Hidden; "
            "if (-not $process.WaitForExit(90000)) { "
            "$process.Kill(); exit 124 "
            "} "
            "exit $process.ExitCode"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            cwd=str(cwd),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=95,
            check=False,
        )

    def _metrics_from_timer_stats(self, timer_stats: Path, log_path: Path) -> dict:
        if not timer_stats.exists():
            return {}

        selected: dict | None = None
        with timer_stats.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if row.get("Name") == "FEngineLoop::Tick":
                    selected = row
                    break
                if row.get("Name") == "Frame" and selected is None:
                    selected = row

        if not selected:
            return {}

        frame_time_s = self._float(selected.get("I.Avg"))
        frame_count = int(self._float(selected.get("Count")))
        total_inclusive_s = self._float(selected.get("Incl"))
        session_duration_s = self._session_duration_from_log(log_path)
        cpu_percent = 0.0
        if session_duration_s > 0 and total_inclusive_s > 0:
            cpu_percent = min(100.0, (total_inclusive_s / session_duration_s) * 100.0)

        return {
            "avg_frame_time_ms": round(frame_time_s * 1000.0, 2) if frame_time_s > 0 else 0.0,
            "avg_fps": round(1.0 / frame_time_s, 2) if frame_time_s > 0 else 0.0,
            "avg_cpu_percent": round(cpu_percent, 2),
            "trace_frame_count": frame_count,
            "trace_duration_seconds": round(session_duration_s, 2) if session_duration_s > 0 else 0,
        }

    @classmethod
    def _trace_timing_rows(
        cls,
        timing_events: Path,
        game_thread_values: Path | None = None,
        render_thread_values: Path | None = None,
    ) -> list[dict]:
        """Build independent Frame/GT/RT/GPU metrics from their native providers."""
        if not timing_events.exists():
            return []

        game_frames: list[dict] = []
        gpu_frames: list[dict] = []
        post_processing_events: list[dict] = []
        with timing_events.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                thread_name = (row.get("ThreadName") or "").strip()
                timer_name = (row.get("TimerName") or "").strip()
                start = cls._finite_float(row.get("StartTime"))
                end = cls._finite_float(row.get("EndTime"))
                duration = cls._finite_float(row.get("Duration"))
                if start is None or end is None or duration is None or duration <= 0:
                    continue
                event = {"start": start, "end": end, "duration_ms": duration * 1000.0}
                if timer_name == "Frame":
                    if thread_name == "GameThread":
                        game_frames.append(event)
                    elif thread_name.startswith("GPU") and "Graphics" in thread_name:
                        gpu_frames.append(event)
                elif (
                    timer_name == "PostProcessing"
                    and thread_name.startswith("GPU")
                    and "Graphics" in thread_name
                ):
                    post_processing_events.append(event)

        game_frames.sort(key=lambda event: event["start"])
        gpu_frames.sort(key=lambda event: event["start"])
        post_processing_events.sort(key=lambda event: event["start"])
        if not game_frames:
            return []

        rows: list[dict] = []
        for game_frame in game_frames:
            gpu_frame = cls._best_overlapping_event(gpu_frames, game_frame)
            post_processing = (
                cls._best_contained_event(post_processing_events, gpu_frame)
                if gpu_frame
                else None
            )
            frame_time_ms = game_frame["duration_ms"]
            if not 0 < frame_time_ms < 1000:
                continue
            rows.append({
                "frame_time_ms": round(frame_time_ms, 6),
                "game_thread_ms": 0.0,
                "render_thread_ms": 0.0,
                "gpu_ms": round(gpu_frame["duration_ms"], 6) if gpu_frame else 0.0,
                "post_processing_ms": (
                    round(post_processing["duration_ms"], 6) if post_processing else 0.0
                ),
                "start_time": game_frame["start"],
                "end_time": game_frame["end"],
            })
        cls._attach_native_thread_times(
            rows,
            cls._counter_samples(game_thread_values),
            "game_thread_ms",
        )
        cls._attach_native_thread_times(
            rows,
            cls._counter_samples(render_thread_values),
            "render_thread_ms",
        )
        return rows

    @staticmethod
    def _attach_native_thread_times(
        rows: list[dict],
        samples: list[dict],
        metric_name: str,
    ) -> None:
        """Map an OnEndFrame native UE thread-time sample to the same frame."""
        if not rows or not samples:
            return
        for sample in samples:
            containing_index = next(
                (
                    index
                    for index, row in enumerate(rows)
                    if row["start_time"] <= sample["time"] <= row["end_time"]
                ),
                None,
            )
            if containing_index is None:
                continue
            rows[containing_index][metric_name] = round(sample["value"], 6)

    @staticmethod
    def _best_overlapping_event(events: list[dict], frame: dict) -> dict | None:
        best: dict | None = None
        best_overlap = 0.0
        for event in events:
            if event["start"] >= frame["end"]:
                break
            if event["end"] <= frame["start"]:
                continue
            overlap = min(event["end"], frame["end"]) - max(event["start"], frame["start"])
            if overlap > best_overlap:
                best = event
                best_overlap = overlap
        return best

    @staticmethod
    def _best_contained_event(events: list[dict], parent: dict) -> dict | None:
        candidates = [
            event
            for event in events
            if event["start"] >= parent["start"] and event["end"] <= parent["end"]
        ]
        return max(candidates, key=lambda event: event["duration_ms"], default=None)

    @staticmethod
    def _finite_float(value: str | None) -> float | None:
        try:
            number = float(value or "")
        except ValueError:
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _counter_values(path: Path) -> list[float]:
        if not path.exists():
            return []
        values: list[float] = []
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                try:
                    value = float(row.get("Value", "0"))
                except ValueError:
                    continue
                if value > 0:
                    values.append(value)
        return values

    @classmethod
    def _counter_samples(cls, path: Path | None) -> list[dict]:
        if path is None or not path.exists():
            return []
        samples: list[dict] = []
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                timestamp = cls._finite_float(row.get("Time"))
                value = cls._finite_float(row.get("Value"))
                if timestamp is None or value is None or value <= 0:
                    continue
                samples.append({"time": timestamp, "value": value})
        samples.sort(key=lambda sample: sample["time"])
        return samples

    @staticmethod
    def _session_duration_from_log(log_path: Path) -> float:
        if not log_path.exists():
            return 0.0
        text = log_path.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"session duration:\s*([0-9.]+)s", text)
        return float(match.group(1)) if match else 0.0

    @staticmethod
    def _float(value: str | None) -> float:
        try:
            return float(value or 0)
        except ValueError:
            return 0.0

    @staticmethod
    def _ps_quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def summarize(self, samples: list[PerformanceSample], artifacts: dict | None = None) -> dict:
        artifacts = artifacts or {}
        if not samples:
            summary = {
                "sample_count": 0,
                "avg_fps": 0,
                "avg_frame_time_ms": 0,
                "p95_frame_time_ms": 0,
                "avg_game_thread_time_ms": 0,
                "avg_render_thread_time_ms": 0,
                "avg_gpu_time_ms": 0,
                "hitch_count": 0,
                "avg_cpu_percent": 0,
                "avg_memory_mb": 0,
                "avg_temperature_c": 0,
                "source": "none",
                "performance_chart": None,
                "performance_charts": [],
            }
            return self._with_standard_summary(summary, "", artifacts)
        frame_values = [sample.frame_time_ms for sample in samples if sample.frame_time_ms > 0]
        fps_values = [sample.fps for sample in samples if sample.fps > 0]
        memory_values = [sample.memory_mb for sample in samples if sample.memory_mb > 0]
        cpu_values = [sample.cpu_percent for sample in samples if sample.cpu_percent > 0]
        temperature_values = [sample.temperature_c for sample in samples if sample.temperature_c > 0]
        summary = {
            "sample_count": len(frame_values) or len(samples),
            "avg_fps": round(1000.0 / mean(frame_values), 2) if frame_values else (
                round(mean(fps_values), 2) if fps_values else 0
            ),
            "avg_frame_time_ms": round(mean(frame_values), 2) if frame_values else 0,
            "p95_frame_time_ms": round(self._percentile(frame_values, 95), 2) if frame_values else 0,
            "avg_game_thread_time_ms": self._mean_positive(
                [sample.game_thread_ms or getattr(sample, "avg_game_thread_time_ms", 0.0) for sample in samples]
            ),
            "avg_render_thread_time_ms": self._mean_positive(
                [sample.render_thread_ms or getattr(sample, "avg_render_thread_time_ms", 0.0) for sample in samples]
            ),
            "avg_gpu_time_ms": self._mean_positive(
                [sample.gpu_ms or getattr(sample, "avg_gpu_time_ms", 0.0) for sample in samples]
            ),
            "avg_post_processing_time_ms": self._mean_positive(
                [sample.post_processing_ms for sample in samples]
            ),
            "avg_server_tick_ms": round(mean(getattr(sample, "avg_server_tick_ms", 0.0) for sample in samples), 2),
            "hitch_count": sum(value >= 50 for value in frame_values),
            "avg_cpu_percent": round(mean(cpu_values), 2) if cpu_values else 0,
            "avg_memory_mb": round(mean(memory_values), 2) if memory_values else 0,
            "avg_temperature_c": round(mean(temperature_values), 2) if temperature_values else 0,
            "source": samples[0].source,
            "p50_frame_time_ms": round(self._percentile(frame_values, 50), 2) if frame_values else None,
            "p99_frame_time_ms": round(self._percentile(frame_values, 99), 2) if frame_values else None,
            "one_percent_low_fps": self._one_percent_low_fps(frame_values) if frame_values else None,
            "memory_peak_mb": next(
                (
                    float(value)
                    for sample in samples
                    if (value := getattr(sample, "memory_peak_mb", None)) is not None
                ),
                round(max(memory_values), 2) if memory_values else None,
            ),
            "memory_delta_mb": next(
                (
                    float(value)
                    for sample in samples
                    if (value := getattr(sample, "memory_delta_mb", None)) is not None
                ),
                round(memory_values[-1] - memory_values[0], 2) if len(memory_values) > 1 else None,
            ),
            "hitch_over_50ms_count": sum(value >= 50 for value in frame_values),
            "hitch_over_100ms_count": sum(value >= 100 for value in frame_values),
        }
        gpu_temperatures = [sample.gpu_temperature_c for sample in samples if sample.gpu_temperature_c > 0]
        battery_temperatures = [sample.battery_temperature_c for sample in samples if sample.battery_temperature_c > 0]
        thermal_statuses = [sample.thermal_status for sample in samples if sample.thermal_status is not None]
        summary["avg_cpu_temperature_c"] = summary["avg_temperature_c"]
        summary["avg_gpu_temperature_c"] = round(mean(gpu_temperatures), 2) if gpu_temperatures else None
        summary["avg_battery_temperature_c"] = round(mean(battery_temperatures), 2) if battery_temperatures else None
        summary["max_thermal_status"] = max(thermal_statuses) if thermal_statuses else None
        summary["avg_rhi_thread_time_ms"] = self._mean_positive([sample.rhi_thread_ms for sample in samples])
        summary["avg_draw_calls"] = self._mean_positive([float(sample.draw_calls) for sample in samples])
        summary["avg_triangles"] = self._mean_positive([float(sample.triangles) for sample in samples])
        summary["avg_ping_ms"] = self._mean_positive([
            float(getattr(sample, "ping_ms", 0.0)) for sample in samples
        ])
        summary["max_packet_loss_percent"] = max([
            max(
                float(getattr(sample, "packet_loss_incoming", 0.0)),
                float(getattr(sample, "packet_loss_outgoing", 0.0)),
            )
            for sample in samples
        ], default=0.0)
        summary["loaded_uobject_count"] = max([
            int(getattr(sample, "loaded_uobject_count", 0)) for sample in samples
        ], default=0)
        for name in ("player_count", "pawn_count", "bot_pawn_count", "actor_count"):
            summary[name] = max([int(getattr(sample, name, 0)) for sample in samples], default=0)
        source = samples[0].source
        quality = "synthetic" if source == "synthetic" else (
            "direct" if source.startswith(("csv-profiler:", "unreal-insights:", "lyra-test-agent:")) else "estimated"
        )
        availability_values = {
            "fps": fps_values,
            "frame_time_ms": frame_values,
            "cpu_percent": cpu_values,
            "memory_mb": memory_values,
            "temperature_c": temperature_values,
        }
        summary["data_quality"] = quality
        summary["metric_availability"] = {
            name: {
                "available": bool(values),
                "quality": quality if values else "unavailable",
                "source": source,
                "reason": "" if values else f"{name} was not provided by {source}",
            }
            for name, values in availability_values.items()
        }
        provider_capabilities = getattr(samples[0], "provider_capabilities", None)
        if provider_capabilities:
            summary["providers"] = provider_capabilities
        environments = [getattr(sample, "environment", None) for sample in samples]
        environments = [value for value in environments if value]
        if environments:
            summary["environment"] = environments[0]
        trace_files = list(dict.fromkeys(
            trace_file
            for sample in samples
            if sample.source.startswith("unreal-insights:")
            for trace_file in sample.source.removeprefix("unreal-insights:").split(";")
            if trace_file
        ))
        if trace_files:
            summary["trace_files"] = trace_files
        trace_frame_counts = [
            getattr(sample, "trace_frame_count", 0)
            for sample in samples
            if getattr(sample, "trace_frame_count", 0)
        ]
        trace_durations = [
            getattr(sample, "trace_duration_seconds", 0)
            for sample in samples
            if getattr(sample, "trace_duration_seconds", 0)
        ]
        trace_export_dirs = [
            getattr(sample, "trace_export_dir", "")
            for sample in samples
            if getattr(sample, "trace_export_dir", "")
        ]
        csv_files = list(dict.fromkeys(
            getattr(sample, "csv_file", "")
            for sample in samples
            if getattr(sample, "csv_file", "")
        ))
        perf_report_files = list(dict.fromkeys(
            report_file
            for sample in samples
            for report_file in getattr(sample, "perf_report_files", [])
            if report_file
        ))
        if trace_frame_counts:
            summary["trace_frame_count"] = trace_frame_counts[0]
            summary["sample_count"] = max(summary["sample_count"], trace_frame_counts[0])
        if trace_durations:
            summary["trace_duration_seconds"] = trace_durations[0]
        if trace_export_dirs:
            summary["trace_export_dir"] = trace_export_dirs[0]
            summary["trace_analysis_source"] = getattr(samples[0], "trace_analysis_source", "")
        if csv_files:
            summary["csv_files"] = csv_files
            summary["csv_frame_column"] = getattr(samples[0], "csv_frame_column", "")
            summary["csv_sample_count"] = getattr(samples[0], "csv_sample_count", 0)
        if perf_report_files:
            summary["perf_report_files"] = perf_report_files
            summary["perf_report_dir"] = getattr(samples[0], "perf_report_dir", "")
        performance_charts = self._build_performance_charts(samples)
        summary["performance_charts"] = performance_charts
        summary["performance_chart"] = next(
            (chart for chart in performance_charts if chart["target_series_id"] == "gpu_time"),
            performance_charts[0] if performance_charts else None,
        )
        return self._with_standard_summary(summary, samples[0].platform, artifacts)

    @classmethod
    def _build_performance_charts(
        cls,
        samples: list[PerformanceSample],
        max_points: int = 360,
    ) -> list[dict]:
        """Build the two approved drill-down charts: FrameTime and GPUTime."""
        if not samples:
            return []

        chart_definitions = (
            (
                "FrameTime 趋势与关键指标叠加图",
                "frame_time",
                (
                    ("frame_time", "FrameTime", "frame_time_ms"),
                    ("game_thread_time", "GameThreadTime", "game_thread_ms"),
                    ("render_thread_time", "RenderThreadTime", "render_thread_ms"),
                    ("gpu_time", "GPUTime", "gpu_ms"),
                ),
            ),
            (
                "GPUTime 趋势与关键指标叠加图",
                "gpu_time",
                (
                    ("gpu_time", "GPUTime", "gpu_ms"),
                    ("post_processing_time", "PostProcessingTime", "post_processing_ms"),
                    ("render_thread_time", "RenderThreadTime", "render_thread_ms"),
                    ("game_thread_time", "GameThreadTime", "game_thread_ms"),
                ),
            ),
        )

        charts = []
        for title, target_series_id, definitions in chart_definitions:
            chart = cls._build_performance_chart(
                samples,
                title,
                target_series_id,
                definitions,
                max_points,
            )
            if chart:
                charts.append(chart)
        return charts

    @classmethod
    def _build_performance_chart(
        cls,
        samples: list[PerformanceSample],
        title: str,
        target_series_id: str,
        definitions: tuple[tuple[str, str, str], ...],
        max_points: int,
    ) -> dict | None:
        raw_series: list[dict] = []
        for series_id, label, source_metric in definitions:
            values = [float(getattr(sample, source_metric, 0.0) or 0.0) for sample in samples]
            if any(value > 0 for value in values):
                raw_series.append({
                    "id": series_id,
                    "label": label,
                    "source_metric": source_metric,
                    "values": values,
                })
        if not raw_series:
            return None
        target_values = next(
            (item["values"] for item in raw_series if item["id"] == target_series_id),
            None,
        )
        if target_values is None:
            return None

        indices = cls._chart_sample_indices(raw_series, len(samples), max_points)
        series = []
        for item in raw_series:
            positive = [value for value in item["values"] if value > 0]
            correlation = (
                cls._correlation(target_values, item["values"])
                if item["id"] != target_series_id
                else None
            )
            series.append({
                "id": item["id"],
                "label": item["label"],
                "source_metric": item["source_metric"],
                "average": round(mean(positive), 2) if positive else None,
                "correlation_to_target": correlation,
                "correlation_to_gpu": correlation if target_series_id == "gpu_time" else None,
                "values": [
                    round(item["values"][index], 3) if item["values"][index] > 0 else None
                    for index in indices
                ],
            })
        return {
            "schema_version": 2,
            "title": title,
            "target_series_id": target_series_id,
            "x_label": "帧序号",
            "unit": "ms",
            "original_sample_count": len(samples),
            "sampled_count": len(indices),
            "frames": indices,
            "series": series,
        }

    @staticmethod
    def _chart_sample_indices(series: list[dict], count: int, max_points: int) -> list[int]:
        if count <= max_points:
            return list(range(count))
        # Retain local extrema so short hitches are not hidden by downsampling.
        bucket_count = max(1, (max_points - 2) // 2)
        selected = {0, count - 1}
        for bucket in range(bucket_count):
            start = 1 + ((count - 2) * bucket // bucket_count)
            end = 1 + ((count - 2) * (bucket + 1) // bucket_count)
            if end <= start:
                continue
            scores = [
                max((item["values"][index] for item in series), default=0.0)
                for index in range(start, end)
            ]
            selected.add(start + scores.index(min(scores)))
            selected.add(start + scores.index(max(scores)))
        return sorted(selected)[:max_points]

    @staticmethod
    def _correlation(left: list[float], right: list[float]) -> float | None:
        pairs = [(x, y) for x, y in zip(left, right) if x > 0 and y > 0]
        if len(pairs) < 2:
            return None
        left_mean = mean(x for x, _ in pairs)
        right_mean = mean(y for _, y in pairs)
        numerator = sum((x - left_mean) * (y - right_mean) for x, y in pairs)
        left_sum = sum((x - left_mean) ** 2 for x, _ in pairs)
        right_sum = sum((y - right_mean) ** 2 for _, y in pairs)
        denominator = math.sqrt(left_sum * right_sum)
        return round(numerator / denominator, 2) if denominator else None

    def _with_standard_summary(self, summary: dict, platform: str, artifacts: dict) -> dict:
        effective_platform = platform or artifacts.get("platform", "")
        csv_files = summary.get("csv_files") or artifacts.get("csv_files") or []
        trace_files = summary.get("trace_files") or artifacts.get("trace_files") or []
        perf_report_files = summary.get("perf_report_files") or artifacts.get("perf_report_files") or []
        raw_log_paths = artifacts.get("raw_log_paths") or []
        gauntlet_report_path = artifacts.get("gauntlet_report_path") or ""
        standard_artifacts = {
            "csv_path": csv_files[0] if csv_files else "",
            "csv_paths": csv_files,
            "raw_log_path": raw_log_paths[0] if raw_log_paths else artifacts.get("raw_log_path", ""),
            "raw_log_paths": raw_log_paths,
            "gauntlet_report_path": gauntlet_report_path,
            "gauntlet_report_dir": artifacts.get("gauntlet_report_dir", ""),
            "perf_report_paths": perf_report_files,
            "trace_paths": trace_files,
            "upload_dir": artifacts.get("upload_dir", ""),
            "failure_evidence_dir": artifacts.get("failure_evidence_dir", ""),
            "failure_summary_path": artifacts.get("failure_summary_path", ""),
            "failure_screenshot": artifacts.get("failure_screenshot", ""),
        }
        standard = {
            "schema_version": 1,
            "platform": platform or artifacts.get("platform", ""),
            "metrics": {
                "avg_fps": self._available_metric(summary, "avg_fps", "fps"),
                "avg_frame_time_ms": self._available_metric(summary, "avg_frame_time_ms", "frame_time_ms"),
                "p50_frame_time_ms": summary.get("p50_frame_time_ms"),
                "p95_frame_time_ms": self._available_metric(summary, "p95_frame_time_ms", "frame_time_ms"),
                "p99_frame_time_ms": summary.get("p99_frame_time_ms"),
                "one_percent_low_fps": summary.get("one_percent_low_fps"),
                "game_thread_ms": summary.get("avg_game_thread_time_ms", 0),
                "render_thread_ms": summary.get("avg_render_thread_time_ms", 0),
                "rhi_thread_ms": summary.get("avg_rhi_thread_time_ms", 0),
                "gpu_ms": summary.get("avg_gpu_time_ms", 0),
                "post_processing_ms": summary.get("avg_post_processing_time_ms", 0),
                "draw_calls": summary.get("avg_draw_calls", 0),
                "triangles": summary.get("avg_triangles", 0),
                "hitch_count": summary.get("hitch_count", 0),
                "cpu_percent": self._available_metric(summary, "avg_cpu_percent", "cpu_percent"),
                "memory_mb": self._available_metric(summary, "avg_memory_mb", "memory_mb"),
                "memory_peak_mb": summary.get("memory_peak_mb"),
                "memory_delta_mb": summary.get("memory_delta_mb"),
                "temperature_c": self._available_metric(summary, "avg_temperature_c", "temperature_c"),
                "cpu_temperature_c": summary.get("avg_cpu_temperature_c"),
                "gpu_temperature_c": summary.get("avg_gpu_temperature_c"),
                "battery_temperature_c": summary.get("avg_battery_temperature_c"),
                "thermal_status": summary.get("max_thermal_status"),
                "ping_ms": summary.get("avg_ping_ms", 0),
                "packet_loss_percent": summary.get("max_packet_loss_percent", 0),
                "loaded_uobject_count": summary.get("loaded_uobject_count", 0),
                "player_count": summary.get("player_count", 0),
                "pawn_count": summary.get("pawn_count", 0),
                "bot_pawn_count": summary.get("bot_pawn_count", 0),
                "actor_count": summary.get("actor_count", 0),
                "hitch_over_50ms_count": summary.get("hitch_over_50ms_count", 0),
                "hitch_over_100ms_count": summary.get("hitch_over_100ms_count", 0),
                "sample_count": summary.get("sample_count", 0),
            },
            "server": {
                "tick_ms": summary.get("avg_server_tick_ms", 0) or (
                    summary.get("avg_frame_time_ms", 0) if effective_platform.endswith("server") else 0
                ),
                "cpu_percent": summary.get("avg_cpu_percent", 0) if effective_platform.endswith("server") else 0,
                "memory_mb": summary.get("avg_memory_mb", 0) if effective_platform.endswith("server") else 0,
            },
            "artifacts": standard_artifacts,
        }
        summary["standard_summary"] = standard
        summary["artifacts"] = standard_artifacts
        summary["metrics"] = standard["metrics"]
        summary["server"] = standard["server"]
        if artifacts.get("scene_layer_experiment"):
            summary["scene_layer_experiment"] = artifacts["scene_layer_experiment"]
        standard["data_quality"] = summary.get("data_quality", "unavailable")
        standard["metric_availability"] = summary.get("metric_availability", {})
        return summary

    @staticmethod
    def _available_metric(summary: dict, key: str, availability_key: str):
        availability = (summary.get("metric_availability") or {}).get(availability_key)
        if availability and not availability.get("available"):
            return None
        value = summary.get(key)
        return value if value not in (None, 0, 0.0) else None

    def standardize_existing_summary(self, summary: dict, platform: str, artifacts: dict | None = None) -> dict:
        summary = dict(summary or {})
        artifacts = artifacts or {}
        return self._with_standard_summary(summary, platform, artifacts)

    @staticmethod
    def _pick_csv_column(fieldnames: list[str], preferred: list[str], fallback: list[str]) -> str:
        normalized = {name.lower(): name for name in fieldnames}
        for name in [*preferred, *fallback]:
            if name.lower() in normalized:
                return normalized[name.lower()]
        compact = {name.lower().replace("_", "").replace("/", ""): name for name in fieldnames}
        for name in [*preferred, *fallback]:
            key = name.lower().replace("_", "").replace("/", "")
            if key in compact:
                return compact[key]
        return ""

    @staticmethod
    def _normalize_frame_time_ms(value: float) -> float:
        return value * 1000.0 if 0 < value < 1 else value

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float:
        if not values:
            return 0.0
        sorted_values = sorted(values)
        index = (len(sorted_values) - 1) * percentile / 100.0
        lower = int(index)
        upper = min(lower + 1, len(sorted_values) - 1)
        weight = index - lower
        return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight

    @staticmethod
    def _mean_positive(values: list[float]) -> float:
        available = [value for value in values if value > 0]
        return round(mean(available), 2) if available else 0.0

    @staticmethod
    def _one_percent_low_fps(frame_times_ms: list[float]) -> float:
        if not frame_times_ms:
            return 0.0
        worst_count = max(1, math.ceil(len(frame_times_ms) * 0.01))
        slowest = sorted(frame_times_ms, reverse=True)[:worst_count]
        return round(1000.0 / mean(slowest), 2)

    def _android_frame_time_ms(
        self,
        adb_service: AdbService,
        device_id: str,
        package_name: str,
    ) -> float:
        try:
            output = subprocess.check_output(
                [adb_service.adb_path, "-s", device_id, "shell", "dumpsys", "gfxinfo", package_name, "framestats"],
                text=True,
                timeout=8,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return 0.0

        frame_times: list[float] = []
        in_profile = False
        for line in output.splitlines():
            text = line.strip()
            if text == "---PROFILEDATA---":
                in_profile = True
                continue
            if text == "---PROFILEDATAEND---":
                in_profile = False
                continue
            if not in_profile or not text or text.startswith("Flags,"):
                continue
            parts = text.split(",")
            if len(parts) < 14:
                continue
            try:
                intended_vsync = int(parts[1])
                frame_completed = int(parts[13])
            except ValueError:
                continue
            if intended_vsync > 0 and frame_completed > intended_vsync:
                frame_times.append((frame_completed - intended_vsync) / 1_000_000.0)

        recent = [value for value in frame_times[-120:] if 0 < value < 250]
        if recent:
            return mean(recent)
        return self._android_surfaceflinger_frame_time_ms(adb_service, device_id, package_name)

    def _android_surfaceflinger_frame_time_ms(
        self,
        adb_service: AdbService,
        device_id: str,
        package_name: str,
    ) -> float:
        try:
            layers = subprocess.check_output(
                [adb_service.adb_path, "-s", device_id, "shell", "dumpsys", "SurfaceFlinger", "--list"],
                text=True,
                timeout=5,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return 0.0

        layer_name = ""
        pattern = re.compile(r"RequestedLayerState\{([^{}]*SurfaceView\[" + re.escape(package_name) + r"/[^\]]+\]\(BLAST\)#\d+)")
        for line in layers.splitlines():
            match = pattern.search(line)
            if match:
                layer_name = match.group(1)
        if not layer_name:
            return 0.0

        try:
            output = subprocess.check_output(
                [
                    adb_service.adb_path,
                    "-s",
                    device_id,
                    "shell",
                    "dumpsys",
                    "SurfaceFlinger",
                    "--latency",
                    f"'{layer_name}'",
                ],
                text=True,
                timeout=5,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return 0.0

        timestamps: list[int] = []
        for line in output.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 3:
                continue
            try:
                presented_at = int(parts[0])
            except ValueError:
                continue
            if presented_at > 0:
                timestamps.append(presented_at)

        deltas = [
            (current - previous) / 1_000_000.0
            for previous, current in zip(timestamps, timestamps[1:])
            if current > previous
        ]
        recent = [value for value in deltas[-120:] if 0 < value < 250]
        return mean(recent) if recent else 0.0

    def _android_memory_mb(
        self,
        adb_service: AdbService,
        device_id: str,
        package_name: str,
    ) -> float:
        try:
            output = subprocess.check_output(
                [adb_service.adb_path, "-s", device_id, "shell", "dumpsys", "meminfo", package_name],
                text=True,
                timeout=8,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return 0.0
        match = re.search(r"TOTAL\s+(\d+)", output)
        return round(int(match.group(1)) / 1024.0, 2) if match else 0.0

    def _android_cpu_percent(
        self,
        adb_service: AdbService,
        device_id: str,
        package_name: str,
    ) -> float:
        try:
            output = subprocess.check_output(
                [adb_service.adb_path, "-s", device_id, "shell", "top", "-b", "-n", "1"],
                text=True,
                timeout=8,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return 0.0

        for line in output.splitlines():
            if package_name not in line:
                continue
            match = re.search(r"(\d+(?:\.\d+)?)%", line)
            if match:
                return round(float(match.group(1)) / self._android_cpu_count(adb_service, device_id), 2)
            parts = line.split()
            for index, part in enumerate(parts):
                if part in {"R", "S", "D", "T", "Z"} and index + 1 < len(parts):
                    try:
                        return round(float(parts[index + 1]) / self._android_cpu_count(adb_service, device_id), 2)
                    except ValueError:
                        return 0.0
        return 0.0

    @staticmethod
    def _android_cpu_count(adb_service: AdbService, device_id: str) -> int:
        try:
            output = subprocess.check_output(
                [adb_service.adb_path, "-s", device_id, "shell", "getconf", "_NPROCESSORS_ONLN"],
                text=True, timeout=5, errors="replace",
            ).strip()
            return max(1, int(output))
        except (subprocess.SubprocessError, OSError, ValueError):
            return 1

    def _android_temperatures(self, adb_service: AdbService, device_id: str) -> dict:
        try:
            output = subprocess.check_output(
                [adb_service.adb_path, "-s", device_id, "shell", "dumpsys", "thermalservice"],
                text=True,
                timeout=8,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return self._empty_android_temperatures()
        status_match = re.search(r"Thermal Status:\s*(\d+)", output)
        # Use the current HAL section when available; cached values can be stale.
        current = output.split("Current temperatures from HAL:", 1)[-1]
        current = current.split("Current cooling devices from HAL:", 1)[0]
        by_type: dict[int, list[float]] = {0: [], 1: [], 2: []}
        for value, sensor_type in re.findall(
            r"Temperature\{mValue=([-+0-9.]+),\s*mType=(\d+),", current
        ):
            numeric = float(value)
            kind = int(sensor_type)
            if kind in by_type and 0 < numeric < 150:
                by_type[kind].append(numeric)
        return {
            "cpu_temperature_c": round(max(by_type[0]), 2) if by_type[0] else 0.0,
            "gpu_temperature_c": round(max(by_type[1]), 2) if by_type[1] else 0.0,
            "battery_temperature_c": round(max(by_type[2]), 2) if by_type[2] else 0.0,
            "thermal_status": int(status_match.group(1)) if status_match else None,
        }

    @staticmethod
    def _empty_android_temperatures() -> dict:
        return {
            "cpu_temperature_c": 0.0,
            "gpu_temperature_c": 0.0,
            "battery_temperature_c": 0.0,
            "thermal_status": None,
        }

    def _android_temperature_c(self, adb_service: AdbService, device_id: str) -> float:
        """Compatibility helper for callers that still expect one CPU temperature."""
        return self._android_temperatures(adb_service, device_id)["cpu_temperature_c"]

    def _android_environment(self, adb_service: AdbService, device_id: str) -> dict:
        def shell(*args: str) -> str:
            try:
                return subprocess.check_output(
                    [adb_service.adb_path, "-s", device_id, "shell", *args],
                    text=True, timeout=8, errors="replace",
                ).strip()
            except (subprocess.SubprocessError, OSError):
                return ""

        display = shell("dumpsys", "display")
        battery = shell("dumpsys", "battery")
        refresh = re.search(r"renderFrameRate\s+([0-9.]+)", display)
        level = re.search(r"\blevel:\s*(\d+)", battery)
        powered = re.search(r"(?:AC|USB|Wireless) powered:\s*true", battery, re.IGNORECASE)
        return {
            "device_id": device_id,
            "model": shell("getprop", "ro.product.model"),
            "os_version": shell("getprop", "ro.build.version.release"),
            "build_fingerprint": shell("getprop", "ro.build.fingerprint"),
            "refresh_rate_hz": round(float(refresh.group(1)), 2) if refresh else None,
            "battery_level": int(level.group(1)) if level else None,
            "charging": bool(powered),
        }

    def android_environment(self, adb_service: AdbService, device_id: str) -> dict:
        return self._android_environment(adb_service, device_id)

    @staticmethod
    def windows_environment() -> dict:
        script = (
            "$os=Get-CimInstance Win32_OperatingSystem; "
            "$controllers=Get-CimInstance Win32_VideoController; "
            "$gpu=$controllers | Where-Object {$_.PNPDeviceID -like 'PCI*'} | "
            "Sort-Object AdapterRAM -Descending | Select-Object -First 1; "
            "$display=$controllers | Where-Object {$_.CurrentHorizontalResolution} | Select-Object -First 1; "
            "[pscustomobject]@{ os_version=$os.Version; os_build=$os.BuildNumber; "
            "gpu=$gpu.Name; gpu_driver=$gpu.DriverVersion; "
            "width=$display.CurrentHorizontalResolution; height=$display.CurrentVerticalResolution } | "
            "ConvertTo-Json -Compress"
        )
        try:
            value = json.loads(subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", script],
                text=True, timeout=10, errors="replace",
            ))
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
            return {}
        return {
            "os_version": str(value.get("os_version") or ""),
            "os_build": str(value.get("os_build") or ""),
            "gpu": str(value.get("gpu") or ""),
            "gpu_driver": str(value.get("gpu_driver") or ""),
            "resolution": (
                f"{value['width']}x{value['height']}"
                if value.get("width") and value.get("height") else ""
            ),
        }

    def _windows_process_cpu_seconds(self, process_name: str) -> dict | None:
        script = (
            f"$p=Get-Process -Name '{process_name}' -ErrorAction SilentlyContinue | "
            "Sort-Object StartTime -Descending | Select-Object -First 1 CPU,WorkingSet64,Id; "
            "if($p){ [pscustomobject]@{ cpu=$p.CPU; memory=$p.WorkingSet64; pid=$p.Id } | ConvertTo-Json -Compress }"
        )
        try:
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", script],
                text=True,
                timeout=5,
                errors="replace",
            ).strip()
        except (subprocess.SubprocessError, OSError):
            return None
        if not output:
            return None
        cpu_match = re.search(r'"cpu":\s*([0-9.]+)', output, re.IGNORECASE)
        mem_match = re.search(r'"memory":\s*(\d+)', output, re.IGNORECASE)
        pid_match = re.search(r'"pid":\s*(\d+)', output, re.IGNORECASE)
        if not cpu_match or not mem_match or not pid_match:
            return None
        return {
            "cpu_seconds": float(cpu_match.group(1)),
            "memory_mb": int(mem_match.group(1)) / 1024 / 1024,
            "pid": int(pid_match.group(1)),
        }

    @staticmethod
    def _logical_processor_count() -> int:
        try:
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_ComputerSystem).NumberOfLogicalProcessors"],
                text=True,
                timeout=5,
            ).strip()
            return int(output)
        except (subprocess.SubprocessError, OSError, ValueError):
            return 1
