from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from app.services.adb import AdbService
from app.services.runner import RunCreate, TestRunner as BasicTestRunner
from app.config import get_unreal_project_config
from app.services.automation import AutomationRunCreate, AutomationService
from app.security import is_valid_api_token, matches_any_api_token
from app.api.automation import create_automation_router


class RuntimeSafetyTests(unittest.TestCase):
    def test_screen_mirror_is_always_on_top_and_closes_after_last_user(self) -> None:
        service = AdbService(adb_path="adb", allow_demo=False, scrcpy_path="scrcpy.exe")
        process = Mock(pid=42)
        process.poll.return_value = None

        with patch("app.services.adb.subprocess.Popen", return_value=process) as popen:
            first = service.ensure_screen_mirror("device-001")
            second = service.ensure_screen_mirror("device-001")
            retained = service.close_screen_mirror("device-001")
            closed = service.close_screen_mirror("device-001")

        self.assertIn("started", first)
        self.assertIn("already running", second)
        popen.assert_called_once()
        command = popen.call_args.args[0]
        self.assertEqual(command[:3], ["scrcpy.exe", "--serial", "device-001"])
        self.assertIn("Android-Test-device-001", command)
        self.assertIn("--always-on-top", command)
        self.assertIn("retained", retained)
        self.assertIn("closed", closed)
        process.terminate.assert_called_once()

    def test_production_mode_does_not_fabricate_devices_without_adb(self) -> None:
        service = AdbService(adb_path=None, allow_demo=False)
        service.adb_path = None

        self.assertEqual(service.list_devices(), [])

    def test_production_mode_rejects_demo_device_execution(self) -> None:
        service = AdbService(adb_path=None, allow_demo=False)
        service.adb_path = None

        with self.assertRaisesRegex(RuntimeError, "Demo devices are disabled"):
            service.launch_app("demo-device-001", "com.example.game")

    def test_basic_run_is_restored_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "runtime.db"
            first = BasicTestRunner(AdbService(allow_demo=True), db_path=db_path)
            created = first.create_run(
                RunCreate(name="persisted", device_id="demo-device-001"),
                background=False,
            )

            restored = BasicTestRunner(AdbService(allow_demo=True), db_path=db_path)

            self.assertEqual(restored.get_run(created["id"])["status"], "passed")
            self.assertEqual(restored.get_run(created["id"])["execution_source"], "simulated")

    def test_automation_dry_run_is_restored_after_restart(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            db_path = Path(temp_dir) / "runtime.db"
            config = get_unreal_project_config()
            first = AutomationService(config, AdbService(allow_demo=True), db_path=db_path)
            created = first.create_run(
                AutomationRunCreate(suite_id="automation_driver_target", execute=False)
            )

            restored = AutomationService(config, AdbService(allow_demo=True), db_path=db_path)
            run = restored.get_run(created["id"])

            self.assertEqual(run["status"], "dry_run")
            self.assertEqual(run["execution_source"], "simulated")

    def test_shell_metacharacters_are_rejected_from_extra_args(self) -> None:
        with self.assertRaisesRegex(ValueError, "forbidden shell metacharacter"):
            AutomationRunCreate(
                suite_id="automation_driver_target",
                extra_args=["-foo & whoami"],
            )

    def test_api_token_accepts_header_or_bearer_and_rejects_invalid_value(self) -> None:
        self.assertTrue(is_valid_api_token("secret", header_token="secret"))
        self.assertTrue(is_valid_api_token("secret", authorization="Bearer secret"))
        self.assertFalse(is_valid_api_token("secret", header_token="wrong"))
        self.assertTrue(matches_any_api_token(("reader", "admin"), "admin"))
        self.assertFalse(matches_any_api_token(("reader", "admin"), "wrong"))

    def test_automation_router_keeps_public_paths_stable(self) -> None:
        service = AutomationService(get_unreal_project_config(), AdbService(allow_demo=True))
        paths = {route.path for route in create_automation_router(service).routes}
        self.assertIn("/api/automation/runs", paths)
        self.assertIn("/api/buildgraph/runs", paths)


if __name__ == "__main__":
    unittest.main()
