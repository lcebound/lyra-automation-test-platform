from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.services.performance import PerformanceCollector, PerformanceSample
from app.services.performance_baseline import PerformanceBaselineStore
from app.services.performance_ingest import PerfBatch, PerformanceIngestStore


class ProfessionalPerformanceTests(unittest.TestCase):
    def test_summary_exposes_percentiles_quality_and_availability(self) -> None:
        samples = [
            PerformanceSample(
                timestamp=datetime.now(timezone.utc).isoformat(),
                platform="android",
                source="csv-profiler:sample.csv",
                fps=fps,
                frame_time_ms=frame,
                cpu_percent=40,
                memory_mb=1000 + index * 10,
                temperature_c=38,
            )
            for index, (fps, frame) in enumerate(((60, 16.6), (55, 18.1), (20, 60.0), (58, 17.2)))
        ]
        summary = PerformanceCollector().summarize(samples)
        self.assertEqual(summary["data_quality"], "direct")
        self.assertTrue(summary["metric_availability"]["fps"]["available"])
        self.assertIsNotNone(summary["metrics"]["p99_frame_time_ms"])
        self.assertEqual(summary["metrics"]["hitch_over_50ms_count"], 1)

    def test_baseline_comparison_rejects_synthetic_and_reports_delta(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = PerformanceBaselineStore(Path(temp_dir) / "platform.db")
            with self.assertRaises(ValueError):
                store.promote("case", "device", "run-0", {"data_quality": "synthetic", "metrics": {"avg_fps": 60}})
            for index in range(3):
                store.promote(
                    "case", "device", f"run-{index + 1}",
                    {"data_quality": "direct", "metrics": {
                        "avg_fps": 60, "p95_frame_time_ms": 20, "sample_count": 120,
                    }},
                )
            comparison = store.compare(
                "case", "device", {"metrics": {"avg_fps": 54, "p95_frame_time_ms": 22}}
            )
        self.assertEqual(comparison["deltas"]["avg_fps"]["delta_percent"], -10.0)
        self.assertEqual(comparison["deltas"]["p95_frame_time_ms"]["delta_percent"], 10.0)

    def test_csv_profiler_preserves_frame_distribution(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "profile.csv"
            csv_path.write_text(
                "FrameTime,PhysicalUsedMB,GameThreadTime,RenderThreadTime,GPUFrameTime,"
                "PostProcessingTime,UpdateParticleSystems\n"
                "16,1000,8,9,7,5,80\n20,1010,9,10,8,6,90\n"
                "60,1040,30,40,25,20,100\n120,1050,50,70,45,40,110\n",
                encoding="utf-8",
            )
            collector = PerformanceCollector()
            samples = collector.samples_from_csv_profiler("windows_client", Path(temp_dir))
            summary = collector.summarize(samples)
        self.assertEqual(len(samples), 4)
        self.assertEqual(summary["sample_count"], 4)
        self.assertEqual(summary["p50_frame_time_ms"], 40.0)
        self.assertGreater(summary["p99_frame_time_ms"], 100)
        self.assertEqual(summary["hitch_over_50ms_count"], 2)
        self.assertEqual(summary["hitch_over_100ms_count"], 1)
        self.assertEqual(summary["memory_peak_mb"], 1050)
        self.assertEqual(summary["memory_delta_mb"], 50)
        self.assertEqual(len(summary["performance_charts"]), 2)
        frame_chart, chart = summary["performance_charts"]
        self.assertEqual(frame_chart["target_series_id"], "frame_time")
        self.assertEqual(chart["target_series_id"], "gpu_time")
        self.assertEqual(chart["original_sample_count"], 4)
        self.assertEqual(
            [series["label"] for series in chart["series"]],
            ["GPUTime", "PostProcessingTime", "RenderThreadTime", "GameThreadTime"],
        )
        self.assertNotIn("updateParticleSystems", str(chart))
        self.assertEqual(chart["series"][1]["values"], [5.0, 6.0, 20.0, 40.0])

    def test_legacy_csv_names_map_to_approved_chart_names_without_frame_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "legacy.csv"
            csv_path.write_text(
                "FrameTime,GameThreadTime,RenderCommandThreadTime,GPUTime,AfterRenderTime\n"
                "16,8,9,7,5\n20,9,10,8,0\n",
                encoding="utf-8",
            )
            samples = PerformanceCollector().samples_from_csv_profiler(
                "windows_client", Path(temp_dir)
            )
            charts = PerformanceCollector().summarize(samples)["performance_charts"]

        gpu_chart = charts[1]
        self.assertEqual(
            [series["label"] for series in gpu_chart["series"]],
            ["GPUTime", "PostProcessingTime", "RenderThreadTime", "GameThreadTime"],
        )
        self.assertEqual(gpu_chart["series"][1]["values"], [5.0, None])

    def test_timing_events_build_nonzero_trace_rows_and_ignore_non_graphics_gpu(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            timing_events = Path(temp_dir) / "TimingEvents.csv"
            timing_events.write_text(
                "ThreadId,ThreadName,TimerId,TimerName,StartTime,EndTime,Duration,Depth\n"
                "2,GameThread,1,Frame,1.000,1.020,0.020,0\n"
                "3,RenderThread 0,2,Frame,1.002,1.017,0.015,0\n"
                "4,GPU0-Graphics0,3,Frame,1.001,1.019,0.018,0\n"
                "4,GPU0-Graphics0,4,PostProcessing,1.010,1.016,0.006,2\n"
                "5,GPU0-Compute0,4,PostProcessing,1.011,1.018,0.007,2\n",
                encoding="utf-8",
            )
            rows = PerformanceCollector._trace_timing_rows(timing_events)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["frame_time_ms"], 20.0)
        self.assertEqual(rows[0]["game_thread_ms"], 0.0)
        self.assertEqual(rows[0]["render_thread_ms"], 0.0)
        self.assertEqual(rows[0]["gpu_ms"], 18.0)
        self.assertEqual(rows[0]["post_processing_ms"], 6.0)

    def test_timing_events_use_native_thread_counters_not_frame_duration(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            timing_events = Path(temp_dir) / "TimingEvents.csv"
            game_values = Path(temp_dir) / "GameThread.csv"
            render_values = Path(temp_dir) / "RenderThread.csv"
            timing_events.write_text(
                "ThreadId,ThreadName,TimerId,TimerName,StartTime,EndTime,Duration,Depth\n"
                "2,GameThread,1,Frame,1.000,1.020,0.020,0\n"
                "2,GameThread,1,Frame,1.020,1.040,0.020,0\n"
                "2,GameThread,1,Frame,1.040,1.060,0.020,0\n"
                "3,RenderThread 0,2,WaitForTasks,1.000,1.060,0.060,0\n",
                encoding="utf-8",
            )
            game_values.write_text(
                "Time,Value\n1.015,4.5\n1.035,5.5\n",
                encoding="utf-8",
            )
            render_values.write_text(
                "Time,Value\n1.015,7.25\n1.035,8.25\n",
                encoding="utf-8",
            )
            rows = PerformanceCollector._trace_timing_rows(
                timing_events,
                game_values,
                render_values,
            )

        self.assertEqual([row["frame_time_ms"] for row in rows], [20.0, 20.0, 20.0])
        self.assertEqual([row["game_thread_ms"] for row in rows], [4.5, 5.5, 0.0])
        self.assertEqual([row["render_thread_ms"] for row in rows], [7.25, 8.25, 0.0])

    def test_insights_analysis_uses_one_response_file_export(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            engine_root = root / "EngineRoot"
            insights = engine_root / "Engine" / "Binaries" / "Win64" / "UnrealInsights.exe"
            insights.parent.mkdir(parents=True)
            insights.touch()
            trace_file = root / "action.utrace"
            trace_file.touch()
            collector = PerformanceCollector()

            with patch.object(collector, "_run_unreal_insights_export") as export:
                metrics = collector.analyze_unreal_trace(engine_root, trace_file, root / "exports")

            export.assert_called_once()
            command = export.call_args.args[3]
            self.assertTrue(command.startswith("@="))
            response_file = Path(command[2:])
            commands = response_file.read_text(encoding="utf-8")
            self.assertIn("ExportTimingEvents", commands)
            self.assertIn("ExportTimerStatistics", commands)
            self.assertIn("ExportCounters", commands)
            self.assertIn("STAT_CPUTimePct", commands)
            self.assertIn("STAT_CPUTimePct (1/frame)", commands)
            self.assertIn("AutomationPlatform/CPUPercent", commands)
            self.assertIn("AutomationPlatform/GameThreadTimeMs", commands)
            self.assertIn("AutomationPlatform/RenderThreadTimeMs", commands)
            self.assertIn("PC / CPU / Total Usage", commands)
            self.assertIn("STAT_WorkingSetSizeLLM", commands)
            self.assertIn("PlatformMemory/UsedPhysical", commands)
            self.assertEqual(metrics["trace_analysis_source"], "UnrealInsights.ResponseFileSingleProcess")

    def test_performance_chart_downsampling_retains_spike_and_limits_payload(self) -> None:
        samples = [
            PerformanceSample(
                timestamp=datetime.now(timezone.utc).isoformat(),
                platform="android",
                source="lyra-test-agent:perf-batch",
                fps=60,
                frame_time_ms=16,
                cpu_percent=0,
                memory_mb=0,
                temperature_c=0,
                gpu_ms=200 if index == 500 else 8,
                game_thread_ms=5,
                render_thread_ms=4,
            )
            for index in range(1000)
        ]
        summary = PerformanceCollector().summarize(samples)
        chart = summary["performance_chart"]
        self.assertLessEqual(chart["sampled_count"], 360)
        self.assertIn(500, chart["frames"])
        self.assertNotIn("performance_chart", summary["standard_summary"])
        self.assertNotIn("performance_charts", summary["standard_summary"])

    def test_perf_batch_is_idempotent_and_restores_rich_samples(self) -> None:
        payload = {
            "session_id": "run-action-window",
            "platform": "Android",
            "device_id": "device-1",
            "batch_time_us": 1_800_000,
            "memory": {"physical_used_mb": 900, "physical_total_mb": 12000},
            "ping_ms": 28,
            "packet_loss_incoming": 1.5,
            "player_count": 2,
            "actor_count": 80,
            "frames": [
                {
                    "fps": 50, "frame_time_ms": 20, "game_thread_ms": 8,
                    "render_thread_ms": 12, "rhi_thread_ms": 4, "gpu_frame_ms": 10,
                    "draw_calls": 700, "triangles": 120000, "timestamp_us": 1_700_000,
                },
                {
                    "fps": 20, "frame_time_ms": 50, "game_thread_ms": 15,
                    "render_thread_ms": 35, "rhi_thread_ms": 5, "gpu_frame_ms": 30,
                    "draw_calls": 900, "triangles": 150000, "timestamp_us": 1_800_000,
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            store = PerformanceIngestStore(
                PerformanceBaselineStore(Path(temp_dir) / "perf.db").database
            )
            first = store.ingest(PerfBatch.model_validate(payload))
            second = store.ingest(PerfBatch.model_validate(payload))
            samples = store.samples_for_session("run-action-window")
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0].platform, "android")
        self.assertEqual(samples[0].rhi_thread_ms, 4)
        self.assertEqual(samples[0].draw_calls, 700)
        self.assertEqual(samples[0].ping_ms, 28)
