import sys
import json
import tempfile
import unittest
import ctypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.adb import AdbService
from app.services.input_recording import (
    InputRecordingService,
    RecordingPreflightCreate,
    RecordingSession,
    RecordingStartCreate,
)
from app.services.recording_actions import InputActionCompiler


class InputActionCompilerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.compiler = InputActionCompiler()

    def test_gameplay_profile_compiles_movement_segments_and_buttons(self):
        events = [
            {"t": 0, "type": "key_down", "key": "W"},
            {"t": 100, "type": "key_down", "key": "D"},
            {"t": 200, "type": "key_down", "key": "SPACE"},
            {"t": 240, "type": "key_up", "key": "SPACE"},
            {"t": 250, "type": "key_down", "key": "SHIFT"},
            {"t": 280, "type": "key_up", "key": "SHIFT"},
            {"t": 300, "type": "key_up", "key": "D"},
            {"t": 500, "type": "key_up", "key": "W"},
            {"t": 550, "type": "mouse_down", "button": "left"},
            {"t": 620, "type": "mouse_up", "button": "left"},
        ]

        actions = self.compiler.compile(events, "lyra_gameplay")
        movement = [action for action in actions if action["type"] == "move"]

        self.assertEqual(
            movement,
            [
                {"at_ms": 0, "type": "move", "duration_ms": 100, "vector": [0.0, 1.0]},
                {"at_ms": 100, "type": "move", "duration_ms": 200, "vector": [0.707107, 0.707107]},
                {"at_ms": 300, "type": "move", "duration_ms": 200, "vector": [0.0, 1.0]},
            ],
        )
        self.assertIn({"at_ms": 200, "type": "button", "name": "jump", "state": "press"}, actions)
        self.assertIn({"at_ms": 250, "type": "button", "name": "dodge", "state": "press"}, actions)
        self.assertIn({"at_ms": 550, "type": "button", "name": "fire", "state": "press"}, actions)
        self.assertIn({"at_ms": 620, "type": "button", "name": "fire", "state": "release"}, actions)

    def test_legacy_gameplay_recording_preserves_sprint_and_standalone_topology(self):
        upgraded = self.compiler.upgrade_legacy(
            {
                "id": "legacy-flow",
                "name": "Legacy flow",
                "map_name": "/ShooterExplorer/Maps/L_InteractionTestMap",
                "started_at": "2026-05-30T00:00:00Z",
                "saved_at": "2026-05-30T00:00:01Z",
                "events": [
                    {"t": 100, "type": "key_down", "key": "SHIFT"},
                    {"t": 200, "type": "key_up", "key": "SHIFT"},
                ],
            }
        )

        self.assertEqual(upgraded["profile_version"], 1)
        self.assertEqual(upgraded["test_environment"], {"legacy_standalone": True})
        self.assertEqual(
            [(action["name"], action["state"]) for action in upgraded["actions"]],
            [("sprint", "press"), ("sprint", "release")],
        )

    def test_gameplay_profile_groups_relative_look_input(self):
        events = [
            {"t": 10, "type": "mouse_move", "ndx": 0.01, "ndy": -0.01},
            {"t": 30, "type": "mouse_move", "ndx": 0.02, "ndy": 0.005},
            {"t": 300, "type": "mouse_move", "ndx": -0.04, "ndy": 0.0},
        ]

        actions = self.compiler.compile(events, "lyra_gameplay")

        self.assertEqual(
            actions,
            [
                {"at_ms": 10, "type": "look", "duration_ms": 20, "vector": [0.03, -0.005]},
                {"at_ms": 300, "type": "look", "duration_ms": 16, "vector": [-0.04, 0.0]},
            ],
        )

    def test_ui_profile_compiles_tap_and_swipe_using_normalized_viewport(self):
        events = [
            {"t": 100, "type": "mouse_down", "button": "left", "nx": 0.25, "ny": 0.5},
            {"t": 140, "type": "mouse_up", "button": "left", "nx": 0.251, "ny": 0.501},
            {"t": 300, "type": "mouse_down", "button": "left", "nx": 0.1, "ny": 0.2},
            {"t": 700, "type": "mouse_up", "button": "left", "nx": 0.8, "ny": 0.7},
        ]

        actions = self.compiler.compile(events, "desktop_ui")

        self.assertEqual(actions[0], {"at_ms": 100, "type": "ui_tap", "position": [0.251, 0.501]})
        self.assertEqual(
            actions[1],
            {
                "at_ms": 300,
                "type": "ui_swipe",
                "duration_ms": 400,
                "start": [0.1, 0.2],
                "end": [0.8, 0.7],
            },
        )

    def test_legacy_recording_is_upgraded_without_rewriting_source(self):
        legacy = {
            "id": "old",
            "name": "old recording",
            "description": "",
            "map_name": "/Game/Test",
            "started_at": "2026-01-01T00:00:00Z",
            "saved_at": "2026-01-01T00:00:01Z",
            "events": [
                {"t": 0, "type": "key_down", "key": "W"},
                {"t": 1000, "type": "key_up", "key": "W"},
            ],
        }

        upgraded = self.compiler.upgrade_legacy(legacy)

        self.assertEqual(upgraded["schema_version"], 3)
        self.assertEqual(upgraded["coordinate_space"], "normalized_viewport")
        self.assertEqual(upgraded["raw_events"], legacy["events"])
        self.assertEqual(upgraded["actions"][0]["type"], "move")


class PlatformActionRenderingTests(unittest.TestCase):

    def test_recording_bot_count_defaults_to_map_environment(self):
        payload = RecordingStartCreate()

        self.assertIsNone(payload.bot_count)
        self.assertEqual(RecordingStartCreate(bot_count=0).bot_count, 0)
        self.assertEqual(RecordingStartCreate(bot_count=5).bot_count, 5)

    def test_server_omits_num_bots_for_map_default_and_preserves_explicit_zero(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            server = Path(temp_dir) / "LyraServer.exe"
            server.touch()
            config = SimpleNamespace(name="LyraStarterGame", windows_server_exe=server)
            service = InputRecordingService(AdbService(), config=config)
            fake_process = SimpleNamespace()
            with patch("app.services.input_recording.subprocess.Popen", return_value=fake_process) as popen:
                self.assertIs(service._launch_windows_server("/Game/Test", "server", None, 1001), fake_process)
                default_command = popen.call_args.args[0]
                service._launch_windows_server("/Game/Test", "server", 0, 1001)
                zero_command = popen.call_args.args[0]

        self.assertEqual(default_command[1], "/Game/Test")
        self.assertEqual(zero_command[1], "/Game/Test?NumBots=0")

    def test_prepare_map_default_bots_records_actual_count_without_overriding_it(self):
        class FakeBridge:
            def __init__(self):
                self.options = None

            def prepare_test_environment(self, _device_id, options):
                self.options = options
                return {"event": "test_ready", "detail": "map=L_Test bots=5 location=(0,0,0)"}

        bridge = FakeBridge()
        service = InputRecordingService(AdbService(), replay_bridge_hub=bridge)
        with patch("app.services.input_recording.time.sleep"):
            event = service._prepare_network_test(
                "server",
                {"test_environment": {"seed": 1001, "bot_count": None, "team_id": 1}},
            )

        self.assertNotIn("bot_count", bridge.options)
        self.assertEqual(service._bot_count_from_prepare_event(event), 5)

    def test_prepare_explicit_bot_count_keeps_zero_override(self):
        class FakeBridge:
            def __init__(self):
                self.options = None

            def prepare_test_environment(self, _device_id, options):
                self.options = options
                return {"event": "test_ready", "detail": "map=L_Test bots=0 location=(0,0,0)"}

        bridge = FakeBridge()
        service = InputRecordingService(AdbService(), replay_bridge_hub=bridge)
        with patch("app.services.input_recording.time.sleep"):
            event = service._prepare_network_test(
                "server",
                {"test_environment": {"seed": 1001, "bot_count": 0, "team_id": 1}},
            )

        self.assertEqual(bridge.options["bot_count"], 0)
        self.assertEqual(service._bot_count_from_prepare_event(event), 0)

    def test_prepare_event_requires_actual_bot_count(self):
        with self.assertRaisesRegex(RuntimeError, "actual bot count"):
            InputRecordingService._bot_count_from_prepare_event(
                {"event": "test_ready", "detail": "map=L_Test location=(0,0,0)"}
            )

    def test_native_camera_deltas_replace_external_mouse_look(self):
        actions = [
            {"at_ms": 0, "type": "move", "duration_ms": 100, "vector": [0, 1]},
            {"at_ms": 10, "type": "look", "duration_ms": 16, "vector": [0.5, 0.5]},
        ]
        sequence = {
            "start_time_us": 1_000_000,
            "actions": [
                {"type": "3", "wall_time_us": 1_020_000, "yaw_delta": 1.5, "pitch_delta": -0.75}
            ],
        }

        merged = InputRecordingService._merge_native_look_actions(actions, sequence)

        self.assertEqual([action["type"] for action in merged], ["move", "look"])
        self.assertEqual(merged[1]["at_ms"], 20)
        self.assertEqual(merged[1]["vector"], [1.5, -0.75])
        self.assertEqual(merged[1]["units"], "degrees")

    def test_native_actions_are_aligned_to_host_capture_clock(self):
        merged = InputRecordingService._merge_native_gameplay_actions(
            [{"at_ms": 25, "type": "button", "name": "fire", "state": "press"}],
            {
                "start_time_us": 1_000_000,
                "actions": [
                    {
                        "type": "3",
                        "wall_time_us": 1_025_000,
                        "yaw_delta": 2.0,
                        "pitch_delta": -1.0,
                    }
                ],
            },
            host_capture_start_wall_us=1_010_000,
        )

        look = next(action for action in merged if action["type"] == "look")
        self.assertEqual(look["at_ms"], 15)

    def test_stale_host_clock_falls_back_to_native_recording_origin(self):
        merged = InputRecordingService._merge_native_gameplay_actions(
            [{"at_ms": 25, "type": "button", "name": "fire", "state": "press"}],
            {
                "start_time_us": 1_000_000,
                "end_time_us": 1_100_000,
                "actions": [
                    {
                        "type": "3",
                        "wall_time_us": 1_020_000,
                        "yaw_delta": 2.0,
                        "pitch_delta": -1.0,
                    }
                ],
            },
            host_capture_start_wall_us=5_000_000,
        )

        look = next(action for action in merged if action["type"] == "look")
        self.assertEqual(look["at_ms"], 20)
        self.assertEqual(look["units"], "degrees")

    def test_native_world_movement_replaces_polled_keyboard_segments(self):
        merged = InputRecordingService._merge_native_gameplay_actions(
            [{"at_ms": 0, "type": "move", "duration_ms": 500, "vector": [0, 1]}],
            {
                "start_time_us": 1_000_000,
                "actions": [
                    {"type": "2", "wall_time_us": 1_010_000, "move_forward": 0.5, "move_right": -0.25},
                    {"type": "2", "wall_time_us": 1_026_000, "move_forward": 0.5, "move_right": -0.25},
                    {"type": "2", "wall_time_us": 1_042_000, "move_forward": 1.0, "move_right": 0.0},
                ],
            },
        )

        movement = [action for action in merged if action["type"] == "move"]
        self.assertEqual(len(movement), 2)
        self.assertEqual(movement[0]["at_ms"], 10)
        self.assertEqual(movement[0]["duration_ms"], 32)
        self.assertEqual(movement[0]["vector"], [-0.25, 0.5])
        self.assertFalse(movement[0]["camera_relative"])
        self.assertEqual(movement[1]["vector"], [0.0, 1.0])

    def test_native_state_track_uses_same_host_capture_clock(self):
        state_track = InputRecordingService._merge_native_state_track(
            {
                "start_time_us": 1_000_000,
                "state_samples": [
                    {
                        "wall_time_us": 1_025_000,
                        "location": {"x": 1, "y": 2, "z": 3},
                        "velocity": {"x": 4, "y": 5, "z": 6},
                        "control_yaw": 30,
                        "control_pitch": -10,
                        "camera_location": {"x": 7, "y": 8, "z": 9},
                        "camera_yaw": 31,
                        "camera_pitch": -9,
                        "camera_roll": 0,
                        "camera_fov": 80,
                        "movement_mode": 1,
                        "custom_movement_mode": 2,
                    }
                ],
            },
            host_capture_start_wall_us=1_010_000,
        )

        self.assertEqual(state_track[0]["at_ms"], 15)
        self.assertEqual(state_track[0]["location"], [1.0, 2.0, 3.0])
        self.assertEqual(state_track[0]["control_rotation"], [30.0, -10.0])
        self.assertEqual(state_track[0]["camera_rotation"], [31.0, -9.0, 0.0])
        self.assertEqual(state_track[0]["custom_movement_mode"], 2)

    def test_delete_recording_removes_saved_file_and_rejects_active_session(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = InputRecordingService(AdbService(), recording_dir=Path(temp_dir))
            saved_path = Path(temp_dir) / "saved.json"
            saved_path.write_text("{}", encoding="utf-8")

            self.assertTrue(service.delete_recording("saved"))
            self.assertFalse(saved_path.exists())

            service._sessions["active"] = RecordingSession(
                id="active",
                name="active",
                description="",
                map_name="/Game/Test",
                started_at="now",
            )
            with self.assertRaisesRegex(ValueError, "still active"):
                service.delete_recording("active")

    def test_recording_id_cannot_escape_the_recording_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = InputRecordingService(AdbService(), recording_dir=Path(temp_dir))

            with self.assertRaisesRegex(ValueError, "invalid path characters"):
                service.delete_recording("../outside")

    def test_recorder_relocks_foreground_window_when_launch_window_is_replaced(self):
        class FakeUser32:
            def GetForegroundWindow(self):
                return 22

            def IsWindow(self, hwnd):
                return hwnd == 22

            def IsWindowVisible(self, hwnd):
                return hwnd == 22

            def GetWindowThreadProcessId(self, _hwnd, pointer):
                pointer._obj.value = 123

            def GetClientRect(self, _hwnd, pointer):
                pointer._obj.right = 1600
                pointer._obj.bottom = 900
                return True

            def ClientToScreen(self, _hwnd, pointer):
                pointer._obj.x = 50
                pointer._obj.y = 80
                return True

            def GetDpiForWindow(self, _hwnd):
                return 120

            def GetSystemMetrics(self, index):
                return 2560 if index == 0 else 1440

        session = RecordingSession(
            id="session",
            name="test",
            description="",
            map_name="/Game/Test",
            started_at="now",
            process=SimpleNamespace(pid=123),
            window_handle=11,
        )
        service = InputRecordingService(AdbService())

        with patch.object(ctypes, "windll", SimpleNamespace(user32=FakeUser32())):
            viewport = service._active_viewport(session)

        self.assertEqual(session.window_handle, 22)
        self.assertEqual(viewport["width"], 1600)
        self.assertEqual(viewport["dpi"], 120)

    def test_android_renderer_combines_move_and_look_axes_on_one_timeline(self):
        service = InputRecordingService(AdbService())
        steps = [
            {"at_ms": 0, "type": "move", "vector": [0.0, 1.0], "duration_ms": 1000},
            {"at_ms": 100, "type": "look", "vector": [0.05, -0.02], "duration_ms": 200},
        ]

        commands = service._android_actions_from_steps(steps, 1920, 1080)
        joystick_commands = [command for command in commands if command[0:3] == ["input", "joystick", "motionevent"]]

        self.assertEqual(len(joystick_commands), 4)
        combined = joystick_commands[1]
        self.assertIn("Y,-1.000", combined)
        self.assertIn("Z,0.400", combined)
        self.assertIn("RZ,-0.160", combined)
        self.assertEqual(commands[-1], service._android_joystick_axes())

    def test_saved_legacy_recording_is_listed_and_previewed_after_restart(self):
        legacy = {
            "id": "persisted",
            "name": "persisted recording",
            "description": "",
            "map_name": "/Game/Test",
            "started_at": "2026-01-01T00:00:00Z",
            "saved_at": "2026-01-01T00:00:01Z",
            "events": [
                {"t": 0, "type": "key_down", "key": "W"},
                {"t": 500, "type": "key_up", "key": "W"},
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            recording_dir = Path(temp_dir)
            (recording_dir / "persisted.json").write_text(json.dumps(legacy), encoding="utf-8")
            service = InputRecordingService(AdbService(), recording_dir=recording_dir)

            recordings = service.status()
            preview = service.get_recording("persisted")

        self.assertEqual(recordings[0]["status"], "saved")
        self.assertEqual(recordings[0]["action_count"], 1)
        self.assertEqual(preview["schema_version"], 3)
        self.assertEqual(preview["actions"][0]["type"], "move")

    def test_android_replay_does_not_install_without_explicit_policy(self):
        class FakeAdb:
            adb_path = "adb"

            def is_package_installed(self, _device_id, _package_name):
                return False

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "recording.json"
            path.write_text(json.dumps(self._empty_recording()), encoding="utf-8")
            service = InputRecordingService(FakeAdb(), recording_dir=Path(temp_dir))

            with self.assertRaisesRegex(RuntimeError, "未安装"):
                service.replay_android(str(path), "device-1", "com.example.game")

    def test_android_replay_installs_only_when_selected_and_waits_for_foreground(self):
        class FakeAdb:
            adb_path = "adb"

            def __init__(self):
                self.install_calls = []
                self.launch_calls = []

            def is_package_installed(self, _device_id, _package_name):
                return False

            def install_apk(self, device_id, apk_path, replace):
                self.install_calls.append((device_id, apk_path, replace))
                return "APK installed successfully"

            def launch_app_stably(self, device_id, package_name, launch_args, project_name, timeout_seconds, attempts, stable_seconds):
                self.launch_calls.append((device_id, package_name, launch_args, project_name))
                self.timeout_seconds = timeout_seconds
                self.attempts = attempts
                self.stable_seconds = stable_seconds
                return "app ready in foreground; app stable"

            def assert_app_healthy(self, _device_id, _package_name):
                self.health_checked = True
                return "app healthy in foreground"

            def wait_for_log(self, _device_id, _package_name, pattern, _timeout_seconds, project_name):
                self.ready_pattern = pattern
                return f"matched log pattern: {pattern}"

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "recording.json"
            path.write_text(json.dumps(self._empty_recording()), encoding="utf-8")
            adb = FakeAdb()
            service = InputRecordingService(adb, recording_dir=Path(temp_dir))
            service._android_screen_size = lambda _device_id: (2400, 1080)

            summary = service.replay_android(
                str(path),
                "device-1",
                "com.example.game",
                install_policy="if_missing",
            )

        self.assertEqual(len(adb.install_calls), 1)
        self.assertFalse(adb.install_calls[0][2])
        self.assertEqual(len(adb.launch_calls), 1)
        self.assertEqual(adb.timeout_seconds, 60)
        self.assertEqual(adb.attempts, 2)
        self.assertEqual(adb.stable_seconds, 3.0)
        self.assertEqual(adb.ready_pattern, "EXPERIENCE: OnExperienceLoadComplete")
        self.assertTrue(adb.health_checked)
        self.assertIn("app ready in foreground", summary)

    @staticmethod
    def _empty_recording():
        return {
            "schema_version": 2,
            "id": "empty",
            "name": "empty",
            "description": "",
            "map_name": "/Game/Test",
            "started_at": "2026-01-01T00:00:00Z",
            "saved_at": "2026-01-01T00:00:01Z",
            "source_platform": "windows",
            "profile": "lyra_gameplay",
            "coordinate_space": "normalized_viewport",
            "viewport": {"x": 0, "y": 0, "width": 1920, "height": 1080, "dpi_scale": 1.0},
            "raw_events": [],
            "actions": [],
        }

class RecordingPreflightTests(unittest.TestCase):
    def test_android_preflight_reports_unreachable_server_as_blocker(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = InputRecordingService(AdbService(), recording_dir=Path(temp_dir))
            recording = {
                "schema_version": 3,
                "profile": "lyra_gameplay",
                "viewport": {"x": 0, "y": 0, "width": 1920, "height": 1080, "dpi_scale": 1.0},
                "actions": [{"at_ms": 0, "type": "wait", "duration_ms": 1, "enabled": True}],
                "initial_pose": {"location": {"x": 0, "y": 0, "z": 0}},
                "test_environment": {},
                "conversion_warnings": [],
            }
            device = SimpleNamespace(id="android-1", state="device")
            with (
                patch.object(service, "get_recording", return_value=recording),
                patch.object(service.bridge_compiler, "compile", return_value=([], [])),
                patch.object(service.adb_service, "list_devices", return_value=[device]),
                patch.object(service.adb_service, "is_package_installed", return_value=True),
                patch.object(service, "_android_server_address", return_value="192.168.1.76"),
                patch.object(
                    service,
                    "_assert_android_can_reach_server",
                    side_effect=RuntimeError("Android 设备无法访问 Windows 服务端地址 192.168.1.76:7777"),
                ),
            ):
                result = service.preflight(
                    "recording-1",
                    RecordingPreflightCreate(
                        target_platform="android",
                        device_id="android-1",
                        package_name="com.example.game",
                    ),
                )

        self.assertFalse(result["executable"])
        self.assertFalse(result["environment"]["server_reachable"])
        self.assertEqual(result["environment"]["server_address"], "192.168.1.76:7777")
        self.assertIn("无法访问", result["blockers"][0])


if __name__ == "__main__":
    unittest.main()
