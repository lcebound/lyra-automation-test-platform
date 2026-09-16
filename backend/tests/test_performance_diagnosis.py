from __future__ import annotations

import unittest

from app.services.performance_diagnosis import PerformanceDiagnosisService


def make_run(metrics: dict, quality: str = "direct") -> dict:
    return {
        "id": "run-1",
        "case_id": "case-1",
        "case_name": "Recorded combat route",
        "target_platform": "windows_client",
        "device_id": "local-windows-client",
        "performance_summary": {
            "standard_summary": {
                "data_quality": quality,
                "metrics": metrics,
                "artifacts": {"trace_paths": ["sample.utrace"]},
            }
        },
    }


class PerformanceDiagnosisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = PerformanceDiagnosisService()

    def test_reports_mixed_render_gpu_bottleneck_and_simple_analyses(self):
        diagnosis = self.service.analyze(make_run({
            "sample_count": 554,
            "avg_fps": 34.97,
            "avg_frame_time_ms": 28.6,
            "p95_frame_time_ms": 30.61,
            "p99_frame_time_ms": 32.06,
            "one_percent_low_fps": 30.2,
            "game_thread_ms": 4.11,
            "render_thread_ms": 28.59,
            "rhi_thread_ms": 24.96,
            "gpu_ms": 27.41,
            "hitch_over_50ms_count": 0,
            "hitch_over_100ms_count": 0,
            "cpu_percent": 28.84,
            "memory_mb": 2510.33,
            "memory_peak_mb": 2538.41,
            "memory_delta_mb": -74.27,
            "ping_ms": 6.36,
            "packet_loss_percent": 0,
        }), target_fps=60)

        self.assertEqual(diagnosis["bottleneck"]["type"], "mixed")
        self.assertIn("Render Thread", diagnosis["headline"])
        self.assertEqual(diagnosis["bottleneck"]["confidence"], "high")
        self.assertEqual(
            {item["key"] for item in diagnosis["analyses"]},
            {"frame_rate", "hitches", "memory", "thermal", "cpu", "network"},
        )
        self.assertEqual(next(item for item in diagnosis["analyses"] if item["key"] == "frame_rate")["status"], "critical")

    def test_reports_game_thread_as_primary_bottleneck(self):
        diagnosis = self.service.analyze(make_run({
            "sample_count": 300,
            "avg_fps": 40,
            "avg_frame_time_ms": 25,
            "p95_frame_time_ms": 28,
            "game_thread_ms": 24,
            "render_thread_ms": 10,
            "rhi_thread_ms": 6,
            "gpu_ms": 12,
        }))
        self.assertEqual(diagnosis["bottleneck"]["type"], "game_thread")
        self.assertEqual(diagnosis["bottleneck"]["label"], "Game Thread")

    def test_does_not_invent_bottleneck_without_component_metrics(self):
        diagnosis = self.service.analyze(make_run({
            "sample_count": 30,
            "avg_fps": 45,
            "avg_frame_time_ms": 22.2,
            "p95_frame_time_ms": 25,
        }, quality="estimated"))
        self.assertEqual(diagnosis["bottleneck"]["type"], "unknown")
        self.assertTrue(any("缺少 Game/Render/RHI/GPU" in item for item in diagnosis["limitations"]))

    def test_returns_insufficient_data_for_snapshot_without_frame_time(self):
        diagnosis = self.service.analyze(make_run({"sample_count": 1, "memory_mb": 1000}))
        self.assertEqual(diagnosis["status"], "insufficient_data")

    def test_does_not_call_a_healthy_run_a_bottleneck(self):
        diagnosis = self.service.analyze(make_run({
            "sample_count": 240,
            "avg_fps": 75,
            "avg_frame_time_ms": 13.3,
            "p95_frame_time_ms": 15.5,
            "game_thread_ms": 6.2,
            "render_thread_ms": 10.1,
            "rhi_thread_ms": 7.4,
            "gpu_ms": 11.8,
        }), target_fps=60)
        self.assertEqual(diagnosis["status"], "healthy")
        self.assertEqual(diagnosis["bottleneck"]["type"], "none")
        self.assertEqual(diagnosis["headline"], "当前性能满足目标")


if __name__ == "__main__":
    unittest.main()
