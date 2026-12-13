from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.services.adb import AdbService
from app.services.runner import RunCreate, TestRunner as BasicTestRunner
from app.services.execution_queue import ExecutionCancelled


class BasicRunnerValidationTests(unittest.TestCase):
    def test_wait_can_be_canceled_without_waiting_for_its_full_duration(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            case_file = Path(temp_dir) / "wait.yaml"
            case_file.write_text("steps:\n  - action: wait\n    seconds: 3600\n", encoding="utf-8")
            runner = BasicTestRunner(AdbService(allow_demo=True))
            request = RunCreate(name="cancel-wait", device_id="demo-wait", case_file=str(case_file))
            run = runner._restore(dict(id="wait-run", name=request.name, package_name=request.package_name,
                map_name=request.map_name, device_id=request.device_id, target_platform="android",
                status="queued", created_at="2026-01-01T00:00:00+00:00", steps=[], logs=[], performance=[]),
                recover_interrupted=False)
            context = Mock()
            context.raise_if_cancelled.side_effect = [None, ExecutionCancelled("canceled during wait")]
            with self.assertRaises(ExecutionCancelled):
                runner._execute(run, request, context)
            self.assertEqual(run.status, "canceled")

    def test_wait_rejects_unbounded_or_invalid_duration(self):
        for seconds in ("-1", "86401", ".nan", ".inf"):
            with self.subTest(seconds=seconds), tempfile.TemporaryDirectory() as temp_dir:
                case_file = Path(temp_dir) / "wait.yaml"
                case_file.write_text(f"steps:\n  - action: wait\n    seconds: {seconds}\n", encoding="utf-8")
                runner = BasicTestRunner(AdbService(allow_demo=True))
                result = runner.create_run(RunCreate(name="invalid-wait", device_id="demo-wait", case_file=str(case_file)))
                self.assertEqual(result["status"], "failed")

    def test_unknown_action_fails_instead_of_being_reported_as_passed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            case_file = Path(temp_dir) / "invalid.yaml"
            case_file.write_text("steps:\n  - action: typo_action\n", encoding="utf-8")
            runner = BasicTestRunner(AdbService(allow_demo=True))

            run = runner.create_run(
                RunCreate(
                    name="invalid-action",
                    device_id="demo-device-001",
                    case_file=str(case_file),
                )
            )

        self.assertEqual(run["status"], "failed")
        self.assertIn("Unsupported basic-run action", run["steps"][-1]["detail"])

    def test_missing_case_file_is_persisted_as_a_failed_run(self) -> None:
        runner = BasicTestRunner(AdbService(allow_demo=True))

        run = runner.create_run(
            RunCreate(
                name="missing-case",
                device_id="demo-device-001",
                case_file="sample_tests/does-not-exist.yaml",
            )
        )

        self.assertEqual(run["status"], "failed")
        self.assertIn("case file not found", run["steps"][-1]["detail"])

    def test_windows_client_and_server_launch_their_configured_executables(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            client_exe = root / "LyraGame.exe"
            server_exe = root / "LyraServer.exe"
            client_exe.touch()
            server_exe.touch()
            case_file = root / "windows.yaml"
            case_file.write_text("steps:\n  - action: launch\n", encoding="utf-8")
            runner = BasicTestRunner(AdbService(allow_demo=True))
            runner.config = SimpleNamespace(
                project_root=root,
                windows_client_exe=client_exe,
                windows_server_exe=server_exe,
                name="LyraStarterGame",
            )

            for platform, expected_exe in (
                ("windows_client", client_exe),
                ("windows_server", server_exe),
            ):
                process = Mock(pid=1234)
                process.poll.return_value = None
                with self.subTest(platform=platform), patch(
                    "app.services.runner.subprocess.Popen", return_value=process
                ) as popen, patch("app.services.runner.time.sleep"):
                    run = runner.create_run(
                        RunCreate(
                            name=platform,
                            device_id=f"local-{platform}",
                            target_platform=platform,
                            case_file=str(case_file),
                        )
                    )

                self.assertEqual(run["status"], "passed")
                self.assertEqual(popen.call_args.args[0][0], str(expected_exe))
                self.assertTrue(
                    any(
                        str(argument).startswith("-abslog=")
                        for argument in popen.call_args.args[0]
                    )
                )
                process.terminate.assert_called_once()

    def test_windows_wait_for_log_does_not_match_stale_default_log(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Saved" / "Logs").mkdir(parents=True)
            (root / "Saved" / "Logs" / "LyraStarterGame.log").write_text(
                "LoadMap(/ShooterMaps/Maps/L_Expanse)\n", encoding="utf-8"
            )
            client_exe = root / "LyraGame.exe"
            client_exe.touch()
            case_file = root / "windows.yaml"
            case_file.write_text(
                "steps:\n"
                "  - action: launch\n"
                "  - action: wait_for_log\n"
                "    pattern: LoadMap(/ShooterMaps/Maps/L_Expanse)\n"
                "    timeout_seconds: 1\n",
                encoding="utf-8",
            )
            runner = BasicTestRunner(AdbService(allow_demo=True))
            runner.config = SimpleNamespace(
                project_root=root,
                windows_client_exe=client_exe,
                windows_server_exe=root / "LyraServer.exe",
                name="LyraStarterGame",
            )
            process = Mock(pid=4321)
            process.poll.return_value = None
            with patch(
                "app.services.runner.subprocess.Popen", return_value=process
            ), patch("app.services.runner.time.sleep"):
                run = runner.create_run(
                    RunCreate(
                        name="stale-log",
                        device_id="local-windows-client",
                        target_platform="windows_client",
                        case_file=str(case_file),
                    )
                )

            self.assertEqual(run["status"], "failed")
            self.assertIn("Timed out waiting", run["steps"][-1]["detail"])


if __name__ == "__main__":
    unittest.main()
