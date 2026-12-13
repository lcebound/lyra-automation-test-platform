from __future__ import annotations

import ctypes
import ctypes.wintypes
import ipaddress
import json
import math
import re
import shutil
import socket
import statistics
from app.services.device_access import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, Field
from PIL import Image, ImageChops, ImageStat

from app.config import UnrealProjectConfig, get_unreal_project_config
from app.runtime_network import configured_replay_bridge_port, replay_bridge_ws_url
from app.services.adb import AdbService
from app.services.recording_actions import (
    InputActionCompiler,
    RecordingDocument,
    RecordingProfile,
    ReplayAction,
    ViewportInfo,
)
from app.services.replay_bridge import ReplayBridgeHub, ReplayBridgeSequenceCompiler
from app.services.replay_evidence import ReplayEvidenceRecorder


AndroidInstallPolicy = Literal["never", "if_missing", "replace"]
ReplayExecutionMode = Literal["replay_bridge", "compatibility"]


ULONG_PTR = ctypes.wintypes.WPARAM


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.wintypes.LONG),
        ("dy", ctypes.wintypes.LONG),
        ("mouseData", ctypes.wintypes.DWORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.wintypes.WORD),
        ("wScan", ctypes.wintypes.WORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.wintypes.DWORD),
        ("wParamL", ctypes.wintypes.WORD),
        ("wParamH", ctypes.wintypes.WORD),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = [("type", ctypes.wintypes.DWORD), ("union", INPUTUNION)]


class RecordingStartCreate(BaseModel):
    name: str = Field(default="Recorded Lyra Flow", min_length=1)
    description: str = "Windows recorded input flow. Windows replays raw input; Android translates it to touch controls."
    map_name: str | None = None
    launch_game: bool = True
    profile: RecordingProfile = "lyra_gameplay"
    bot_count: int | None = Field(default=None, ge=0, le=128)


class RecordingStopCreate(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    description: str | None = None


class RecordingTimelineUpdate(BaseModel):
    actions: list[ReplayAction]


class RecordingRecompileCreate(BaseModel):
    profile: RecordingProfile | None = None


class RecordingPreflightCreate(BaseModel):
    target_platform: Literal["windows", "android"]
    device_id: str | None = None
    package_name: str | None = None
    execution_mode: ReplayExecutionMode = "replay_bridge"


@dataclass
class RecordingSession:
    id: str
    name: str
    description: str
    map_name: str
    started_at: str
    profile: RecordingProfile = "lyra_gameplay"
    look_input_scale: list[float] = field(default_factory=lambda: [0.5, 0.5])
    viewport: dict = field(
        default_factory=lambda: {
            "x": 0,
            "y": 0,
            "width": 1,
            "height": 1,
            "dpi_scale": 1.0,
            "dpi": 96,
            "screen_width": 1,
            "screen_height": 1,
            "orientation": "landscape",
        }
    )
    window_handle: int | None = None
    status: str = "recording"
    events: list[dict] = field(default_factory=list)
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    process: subprocess.Popen | None = None
    server_process: subprocess.Popen | None = None
    native_device_id: str = ""
    server_device_id: str = ""
    native_recording_started: bool = False
    native_sequence: dict | None = None
    native_error: str = ""
    host_capture_start_wall_us: int = 0
    requested_bot_count: int | None = None
    actual_bot_count: int | None = None


class InputRecordingService:
    KEY_CODES = {
        "W": 0x57,
        "A": 0x41,
        "S": 0x53,
        "D": 0x44,
        "Q": 0x51,
        "E": 0x45,
        "R": 0x52,
        "F": 0x46,
        "SPACE": 0x20,
        "SHIFT": 0x10,
        "CTRL": 0x11,
        "ESC": 0x1B,
        "1": 0x31,
        "2": 0x32,
        "3": 0x33,
        "4": 0x34,
        "5": 0x35,
    }

    def __init__(
        self,
        adb_service: AdbService,
        config: UnrealProjectConfig | None = None,
        recording_dir: Path | None = None,
        evidence_root: Path | None = None,
        replay_bridge_hub: ReplayBridgeHub | None = None,
    ) -> None:
        self.adb_service = adb_service
        self.config = config or get_unreal_project_config()
        self.recording_dir = recording_dir or Path(__file__).resolve().parents[3] / "data" / "recordings"
        self.recording_dir.mkdir(parents=True, exist_ok=True)
        self._sessions: dict[str, RecordingSession] = {}
        self._lock = threading.Lock()
        self.action_compiler = InputActionCompiler()
        self.replay_bridge_hub = replay_bridge_hub
        self.backend_port = configured_replay_bridge_port()
        self.replay_bridge_ws_url = replay_bridge_ws_url()
        self.bridge_compiler = ReplayBridgeSequenceCompiler()
        self.evidence = ReplayEvidenceRecorder(
            evidence_root or Path(__file__).resolve().parents[3] / "data" / "replay_runs"
        )
        self._evidence_dirs: dict[str, Path] = {}

    def shutdown(self):
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            session.stop_event.set()
        for session in sessions:
            if session.thread:
                session.thread.join(timeout=3)
            self._stop_owned_processes(session)
            if session.status == "recording":
                session.status = "interrupted"

    @staticmethod
    def _stop_owned_processes(session):
        for process in (session.process, session.server_process):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)

    def start(self, payload: RecordingStartCreate) -> dict:
        session_id = str(uuid.uuid4())
        map_name = payload.map_name or self.config.default_map
        session = RecordingSession(
            id=session_id,
            name=payload.name,
            description=payload.description,
            map_name=map_name,
            started_at=self._now(),
            profile=payload.profile,
            look_input_scale=self._windows_mouse_capture_scale(),
            native_device_id=f"recording-client-{session_id}",
            server_device_id=f"recording-server-{session_id}",
            requested_bot_count=payload.bot_count,
        )
        if payload.launch_game:
            try:
                session.server_process = self._launch_windows_server(
                    map_name,
                    session.server_device_id,
                    bot_count=payload.bot_count,
                    seed=1001,
                )
                if self.replay_bridge_hub:
                    self.replay_bridge_hub.wait_connected(session.server_device_id, timeout_seconds=60)
                session.process = self._launch_windows_game(
                    "127.0.0.1:7777",
                    [
                        f"-ReplayBridgeDeviceId={session.native_device_id}",
                        f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                        "-HttpNoProxy=127.0.0.1,localhost",
                    ],
                )
            except Exception:
                if session.process and session.process.poll() is None:
                    session.process.terminate()
                if session.server_process and session.server_process.poll() is None:
                    session.server_process.terminate()
                raise
        session.thread = threading.Thread(target=self._record_loop, args=(session,), daemon=True)
        with self._lock:
            self._sessions[session_id] = session
        session.thread.start()
        return self._session_view(session)

    def stop(self, session_id: str, payload: RecordingStopCreate) -> dict:
        try:
            session = self._get_session(session_id)
        except KeyError:
            data = self.get_recording(session_id)
            return self._saved_recording_view(data, self.recording_path(session_id))
        if session.status != "recording":
            return self._session_view(session)
        if payload.name:
            session.name = payload.name
        if payload.description is not None:
            session.description = payload.description
        session.stop_event.set()
        if session.thread:
            session.thread.join(timeout=3)
            if session.thread.is_alive():
                raise ValueError("Recording capture is still stopping; retry after it exits")
        if session.profile == "lyra_gameplay" and not session.native_recording_started:
            self._stop_owned_processes(session)
            session.status = "failed"
            detail = session.native_error or "server, pawn, and game-native recorder were not ready"
            raise ValueError(f"Recording was not ready and was not saved: {detail}")
        if session.profile == "lyra_gameplay" and session.actual_bot_count is None:
            self._stop_owned_processes(session)
            session.status = "failed"
            raise ValueError("Recording environment did not report the actual bot count and was not saved")
        if session.native_recording_started and self.replay_bridge_hub and session.native_sequence is None:
            try:
                self.replay_bridge_hub.send(session.native_device_id, {"action": "stop_record"})
                native_event = self.replay_bridge_hub.wait_for_event(
                    session.native_device_id, {"native_recording"}, timeout_seconds=15
                )
                session.native_sequence = json.loads(native_event["sequence_json"])
            except Exception as exc:
                session.native_error = str(exc)
        self._stop_owned_processes(session)
        path = self.recording_path(session.id)
        profile_config = self.action_compiler.load_profile(session.profile)
        actions, conversion_warnings = self.action_compiler.compile_with_diagnostics(session.events, session.profile)
        initial_pose = None
        state_track: list[dict] = []
        if session.native_sequence:
            actions = self._merge_native_gameplay_actions(
                actions,
                session.native_sequence,
                session.host_capture_start_wall_us,
            )
            state_track = self._merge_native_state_track(
                session.native_sequence,
                session.host_capture_start_wall_us,
            )
            if session.native_sequence.get("has_initial_pose"):
                initial_pose = {
                    "location": session.native_sequence.get("initial_location") or {},
                    "control_yaw": float(session.native_sequence.get("initial_control_yaw", 0.0)),
                    "control_pitch": float(session.native_sequence.get("initial_control_pitch", 0.0)),
                }
        elif session.native_error:
            conversion_warnings.append(f"game-native recording unavailable: {session.native_error}")
        if not actions:
            session.status = "failed"
            raise ValueError("Recording contains no executable gameplay actions and was not saved")
        data = RecordingDocument(
            schema_version=4 if state_track else 3,
            id=session.id,
            name=session.name,
            description=session.description,
            map_name=session.map_name,
            started_at=session.started_at,
            saved_at=self._now(),
            source_platform="windows",
            profile=session.profile,
            profile_version=profile_config.version,
            coordinate_space="normalized_viewport",
            viewport=ViewportInfo.model_validate(session.viewport),
            look_input_scale=session.look_input_scale,
            initial_pose=initial_pose,
            test_environment={
                "seed": 1001,
                "bot_count": int(session.actual_bot_count or 0),
                "bot_count_source": "map_default" if session.requested_bot_count is None else "explicit",
                "team_id": 1,
                "refill_ammo": True,
                "required_game_phase": "ShooterGame.GamePhase.Playing",
            },
            raw_events=session.events,
            actions=actions,
            state_track=state_track,
            conversion_warnings=conversion_warnings,
        ).model_dump(mode="json")
        self._atomic_write_recording(path, data)
        session.status = "saved"
        view = self._session_view(session)
        view["action_count"] = len(actions)
        view["state_sample_count"] = len(state_track)
        view["path"] = str(path)
        view["case_id"] = self.case_id(session.id)
        # Saved history lives on disk. Do not retain every raw event and native
        # sequence, or recompile those arrays on every subsequent status poll.
        with self._lock:
            self._sessions.pop(session.id, None)
        return view

    def status(self) -> list[dict]:
        with self._lock:
            sessions = {session.id: self._session_view(session) for session in self._sessions.values()}
        for path in self.recording_dir.glob("*.json"):
            if path.stem in sessions:
                continue
            try:
                data = self._load_recording(str(path))
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            sessions[path.stem] = self._saved_recording_view(data, path)
        return sorted(sessions.values(), key=lambda item: item.get("started_at", ""))

    def get_recording(self, recording_id: str) -> dict:
        path = self.recording_path(recording_id)
        if not path.exists():
            raise KeyError(recording_id)
        data = self._load_recording(str(path))
        data["path"] = str(path)
        data["event_count"] = len(data["raw_events"])
        data["action_count"] = len(data["actions"])
        return data

    def delete_recording(self, recording_id: str) -> bool:
        with self._lock:
            session = self._sessions.get(recording_id)
            if session and session.status == "recording":
                raise ValueError("Recording is still active and cannot be deleted")
            self._sessions.pop(recording_id, None)
        path = self.recording_path(recording_id)
        existed = path.exists()
        path.unlink(missing_ok=True)
        return existed or session is not None

    def list_profiles(self) -> list[dict]:
        return self.action_compiler.list_profiles()

    def update_timeline(self, recording_id: str, payload: RecordingTimelineUpdate) -> dict:
        path = self.recording_path(recording_id)
        if not path.exists():
            raise KeyError(recording_id)
        data = self._load_recording(str(path))
        actions = [action.model_dump(mode="json", exclude_none=True, exclude_defaults=True) for action in payload.actions]
        actions.sort(key=lambda action: int(action.get("at_ms", 0)))
        data["actions"] = actions
        data["modified_at"] = self._now()
        validated = RecordingDocument.model_validate(data).model_dump(mode="json")
        self._atomic_write_recording(path, validated)
        return self.get_recording(recording_id)

    def recompile(self, recording_id: str, payload: RecordingRecompileCreate) -> dict:
        path = self.recording_path(recording_id)
        if not path.exists():
            raise KeyError(recording_id)
        data = self._load_recording(str(path))
        profile_id = payload.profile or data["profile"]
        profile = self.action_compiler.load_profile(profile_id)
        actions, warnings = self.action_compiler.compile_with_diagnostics(data["raw_events"], profile_id)
        native_actions = [
            action
            for action in data.get("actions", [])
            if (
                action.get("type") == "look"
                and action.get("units") == "degrees"
            )
            or (
                action.get("type") == "move"
                and action.get("camera_relative") is False
            )
        ]
        raw_timeline_end_ms = max(
            (int(event.get("t", 0)) for event in data.get("raw_events", [])),
            default=0,
        )
        native_timeline_end_ms = max(
            (int(action.get("at_ms", 0)) for action in native_actions),
            default=0,
        )
        if native_actions and raw_timeline_end_ms > 1000 and native_timeline_end_ms == 0:
            # Native look is measured in UE control-rotation degrees and native
            # movement is sampled in world space. Host mouse/WASD events are not
            # an equivalent fallback (cursor clipping, sensitivity and changing
            # camera orientation make the conversion lossy). Refuse to overwrite
            # the recording instead of silently creating a replay with amplified
            # look and a different movement path.
            raise ValueError(
                "Native movement/look timeline is collapsed at 0ms and cannot be safely "
                "recompiled from host input; create a new recording"
            )
        if native_actions:
            replaced_types = {action["type"] for action in native_actions}
            actions = [action for action in actions if action.get("type") not in replaced_types]
            actions.extend(native_actions)
            actions.sort(key=lambda action: (int(action.get("at_ms", 0)), InputActionCompiler._priority(action["type"])))
        data.update(
            {
                "profile": profile_id,
                "profile_version": profile.version,
                "actions": actions,
                "conversion_warnings": warnings,
                "modified_at": self._now(),
            }
        )
        validated = RecordingDocument.model_validate(data).model_dump(mode="json")
        self._atomic_write_recording(path, validated)
        return self.get_recording(recording_id)

    def preflight(self, recording_id: str, payload: RecordingPreflightCreate) -> dict:
        recording = self.get_recording(recording_id)
        blockers: list[str] = []
        warnings = list(recording.get("conversion_warnings", []))
        enabled_actions = [action for action in recording["actions"] if action.get("enabled", True)]
        if not enabled_actions:
            blockers.append("时间轴没有启用的动作")
        if payload.execution_mode == "replay_bridge":
            try:
                _sequence, bridge_warnings = self.bridge_compiler.compile(recording)
                warnings.extend(bridge_warnings)
            except ValueError as exc:
                blockers.append(str(exc))

        environment: dict = {
            "schema_version": recording["schema_version"],
            "profile": recording["profile"],
            "action_count": len(enabled_actions),
            "viewport": recording["viewport"],
            "execution_mode": payload.execution_mode,
            "server_build": str(self.config.windows_server_exe),
            "server_build_exists": self.config.windows_server_exe.exists(),
            "initial_pose": recording.get("initial_pose"),
            "test_environment": recording.get("test_environment"),
        }
        if payload.execution_mode == "replay_bridge" and not self.config.windows_server_exe.exists():
            blockers.append(f"Windows Server build does not exist: {self.config.windows_server_exe}")
        if payload.execution_mode == "replay_bridge" and not recording.get("initial_pose"):
            warnings.append("Legacy recording has no game-native initial pose; spawn restoration will be unavailable")
        if payload.target_platform == "windows":
            environment["build"] = str(self.config.windows_client_exe)
            environment["build_exists"] = self.config.windows_client_exe.exists()
            if not self.config.windows_client_exe.exists():
                blockers.append(f"Windows 构建不存在：{self.config.windows_client_exe}")
            environment["bridge_connected"] = any(
                item["device_id"] == "windows-client"
                for item in (self.replay_bridge_hub.connected_devices() if self.replay_bridge_hub else [])
            )
        else:
            device_id = payload.device_id or ""
            package_name = payload.package_name or self.config.package_name
            devices = {device.id: device for device in self.adb_service.list_devices()}
            device = devices.get(device_id)
            environment.update(
                {
                    "device_id": device_id,
                    "device_state": device.state if device else "missing",
                    "package_name": package_name,
                    "package_installed": bool(device and self.adb_service.is_package_installed(device_id, package_name)),
                    "apk": str(self.config.android_apk),
                    "apk_exists": self.config.android_apk.exists(),
                }
            )
            if not device or device.state != "device":
                blockers.append(f"Android 设备不可用：{device_id or '未选择'}")
            elif not environment["package_installed"]:
                warnings.append("目标应用尚未安装，运行时需要选择安装策略")
            if (
                payload.execution_mode == "replay_bridge"
                and device
                and device.state == "device"
                and self.config.windows_server_exe.exists()
            ):
                server_address = self._android_server_address(device_id)
                environment["server_address"] = f"{server_address}:7777"
                try:
                    self._assert_android_can_reach_server(device_id, server_address)
                    environment["server_reachable"] = True
                except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                    environment["server_reachable"] = False
                    blockers.append(str(exc))
        return {
            "recording_id": recording_id,
            "target_platform": payload.target_platform,
            "executable": not blockers,
            "blockers": blockers,
            "warnings": list(dict.fromkeys(warnings)),
            "environment": environment,
        }

    def recording_path(self, recording_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", recording_id) or recording_id in {".", ".."}:
            raise ValueError("recording_id contains invalid path characters")
        return self.recording_dir / f"{recording_id}.json"

    def case_id(self, recording_id: str) -> str:
        return f"recorded.{recording_id}"

    def replay_windows(
        self,
        recording_path: str,
        performance_callback: Callable[[], list] | None = None,
        execution_mode: ReplayExecutionMode = "compatibility",
        run_id: str | None = None,
        require_trace_artifact: bool = True,
        scene_layer_experiment: dict | None = None,
    ) -> tuple[str, list]:
        data = self._load_recording(recording_path)
        if execution_mode == "replay_bridge":
            self.bridge_compiler.compile(data)
        run_dir = self._start_evidence(run_id, data, "windows", "windows-client", execution_mode)
        map_name = self._normalize_map_name(
            (scene_layer_experiment or {}).get("map_name")
            or data.get("map_name")
            or self.config.default_map
        )
        environment = data.get("test_environment") or {}
        legacy_standalone = bool(environment.get("legacy_standalone"))
        suffix = run_id or uuid.uuid4().hex
        server_device_id = f"windows-server-{suffix}"
        client_device_id = f"windows-client-{suffix}"
        server_process = None
        if not self.replay_bridge_hub:
            raise RuntimeError("ReplayBridge is required for deterministic network replay")
        try:
            if legacy_standalone:
                process = self._launch_windows_game(
                    map_name,
                    [
                        f"-ReplayBridgeDeviceId={client_device_id}",
                        f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                        "-HttpNoProxy=127.0.0.1,localhost",
                        *self._scene_layer_client_args(scene_layer_experiment),
                    ],
                )
            else:
                server_process = self._launch_windows_server(
                    map_name,
                    server_device_id,
                    bot_count=int(environment.get("bot_count", 0)),
                    seed=int(environment.get("seed", 1001)),
                )
                self.replay_bridge_hub.wait_connected(server_device_id, timeout_seconds=60)
                process = self._launch_windows_game(
                    "127.0.0.1:7777",
                    [
                        f"-ReplayBridgeDeviceId={client_device_id}",
                        f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                        "-HttpNoProxy=127.0.0.1,localhost",
                        *self._scene_layer_client_args(scene_layer_experiment),
                    ],
                )
        except Exception:
            if server_process is not None and server_process.poll() is None:
                server_process.terminate()
            raise
        try:
            if execution_mode == "replay_bridge":
                # Semantic replay does not depend on foreground input. A packaged
                # build may also start through a bootstrap executable whose PID
                # never owns the Slate window, so the bridge connection is the
                # authoritative readiness signal in this mode.
                self.replay_bridge_hub.wait_connected(client_device_id, timeout_seconds=60)
                hwnd = self._wait_for_process_window(process.pid, timeout_seconds=5)
            else:
                hwnd = self._wait_for_process_window(process.pid, timeout_seconds=15)
                if not hwnd:
                    raise RuntimeError("Windows game window did not become ready within 15 seconds.")
                self.replay_bridge_hub.wait_connected(client_device_id, timeout_seconds=60)
            if hwnd:
                ctypes.windll.user32.SetForegroundWindow(hwnd)
                time.sleep(0.5)
            if legacy_standalone:
                prepare_event = {
                    "event": "test_ready",
                    "detail": f"map={Path(map_name).name} topology=legacy_standalone",
                }
            else:
                prepare_event = self._prepare_network_test(
                    server_device_id,
                    data,
                    data_layers=(scene_layer_experiment or {}).get("data_layers"),
                )
                if scene_layer_experiment:
                    time.sleep(max(0.0, min(float(scene_layer_experiment.get("warmup_seconds", 15)), 300.0)))
            if run_dir:
                self.evidence.append(
                    run_dir,
                    {
                        "executor": "replay_bridge" if legacy_standalone else "server_replay_bridge",
                        **prepare_event,
                    },
                )
            performance_samples = performance_callback() if performance_callback else []
            if execution_mode == "replay_bridge":
                summary = self._replay_via_bridge(
                    data,
                    client_device_id,
                    run_dir=run_dir,
                    open_map=False,
                    include_initial_pose=False,
                    target_platform="windows",
                    process=process,
                    require_trace_artifact=require_trace_artifact,
                )
            else:
                actions = data["actions"]
                self._replay_windows_actions(
                    actions,
                    event_callback=(lambda event: self.evidence.append(run_dir, event)) if run_dir else None,
                    checkpoint_callback=lambda checkpoint: self._evaluate_checkpoint(
                        checkpoint,
                        "windows",
                        client_device_id,
                        "",
                        process,
                        run_dir,
                    ),
                )
                summary = f"replayed {len(actions)} compatibility actions on Windows map={map_name}"
            checkpoint_count = len(
                [action for action in data.get("actions", []) if action.get("enabled", True) and action.get("type") == "checkpoint"]
            )
            summary = f"{summary}; checkpoints={checkpoint_count}"
            if run_dir:
                self._capture_windows_screenshot(run_dir / "final.png", hwnd)
                self.evidence.finish(
                    run_dir,
                    "passed",
                    summary,
                    {
                        "window_handle": hwnd,
                        "process_id": process.pid,
                        "server_process_id": server_process.pid if server_process is not None else None,
                        "server_prepare": prepare_event.get("detail", ""),
                    },
                )
            return summary, performance_samples
        finally:
            if process.poll() is None:
                process.terminate()
            if server_process is not None and server_process.poll() is None:
                server_process.terminate()

    def replay_android(
        self,
        recording_path: str,
        device_id: str,
        package_name: str,
        install_policy: AndroidInstallPolicy = "never",
        execution_mode: ReplayExecutionMode = "compatibility",
        run_id: str | None = None,
        require_trace_artifact: bool = True,
    ) -> str:
        if not self.adb_service.adb_path or device_id.startswith("demo-"):
            raise RuntimeError("Recorded Android replay requires a real adb device.")
        data = self._load_recording(recording_path)
        if execution_mode == "replay_bridge":
            self.bridge_compiler.compile(data)
        run_dir = self._start_evidence(run_id, data, "android", device_id, execution_mode)
        map_name = self._normalize_map_name(data.get("map_name") or self.config.default_map)
        installed = self.adb_service.is_package_installed(device_id, package_name)
        install_detail = "existing APK"
        if install_policy == "replace":
            install_detail = self.adb_service.install_apk(device_id, self.config.android_apk, replace=installed)
        elif not installed and install_policy == "if_missing":
            install_detail = self.adb_service.install_apk(device_id, self.config.android_apk, replace=False)
        elif not installed:
            raise RuntimeError(
                f"Android 应用 {package_name} 未安装；请选择“缺失时安装”，或先在设备上手动安装。"
            )
        server_process = None
        server_device_id = ""
        if execution_mode == "replay_bridge":
            environment = data.get("test_environment") or {}
            suffix = run_id or uuid.uuid4().hex
            server_device_id = f"android-server-{suffix}"
            server_process = self._launch_windows_server(
                map_name,
                server_device_id,
                bot_count=int(environment.get("bot_count", 0)),
                seed=int(environment.get("seed", 1001)),
            )
            if not self.replay_bridge_hub:
                server_process.terminate()
                raise RuntimeError("ReplayBridge is required for deterministic Android replay")
            try:
                self.replay_bridge_hub.wait_connected(server_device_id, timeout_seconds=60)
                subprocess.check_call(
                    [
                        self.adb_service.adb_path,
                        "-s",
                        device_id,
                        "reverse",
                        f"tcp:{self.backend_port}",
                        f"tcp:{self.backend_port}",
                    ],
                    timeout=10,
                )
                android_server_address = self._android_server_address(device_id)
                self._assert_android_can_reach_server(device_id, android_server_address)
            except Exception:
                if server_process.poll() is None:
                    server_process.terminate()
                raise
        try:
            ready_detail = self.adb_service.launch_app_stably(
                device_id,
                package_name,
                launch_args=[
                    f"{android_server_address}:7777" if execution_mode == "replay_bridge" else map_name,
                    "-log",
                    "-ClearVulkanBinaryProgramCache",
                    "-r.Vulkan.PipelineCacheLoad=0",
                    "-norhithread",
                    f"-ReplayBridgeDeviceId={device_id}",
                    f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                ],
                project_name=self.config.name,
                timeout_seconds=60,
                attempts=2,
                stable_seconds=3.0,
            )
            if execution_mode == "replay_bridge":
                self.replay_bridge_hub.wait_connected(device_id, timeout_seconds=60)
                ready_detail = f"{ready_detail}; {self._wait_for_android_replay_ready(device_id, package_name)}"
                prepare_event = self._prepare_network_test(server_device_id, data)
                if run_dir:
                    self.evidence.append(run_dir, {"executor": "server_replay_bridge", **prepare_event})
                summary = self._replay_via_bridge(
                    data,
                    device_id,
                    run_dir=run_dir,
                    open_map=False,
                    include_initial_pose=False,
                    target_platform="android",
                    package_name=package_name,
                    require_trace_artifact=require_trace_artifact,
                )
                checkpoint_count = len(
                    [action for action in data.get("actions", []) if action.get("enabled", True) and action.get("type") == "checkpoint"]
                )
                health_detail = self.adb_service.assert_app_healthy(device_id, package_name)
                final_summary = f"{summary}; checkpoints={checkpoint_count}; {install_detail}; {ready_detail}; {health_detail}"
                if run_dir:
                    self.adb_service.capture_screenshot(device_id, run_dir / "final.png")
                    self.evidence.finish(run_dir, "passed", final_summary, self._android_environment(device_id, package_name))
                return final_summary

            width, height = self._android_screen_size(device_id)
            ready_detail = f"{ready_detail}; {self._wait_for_android_replay_ready(device_id, package_name)}"
            actions = self._android_actions_from_steps(data["actions"], width, height)
            for index, action in enumerate(actions, start=1):
                if action[0] == "sleep":
                    time.sleep(float(action[1]))
                    continue
                if action[0] == "checkpoint":
                    checkpoint = json.loads(action[1])
                    self._evaluate_checkpoint(
                        checkpoint, "android", device_id, package_name, run_dir=run_dir, index=index - 1
                    )
                    continue
                completed = subprocess.run(
                    [self.adb_service.adb_path, "-s", device_id, "shell", *action],
                    timeout=10,
                    text=True,
                    capture_output=True,
                    errors="replace",
                    check=False,
                )
                if completed.returncode != 0:
                    detail = (completed.stderr or completed.stdout or "unknown adb error").strip()
                    raise RuntimeError(f"Android 输入动作 {index}/{len(actions)} 执行失败：{' '.join(action)}；{detail}")
                if run_dir:
                    self.evidence.append(
                        run_dir,
                        {"executor": "adb", "action_index": index - 1, "command": action, "exit_code": completed.returncode},
                    )
            time.sleep(1)
            checkpoint_count = len(
                [action for action in data.get("actions", []) if action.get("enabled", True) and action.get("type") == "checkpoint"]
            )
            health_detail = self.adb_service.assert_app_healthy(device_id, package_name)
            adb_actions = len([action for action in actions if action[0] not in {"sleep", "checkpoint"}])
            final_summary = (
                f"replayed {adb_actions} deterministic actions on Android map={map_name} display={width}x{height}; "
                f"checkpoints={checkpoint_count}; {install_detail}; {ready_detail}; {health_detail}"
            )
            if run_dir:
                self.adb_service.capture_screenshot(device_id, run_dir / "final.png")
                self.evidence.finish(run_dir, "passed", final_summary, self._android_environment(device_id, package_name))
            return final_summary
        finally:
            if hasattr(self.adb_service, "reset_app_command_line_to_default_menu"):
                self.adb_service.reset_app_command_line_to_default_menu(
                    device_id,
                    package_name,
                    project_name=self.config.name,
                )
            if server_process and server_process.poll() is None:
                server_process.terminate()

    def _wait_for_android_replay_ready(self, device_id: str, package_name: str) -> str:
        if not hasattr(self.adb_service, "wait_for_log"):
            return "readiness log skipped"
        for pattern, timeout_seconds in (
            ("EXPERIENCE: OnExperienceLoadComplete", 25),
            ("LogLoadingScreen: Hiding loading screen", 10),
            ("All listeners started", 10),
        ):
            try:
                return self.adb_service.wait_for_log(
                    device_id,
                    package_name,
                    pattern,
                    timeout_seconds,
                    project_name=self.config.name,
                )
            except Exception:
                continue
        return "readiness log unavailable; foreground stability check passed"

    def _replay_via_bridge(
        self,
        recording: dict,
        bridge_device_id: str,
        run_dir: Path | None = None,
        open_map: bool = True,
        include_initial_pose: bool = True,
        target_platform: str = "",
        package_name: str = "",
        process: subprocess.Popen | None = None,
        require_trace_artifact: bool = True,
    ) -> str:
        enabled = sorted(
            [action for action in recording.get("actions", []) if action.get("enabled", True)],
            key=lambda action: int(action.get("at_ms", 0)),
        )
        checkpoints = [action for action in enabled if action.get("type") == "checkpoint"]
        semantic_actions = [action for action in enabled if action.get("type") != "checkpoint"]
        observation_started = False
        primary_error: BaseException | None = None
        observation_run_id = run_dir.name if run_dir else str(recording.get("id") or uuid.uuid4())

        if open_map:
            self._prepare_bridge_scene(
                recording, bridge_device_id, target_platform, package_name, process, run_dir
            )

        def begin_observation() -> None:
            nonlocal observation_started
            if observation_started or not semantic_actions:
                return
            if not self.replay_bridge_hub:
                raise RuntimeError("ReplayBridge is not configured in the backend process")
            event = self.replay_bridge_hub.begin_observation_window(
                bridge_device_id, observation_run_id
            )
            observation_started = True
            if run_dir:
                self.evidence.append(run_dir, {"executor": "replay_bridge", **event})

        try:
            if not checkpoints:
                begin_observation()
                result = self._replay_bridge_segment(
                    recording, bridge_device_id, run_dir, False, include_initial_pose
                )
            else:
                summaries: list[str] = []
                segment_start = 0
                first = True
                boundaries = checkpoints + [{"at_ms": 2**63 - 1, "type": "end"}]
                for index, boundary in enumerate(boundaries):
                    boundary_at = int(boundary.get("at_ms", 0))
                    segment_actions = [
                        action for action in semantic_actions
                        if segment_start <= int(action.get("at_ms", 0)) < boundary_at
                    ]
                    if segment_actions:
                        begin_observation()
                        segment = {
                            **recording,
                            "id": f"{recording.get('id', 'recording')}-segment-{index + 1}",
                            "actions": [
                                {**action, "at_ms": max(0, int(action.get("at_ms", 0)) - segment_start)}
                                for action in segment_actions
                            ],
                        }
                        summaries.append(
                            self._replay_bridge_segment(
                                segment, bridge_device_id, run_dir,
                                False, include_initial_pose and first
                            )
                        )
                        first = False
                    if boundary.get("type") == "checkpoint":
                        self._evaluate_checkpoint(
                            boundary, target_platform, bridge_device_id, package_name,
                            process, run_dir, index
                        )
                        segment_start = boundary_at
                result = (
                    f"ReplayBridge completed {len(summaries)} state-synchronized segment(s); "
                    f"checkpoints={len(checkpoints)}"
                )
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            if observation_started and self.replay_bridge_hub:
                try:
                    event = self.replay_bridge_hub.end_observation_window(
                        bridge_device_id, observation_run_id
                    )
                    if run_dir:
                        trace_artifact = self._collect_observation_trace(
                            event, target_platform, bridge_device_id, run_dir
                        )
                        self.evidence.append(
                            run_dir,
                            {
                                "executor": "replay_bridge",
                                **event,
                                "trace_artifact": str(trace_artifact) if trace_artifact else "",
                            },
                        )
                except Exception as cleanup_error:
                    if run_dir:
                        self.evidence.append(
                            run_dir,
                            {
                                "executor": "replay_bridge",
                                "event": "observation_window_cleanup_failed",
                                "detail": str(cleanup_error),
                            },
                        )
                    if primary_error is None and require_trace_artifact:
                        raise
        return result

    def _prepare_bridge_scene(
        self,
        recording: dict,
        bridge_device_id: str,
        target_platform: str,
        package_name: str,
        process: subprocess.Popen | None,
        run_dir: Path | None,
    ) -> None:
        if not self.replay_bridge_hub:
            raise RuntimeError("ReplayBridge is not configured in the backend process")
        map_name = str(recording.get("map_name") or "").strip()
        if not map_name:
            return
        connection = self.replay_bridge_hub.wait_connected(
            bridge_device_id, timeout_seconds=45
        )
        self.replay_bridge_hub.clear_events(connection.device_id)
        self.replay_bridge_hub.send(
            bridge_device_id,
            {"action": "travel", "map": map_name, "wait_seconds": 0.5},
        )
        map_event = self.replay_bridge_hub.wait_for_event(
            bridge_device_id, {"map_ready"}, timeout_seconds=90
        )
        if run_dir:
            self.evidence.append(run_dir, {"executor": "replay_bridge", **map_event})
        self._evaluate_checkpoint(
            {
                "name": "bridge_scene_ready",
                "condition": "assert_map_loaded",
                "expected": map_name,
                "timeout_ms": 60000,
                "poll_interval_ms": 200,
            },
            target_platform,
            bridge_device_id,
            package_name,
            process,
            run_dir,
            -1,
        )

    def _collect_observation_trace(
        self,
        event: dict,
        target_platform: str,
        device_id: str,
        run_dir: Path,
    ) -> Path | None:
        source = str(event.get("trace_file") or "").strip()
        if not source:
            return None
        destination = run_dir / "trace" / "action_window.utrace"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if target_platform.lower() == "android":
            if not self.adb_service.adb_path:
                raise RuntimeError("adb is required to collect the Android Unreal Trace artifact")
            attempts: list[str] = []
            completed = None
            for candidate in self._android_trace_candidates(source):
                completed = subprocess.run(
                    [self.adb_service.adb_path, "-s", device_id, "pull", candidate, str(destination)],
                    text=True,
                    capture_output=True,
                    timeout=60,
                )
                if completed.returncode == 0:
                    break
                attempts.append(
                    f"{candidate}: "
                    f"{(completed.stderr or completed.stdout or 'adb pull failed').strip()}"
                )
            if completed is None or completed.returncode != 0:
                raise RuntimeError(
                    "Failed to collect Android Unreal Trace; checked " + " | ".join(attempts)
                )
        else:
            trace_source, candidates = self._resolve_windows_trace_path(source)
            deadline = time.monotonic() + 5.0
            while trace_source is None and time.monotonic() < deadline:
                time.sleep(0.1)
                trace_source, candidates = self._resolve_windows_trace_path(source)
            if trace_source is None:
                checked = ", ".join(str(path) for path in candidates)
                raise RuntimeError(
                    f"Windows Unreal Trace file was not created. Reported path: {source}; "
                    f"checked: {checked}"
                )
            shutil.copy2(trace_source, destination)
        if destination.stat().st_size <= 0:
            raise RuntimeError(f"Collected Unreal Trace is empty: {destination}")
        return destination

    def _android_trace_candidates(self, source: str) -> list[str]:
        """Expand Unreal's Saved-relative trace path into Android external-storage sandboxes."""
        normalized = source.replace("\\", "/")
        candidates = [normalized]
        marker = "/saved/"
        marker_index = normalized.lower().find(marker)
        if marker_index >= 0:
            saved_suffix = normalized[marker_index + 1 :]
            project = self.config.name
            candidates.extend(
                [
                    f"/sdcard/Android/data/{self.config.package_name}/files/UnrealGame/"
                    f"{project}/{project}/{saved_suffix}",
                    f"/sdcard/UnrealGame/{project}/{project}/{saved_suffix}",
                ]
            )
        return list(dict.fromkeys(candidates))

    def _resolve_windows_trace_path(self, source: str) -> tuple[Path | None, list[Path]]:
        """Resolve Unreal's logical trace path to the packaged Windows sandbox."""
        reported = Path(source)
        candidates: list[Path] = [reported]
        if not reported.is_absolute():
            candidates.extend(
                [
                    self.config.windows_client_exe.parent / reported,
                    self.config.engine_root / "Engine" / "Binaries" / "Win64" / reported,
                ]
            )

        parts = reported.parts
        saved_indexes = [index for index, part in enumerate(parts) if part.lower() == "saved"]
        if saved_indexes:
            saved_suffix = Path(*parts[saved_indexes[-1] :])
            candidates.extend(
                [
                    self.config.project_root / saved_suffix,
                    self.config.project_root
                    / "WindowsClient"
                    / self.config.name
                    / saved_suffix,
                    self.config.project_root
                    / "Saved"
                    / "Cooked"
                    / "Windows"
                    / self.config.name
                    / saved_suffix,
                ]
            )

        unique_candidates: list[Path] = []
        seen: set[str] = set()
        for candidate in candidates:
            normalized = candidate.resolve(strict=False)
            key = str(normalized).casefold()
            if key in seen:
                continue
            seen.add(key)
            unique_candidates.append(normalized)
            if normalized.is_file() and normalized.stat().st_size > 0:
                return normalized, unique_candidates
        return None, unique_candidates

    def _replay_bridge_segment(
        self,
        recording: dict,
        bridge_device_id: str,
        run_dir: Path | None = None,
        open_map: bool = True,
        include_initial_pose: bool = True,
    ) -> str:
        if not self.replay_bridge_hub:
            raise RuntimeError("ReplayBridge is not configured in the backend process")
        sequence, warnings = self.bridge_compiler.compile(recording)
        if not include_initial_pose:
            sequence["has_initial_pose"] = False
        connection = self.replay_bridge_hub.wait_connected(bridge_device_id, timeout_seconds=45)
        self.replay_bridge_hub.clear_events(connection.device_id)
        replay_sent_at = time.time()
        options = {
            "sequence_json": json.dumps(sequence, ensure_ascii=False, separators=(",", ":")),
        }
        if open_map:
            options.update(
                {
                    "open_map": str(recording.get("map_name") or "").strip(),
                    "travel_wait_seconds": 3.0,
                }
            )
        self.replay_bridge_hub.send(
            bridge_device_id,
            {
                "action": "start_replay",
                "options": options,
            },
        )
        started_event = self.replay_bridge_hub.wait_for_event(
            bridge_device_id, {"replay_started", "replay_failed"}, timeout_seconds=30
        )
        if started_event.get("event") == "replay_failed":
            raise RuntimeError(f"ReplayBridge rejected replay: {started_event}")
        duration = max((float(action.get("game_time_sec", 0)) + float(action.get("duration_sec", 0)) for action in sequence["actions"]), default=0)
        completed_event = self.replay_bridge_hub.wait_for_event(
            bridge_device_id,
            {"replay_complete", "replay_failed"},
            timeout_seconds=max(30.0, duration + 30.0),
        )
        if completed_event.get("event") == "replay_failed":
            raise RuntimeError(f"ReplayBridge replay failed: {completed_event}")
        if run_dir:
            for event in self.replay_bridge_hub.events_since(bridge_device_id, replay_sent_at):
                self.evidence.append(run_dir, {"executor": "replay_bridge", **event})
        return f"ReplayBridge completed {len(sequence['actions'])} semantic actions on {bridge_device_id}; warnings={len(warnings)}"

    def _prepare_network_test(
        self,
        server_device_id: str,
        recording: dict,
        data_layers: list[dict] | None = None,
    ) -> dict:
        if not self.replay_bridge_hub:
            raise RuntimeError("ReplayBridge is not configured")
        environment = recording.get("test_environment") or {}
        initial_pose = recording.get("initial_pose") or {}
        options = {
            "seed": int(environment.get("seed", 1001)),
            "team_id": int(environment.get("team_id", 1)),
            "refill_ammo": bool(environment.get("refill_ammo", True)),
            "control_yaw": float(initial_pose.get("control_yaw", 0.0)),
            "control_pitch": float(initial_pose.get("control_pitch", 0.0)),
        }
        if environment.get("bot_count") is not None:
            options["bot_count"] = int(environment["bot_count"])
        required_game_phase = str(environment.get("required_game_phase") or "").strip()
        if required_game_phase:
            options["required_game_phase"] = required_game_phase
        if initial_pose.get("location"):
            options["location"] = initial_pose["location"]
        if data_layers:
            options["data_layers"] = data_layers

        event = self.replay_bridge_hub.prepare_test_environment(server_device_id, options)
        # Allow authoritative state changes to replicate before input injection.
        time.sleep(0.75)
        return event

    @staticmethod
    def _scene_layer_client_args(experiment: dict | None) -> list[str]:
        if not experiment:
            return []
        rhi = str(experiment.get("rhi") or "dx12").lower()
        if rhi not in {"dx11", "dx12"}:
            raise ValueError(f"Unsupported Scene Layer RHI: {rhi}")
        resolution_x = max(320, min(int(experiment.get("resolution_x", 1920)), 7680))
        resolution_y = max(200, min(int(experiment.get("resolution_y", 1080)), 4320))
        screen_percentage = max(25, min(int(experiment.get("screen_percentage", 100)), 200))
        scalability = str(experiment.get("scalability") or "epic").lower()
        scalability_level = {"low": 0, "medium": 1, "high": 2, "epic": 3, "cinematic": 4}.get(scalability)
        if scalability_level is None:
            raise ValueError(f"Unsupported Scene Layer scalability: {scalability}")
        return [
            f"-{rhi}",
            "-windowed",
            f"-ResX={resolution_x}",
            f"-ResY={resolution_y}",
            "-ForceRes",
            "-NoVSync",
            f"-ExecCmds=Scalability {scalability_level};r.ScreenPercentage {screen_percentage}",
        ]

    @staticmethod
    def _bot_count_from_prepare_event(event: dict) -> int:
        if event.get("bot_count") is not None:
            return max(0, int(event["bot_count"]))
        match = re.search(r"\bbots=(\d+)\b", str(event.get("detail") or ""))
        if not match:
            raise RuntimeError(f"ReplayBridge test_ready did not report the actual bot count: {event}")
        return int(match.group(1))

    def _record_loop(self, session: RecordingSession) -> None:
        user32 = ctypes.windll.user32
        if self.replay_bridge_hub and session.native_device_id:
            try:
                self.replay_bridge_hub.wait_connected(session.native_device_id, timeout_seconds=90)
                prepared = self._prepare_network_test(
                    session.server_device_id,
                    {
                        "test_environment": {
                            "seed": 1001,
                            "bot_count": session.requested_bot_count,
                            "team_id": 1,
                        },
                    },
                )
                session.actual_bot_count = self._bot_count_from_prepare_event(prepared)
                time.sleep(1.0)
                self.replay_bridge_hub.clear_events(session.native_device_id)
                self.replay_bridge_hub.send(
                    session.native_device_id,
                    {"action": "start_record", "session_id": session.id},
                )
                deadline = time.perf_counter() + 90
                while time.perf_counter() < deadline:
                    event = self.replay_bridge_hub.wait_for_event(
                        session.native_device_id, {"status"}, timeout_seconds=5
                    )
                    if event.get("state") == "recording":
                        session.native_recording_started = True
                        break
                if not session.native_recording_started:
                    raise RuntimeError("game-native recorder did not become ready")
            except Exception as exc:
                session.native_error = str(exc)
        # Pair the high-resolution elapsed clock with an epoch timestamp. Native
        # UE actions use epoch microseconds, while Windows key/button polling uses
        # perf_counter. Saving this pair lets both streams share one origin.
        session.host_capture_start_wall_us = time.time_ns() // 1_000
        start = time.perf_counter()
        if session.process is None:
            time.sleep(1.0)
        last_keys = {name: False for name in self.KEY_CODES}
        last_mouse = {"left": False, "right": False}
        last_move = (None, None)
        pending_dx = 0
        pending_dy = 0
        last_move_emit_ms = 0
        try:
            while not session.stop_event.is_set():
                viewport = self._active_viewport(session)
                if viewport is None:
                    time.sleep(0.05)
                    continue
                elapsed_ms = int((time.perf_counter() - start) * 1000)
                for name, code in self.KEY_CODES.items():
                    pressed = bool(user32.GetAsyncKeyState(code) & 0x8000)
                    if pressed != last_keys[name]:
                        session.events.append({"t": elapsed_ms, "type": "key_down" if pressed else "key_up", "key": name})
                        last_keys[name] = pressed

                point = ctypes.wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(point))
                x = int(point.x) - int(viewport["x"])
                y = int(point.y) - int(viewport["y"])
                screen_w = int(viewport["width"])
                screen_h = int(viewport["height"])
                if last_move[0] is None:
                    last_move = (x, y)
                pending_dx += x - last_move[0]
                pending_dy += y - last_move[1]
                last_move = (x, y)
                left = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
                right = bool(user32.GetAsyncKeyState(0x02) & 0x8000)
                for button, pressed in {"left": left, "right": right}.items():
                    if pressed != last_mouse[button]:
                        session.events.append(
                            self._mouse_event(
                                elapsed_ms,
                                "mouse_down" if pressed else "mouse_up",
                                button,
                                x,
                                y,
                                screen_w,
                                screen_h,
                            )
                        )
                        last_mouse[button] = pressed
                movement = abs(pending_dx) + abs(pending_dy)
                if movement >= 6 and elapsed_ms - last_move_emit_ms >= 16:
                    session.events.append(
                        self._mouse_event(
                            elapsed_ms,
                            "mouse_move",
                            "left" if left else "none",
                            x,
                            y,
                            screen_w,
                            screen_h,
                            pending_dx,
                            pending_dy,
                        )
                    )
                    pending_dx = 0
                    pending_dy = 0
                    last_move_emit_ms = elapsed_ms
                time.sleep(0.016)
        finally:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            for name, pressed in last_keys.items():
                if pressed:
                    session.events.append({"t": elapsed_ms, "type": "key_up", "key": name, "synthetic": True})
            for button, pressed in last_mouse.items():
                if pressed:
                    session.events.append(
                        self._mouse_event(elapsed_ms, "mouse_up", button, 0, 0, 1, 1) | {"synthetic": True}
                    )

    def _active_viewport(self, session: RecordingSession) -> dict | None:
        user32 = ctypes.windll.user32
        foreground = user32.GetForegroundWindow()
        hwnd = session.window_handle
        if hwnd and (not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd)):
            session.window_handle = None
            hwnd = None

        if session.process and foreground:
            foreground_pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(foreground, ctypes.byref(foreground_pid))
            if foreground_pid.value == session.process.pid and user32.IsWindowVisible(foreground):
                hwnd = int(foreground)
                session.window_handle = hwnd

        if hwnd is None:
            session.window_handle = self._find_process_window(session.process.pid) if session.process else foreground
        hwnd = session.window_handle
        if not hwnd or not user32.IsWindow(hwnd) or foreground != hwnd:
            return None

        rect = ctypes.wintypes.RECT()
        origin = ctypes.wintypes.POINT(0, 0)
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)) or not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return None
        width = max(1, int(rect.right - rect.left))
        height = max(1, int(rect.bottom - rect.top))
        dpi = 96
        get_dpi_for_window = getattr(user32, "GetDpiForWindow", None)
        if get_dpi_for_window:
            dpi = max(48, int(get_dpi_for_window(hwnd) or 96))
        screen_width = max(1, int(user32.GetSystemMetrics(0)))
        screen_height = max(1, int(user32.GetSystemMetrics(1)))
        orientation = "square" if width == height else ("landscape" if width > height else "portrait")
        session.viewport = {
            "x": int(origin.x),
            "y": int(origin.y),
            "width": width,
            "height": height,
            "dpi_scale": round(dpi / 96.0, 4),
            "dpi": dpi,
            "screen_width": screen_width,
            "screen_height": screen_height,
            "orientation": orientation,
        }
        return session.viewport

    @staticmethod
    def _find_process_window(process_id: int) -> int | None:
        user32 = ctypes.windll.user32
        found: list[int] = []
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

        def visit(hwnd: int, _lparam: int) -> bool:
            pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == process_id and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(callback_type(visit), 0)
        return found[0] if found else None

    def _wait_for_process_window(self, process_id: int, timeout_seconds: float) -> int | None:
        deadline = time.perf_counter() + timeout_seconds
        while time.perf_counter() < deadline:
            hwnd = self._find_process_window(process_id)
            if hwnd:
                return hwnd
            time.sleep(0.1)
        return None

    @staticmethod
    def _windows_mouse_capture_scale() -> list[float]:
        """Convert accelerated cursor deltas back toward UE raw Mouse2D counts."""
        mouse = (ctypes.c_int * 3)()
        try:
            ok = ctypes.windll.user32.SystemParametersInfoW(0x0003, 0, mouse, 0)  # SPI_GETMOUSE
        except (AttributeError, OSError):
            return [1.0, 1.0]
        if not ok or mouse[2] <= 0:
            return [1.0, 1.0]
        # Enhance pointer precision doubles deltas beyond threshold 1. The
        # recorder polls at frame cadence, so gameplay movements overwhelmingly
        # arrive in that accelerated range. Acceleration level 2 can double again.
        scale = 0.25 if mouse[2] >= 2 else 0.5
        return [scale, scale]

    @staticmethod
    def _native_timeline_origin_us(sequence: dict, host_capture_start_wall_us: int = 0) -> int:
        start_time_us = int(sequence.get("start_time_us") or 0)
        end_time_us = int(sequence.get("end_time_us") or 0)
        host_origin_us = int(host_capture_start_wall_us or 0)
        native_wall_times = [
            int(item.get("wall_time_us") or 0)
            for field in ("actions", "state_samples")
            for item in sequence.get(field) or []
            if int(item.get("wall_time_us") or 0) > 0
        ]
        native_timeline_end_us = max([start_time_us, end_time_us, *native_wall_times])
        earliest_plausible_host_us = max(0, start_time_us - 60_000_000)
        if earliest_plausible_host_us <= host_origin_us <= native_timeline_end_us and host_origin_us > 0:
            return host_origin_us
        return start_time_us

    @staticmethod
    def _merge_native_gameplay_actions(
        actions: list[dict],
        sequence: dict,
        host_capture_start_wall_us: int = 0,
    ) -> list[dict]:
        """Replace inferred host movement/look with UE-native samples on one clock.

        MovementProbe records world-space pending movement in TG_PrePhysics. The
        samples are compressed into sustained segments so replay can integrate
        them at a different frame rate without converting them through camera
        orientation again.
        """
        start_time_us = int(sequence.get("start_time_us") or 0)
        timeline_origin_us = InputRecordingService._native_timeline_origin_us(
            sequence, host_capture_start_wall_us
        )

        def at_ms(action: dict) -> int:
            wall_time_us = int(action.get("wall_time_us") or start_time_us)
            return max(0, round((wall_time_us - timeline_origin_us) / 1000))

        native_look = []
        for action in sequence.get("actions") or []:
            if str(action.get("type")) != "3":
                continue
            native_look.append(
                {
                    "at_ms": at_ms(action),
                    "type": "look",
                    "duration_ms": 0,
                    "vector": [
                        float(action.get("yaw_delta") or 0.0),
                        float(action.get("pitch_delta") or 0.0),
                    ],
                    "units": "degrees",
                }
            )

        native_move_samples = sorted(
            [action for action in sequence.get("actions") or [] if str(action.get("type")) == "2"],
            key=lambda action: int(action.get("wall_time_us") or 0),
        )
        native_move: list[dict] = []
        if native_move_samples:
            positive_intervals = [
                int(native_move_samples[index + 1].get("wall_time_us") or 0)
                - int(native_move_samples[index].get("wall_time_us") or 0)
                for index in range(len(native_move_samples) - 1)
            ]
            positive_intervals = [interval for interval in positive_intervals if 0 < interval <= 100_000]
            typical_interval_us = (
                int(statistics.median(positive_intervals)) if positive_intervals else 16_667
            )
            contiguous_limit_us = max(50_000, typical_interval_us * 3)

            segments: list[dict] = []
            for index, sample in enumerate(native_move_samples):
                sample_wall_us = int(sample.get("wall_time_us") or start_time_us)
                next_wall_us = (
                    int(native_move_samples[index + 1].get("wall_time_us") or 0)
                    if index + 1 < len(native_move_samples)
                    else 0
                )
                interval_us = next_wall_us - sample_wall_us
                duration_us = (
                    interval_us
                    if 0 < interval_us <= contiguous_limit_us
                    else typical_interval_us
                )
                vector = [
                    round(float(sample.get("move_right") or 0.0), 6),
                    round(float(sample.get("move_forward") or 0.0), 6),
                ]
                sample_start_ms = at_ms(sample)
                sample_end_ms = sample_start_ms + max(1, round(duration_us / 1000))
                if (
                    segments
                    and segments[-1]["vector"] == vector
                    and sample_start_ms <= segments[-1]["end_ms"] + 2
                ):
                    segments[-1]["end_ms"] = max(segments[-1]["end_ms"], sample_end_ms)
                else:
                    segments.append(
                        {"at_ms": sample_start_ms, "end_ms": sample_end_ms, "vector": vector}
                    )
            native_move = [
                {
                    "at_ms": segment["at_ms"],
                    "type": "move",
                    "duration_ms": max(1, segment["end_ms"] - segment["at_ms"]),
                    "vector": segment["vector"],
                    "camera_relative": False,
                }
                for segment in segments
            ]

        replaced_types = set()
        if native_look:
            replaced_types.add("look")
        if native_move:
            replaced_types.add("move")
        merged = [action for action in actions if action.get("type") not in replaced_types]
        merged.extend(native_look)
        merged.extend(native_move)
        merged.sort(key=lambda action: (int(action.get("at_ms", 0)), InputActionCompiler._priority(action["type"])))
        return merged

    @staticmethod
    def _merge_native_state_track(
        sequence: dict,
        host_capture_start_wall_us: int = 0,
    ) -> list[dict]:
        """Normalize UE state samples onto the same host-relative action clock."""
        samples = sequence.get("state_samples") or []
        if not samples:
            return []
        start_time_us = int(sequence.get("start_time_us") or 0)
        timeline_origin_us = InputRecordingService._native_timeline_origin_us(
            sequence, host_capture_start_wall_us
        )

        def vec3(sample: dict, field: str) -> list[float]:
            value = sample.get(field) or {}
            return [
                float(value.get("x") or 0.0),
                float(value.get("y") or 0.0),
                float(value.get("z") or 0.0),
            ]

        output: list[dict] = []
        for sample in samples:
            wall_time_us = int(sample.get("wall_time_us") or start_time_us)
            output.append(
                {
                    "at_ms": max(0, round((wall_time_us - timeline_origin_us) / 1000)),
                    "location": vec3(sample, "location"),
                    "velocity": vec3(sample, "velocity"),
                    "control_rotation": [
                        float(sample.get("control_yaw") or 0.0),
                        float(sample.get("control_pitch") or 0.0),
                    ],
                    "camera_location": vec3(sample, "camera_location"),
                    "camera_rotation": [
                        float(sample.get("camera_yaw") or 0.0),
                        float(sample.get("camera_pitch") or 0.0),
                        float(sample.get("camera_roll") or 0.0),
                    ],
                    "camera_fov": float(sample.get("camera_fov") or 0.0),
                    "movement_mode": int(sample.get("movement_mode") or 0),
                    "custom_movement_mode": int(sample.get("custom_movement_mode") or 0),
                }
            )
        output.sort(key=lambda item: item["at_ms"])
        # Multiple samples can collapse onto one millisecond; keep the latest
        # state so interpolation remains monotonic and unambiguous.
        deduplicated: list[dict] = []
        for sample in output:
            if deduplicated and deduplicated[-1]["at_ms"] == sample["at_ms"]:
                deduplicated[-1] = sample
            else:
                deduplicated.append(sample)
        return deduplicated

    @staticmethod
    def _merge_native_look_actions(actions: list[dict], sequence: dict) -> list[dict]:
        """Backward-compatible wrapper for callers/tests using the former name."""
        return InputRecordingService._merge_native_gameplay_actions(actions, sequence)

    def _resolve_packaged_executable(self, configured_executable: Path) -> Path:
        """Resolve a staged UE bootstrap executable to the real game binary."""
        configured_executable = Path(configured_executable)
        staged_binary = (
            configured_executable.parent
            / self.config.name
            / "Binaries"
            / "Win64"
            / configured_executable.name
        )
        if staged_binary.is_file():
            return staged_binary

        # Accommodate staged directories whose folder name differs from the
        # project display name, while keeping the search inside this package.
        candidates = sorted(
            path
            for path in configured_executable.parent.glob(
                f"*/Binaries/Win64/{configured_executable.name}"
            )
            if path.is_file()
        )
        return candidates[0] if len(candidates) == 1 else configured_executable

    def _launch_windows_game(self, map_name: str, extra_args: list[str] | None = None) -> subprocess.Popen:
        if not self.config.windows_client_exe.exists():
            raise FileNotFoundError(f"Build not found: {self.config.windows_client_exe}")
        executable = self._resolve_packaged_executable(self.config.windows_client_exe)
        return subprocess.Popen(
            [str(executable), map_name, "-log", *(extra_args or [])],
            cwd=executable.parent,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _launch_windows_server(
        self,
        map_name: str,
        bridge_device_id: str,
        bot_count: int | None,
        seed: int,
    ) -> subprocess.Popen:
        if not self.config.windows_server_exe.exists():
            raise FileNotFoundError(f"Server build not found: {self.config.windows_server_exe}")
        map_url = self._normalize_map_name(map_name)
        if bot_count is not None:
            map_url = f"{map_url}?NumBots={max(0, int(bot_count))}"
        executable = self._resolve_packaged_executable(self.config.windows_server_exe)
        return subprocess.Popen(
            [
                str(executable),
                map_url,
                "-port=7777",
                "-log",
                f"-FixedSeed={int(seed)}",
                f"-ReplayBridgeDeviceId={bridge_device_id}",
                f"-LyraTestAgentOrchestratorWs={self.replay_bridge_ws_url}",
                "-HttpNoProxy=127.0.0.1,localhost",
            ],
            cwd=executable.parent,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _replay_windows_events(self, events: list[dict]) -> None:
        user32 = ctypes.windll.user32
        previous = 0
        for event in events:
            delay = max(0, event["t"] - previous) / 1000.0
            time.sleep(min(delay, 5))
            previous = event["t"]
            if event["type"].startswith("key_"):
                self._windows_key(event.get("key", ""), "press" if event["type"] == "key_down" else "release")
            elif event["type"] in {"mouse_down", "mouse_up", "mouse_move"}:
                if event["type"] == "mouse_move":
                    self._windows_mouse_move_relative(int(event.get("dx", 0)), int(event.get("dy", 0)))
                else:
                    user32.SetCursorPos(int(event["x"]), int(event["y"]))
                if event["type"] in {"mouse_down", "mouse_up"}:
                    self._windows_mouse_button(
                        event["button"], "press" if event["type"] == "mouse_down" else "release"
                    )

    def _replay_windows_actions(
        self,
        actions: list[dict],
        event_callback: Callable[[dict], None] | None = None,
        checkpoint_callback: Callable[[dict], dict] | None = None,
    ) -> None:
        commands: list[tuple[int, int, str, dict]] = []
        for action in actions:
            if not action.get("enabled", True):
                continue
            timestamp = int(action.get("at_ms", 0))
            action_type = action.get("type")
            if action_type == "move":
                keys = self._windows_movement_keys(action.get("vector") or [0, 0])
                for key in keys:
                    commands.append((timestamp, 1, "key", {"key": key, "state": "press"}))
                    commands.append(
                        (
                            timestamp + int(action.get("duration_ms", 0)),
                            0,
                            "key",
                            {"key": key, "state": "release"},
                        )
                    )
            elif action_type == "look":
                commands.append((timestamp, 2, "look", action))
            elif action_type == "button":
                commands.append((timestamp, 2, "button", action))
            elif action_type == "key":
                commands.append((timestamp, 2, "key", action))
            elif action_type == "ui_tap":
                commands.append((timestamp, 2, "pointer", {"position": action.get("position"), "state": "press"}))
                commands.append((timestamp + 35, 0, "pointer", {"position": action.get("position"), "state": "release"}))
            elif action_type == "ui_swipe":
                commands.append((timestamp, 2, "pointer", {"position": action.get("start"), "state": "press"}))
                commands.append(
                    (
                        timestamp + int(action.get("duration_ms", 0)),
                        0,
                        "pointer",
                        {"position": action.get("end"), "state": "release"},
                    )
                )
            elif action_type == "checkpoint":
                commands.append((timestamp, -1, "checkpoint", action))

        started = time.perf_counter()
        pressed_keys: set[str] = set()
        pressed_mouse: set[str] = set()
        try:
            for timestamp, _priority, command_type, payload in sorted(commands, key=lambda item: (item[0], item[1])):
                remaining = timestamp / 1000.0 - (time.perf_counter() - started)
                if remaining > 0:
                    time.sleep(remaining)
                if command_type == "checkpoint":
                    if checkpoint_callback is None:
                        raise RuntimeError("Timeline checkpoint requires a state evaluator")
                    result = checkpoint_callback(payload)
                    if event_callback:
                        event_callback({"executor": "state_barrier", **result})
                    # Pause logical replay time: subsequent recorded offsets remain relative
                    # to the moment the state barrier was satisfied.
                    started += float(result.get("waited_ms", 0)) / 1000.0
                    continue
                self._dispatch_windows_command(command_type, payload, pressed_keys, pressed_mouse)
                if event_callback:
                    event_callback(
                        {
                            "executor": "send_input",
                            "planned_at_ms": timestamp,
                            "command": command_type,
                            "payload": payload,
                        }
                    )
        finally:
            for key in list(pressed_keys):
                self._windows_key(key, "release")
            for button in list(pressed_mouse):
                self._windows_mouse_button(button, "release")

    def _evaluate_checkpoints(
        self,
        recording: dict,
        target_platform: str,
        device_id: str,
        package_name: str,
        process: subprocess.Popen | None = None,
        run_dir: Path | None = None,
    ) -> int:
        checkpoints = [
            action
            for action in recording.get("actions", [])
            if action.get("enabled", True) and action.get("type") == "checkpoint"
        ]
        for index, checkpoint in enumerate(checkpoints):
            self._evaluate_checkpoint(
                checkpoint, target_platform, device_id, package_name, process, run_dir, index
            )
        return len(checkpoints)

    def _evaluate_checkpoint(
        self,
        checkpoint: dict,
        target_platform: str,
        device_id: str,
        package_name: str,
        process: subprocess.Popen | None = None,
        run_dir: Path | None = None,
        index: int = 0,
    ) -> dict:
        condition = str(checkpoint.get("condition") or "always").strip().lower()
        timeout_seconds = max(0.1, int(checkpoint.get("timeout_ms") or 5000) / 1000.0)
        poll_seconds = max(0.05, int(checkpoint.get("poll_interval_ms") or 200) / 1000.0)
        expected = checkpoint.get("expected", True)
        operator = str(checkpoint.get("operator") or "equals")
        started = time.perf_counter()
        deadline = started + timeout_seconds
        polls = 0
        observed: object = None
        detail = ""
        passed = False
        while time.perf_counter() < deadline:
            polls += 1
            try:
                if condition in {"", "always", "true"}:
                    observed, detail = True, "unconditional checkpoint"
                elif condition == "bridge_connected":
                    connected = self.replay_bridge_hub.connected_devices() if self.replay_bridge_hub else []
                    observed = any(item["device_id"] == device_id for item in connected)
                    detail = f"ReplayBridge connected={observed}"
                elif condition == "process_alive":
                    observed = process is not None and process.poll() is None
                    detail = f"process_alive={observed}"
                elif condition == "app_foreground" and target_platform == "android":
                    detail = self.adb_service.wait_for_app_foreground(device_id, package_name, timeout_seconds)
                    observed = True
                elif condition == "app_healthy" and target_platform == "android":
                    detail = self.adb_service.assert_app_healthy(device_id, package_name)
                    observed = True
                elif condition == "game_ready":
                    if target_platform == "android":
                        detail = self._wait_for_android_replay_ready(device_id, package_name)
                        observed = True
                    else:
                        observed = process is not None and process.poll() is None
                        detail = f"game process ready={observed}"
                elif condition == "unreal_log_contains":
                    pattern = str(checkpoint.get("expected") or "")
                    if target_platform == "android":
                        detail = self.adb_service.wait_for_log(
                            device_id, package_name, pattern, max(1, int(timeout_seconds)), self.config.name
                        )
                    else:
                        detail = self._wait_for_local_log(
                            self.config.project_root / "Saved" / "Logs" / f"{self.config.name}.log",
                            pattern,
                            max(1, int(timeout_seconds)),
                        )
                    observed = pattern
                    expected = pattern
                elif condition in {"map_loaded", "assert_map_loaded", "scene_ready"}:
                    expected_map = str(checkpoint.get("expected") or self.config.default_map)
                    state = self._query_replay_state(
                        device_id,
                        ["world.map_name", "world.begun_play", "world.streaming.complete"],
                        timeout_seconds,
                    )
                    current_map = str(self._nested_state_value(state, "world.map_name") or "")
                    begun_play = bool(self._nested_state_value(state, "world.begun_play"))
                    streaming_complete = bool(self._nested_state_value(state, "world.streaming.complete"))
                    observed = self._map_names_match(current_map, expected_map) and begun_play and streaming_complete
                    expected = True
                    detail = (
                        f"scene_ready={observed}; map={current_map!r}; expected_map={expected_map!r}; "
                        f"begun_play={begun_play}; streaming_complete={streaming_complete}"
                    )
                elif condition in {"streaming_complete", "wait_until_streaming_complete"}:
                    state = self._query_replay_state(
                        device_id,
                        ["world.streaming.complete"],
                        timeout_seconds,
                    )
                    observed = self._nested_state_value(state, "world.streaming.complete")
                    expected = True
                    detail = f"world.streaming.complete={observed!r}"
                elif condition in {"assert_actor_exists", "actor_exists"}:
                    selector = dict(checkpoint.get("selector") or {})
                    state = self._query_replay_state(
                        device_id,
                        ["actors.matched_count"],
                        timeout_seconds,
                        selectors=[{"kind": "actor_exists", **selector}],
                    )
                    observed = int(self._nested_state_value(state, "actors.matched_count") or 0)
                    expected = int(checkpoint.get("expected") if checkpoint.get("expected") is not None else 1)
                    operator = str(checkpoint.get("operator") or "greater_than_or_equal")
                    detail = f"actors.matched_count={observed}; selector={selector}"
                elif condition in {"assert_no_fatal_log", "no_fatal_log"}:
                    state = self._query_replay_state(
                        device_id,
                        [
                            "diagnostics.critical_log_count",
                            "diagnostics.observation_window_active",
                        ],
                        timeout_seconds,
                    )
                    window_active = bool(
                        self._nested_state_value(state, "diagnostics.observation_window_active")
                    )
                    critical_count = int(
                        self._nested_state_value(state, "diagnostics.critical_log_count") or 0
                    )
                    observed = critical_count if window_active else None
                    expected = 0
                    operator = "equals"
                    detail = (
                        f"diagnostics.critical_log_count={critical_count}; "
                        f"observation_window_active={window_active}"
                    )
                else:
                    state_fields = {
                        "player_spawned": "player.spawned",
                        "wait_until_player_spawned": "player.ready",
                        "player_ready": "player.ready",
                        "player_possessed": "player.possessed",
                        "player_alive": "player.alive",
                        "weapon_equipped": "player.weapon_equipped",
                        "assert_weapon_equipped": "player.weapon_equipped",
                        "weapon": "player.weapon",
                        "match_in_progress": "world.match_in_progress",
                        "match_state": "world.match_state",
                        "world_begun_play": "world.begun_play",
                        "health": "player.health",
                        "max_health": "player.max_health",
                        "ammo": "player.ammo",
                        "ammo_available": "player.ammo_available",
                        "magazine_size": "player.magazine_size",
                        "spare_ammo": "player.spare_ammo",
                        "map_name": "world.map_name",
                    }
                    field = state_fields.get(condition, condition.removeprefix("state:"))
                    state = self._query_replay_state(device_id, [field], timeout_seconds)
                    observed = self._nested_state_value(state, field)
                    detail = f"{field}={observed!r}"
                passed = self._compare_state(observed, expected, operator)
            except Exception as exc:
                detail = str(exc)
                passed = False
            if passed:
                break
            time.sleep(min(poll_seconds, max(0.0, deadline - time.perf_counter())))
        event = {
            "executor": "state_barrier",
            "checkpoint_index": index,
            "name": checkpoint.get("name"),
            "condition": condition,
            "operator": operator,
            "expected": expected,
            "last_observed": observed,
            "passed": passed,
            "detail": detail,
            "poll_count": polls,
            "waited_ms": round((time.perf_counter() - started) * 1000, 2),
        }
        if run_dir:
            if checkpoint.get("capture_screenshot", True):
                checkpoint_name = str(checkpoint.get("name") or f"checkpoint-{index + 1}")
                safe_name = "".join(
                    character if character.isalnum() or character in "._-" else "_"
                    for character in checkpoint_name
                )[:120] or f"checkpoint-{index + 1}"
                screenshot = run_dir / "checkpoints" / f"{index + 1:03d}-{safe_name}.png"
                screenshot.parent.mkdir(parents=True, exist_ok=True)
                try:
                    window_handle = None
                    if target_platform != "android" and process is not None and getattr(process, "pid", None):
                        window_handle = self._wait_for_process_window(process.pid, timeout_seconds=1)
                    stability = self._capture_stable_checkpoint_image(
                        checkpoint, target_platform, device_id, screenshot, passed, window_handle
                    )
                    event["screenshot"] = str(screenshot)
                    event["screenshot_status"] = "captured"
                    event["visual_stability"] = stability
                except Exception as exc:
                    # State correctness and evidence availability are separate
                    # conclusions. Preserve the checkpoint result and make the
                    # missing screenshot explicit for visual analysis.
                    event["screenshot"] = ""
                    event["screenshot_status"] = "unavailable"
                    event["screenshot_error"] = str(exc)
            self.evidence.append(run_dir, event)
        if not passed:
            raise RuntimeError(
                f"State checkpoint {checkpoint.get('name')!r} timed out after {timeout_seconds:g}s: {detail}"
            )
        return event

    def _capture_stable_checkpoint_image(
        self,
        checkpoint: dict,
        target_platform: str,
        device_id: str,
        destination: Path,
        checkpoint_passed: bool,
        window_handle: int | None = None,
    ) -> dict:
        contract = checkpoint.get("visual_inspection") or {}
        enabled = isinstance(contract, dict) and contract.get("enabled", True)
        mode = str(contract.get("stability_mode") or "full_frame") if enabled else "single_frame"

        def capture(path: Path) -> None:
            if target_platform == "android":
                self.adb_service.capture_screenshot(device_id, path)
            else:
                if not window_handle:
                    raise RuntimeError("Target Unreal window is unavailable for checkpoint capture")
                self._capture_windows_screenshot(path, window_handle)

        if not enabled or mode == "semantic":
            capture(destination)
            return {
                "mode": mode,
                "verified": bool(checkpoint_passed) if mode == "semantic" else False,
                "sample_count": 1,
                "max_pair_difference": None,
                "reason": "semantic_checkpoint" if mode == "semantic" else "not_requested",
            }

        timeout_seconds = max(0.2, min(float(contract.get("stability_timeout_ms") or 3000) / 1000, 30.0))
        poll_seconds = max(0.1, min(float(contract.get("stability_poll_interval_ms") or 250) / 1000, 5.0))
        threshold = max(0.0, min(float(contract.get("stability_difference_threshold") or 0.01), 1.0))
        required_pairs = max(1, min(int(contract.get("stable_pairs_required") or 2), 10))
        roi = contract.get("roi") if mode == "roi" else None
        sequence_dir = destination.with_suffix("")
        sequence_dir = sequence_dir.parent / f"{sequence_dir.name}-frames"
        sequence_dir.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout_seconds
        previous: Image.Image | None = None
        differences: list[float] = []
        stable_pairs = 0
        sample_count = 0
        final_sample: Path | None = None
        while True:
            sample_count += 1
            sample = sequence_dir / f"{sample_count:03d}.png"
            capture(sample)
            final_sample = sample
            with Image.open(sample) as opened:
                current = opened.convert("RGB")
            current = self._visual_stability_roi(current, roi)
            if previous is not None and previous.size == current.size:
                difference = ImageStat.Stat(ImageChops.difference(previous, current).convert("L")).mean[0] / 255
                differences.append(difference)
                stable_pairs = stable_pairs + 1 if difference <= threshold else 0
                if stable_pairs >= required_pairs:
                    break
            previous = current
            if time.monotonic() >= deadline:
                break
            time.sleep(min(poll_seconds, max(0, deadline - time.monotonic())))
        assert final_sample is not None
        shutil.copy2(final_sample, destination)
        verified = stable_pairs >= required_pairs
        return {
            "mode": mode,
            "verified": verified,
            "sample_count": sample_count,
            "stable_pairs": stable_pairs,
            "required_pairs": required_pairs,
            "difference_threshold": threshold,
            "max_pair_difference": max(differences) if differences else None,
            "last_pair_difference": differences[-1] if differences else None,
            "sequence_directory": str(sequence_dir),
            "reason": "stable" if verified else "stability_timeout",
        }

    @staticmethod
    def _visual_stability_roi(image: Image.Image, roi: object) -> Image.Image:
        if not isinstance(roi, dict):
            return image
        try:
            x = max(0.0, min(float(roi.get("x", 0)), 1.0))
            y = max(0.0, min(float(roi.get("y", 0)), 1.0))
            width = max(0.0, min(float(roi.get("width", 1)), 1.0 - x))
            height = max(0.0, min(float(roi.get("height", 1)), 1.0 - y))
        except (TypeError, ValueError):
            return image
        if width <= 0 or height <= 0:
            return image
        return image.crop((round(x * image.width), round(y * image.height),
                           max(round((x + width) * image.width), 1),
                           max(round((y + height) * image.height), 1)))

    def _query_replay_state(
        self,
        device_id: str,
        fields: list[str],
        timeout_seconds: float,
        selectors: list[dict] | None = None,
    ) -> dict:
        if not self.replay_bridge_hub:
            raise RuntimeError("ReplayBridge is required for game-state checkpoints")
        query_timeout = min(5.0, timeout_seconds)
        if selectors is None:
            return self.replay_bridge_hub.query_state(device_id, fields, query_timeout)
        return self.replay_bridge_hub.query_state(
            device_id, fields, query_timeout, selectors=selectors
        )

    @staticmethod
    def _map_names_match(current: str, expected: str) -> bool:
        def canonical(value: str) -> str:
            text = value.strip().replace("\\", "/").split("?", 1)[0]
            text = text.rsplit("/", 1)[-1].removesuffix(".umap").lower()
            if text.startswith("uedpie_"):
                parts = text.split("_", 2)
                text = parts[2] if len(parts) == 3 else text
            if len(text) > 2 and text[1] == "_" and text[0] in {"l", "b"}:
                text = text[2:]
            return text

        return bool(canonical(current)) and canonical(current) == canonical(expected)

    @staticmethod
    def _nested_state_value(state: dict, field: str):
        value: object = state
        for part in field.split("."):
            if not isinstance(value, dict):
                return None
            value = value.get(part)
        return value

    @staticmethod
    def _wait_for_local_log(path: Path, pattern: str, timeout_seconds: int) -> str:
        deadline = time.perf_counter() + timeout_seconds
        while time.perf_counter() < deadline:
            if path.exists() and pattern in path.read_text(encoding="utf-8", errors="replace"):
                return f"matched log pattern: {pattern}"
            time.sleep(0.2)
        raise RuntimeError(f"Timed out waiting for log pattern {pattern!r} in {path}")

    @staticmethod
    def _compare_state(observed, expected, operator: str) -> bool:
        if operator == "not_equals":
            return observed != expected
        if operator == "contains":
            return str(expected) in str(observed)
        if operator == "greater_than":
            return observed is not None and float(observed) > float(expected)
        if operator == "greater_than_or_equal":
            return observed is not None and float(observed) >= float(expected)
        if operator == "less_than":
            return observed is not None and float(observed) < float(expected)
        if operator == "less_than_or_equal":
            return observed is not None and float(observed) <= float(expected)
        return observed == expected

    def _dispatch_windows_command(
        self,
        command_type: str,
        payload: dict,
        pressed_keys: set[str],
        pressed_mouse: set[str],
    ) -> None:
        user32 = ctypes.windll.user32
        if command_type == "key":
            key = str(payload.get("key") or payload.get("name") or "")
            state = str(payload.get("state", "press"))
            self._windows_key(key, state)
            (pressed_keys.add if state == "press" else pressed_keys.discard)(key)
        elif command_type == "look":
            vector = payload.get("vector") or [0, 0]
            dx = int(float(vector[0]) * max(1, user32.GetSystemMetrics(0)))
            dy = int(float(vector[1]) * max(1, user32.GetSystemMetrics(1)))
            self._windows_mouse_move_relative(dx, dy)
        elif command_type == "button":
            name = str(payload.get("name", ""))
            state = str(payload.get("state", "press"))
            if name in {"fire", "aim"}:
                button = "left" if name == "fire" else "right"
                self._windows_mouse_button(button, state)
                (pressed_mouse.add if state == "press" else pressed_mouse.discard)(button)
            else:
                key = {
                    "jump": "SPACE",
                    "dodge": "SHIFT",
                    "sprint": "SHIFT",
                    "crouch": "CTRL",
                    "interact": "E",
                    "reload": "R",
                    "ability": "Q",
                    "escape": "ESC",
                    **{f"slot_{number}": str(number) for number in range(1, 6)},
                }.get(name)
                if key:
                    self._windows_key(key, state)
                    (pressed_keys.add if state == "press" else pressed_keys.discard)(key)
        elif command_type == "pointer":
            position = payload.get("position") or [0, 0]
            x, y = self._windows_viewport_point(float(position[0]), float(position[1]))
            self._windows_mouse_move_absolute(x, y)
            self._windows_mouse_button("left", str(payload.get("state", "press")))

    def _windows_key(self, key: str, state: str) -> None:
        code = self.KEY_CODES.get(key)
        if code:
            event = INPUT(type=1, ki=KEYBDINPUT(wVk=code, wScan=0, dwFlags=0 if state == "press" else 0x0002, time=0, dwExtraInfo=0))
            self._send_input(event)

    @staticmethod
    def _windows_mouse_button(button: str, state: str) -> None:
        flags = {
            ("left", "press"): 0x0002,
            ("left", "release"): 0x0004,
            ("right", "press"): 0x0008,
            ("right", "release"): 0x0010,
        }
        event = INPUT(type=0, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags[(button, state)], time=0, dwExtraInfo=0))
        InputRecordingService._send_input(event)

    @staticmethod
    def _windows_mouse_move_relative(dx: int, dy: int) -> None:
        event = INPUT(type=0, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=0x0001, time=0, dwExtraInfo=0))
        InputRecordingService._send_input(event)

    @staticmethod
    def _windows_mouse_move_absolute(x: int, y: int) -> None:
        user32 = ctypes.windll.user32
        virtual_x = int(user32.GetSystemMetrics(76))
        virtual_y = int(user32.GetSystemMetrics(77))
        virtual_w = max(1, int(user32.GetSystemMetrics(78)))
        virtual_h = max(1, int(user32.GetSystemMetrics(79)))
        normalized_x = round((x - virtual_x) * 65535 / max(1, virtual_w - 1))
        normalized_y = round((y - virtual_y) * 65535 / max(1, virtual_h - 1))
        event = INPUT(
            type=0,
            mi=MOUSEINPUT(
                dx=normalized_x,
                dy=normalized_y,
                mouseData=0,
                dwFlags=0x0001 | 0x8000 | 0x4000,
                time=0,
                dwExtraInfo=0,
            ),
        )
        InputRecordingService._send_input(event)

    @staticmethod
    def _send_input(event: INPUT) -> None:
        sent = ctypes.windll.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))
        if sent != 1:
            raise ctypes.WinError()

    @staticmethod
    def _windows_movement_keys(vector: list[float]) -> list[str]:
        x, y = float(vector[0]), float(vector[1])
        keys = []
        if y > 0.25:
            keys.append("W")
        elif y < -0.25:
            keys.append("S")
        if x > 0.25:
            keys.append("D")
        elif x < -0.25:
            keys.append("A")
        return keys

    @staticmethod
    def _windows_viewport_point(nx: float, ny: float) -> tuple[int, int]:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        rect = ctypes.wintypes.RECT()
        origin = ctypes.wintypes.POINT(0, 0)
        if hwnd and user32.GetClientRect(hwnd, ctypes.byref(rect)) and user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return (
                int(origin.x + max(0.0, min(1.0, nx)) * max(1, rect.right - rect.left)),
                int(origin.y + max(0.0, min(1.0, ny)) * max(1, rect.bottom - rect.top)),
            )
        return (
            int(max(0.0, min(1.0, nx)) * max(1, user32.GetSystemMetrics(0))),
            int(max(0.0, min(1.0, ny)) * max(1, user32.GetSystemMetrics(1))),
        )

    def _android_actions_from_steps(
        self,
        steps: list[dict],
        width: int,
        height: int,
    ) -> list[list[str]]:
        timeline: dict[int, list[tuple[int, str, dict]]] = {}

        def schedule(timestamp: int, priority: int, kind: str, payload: dict) -> None:
            timeline.setdefault(max(0, timestamp), []).append((priority, kind, payload))

        for step in steps:
            if not step.get("enabled", True):
                continue
            timestamp = int(step.get("at_ms", 0))
            step_type = step.get("type")
            if step_type in {"move", "look"}:
                duration = int(step.get("duration_ms", 0))
                schedule(timestamp, 1, step_type, {"vector": step.get("vector") or [0, 0]})
                schedule(timestamp + duration, 0, step_type, {"vector": [0, 0]})
            elif step_type == "button" and step.get("state") == "press":
                schedule(timestamp, 2, "button", step)
            elif step_type == "key" and step.get("state") == "press":
                schedule(timestamp, 2, "key", step)
            elif step_type in {"ui_tap", "ui_swipe"}:
                schedule(timestamp, 2, step_type, step)
            elif step_type == "checkpoint":
                schedule(timestamp, -1, "checkpoint", step)

        actions: list[list[str]] = []
        previous_t = 0
        move_vector = [0.0, 0.0]
        look_vector = [0.0, 0.0]

        def add_sleep(timestamp: int) -> None:
            nonlocal previous_t
            gap = timestamp - previous_t
            if gap >= 20:
                actions.append(["sleep", str(round(gap / 1000.0, 3))])
            previous_t = max(previous_t, timestamp)

        for timestamp in sorted(timeline):
            add_sleep(timestamp)
            axis_changed = False
            discrete: list[tuple[str, dict]] = []
            for _priority, kind, payload in sorted(timeline[timestamp], key=lambda item: item[0]):
                if kind == "move":
                    move_vector = [float(value) for value in payload["vector"]]
                    axis_changed = True
                elif kind == "look":
                    look_vector = [float(value) for value in payload["vector"]]
                    axis_changed = True
                else:
                    discrete.append((kind, payload))

            if axis_changed:
                actions.append(
                    self._android_joystick_axes(
                        left_x=self._clamp_float(move_vector[0], -1.0, 1.0),
                        left_y=self._clamp_float(-move_vector[1], -1.0, 1.0),
                        right_x=self._clamp_float(look_vector[0] * 8.0, -1.0, 1.0),
                        right_y=self._clamp_float(look_vector[1] * 8.0, -1.0, 1.0),
                    )
                )

            for kind, payload in discrete:
                if kind == "checkpoint":
                    actions.append(["checkpoint", json.dumps(payload, ensure_ascii=False)])
                elif kind == "button":
                    key_name = {
                        "jump": "BUTTON_A",
                        "interact": "BUTTON_X",
                        "reload": "BUTTON_X",
                        "fire": "BUTTON_R2",
                        "aim": "BUTTON_L2",
                        "crouch": "BUTTON_B",
                        "ability": "BUTTON_Y",
                        "sprint": "BUTTON_THUMBL",
                    }.get(str(payload.get("name", "")))
                    if key_name:
                        actions.append(["input", "gamepad", "keyevent", key_name])
                    elif payload.get("name") == "escape":
                        actions.append(["input", "keyevent", "111"])
                elif kind == "key":
                    android_key = {"SPACE": "62", "ESC": "111"}.get(str(payload.get("name", "")))
                    if android_key:
                        actions.append(["input", "keyevent", android_key])
                elif kind == "ui_tap":
                    position = payload.get("position") or [0, 0]
                    actions.append(
                        ["input", "tap", str(int(width * float(position[0]))), str(int(height * float(position[1])))]
                    )
                elif kind == "ui_swipe":
                    start = payload.get("start") or [0, 0]
                    end = payload.get("end") or [0, 0]
                    actions.append(
                        [
                            "input",
                            "swipe",
                            str(int(width * float(start[0]))),
                            str(int(height * float(start[1]))),
                            str(int(width * float(end[0]))),
                            str(int(height * float(end[1]))),
                            str(max(80, int(payload.get("duration_ms", 80)))),
                        ]
                    )
        return actions

    @staticmethod
    def _android_joystick_axes(
        left_x: float = 0.0,
        left_y: float = 0.0,
        right_x: float = 0.0,
        right_y: float = 0.0,
    ) -> list[str]:
        left_x = 0.0 if abs(left_x) < 0.0005 else left_x
        left_y = 0.0 if abs(left_y) < 0.0005 else left_y
        right_x = 0.0 if abs(right_x) < 0.0005 else right_x
        right_y = 0.0 if abs(right_y) < 0.0005 else right_y
        return [
            "input",
            "joystick",
            "motionevent",
            "MOVE",
            "0",
            "0",
            "--axis",
            f"X,{left_x:.3f}",
            "--axis",
            f"Y,{left_y:.3f}",
            "--axis",
            f"Z,{right_x:.3f}",
            "--axis",
            f"RZ,{right_y:.3f}",
            "--axis",
            f"RX,{right_x:.3f}",
            "--axis",
            f"RY,{right_y:.3f}",
        ]

    def _android_actions_from_events(self, events: list[dict], width: int, height: int) -> list[list[str]]:
        actions: list[list[str]] = []
        move_keys: set[str] = set()
        move_started_at: int | None = None
        look_started_at: int | None = None
        look_last_at: int | None = None
        look_dx = 0.0
        look_dy = 0.0
        left_down = False
        previous_t = 0

        def add_sleep_until(timestamp: int) -> None:
            nonlocal previous_t
            gap = max(0, timestamp - previous_t)
            if gap >= 180:
                actions.append(["sleep", str(round(min(gap / 1000.0, 1.5), 3))])
            previous_t = max(previous_t, timestamp)

        def tap(x_ratio: float, y_ratio: float) -> None:
            actions.append(["input", "tap", str(int(width * x_ratio)), str(int(height * y_ratio))])

        def gamepad_key(key_name: str) -> None:
            actions.append(["input", "gamepad", "keyevent", key_name])

        def joystick_axes(left_x: float = 0.0, left_y: float = 0.0, right_x: float = 0.0, right_y: float = 0.0) -> list[str]:
            return [
                "input",
                "joystick",
                "motionevent",
                "MOVE",
                "0",
                "0",
                "--axis",
                f"X,{left_x:.3f}",
                "--axis",
                f"Y,{left_y:.3f}",
                "--axis",
                f"Z,{right_x:.3f}",
                "--axis",
                f"RZ,{right_y:.3f}",
                "--axis",
                f"RX,{right_x:.3f}",
                "--axis",
                f"RY,{right_y:.3f}",
            ]

        def reset_joystick() -> None:
            actions.append(joystick_axes())

        def flush_look() -> None:
            nonlocal look_started_at, look_last_at, look_dx, look_dy
            if look_started_at is None or look_last_at is None:
                return
            if abs(look_dx) + abs(look_dy) >= 0.002:
                duration = max(60, min(350, look_last_at - look_started_at))
                right_x = self._clamp_float(look_dx * 8.0, -1.0, 1.0)
                right_y = self._clamp_float(look_dy * 8.0, -1.0, 1.0)
                if abs(right_x) + abs(right_y) >= 0.08:
                    actions.append(joystick_axes(right_x=right_x, right_y=right_y))
                    actions.append(["sleep", str(round(duration / 1000.0, 3))])
                    reset_joystick()
            look_started_at = None
            look_last_at = None
            look_dx = 0.0
            look_dy = 0.0

        def flush_move(until_t: int) -> None:
            nonlocal move_started_at
            if move_started_at is None or not move_keys:
                move_started_at = None
                return
            duration = until_t - move_started_at
            if duration < 80:
                move_started_at = until_t
                return
            x_axis = (1 if "D" in move_keys else 0) - (1 if "A" in move_keys else 0)
            y_axis = (1 if "S" in move_keys else 0) - (1 if "W" in move_keys else 0)
            if x_axis or y_axis:
                length = math.hypot(x_axis, y_axis)
                left_x = x_axis / length
                left_y = y_axis / length
                for chunk in self._duration_chunks(duration, 1100):
                    actions.append(joystick_axes(left_x=left_x, left_y=left_y))
                    actions.append(["sleep", str(round(chunk / 1000.0, 3))])
                    reset_joystick()
            move_started_at = until_t if move_keys else None

        for event in events:
            event_t = int(event.get("t", previous_t))
            event_type = event.get("type")
            if event_type != "mouse_move":
                flush_look()

            if event_type in {"key_down", "key_up"} and event.get("key") in {"W", "A", "S", "D"}:
                flush_move(event_t)
                key = str(event.get("key"))
                if event_type == "key_down":
                    move_keys.add(key)
                    if move_started_at is None:
                        move_started_at = event_t
                else:
                    move_keys.discard(key)
                    move_started_at = event_t if move_keys else None
                previous_t = max(previous_t, event_t)
                continue

            add_sleep_until(event_t)

            if event_type == "key_down":
                key_name = event.get("key")
                if key_name == "SPACE":
                    gamepad_key("BUTTON_A")
                elif key_name in {"E", "F"}:
                    gamepad_key("BUTTON_X")
                elif key_name == "R":
                    gamepad_key("BUTTON_X")
                elif key_name == "ESC":
                    actions.append(["input", "keyevent", "111"])
            elif event_type == "mouse_down" and event.get("button") == "left":
                left_down = True
            elif event_type == "mouse_up" and event.get("button") == "left" and left_down:
                gamepad_key("BUTTON_R2")
                left_down = False
            elif event_type in {"mouse_down", "mouse_up"} and event.get("button") == "right":
                continue
            elif event_type == "mouse_move":
                ndx = float(event.get("ndx", 0))
                ndy = float(event.get("ndy", 0))
                if abs(ndx) + abs(ndy) >= 0.001:
                    if look_last_at is not None and event_t - look_last_at > 180:
                        flush_look()
                    if look_started_at is None:
                        look_started_at = event_t
                    look_last_at = event_t
                    look_dx += ndx
                    look_dy += ndy
                    if abs(look_dx) + abs(look_dy) >= 0.025:
                        flush_look()

        flush_look()
        last_t = max([int(event.get("t", 0)) for event in events], default=previous_t)
        flush_move(last_t)
        return actions

    def _android_screen_size(self, device_id: str) -> tuple[int, int]:
        current = self._android_current_display_size(device_id)
        if current:
            return current
        try:
            output = subprocess.check_output(
                [self.adb_service.adb_path, "-s", device_id, "shell", "wm", "size"],
                text=True,
                timeout=5,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return 1920, 1080
        numbers = [int(value) for value in output.replace("x", " ").split() if value.isdigit()]
        if len(numbers) >= 2:
            width, height = numbers[-2], numbers[-1]
            return (max(width, height), min(width, height))
        return 1920, 1080

    def _android_server_address(self, device_id: str) -> str:
        """Select the host LAN address routable from the physical Android device."""
        try:
            route_output = subprocess.check_output(
                [self.adb_service.adb_path, "-s", device_id, "shell", "ip", "route"],
                text=True,
                timeout=5,
                errors="replace",
            )
            match = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", route_output)
            if match:
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    probe.connect((match.group(1), 9))
                    return str(probe.getsockname()[0])
                finally:
                    probe.close()
        except (OSError, subprocess.SubprocessError):
            pass
        candidates = socket.gethostbyname_ex(socket.gethostname())[2]
        return next((address for address in candidates if not address.startswith("127.")), "127.0.0.1")

    def _assert_android_can_reach_server(
        self, device_id: str, host_address: str, port: int = 7777
    ) -> None:
        if not self.adb_service.adb_path or device_id.startswith("demo-"):
            return
        route = ""
        completed = subprocess.run(
            [self.adb_service.adb_path, "-s", device_id, "shell", "ping", "-c", "1", "-W", "2", host_address],
            text=True,
            timeout=8,
            capture_output=True,
            errors="replace",
            check=False,
        )
        output = "\n".join(part.strip() for part in (completed.stdout, completed.stderr) if part.strip())
        if completed.returncode == 0:
            return
        try:
            route = subprocess.check_output(
                [self.adb_service.adb_path, "-s", device_id, "shell", "ip", "route"],
                text=True,
                timeout=5,
                errors="replace",
            ).strip()
        except (OSError, subprocess.SubprocessError):
            pass
        if self._android_route_contains_host(route, host_address):
            # Windows often blocks ICMP echo on public Wi-Fi while still allowing the
            # LyraServer UDP rule. Do not reject a same-subnet device only because
            # ping is disabled; the Unreal connection attempt below is authoritative.
            return
        detail = output or f"ping exit code {completed.returncode}"
        if route:
            detail = f"{detail}; device route: {route}"
        raise RuntimeError(
            "Android 设备无法访问 Windows 服务端地址 "
            f"{host_address}:{port}；请确认手机和电脑在同一可互通网络，或关闭 Wi-Fi/AP 隔离。"
            f"诊断：{detail}"
        )

    @staticmethod
    def _android_route_contains_host(route_output: str, host_address: str) -> bool:
        try:
            host = ipaddress.ip_address(host_address)
        except ValueError:
            return False
        for line in route_output.splitlines():
            match = re.search(r"\b(\d+\.\d+\.\d+\.\d+/\d+)\b", line)
            if not match:
                continue
            try:
                if host in ipaddress.ip_network(match.group(1), strict=False):
                    return True
            except ValueError:
                continue
        return False

    def _android_current_display_size(self, device_id: str) -> tuple[int, int] | None:
        try:
            output = subprocess.check_output(
                [self.adb_service.adb_path, "-s", device_id, "shell", "dumpsys", "window", "displays"],
                text=True,
                timeout=5,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return None
        rects = []
        for line in output.splitlines():
            if "mUnrestricted=" not in line and "mDisplayFrames" not in line:
                continue
            for match in re.finditer(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", line):
                width = abs(int(match.group(3)) - int(match.group(1)))
                height = abs(int(match.group(4)) - int(match.group(2)))
                if width > 100 and height > 100:
                    rects.append((width, height))
        if not rects:
            return None
        return max(rects, key=lambda item: item[0] * item[1])

    @staticmethod
    def _normalize_map_name(map_name: str) -> str:
        text = (map_name or "").strip()
        if text.endswith(".umap"):
            text = text[:-5]
        return text or "/ShooterMaps/Maps/L_Expanse"

    @staticmethod
    def _scale_point(event: dict, width: int, height: int) -> tuple[int, int]:
        return int(float(event.get("nx", 0)) * width), int(float(event.get("ny", 0)) * height)

    @staticmethod
    def _clamp_int(value: int, low: int, high: int) -> int:
        return max(low, min(high, value))

    @staticmethod
    def _clamp_float(value: float, low: float, high: float) -> float:
        return max(low, min(high, value))

    @staticmethod
    def _duration_chunks(duration_ms: int, max_chunk_ms: int) -> list[int]:
        chunks = []
        remaining = max(80, min(duration_ms, 15000))
        while remaining > 0:
            chunk = min(max_chunk_ms, remaining)
            chunks.append(max(80, int(chunk)))
            remaining -= chunk
        return chunks

    @staticmethod
    def _mouse_event(
        t: int,
        event_type: str,
        button: str,
        x: int,
        y: int,
        screen_w: int,
        screen_h: int,
        dx: int = 0,
        dy: int = 0,
    ) -> dict:
        return {
            "t": t,
            "type": event_type,
            "button": button,
            "x": x,
            "y": y,
            "dx": dx,
            "dy": dy,
            "nx": round(x / screen_w, 6),
            "ny": round(y / screen_h, 6),
            "ndx": round(dx / screen_w, 6),
            "ndy": round(dy / screen_h, 6),
        }

    def _get_session(self, session_id: str) -> RecordingSession:
        with self._lock:
            session = self._sessions.get(session_id)
        if not session:
            raise KeyError(session_id)
        return session

    def _load_recording(self, recording_path: str) -> dict:
        data = json.loads(Path(recording_path).read_text(encoding="utf-8"))
        return self.action_compiler.upgrade_legacy(data)

    def _session_view(self, session: RecordingSession) -> dict:
        view = {
            "id": session.id,
            "name": session.name,
            "description": session.description,
            "map_name": session.map_name,
            "profile": session.profile,
            "status": session.status,
            "started_at": session.started_at,
            "event_count": len(session.events),
            "target_locked": session.window_handle is not None and int(session.viewport.get("width", 1)) > 1,
            "game_recorder_ready": session.native_recording_started,
            "game_recorder_error": session.native_error,
            "bot_count_source": "map_default" if session.requested_bot_count is None else "explicit",
            "requested_bot_count": session.requested_bot_count,
            "bot_count": session.actual_bot_count,
        }
        if session.status == "saved":
            view["action_count"] = len(self.action_compiler.compile(session.events, session.profile))
        return view

    @staticmethod
    def _saved_recording_view(data: dict, path: Path) -> dict:
        environment = data.get("test_environment") or {}
        return {
            "id": data["id"],
            "name": data["name"],
            "description": data.get("description", ""),
            "map_name": data["map_name"],
            "profile": data["profile"],
            "status": "saved",
            "started_at": data["started_at"],
            "event_count": len(data["raw_events"]),
            "action_count": len(data["actions"]),
            "warning_count": len(data.get("conversion_warnings", [])),
            "path": str(path),
            "bot_count": environment.get("bot_count"),
            "bot_count_source": environment.get("bot_count_source", "legacy"),
            "network_compatible": environment.get("legacy_standalone") is not True,
        }

    def fail_evidence(
        self,
        run_id: str,
        target_platform: str,
        device_id: str,
        package_name: str,
        error: Exception,
    ) -> None:
        run_dir = self._evidence_dirs.get(run_id)
        if not run_dir:
            return
        try:
            if target_platform == "android" and self.adb_service.adb_path:
                self.adb_service.capture_screenshot(device_id, run_dir / "final.png")
                environment = self._android_environment(device_id, package_name)
            else:
                self._capture_windows_screenshot(run_dir / "final.png")
                environment = {"platform": "windows"}
        except Exception as screenshot_error:
            environment = {"screenshot_error": str(screenshot_error)}
        self.evidence.append(run_dir, {"event": "failure", "error": str(error)})
        self.evidence.finish(run_dir, "failed", str(error), environment)

    def _start_evidence(
        self,
        run_id: str | None,
        recording: dict,
        platform: str,
        device_id: str,
        execution_mode: str,
    ) -> Path | None:
        if not run_id:
            return None
        run_dir = self.evidence.start(
            run_id,
            recording,
            platform,
            device_id,
            {
                "execution_mode": execution_mode,
            },
        )
        self._evidence_dirs[run_id] = run_dir
        return run_dir

    def _android_environment(self, device_id: str, package_name: str) -> dict:
        device = next((item for item in self.adb_service.list_devices() if item.id == device_id), None)
        width, height = self._android_screen_size(device_id)
        return {
            "device_id": device_id,
            "model": device.model if device else "unknown",
            "android_version": device.android_version if device else "unknown",
            "package_name": package_name,
            "display": {"width": width, "height": height, "orientation": "landscape" if width >= height else "portrait"},
        }

    @staticmethod
    def _capture_windows_screenshot(destination: Path, hwnd: int | None = None) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        escaped = str(destination).replace("'", "''")
        if hwnd:
            # Capture the UE window itself. The replay is semantic and the user
            # may focus another application while it runs, so a desktop grab is
            # not valid replay evidence.
            script = (
                "Add-Type -AssemblyName System.Drawing; "
                "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; "
                "public static class WinCapture { "
                "[StructLayout(LayoutKind.Sequential)] public struct RECT { "
                "public int Left; public int Top; public int Right; public int Bottom; } "
                "[DllImport(\"user32.dll\")] public static extern bool GetWindowRect(IntPtr h, out RECT r); "
                "[DllImport(\"user32.dll\")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint flags); }'; "
                "$r=New-Object WinCapture+RECT; $h=[IntPtr]"
                f"{int(hwnd)}; "
                "if(-not [WinCapture]::GetWindowRect($h,[ref]$r)){exit 2}; "
                "$w=$r.Right-$r.Left; $ht=$r.Bottom-$r.Top; if($w -le 0 -or $ht -le 0){exit 3}; "
                "$i=New-Object System.Drawing.Bitmap $w,$ht; "
                "$g=[System.Drawing.Graphics]::FromImage($i); $dc=$g.GetHdc(); "
                "$ok=[WinCapture]::PrintWindow($h,$dc,2); $g.ReleaseHdc($dc); "
                f"if($ok){{$i.Save('{escaped}',[System.Drawing.Imaging.ImageFormat]::Png)}}else{{exit 4}}; "
                "$g.Dispose(); $i.Dispose()"
            )
        else:
            script = (
                "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                "$b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
                "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
                "$g=[System.Drawing.Graphics]::FromImage($i); "
                "$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); "
                f"$i.Save('{escaped}',[System.Drawing.Imaging.ImageFormat]::Png); "
                "$g.Dispose(); $i.Dispose()"
            )
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            text=True,
            timeout=20,
            capture_output=True,
            errors="replace",
            check=False,
        )
        if completed.returncode != 0 or not destination.exists():
            raise RuntimeError((completed.stderr or completed.stdout or "Windows screenshot failed").strip())

    @staticmethod
    def _atomic_write_recording(path: Path, data: dict) -> None:
        temporary_path = path.with_suffix(f"{path.suffix}.{uuid.uuid4().hex}.tmp")
        try:
            temporary_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
