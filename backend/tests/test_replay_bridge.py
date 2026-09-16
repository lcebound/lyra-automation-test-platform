import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from PIL import Image, ImageDraw


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import UnrealProjectConfig
from app.services.adb import AdbService
from app.services.input_recording import InputRecordingService
from app.services.replay_bridge import ReplayBridgeConnection, ReplayBridgeHub, ReplayBridgeSequenceCompiler
from app.services.replay_evidence import ReplayEvidenceRecorder
from app.services.recording_actions import ReplayAction


class ReplayBridgeCompilerTests(unittest.TestCase):
    def test_compiles_concurrent_semantic_actions_and_reports_host_actions(self):
        recording = {
            "id": "recording-1",
            "source_platform": "windows",
            "viewport": {"width": 1920, "height": 1080},
            "actions": [
                {"at_ms": 0, "type": "move", "vector": [1, 1], "duration_ms": 1000},
                {"at_ms": 100, "type": "look", "vector": [0.1, -0.2], "duration_ms": 250},
                {"at_ms": 200, "type": "button", "name": "fire", "state": "press"},
                {"at_ms": 250, "type": "button", "name": "aim", "state": "release", "duration_ms": None},
                {"at_ms": 275, "type": "button", "name": "jump", "state": "press"},
                {"at_ms": 290, "type": "button", "name": "dodge", "state": "press"},
                {"at_ms": 300, "type": "checkpoint", "name": "alive", "condition": "process_alive"},
                {"at_ms": 400, "type": "ui_tap", "position": [0.5, 0.5]},
            ],
        }

        sequence, warnings = ReplayBridgeSequenceCompiler().compile(recording)

        self.assertEqual([item["type"] for item in sequence["actions"]], ["2", "3", "5", "5", "5", "5"])
        self.assertEqual(sequence["actions"][0]["duration_sec"], 1.0)
        self.assertEqual(sequence["actions"][1]["yaw_delta"], 96.0)
        self.assertEqual(sequence["actions"][1]["pitch_delta"], 108.0)
        self.assertTrue(sequence["actions"][2]["pressed"])
        self.assertEqual(sequence["actions"][3]["duration_sec"], 0.0)
        self.assertEqual(sequence["actions"][4]["input_name"], "jump")
        self.assertEqual(sequence["actions"][5]["input_name"], "dodge")
        self.assertEqual(len(warnings), 2)

    def test_native_world_movement_stays_world_relative(self):
        sequence, warnings = ReplayBridgeSequenceCompiler().compile(
            {
                "id": "native-world-move",
                "source_platform": "windows",
                "actions": [
                    {
                        "at_ms": 0,
                        "type": "move",
                        "duration_ms": 100,
                        "vector": [-0.25, 0.5],
                        "camera_relative": False,
                    }
                ],
            }
        )

        self.assertEqual(warnings, [])
        self.assertFalse(sequence["actions"][0]["camera_relative"])
        self.assertEqual(sequence["actions"][0]["move_forward"], 0.5)
        self.assertEqual(sequence["actions"][0]["move_right"], -0.25)

    def test_legacy_camera_move_is_split_and_reprojected_by_recorded_absolute_yaw(self):
        sequence, warnings = ReplayBridgeSequenceCompiler().compile(
            {
                "id": "legacy-camera-move",
                "source_platform": "windows",
                "initial_pose": {"control_yaw": 0.0, "control_pitch": 0.0},
                "actions": [
                    {
                        "at_ms": 0,
                        "type": "move",
                        "duration_ms": 200,
                        "vector": [0.0, 1.0],
                    },
                    {
                        "at_ms": 100,
                        "type": "look",
                        "duration_ms": 0,
                        "vector": [90.0, 0.0],
                        "units": "degrees",
                    },
                ],
            }
        )

        moves = [action for action in sequence["actions"] if action["type"] == "2"]
        self.assertEqual(warnings, [])
        self.assertEqual(len(moves), 2)
        self.assertEqual([move["duration_sec"] for move in moves], [0.1, 0.1])
        self.assertFalse(any(move["camera_relative"] for move in moves))
        self.assertAlmostEqual(moves[0]["move_forward"], 1.0)
        self.assertAlmostEqual(moves[0]["move_right"], 0.0)
        self.assertAlmostEqual(moves[1]["move_forward"], 0.0, places=6)
        self.assertAlmostEqual(moves[1]["move_right"], 1.0)

    def test_look_reconstructs_same_mouse_counts_at_different_resolutions(self):
        compiler = ReplayBridgeSequenceCompiler()
        angles = []
        for width, height in ((1280, 720), (2560, 1440)):
            sequence, _ = compiler.compile(
                {
                    "id": "look",
                    "source_platform": "windows",
                    "viewport": {"width": width, "height": height},
                    "actions": [
                        {
                            "at_ms": 0,
                            "type": "look",
                            "duration_ms": 16,
                            "vector": [100 / width, 50 / height],
                        }
                    ],
                }
            )
            angles.append((sequence["actions"][0]["yaw_delta"], sequence["actions"][0]["pitch_delta"]))

        self.assertEqual(angles, [(50.0, -25.0), (50.0, -25.0)])

    def test_native_degree_look_is_not_scaled_by_resolution_or_mouse_settings(self):
        sequence, _ = ReplayBridgeSequenceCompiler().compile(
            {
                "id": "native-look",
                "source_platform": "windows",
                "viewport": {"width": 2560, "height": 1440},
                "look_input_scale": [0.1, 0.1],
                "actions": [
                    {
                        "at_ms": 10,
                        "type": "look",
                        "duration_ms": 0,
                        "vector": [2.5, -1.25],
                        "units": "degrees",
                    }
                ],
            }
        )

        self.assertEqual(sequence["actions"][0]["yaw_delta"], 2.5)
        self.assertEqual(sequence["actions"][0]["pitch_delta"], -1.25)

    def test_schema_v4_compiles_state_track_on_shared_timeline(self):
        sequence, warnings = ReplayBridgeSequenceCompiler().compile(
            {
                "schema_version": 4,
                "id": "state-track",
                "source_platform": "windows",
                "actions": [
                    {"at_ms": 250, "type": "button", "name": "fire", "state": "press"}
                ],
                "state_track": [
                    {
                        "at_ms": 100,
                        "location": [1.0, 2.0, 3.0],
                        "velocity": [4.0, 5.0, 6.0],
                        "control_rotation": [30.0, 359.3],
                        "camera_location": [7.0, 8.0, 9.0],
                        "camera_rotation": [359.0, 358.5, 0.0],
                        "camera_fov": 80.0,
                        "movement_mode": 1,
                        "custom_movement_mode": 0,
                    }
                ],
            }
        )

        self.assertEqual(warnings, [])
        self.assertEqual(sequence["schema_version"], 4)
        self.assertEqual(sequence["actions"][0]["game_time_sec"], 0.25)
        self.assertEqual(sequence["state_samples"][0]["game_time_sec"], 0.1)
        self.assertEqual(sequence["state_samples"][0]["control_yaw"], 30.0)
        self.assertAlmostEqual(sequence["state_samples"][0]["control_pitch"], -0.7)
        self.assertEqual(sequence["state_samples"][0]["camera_yaw"], -1.0)
        self.assertEqual(sequence["state_samples"][0]["camera_pitch"], -1.5)
        self.assertEqual(sequence["state_samples"][0]["location"]["y"], 2.0)
        self.assertEqual(sequence["end_time_us"], 250_000)

    def test_replay_forces_recorded_map_before_starting_actions(self):
        class FakeHub:
            def __init__(self):
                self.message = None
                self.messages = []
                self.observation_events = []

            def begin_observation_window(self, device_id, run_id):
                self.observation_events.append(("begin", device_id, run_id))
                return {"event": "observation_window_started", "run_id": run_id}

            def end_observation_window(self, device_id, run_id):
                self.observation_events.append(("end", device_id, run_id))
                return {"event": "observation_window_stopped", "run_id": run_id}

            def wait_connected(self, device_id, timeout_seconds):
                return SimpleNamespace(device_id=device_id)

            def clear_events(self, device_id):
                pass

            def send(self, device_id, message):
                self.message = message
                self.messages.append(message)

            def query_state(self, device_id, fields, timeout_seconds=5):
                return {
                    "world": {
                        "map_name": "L_Expanse",
                        "begun_play": True,
                        "streaming": {"complete": True},
                    }
                }

            def wait_for_event(self, device_id, event_names, timeout_seconds):
                if "map_ready" in event_names:
                    return {"event": "map_ready", "map": "/ShooterMaps/Maps/L_Expanse"}
                if "replay_started" in event_names:
                    return {"event": "replay_started"}
                return {"event": "replay_complete"}

            def events_since(self, device_id, marker):
                return []

        with tempfile.TemporaryDirectory() as temp_dir:
            hub = FakeHub()
            service = InputRecordingService(
                AdbService(), recording_dir=Path(temp_dir), replay_bridge_hub=hub
            )
            service._replay_via_bridge(
                {
                    "id": "recording-1",
                    "source_platform": "windows",
                    "map_name": "/ShooterMaps/Maps/L_Expanse",
                    "actions": [
                        {"at_ms": 0, "type": "button", "name": "fire", "state": "press"},
                        {"at_ms": 50, "type": "button", "name": "fire", "state": "release"},
                    ],
                },
                "windows-client",
            )

        self.assertEqual(hub.messages[0]["action"], "travel")
        self.assertEqual(hub.messages[0]["map"], "/ShooterMaps/Maps/L_Expanse")
        options = hub.message["options"]
        self.assertNotIn("open_map", options)
        self.assertEqual([event[0] for event in hub.observation_events], ["begin", "end"])

class ReplayBridgeEvidenceTests(unittest.TestCase):
    def test_replay_cleanup_preserves_inflight_observation_and_fault_events(self):
        hub = ReplayBridgeHub()
        connection = ReplayBridgeConnection("device", SimpleNamespace(), SimpleNamespace())
        hub._connections["device"] = connection
        connection.pending_events.extend([
            {"event": "replay_complete"},
            {"event": "state_snapshot", "request_id": "observer"},
            {"event": "network_fault_started", "request_id": "fault"},
        ])
        hub.clear_events("device", event_prefix="replay_")
        self.assertEqual([e["event"] for e in connection.pending_events],
                         ["state_snapshot", "network_fault_started"])

    def test_network_start_does_not_discard_other_request_receipts(self):
        hub = ReplayBridgeHub()
        connection = ReplayBridgeConnection("device", SimpleNamespace(), SimpleNamespace())
        hub._connections["device"] = connection
        connection.pending_events.append({"event": "state_snapshot", "request_id": "observer"})
        def send(device, payload, **kwargs):
            connection.pending_events.append({"event": "network_fault_started", "request_id": payload["request_id"]})
        with patch.object(hub, "send", side_effect=send):
            hub.start_network_fault("device", {"id": "fault"})
        self.assertEqual(connection.pending_events, [{"event": "state_snapshot", "request_id": "observer"}])

    def test_staged_bootstrap_resolves_to_real_windows_binary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project_root = root / "LyraStarterGame"
            package_root = project_root / "WindowsClient"
            bootstrap = package_root / "LyraClient.exe"
            real_binary = (
                package_root
                / "LyraStarterGame"
                / "Binaries"
                / "Win64"
                / "LyraClient.exe"
            )
            bootstrap.parent.mkdir(parents=True)
            real_binary.parent.mkdir(parents=True)
            bootstrap.write_bytes(b"bootstrap")
            real_binary.write_bytes(b"real-client")
            config = UnrealProjectConfig(
                name="LyraStarterGame",
                engine_root=root / "Engine",
                project_root=project_root,
                uproject_path=project_root / "LyraStarterGame.uproject",
                package_name="com.example.lyra",
                default_map="/Game/TestMap",
                android_apk=project_root / "Lyra.apk",
                windows_client_exe=bootstrap,
                windows_server_exe=project_root / "WindowsServer" / "LyraServer.exe",
            )
            service = InputRecordingService(AdbService(), config=config, recording_dir=root)

            self.assertEqual(service._resolve_packaged_executable(bootstrap), real_binary)
            with patch("app.services.input_recording.subprocess.Popen") as popen:
                service._launch_windows_game("/Game/TestMap", ["-TestArg"])

            command = popen.call_args.args[0]
            self.assertEqual(Path(command[0]), real_binary)
            self.assertEqual(command[1:], ["/Game/TestMap", "-log", "-TestArg"])
            self.assertEqual(popen.call_args.kwargs["cwd"], real_binary.parent)

    def test_windows_bridge_replay_uses_bridge_readiness_when_window_is_absent(self):
        class FakeHub:
            def __init__(self):
                self.connections = []

            def wait_connected(self, device_id, timeout_seconds):
                self.connections.append((device_id, timeout_seconds))
                return SimpleNamespace(device_id=device_id)

        class FakeProcess:
            def __init__(self, pid):
                self.pid = pid
                self.terminated = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True

        hub = FakeHub()
        service = InputRecordingService(AdbService(), replay_bridge_hub=hub)
        server = FakeProcess(101)
        client = FakeProcess(202)
        recording = {
            "id": "recording",
            "map_name": "/Game/TestMap",
            "actions": [{"at_ms": 0, "type": "button", "name": "fire", "state": "press"}],
        }

        with (
            patch.object(service, "_load_recording", return_value=recording),
            patch.object(service.bridge_compiler, "compile"),
            patch.object(service, "_start_evidence", return_value=None),
            patch.object(service, "_launch_windows_server", return_value=server),
            patch.object(service, "_launch_windows_game", return_value=client),
            patch.object(service, "_wait_for_process_window", return_value=None),
            patch.object(
                service,
                "_prepare_network_test",
                return_value={"event": "network_ready", "detail": "ready"},
            ),
            patch.object(service, "_replay_via_bridge", return_value="bridge replay completed"),
        ):
            summary, samples = service.replay_windows(
                "ignored.json", execution_mode="replay_bridge", run_id="run-1"
            )

        self.assertEqual(summary, "bridge replay completed; checkpoints=0")
        self.assertEqual(samples, [])
        self.assertEqual(
            [device_id for device_id, _ in hub.connections],
            ["windows-server-run-1", "windows-client-run-1"],
        )
        self.assertTrue(client.terminated)
        self.assertTrue(server.terminated)

    def test_network_prepare_only_requires_game_phase_when_recording_declares_it(self):
        class FakeHub:
            def __init__(self):
                self.options = []

            def prepare_test_environment(self, _device_id, options):
                self.options.append(options)
                return {"event": "test_ready", "detail": "ready"}

        hub = FakeHub()
        service = InputRecordingService(AdbService(), replay_bridge_hub=hub)
        with patch("app.services.input_recording.time.sleep"):
            service._prepare_network_test("server", {})
            service._prepare_network_test(
                "server",
                {"test_environment": {"required_game_phase": "ShooterGame.GamePhase.Playing"}},
            )

        self.assertNotIn("required_game_phase", hub.options[0])
        self.assertEqual(
            hub.options[1]["required_game_phase"],
            "ShooterGame.GamePhase.Playing",
        )

    def test_optional_trace_artifact_does_not_fail_successful_replay(self):
        class FakeHub:
            def begin_observation_window(self, _device_id, _run_id):
                return {"event": "observation_window_started"}

            def end_observation_window(self, _device_id, _run_id):
                return {
                    "event": "observation_window_stopped",
                    "trace_file": "missing.utrace",
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            run_dir = Path(temp_dir) / "run"
            run_dir.mkdir()
            service = InputRecordingService(
                AdbService(), recording_dir=Path(temp_dir), replay_bridge_hub=FakeHub()
            )
            with (
                patch.object(service, "_replay_bridge_segment", return_value="replay completed"),
                patch.object(
                    service,
                    "_collect_observation_trace",
                    side_effect=RuntimeError("trace missing"),
                ),
            ):
                result = service._replay_via_bridge(
                    {
                        "id": "recording",
                        "actions": [
                            {"at_ms": 0, "type": "button", "name": "fire", "state": "press"}
                        ],
                    },
                    "windows-client",
                    run_dir=run_dir,
                    open_map=False,
                    target_platform="windows",
                    require_trace_artifact=False,
                )

            self.assertEqual(result, "replay completed")
            timeline = json.loads((run_dir / "actual_timeline.json").read_text(encoding="utf-8"))
            self.assertIn(
                "observation_window_cleanup_failed",
                [event.get("event") for event in timeline["events"]],
            )

    def test_observation_window_is_stopped_when_replay_fails(self):
        class FailingHub:
            def __init__(self):
                self.calls = []

            def begin_observation_window(self, device_id, run_id):
                self.calls.append("begin")
                return {"event": "observation_window_started"}

            def end_observation_window(self, device_id, run_id):
                self.calls.append("end")
                return {"event": "observation_window_stopped"}

            def wait_connected(self, device_id, timeout_seconds):
                return SimpleNamespace(device_id=device_id)

            def clear_events(self, device_id):
                pass

            def send(self, device_id, message):
                pass

            def wait_for_event(self, device_id, event_names, timeout_seconds):
                return {"event": "replay_failed", "detail": "intentional"}

        with tempfile.TemporaryDirectory() as temp_dir:
            hub = FailingHub()
            service = InputRecordingService(
                AdbService(), recording_dir=Path(temp_dir), replay_bridge_hub=hub
            )
            with self.assertRaisesRegex(RuntimeError, "intentional"):
                service._replay_via_bridge(
                    {
                        "id": "failure",
                        "actions": [
                            {"at_ms": 0, "type": "button", "name": "fire", "state": "press"}
                        ],
                    },
                    "windows-client",
                    open_map=False,
                    target_platform="windows",
                )

        self.assertEqual(hub.calls, ["begin", "end"])

    def test_windows_trace_is_copied_into_run_artifacts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.utrace"
            source.write_bytes(b"trace-data")
            run_dir = root / "run"
            run_dir.mkdir()
            service = InputRecordingService(AdbService(), recording_dir=root)

            artifact = service._collect_observation_trace(
                {"trace_file": str(source)}, "windows", "windows-client", run_dir
            )

            self.assertEqual(artifact.read_bytes(), b"trace-data")

    def test_windows_packaged_trace_path_is_resolved_from_saved_suffix(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project_root = root / "Project" / "LyraStarterGame"
            engine_root = root / "UnrealEngine-release"
            source = (
                r"..\..\..\..\UnrealEngine-release\..\Project\LyraStarterGame\Saved"
                r"\AutomationPlatformReports\ReplayBridge\run-1\Trace\action_window.utrace"
            )
            packaged_trace = (
                project_root
                / "Saved"
                / "Cooked"
                / "Windows"
                / "LyraStarterGame"
                / "Saved"
                / "AutomationPlatformReports"
                / "ReplayBridge"
                / "run-1"
                / "Trace"
                / "action_window.utrace"
            )
            packaged_trace.parent.mkdir(parents=True)
            packaged_trace.write_bytes(b"packaged-trace")
            config = UnrealProjectConfig(
                name="LyraStarterGame",
                engine_root=engine_root,
                project_root=project_root,
                uproject_path=project_root / "LyraStarterGame.uproject",
                package_name="com.example.lyra",
                default_map="/Game/TestMap",
                android_apk=project_root / "Binaries" / "Android" / "Lyra.apk",
                windows_client_exe=project_root / "Binaries" / "Win64" / "LyraGame.exe",
                windows_server_exe=project_root / "Binaries" / "Win64" / "LyraServer.exe",
            )
            run_dir = root / "run"
            run_dir.mkdir()
            service = InputRecordingService(AdbService(), config=config, recording_dir=root)

            artifact = service._collect_observation_trace(
                {"trace_file": source}, "windows", "windows-client", run_dir
            )

            self.assertEqual(artifact.read_bytes(), b"packaged-trace")

    def test_windows_client_package_trace_path_is_resolved_from_saved_suffix(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project_root = root / "Project" / "LyraStarterGame"
            saved_suffix = (
                Path("Saved")
                / "AutomationPlatformReports"
                / "ReplayBridge"
                / "run-1"
                / "Trace"
                / "action_window.utrace"
            )
            packaged_trace = (
                project_root / "WindowsClient" / "LyraStarterGame" / saved_suffix
            )
            packaged_trace.parent.mkdir(parents=True)
            packaged_trace.write_bytes(b"windows-client-trace")
            config = UnrealProjectConfig(
                name="LyraStarterGame",
                engine_root=root / "UnrealEngine-release",
                project_root=project_root,
                uproject_path=project_root / "LyraStarterGame.uproject",
                package_name="com.example.lyra",
                default_map="/Game/TestMap",
                android_apk=project_root / "Binaries" / "Android" / "Lyra.apk",
                windows_client_exe=project_root / "Binaries" / "Win64" / "LyraGame.exe",
                windows_server_exe=project_root / "Binaries" / "Win64" / "LyraServer.exe",
            )
            run_dir = root / "run"
            run_dir.mkdir()
            service = InputRecordingService(AdbService(), config=config, recording_dir=root)

            artifact = service._collect_observation_trace(
                {
                    "trace_file": (
                        "../../../LyraStarterGame/"
                        + saved_suffix.as_posix()
                    )
                },
                "windows",
                "windows-client",
                run_dir,
            )

            self.assertEqual(artifact.read_bytes(), b"windows-client-trace")

    def test_android_trace_is_pulled_into_run_artifacts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            run_dir = root / "run"
            run_dir.mkdir()
            adb = AdbService()
            adb.adb_path = Path("adb")
            service = InputRecordingService(adb, recording_dir=root)

            def fake_run(command, **kwargs):
                Path(command[-1]).write_bytes(b"android-trace")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch("app.services.input_recording.subprocess.run", side_effect=fake_run):
                artifact = service._collect_observation_trace(
                    {"trace_file": "/sdcard/action_window.utrace"},
                    "android", "serial-1", run_dir,
                )

            self.assertEqual(artifact.read_bytes(), b"android-trace")

    def test_android_saved_relative_trace_is_resolved_inside_app_sandbox(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            run_dir = root / "run"
            run_dir.mkdir()
            adb = AdbService()
            adb.adb_path = Path("adb")
            service = InputRecordingService(adb, recording_dir=root)
            commands = []

            def fake_run(command, **kwargs):
                commands.append(command)
                if str(command[-2]).startswith("/sdcard/Android/data/"):
                    Path(command[-1]).write_bytes(b"sandbox-trace")
                    return SimpleNamespace(returncode=0, stdout="pulled", stderr="")
                return SimpleNamespace(returncode=1, stdout="", stderr="not found")

            with patch("app.services.input_recording.subprocess.run", side_effect=fake_run):
                artifact = service._collect_observation_trace(
                    {
                        "trace_file": "../../../LyraStarterGame/Saved/AutomationPlatformReports/"
                        "ReplayBridge/run-1/Trace/action_window.utrace"
                    },
                    "android",
                    "serial-1",
                    run_dir,
                )

            self.assertEqual(artifact.read_bytes(), b"sandbox-trace")
            self.assertIn(
                "/sdcard/Android/data/com.YourCompany.LyraStarterGame/files/UnrealGame/"
                "LyraStarterGame/LyraStarterGame/Saved/AutomationPlatformReports/"
                "ReplayBridge/run-1/Trace/action_window.utrace",
                [str(command[-2]) for command in commands],
            )

    def test_actor_checkpoint_rejects_an_unbounded_selector(self):
        with self.assertRaisesRegex(ValueError, "actor_tag, class_name, or name"):
            ReplayAction.model_validate({
                "at_ms": 0,
                "type": "checkpoint",
                "name": "actor",
                "condition": "assert_actor_exists",
                "selector": {},
            })

    def test_game_state_checkpoint_records_observation_instead_of_fixed_wait(self):
        class StateHub:
            def query_state(self, device_id, fields, timeout_seconds=5):
                return {"player": {"spawned": True}}

        with tempfile.TemporaryDirectory() as temp_dir:
            service = InputRecordingService(
                AdbService(), recording_dir=Path(temp_dir), replay_bridge_hub=StateHub()
            )
            event = service._evaluate_checkpoint(
                {
                    "name": "player_ready",
                    "condition": "player_spawned",
                    "expected": True,
                    "timeout_ms": 1000,
                    "poll_interval_ms": 50,
                },
                "windows",
                "windows-client",
                "",
            )

        self.assertTrue(event["passed"])
        self.assertIs(event["last_observed"], True)
        self.assertEqual(event["poll_count"], 1)

    def test_visual_checkpoint_waits_for_stable_roi_and_keeps_sample_sequence(self):
        class ScreenshotAdb(AdbService):
            def __init__(self):
                super().__init__()
                self.frame = 0

            def capture_screenshot(self, _device_id, destination):
                self.frame += 1
                image = Image.new("RGB", (64, 64), "white")
                # The world region changes, while the declared HUD ROI remains stable.
                ImageDraw.Draw(image).rectangle((0, 32, 63, 63), fill="red" if self.frame % 2 else "blue")
                image.save(destination)

        with tempfile.TemporaryDirectory() as temp_dir:
            service = InputRecordingService(ScreenshotAdb(), recording_dir=Path(temp_dir))
            run_dir = service.evidence.start("run-stable", {"id": "rec", "actions": []}, "android", "device", {})
            event = service._evaluate_checkpoint(
                {
                    "name": "hud_ready",
                    "condition": "always",
                    "visual_inspection": {
                        "enabled": True,
                        "detector": "rules",
                        "stability_mode": "roi",
                        "roi": {"x": 0, "y": 0, "width": 1, "height": 0.5},
                        "stability_timeout_ms": 1000,
                        "stability_poll_interval_ms": 100,
                        "stable_pairs_required": 2,
                    },
                },
                "android",
                "device",
                "package",
                run_dir=run_dir,
            )

            self.assertTrue(event["visual_stability"]["verified"])
            self.assertEqual(event["visual_stability"]["sample_count"], 3)
            self.assertEqual(len(list(Path(event["visual_stability"]["sequence_directory"]).glob("*.png"))), 3)
            self.assertTrue(Path(event["screenshot"]).exists())

    def test_ammo_checkpoint_reads_real_magazine_value(self):
        class StateHub:
            def query_state(self, device_id, fields, timeout_seconds=5):
                self.fields = fields
                return {
                    "player": {
                        "ammo": 0,
                        "ammo_available": True,
                        "magazine_size": 30,
                        "spare_ammo": 90,
                    }
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            hub = StateHub()
            service = InputRecordingService(
                AdbService(), recording_dir=Path(temp_dir), replay_bridge_hub=hub
            )
            event = service._evaluate_checkpoint(
                {
                    "name": "magazine_empty",
                    "condition": "ammo",
                    "operator": "equals",
                    "expected": 0,
                    "timeout_ms": 1000,
                    "poll_interval_ms": 50,
                },
                "windows",
                "windows-client",
                "",
            )

        self.assertEqual(hub.fields, ["player.ammo"])
        self.assertTrue(event["passed"])
        self.assertEqual(event["last_observed"], 0)
        self.assertEqual(event["detail"], "player.ammo=0")

    def test_hub_retains_consumed_step_history(self):
        hub = ReplayBridgeHub()
        connection = ReplayBridgeConnection("device", SimpleNamespace(), SimpleNamespace())
        hub._connections["device"] = connection
        marker = time.time()
        hub.ingest(connection, json.dumps({"event": "replay_step", "action_index": 4}))
        consumed = hub.wait_for_event("device", {"replay_step"}, 0.1)

        self.assertEqual(consumed["action_index"], 4)
        self.assertEqual(hub.events_since("device", marker)[0]["event"], "replay_step")

    def test_hub_reports_disconnect_instead_of_waiting_for_timeout(self):
        hub = ReplayBridgeHub()
        connection = ReplayBridgeConnection("device", SimpleNamespace(), SimpleNamespace())
        hub._connections["device"] = connection

        hub.detach(connection)

        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            hub.wait_for_event("device", {"replay_complete"}, 1.0)
        self.assertEqual(connection.history[-1]["event"], "bridge_disconnected")

    def test_request_scoped_wait_does_not_consume_another_request_event(self):
        hub = ReplayBridgeHub()
        connection = ReplayBridgeConnection("device", SimpleNamespace(), SimpleNamespace())
        hub._connections["device"] = connection
        hub.ingest(connection, json.dumps({
            "event": "state_snapshot", "request_id": "request-b", "state": {"value": 2}
        }))
        hub.ingest(connection, json.dumps({
            "event": "state_snapshot", "request_id": "request-a", "state": {"value": 1}
        }))

        event_a = hub.wait_for_event(
            "device", {"state_snapshot"}, 0.1, request_id="request-a"
        )
        event_b = hub.wait_for_event(
            "device", {"state_snapshot"}, 0.1, request_id="request-b"
        )

        self.assertEqual(event_a["state"]["value"], 1)
        self.assertEqual(event_b["state"]["value"], 2)

    def test_extended_replay_state_checkpoints(self):
        class StateHub:
            def query_state(self, device_id, fields, timeout_seconds=5, selectors=None):
                if selectors:
                    self.selectors = selectors
                return {
                    "world": {
                        "map_name": "UEDPIE_0_L_ShooterGym",
                        "begun_play": True,
                        "streaming": {"complete": True},
                    },
                    "player": {"ready": True, "weapon_equipped": True},
                    "actors": {"matched_count": 1},
                    "diagnostics": {
                        "critical_log_count": 0,
                        "observation_window_active": True,
                    },
                }

        cases = [
            ({"condition": "wait_until_player_spawned"}, True),
            ({"condition": "assert_map_loaded", "expected": "/Game/Maps/B_ShooterGym"}, True),
            ({"condition": "assert_weapon_equipped"}, True),
            ({"condition": "wait_until_streaming_complete"}, True),
            ({"condition": "assert_actor_exists", "selector": {"actor_tag": "Test.Target"}}, 1),
            ({"condition": "assert_no_fatal_log"}, 0),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            hub = StateHub()
            service = InputRecordingService(
                AdbService(), recording_dir=Path(temp_dir), replay_bridge_hub=hub
            )
            events = []
            for checkpoint, expected_observed in cases:
                event = service._evaluate_checkpoint(
                    {"name": checkpoint["condition"], "timeout_ms": 100, **checkpoint},
                    "windows", "windows-client", "",
                )
                events.append(event)
                self.assertEqual(event["last_observed"], expected_observed)

        self.assertTrue(all(event["passed"] for event in events))
        self.assertEqual(hub.selectors, [{"kind": "actor_exists", "actor_tag": "Test.Target"}])

    def test_evidence_writes_plan_timeline_and_result_atomically(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            recorder = ReplayEvidenceRecorder(Path(temp_dir))
            run_dir = recorder.start("run-1", {"id": "rec", "actions": []}, "windows", "local", {})
            recorder.append(run_dir, {"event": "replay_step", "action_index": 0})
            recorder.finish(run_dir, "passed", "done", {"dpi": 96})

            timeline = json.loads((run_dir / "actual_timeline.json").read_text(encoding="utf-8"))
            result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))

        self.assertEqual(timeline["events"][0]["event"], "replay_step")
        self.assertEqual(result["status"], "passed")
        self.assertFalse(list(Path(temp_dir).glob("*.tmp")))

    def test_windows_process_checkpoint_is_enforced_and_logged(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = InputRecordingService(AdbService(), recording_dir=Path(temp_dir))
            run_dir = service.evidence.start("run", {"id": "rec", "actions": []}, "windows", "local", {})
            recording = {
                "actions": [
                    {"type": "checkpoint", "name": "game alive", "condition": "process_alive", "enabled": True}
                ]
            }
            process = SimpleNamespace(poll=lambda: None)

            count = service._evaluate_checkpoints(
                recording, "windows", "windows-client", "", process=process, run_dir=run_dir
            )
            timeline = json.loads((run_dir / "actual_timeline.json").read_text(encoding="utf-8"))

        self.assertEqual(count, 1)
        self.assertTrue(timeline["events"][0]["passed"])


if __name__ == "__main__":
    unittest.main()
