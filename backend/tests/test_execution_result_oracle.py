from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.config import get_unreal_project_config
from app.services.adb import AdbService
from app.services.automation import AutomationRun, AutomationService


class ExecutionResultOracleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.service = AutomationService(get_unreal_project_config(), AdbService(allow_demo=True))
        self.service._collect_trace_file = Mock()
        self.service._collect_csv_profiler_files = Mock()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _run(self, suite_id: str, target_id: str) -> AutomationRun:
        return AutomationRun(
            id=f"{suite_id}-{target_id}",
            suite_id=suite_id,
            suite_name=suite_id,
            kind="automation_driver" if suite_id == "automation_driver_target" else "gauntlet",
            target_id=target_id,
            target_name=target_id,
            device_id="oracle-device" if target_id == "android_device" else "local-windows-client",
            report_path=str(self.root / suite_id / target_id),
            command="RunUAT test command",
            status="running",
            created_at="2026-07-22T00:00:00+00:00",
            trace_store_path=str(self.root / "trace"),
            trace_file_path=str(self.root / "trace" / "test.utrace"),
            upload_dir=str(self.root / "performance"),
        )

    @staticmethod
    def _write_passing_report(run: AutomationRun) -> None:
        path = Path(run.report_path) / "TestReport" / "index.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"succeeded": 1, "failed": 0, "inProcess": 0, "notRun": 0}),
            encoding="utf-8",
        )

    def test_android_nonzero_exit_cannot_be_overridden_by_passing_report(self) -> None:
        run = self._run("automation_driver_target", "android_device")
        self._write_passing_report(run)
        self.service._run_command = Mock(
            return_value=subprocess.CompletedProcess(run.command, 7, "Gauntlet failed", None)
        )

        self.service._execute(run)

        self.assertEqual(run.status, "failed")
        self.assertIn("non-zero exit code 7", "\n".join(run.output_tail))

    def test_windows_target_automation_requires_successful_report(self) -> None:
        run = self._run("automation_platform_cqtest", "windows_client")
        self.service._run_command = Mock(
            return_value=subprocess.CompletedProcess(run.command, 0, "Gauntlet completed", None)
        )

        self.service._execute(run)

        self.assertEqual(run.status, "failed")
        self.assertIn("requires a complete successful", "\n".join(run.output_tail))

    def test_native_gauntlet_boot_accepts_zero_exit_without_automation_report(self) -> None:
        run = self._run("gauntlet_boot", "windows_client")
        self.service._run_command = Mock(
            return_value=subprocess.CompletedProcess(run.command, 0, "BootTest passed", None)
        )

        self.service._execute(run)

        self.assertEqual(run.status, "passed")

    def test_timeout_never_passes_even_if_a_report_exists(self) -> None:
        run = self._run("automation_platform_cqtest", "android_device")
        self._write_passing_report(run)
        self.service._run_command = Mock(
            side_effect=subprocess.TimeoutExpired(run.command, 1800, output="shutdown hung")
        )

        self.service._execute(run)

        self.assertEqual(run.status, "failed")
        self.assertEqual(run.exit_code, -1)


if __name__ == "__main__":
    unittest.main()
