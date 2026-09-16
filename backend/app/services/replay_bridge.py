from __future__ import annotations

import asyncio
from bisect import bisect_right
import json
import math
import threading
import uuid
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ReplayBridgeConnection:
    device_id: str
    websocket: Any
    loop: asyncio.AbstractEventLoop
    pending_events: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    event_condition: threading.Condition = field(default_factory=threading.Condition)
    connected_at: float = field(default_factory=time.time)


class ReplayBridgeHub:
    """Thread-safe command/event hub for the Unreal in-game ReplayBridge."""

    def __init__(self) -> None:
        self._connections: dict[str, ReplayBridgeConnection] = {}
        self._recent_disconnects: dict[str, ReplayBridgeConnection] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _record_event(connection: ReplayBridgeConnection, event: dict) -> dict:
        event["received_at"] = time.time()
        with connection.event_condition:
            connection.history.append(dict(event))
            if len(connection.history) > 5000:
                del connection.history[:-2500]
            connection.pending_events.append(event)
            connection.event_condition.notify_all()
        return event

    async def attach(self, device_id: str, websocket: Any) -> ReplayBridgeConnection:
        offered_protocols = str(websocket.headers.get("sec-websocket-protocol", ""))
        selected_protocol = next(
            (item.strip() for item in offered_protocols.split(",") if item.strip()),
            None,
        )
        await websocket.accept(subprotocol=selected_protocol)
        connection = ReplayBridgeConnection(device_id=device_id, websocket=websocket, loop=asyncio.get_running_loop())
        with self._lock:
            previous = self._connections.get(device_id)
            self._connections[device_id] = connection
            self._recent_disconnects.pop(device_id, None)
        if previous:
            try:
                await previous.websocket.close(code=1000)
            except Exception:
                pass
        return connection

    def detach(self, connection: ReplayBridgeConnection) -> None:
        with self._lock:
            if self._connections.get(connection.device_id) is connection:
                self._connections.pop(connection.device_id, None)
                self._recent_disconnects[connection.device_id] = connection
        self._record_event(
            connection,
            {
                "event": "bridge_disconnected",
                "detail": f"ReplayBridge connection closed for device={connection.device_id}",
            },
        )

    def ingest(self, connection: ReplayBridgeConnection, text: str) -> None:
        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            event = {"event": "invalid_json", "raw": text[:500]}
        self._record_event(connection, event)

    def events_since(self, device_id: str, received_at: float) -> list[dict]:
        connection = self.wait_connected(device_id, 0.1)
        with connection.event_condition:
            return [dict(event) for event in connection.history if float(event.get("received_at", 0)) >= received_at]

    def connected_devices(self) -> list[dict]:
        with self._lock:
            return [
                {"device_id": item.device_id, "connected_at": item.connected_at}
                for item in self._connections.values()
            ]

    def wait_connected(self, device_id: str, timeout_seconds: float) -> ReplayBridgeConnection:
        deadline = time.perf_counter() + timeout_seconds
        while time.perf_counter() < deadline:
            with self._lock:
                connection = self._connections.get(device_id)
            if connection:
                return connection
            time.sleep(0.1)
        raise RuntimeError(f"ReplayBridge did not connect for device={device_id} within {timeout_seconds:g}s")

    def clear_events(self, device_id: str, *, event_prefix: str | None = None) -> None:
        connection = self.wait_connected(device_id, 0.1)
        with connection.event_condition:
            if event_prefix is None:
                connection.pending_events.clear()
            else:
                connection.pending_events[:] = [event for event in connection.pending_events
                    if not str(event.get("event", "")).startswith(event_prefix)]

    def prepare_test_environment(
        self, device_id: str, options: dict, timeout_seconds: float = 90
    ) -> dict:
        deadline = time.perf_counter() + timeout_seconds
        last_detail = ""
        while time.perf_counter() < deadline:
            self.clear_events(device_id)
            self.send(device_id, {"action": "prepare_test", "options": options})
            event = self.wait_for_event(
                device_id, {"test_ready", "test_not_ready"}, min(10, timeout_seconds)
            )
            if event.get("event") == "test_ready":
                return event
            last_detail = str(event.get("detail") or event)
            time.sleep(1)
        raise RuntimeError(f"Server test environment did not become ready: {last_detail}")

    def send(self, device_id: str, payload: dict, timeout_seconds: float = 10) -> None:
        connection = self.wait_connected(device_id, timeout_seconds)
        future = asyncio.run_coroutine_threadsafe(
            connection.websocket.send_text(json.dumps(payload, ensure_ascii=False)),
            connection.loop,
        )
        future.result(timeout=timeout_seconds)

    def wait_for_event(
        self,
        device_id: str,
        event_names: set[str],
        timeout_seconds: float,
        request_id: str | None = None,
    ) -> dict:
        try:
            connection = self.wait_connected(device_id, min(timeout_seconds, 5))
        except RuntimeError:
            with self._lock:
                connection = self._recent_disconnects.get(device_id)
            if not connection:
                raise
        deadline = time.perf_counter() + timeout_seconds
        while True:
            with connection.event_condition:
                disconnect = next(
                    (event for event in connection.pending_events if event.get("event") == "bridge_disconnected"),
                    None,
                )
                if disconnect:
                    raise RuntimeError(
                        f"ReplayBridge disconnected while waiting for {sorted(event_names)} on {device_id}; "
                        f"detail={disconnect.get('detail', '')}"
                    )
                for index, event in enumerate(connection.pending_events):
                    if str(event.get("event")) not in event_names:
                        continue
                    if request_id is not None and event.get("request_id") != request_id:
                        continue
                    return connection.pending_events.pop(index)
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                connection.event_condition.wait(timeout=min(0.5, remaining))
        with connection.event_condition:
            seen = connection.history[-5:]
        raise RuntimeError(
            f"ReplayBridge timed out waiting for {sorted(event_names)} on {device_id}; last_events={seen[-5:]}"
        )

    def query_state(
        self,
        device_id: str,
        fields: list[str],
        timeout_seconds: float = 5,
        selectors: list[dict] | None = None,
        player_id: int | None = None,
    ) -> dict:
        request_id = str(uuid.uuid4())
        payload = {"action": "query_state", "request_id": request_id, "fields": fields}
        if selectors:
            payload["selectors"] = selectors
        if player_id is not None:
            payload["player_id"] = int(player_id)
        self.send(
            device_id,
            payload,
            timeout_seconds=timeout_seconds,
        )
        event = self.wait_for_event(
            device_id,
            {"state_snapshot", "state_query_failed"},
            timeout_seconds=timeout_seconds,
            request_id=request_id,
        )
        if event.get("event") == "state_query_failed":
            raise RuntimeError(f"ReplayBridge state query failed: {event.get('detail') or event}")
        return event.get("state") or {}

    def begin_observation_window(
        self,
        device_id: str,
        run_id: str,
        timeout_seconds: float = 10,
    ) -> dict:
        return self._observation_window_request(
            device_id,
            "begin_observation_window",
            {"observation_window_started", "observation_window_failed"},
            run_id,
            timeout_seconds,
        )

    def end_observation_window(
        self,
        device_id: str,
        run_id: str,
        timeout_seconds: float = 15,
    ) -> dict:
        return self._observation_window_request(
            device_id,
            "end_observation_window",
            {"observation_window_stopped", "observation_window_failed"},
            run_id,
            timeout_seconds,
        )

    def _observation_window_request(
        self,
        device_id: str,
        action: str,
        event_names: set[str],
        run_id: str,
        timeout_seconds: float,
    ) -> dict:
        request_id = str(uuid.uuid4())
        self.send(
            device_id,
            {"action": action, "request_id": request_id, "run_id": run_id},
            timeout_seconds=timeout_seconds,
        )
        event = self.wait_for_event(
            device_id,
            event_names,
            timeout_seconds=timeout_seconds,
            request_id=request_id,
        )
        if event.get("event") == "observation_window_failed":
            raise RuntimeError(f"ReplayBridge observation window failed: {event.get('detail') or event}")
        return event

    def start_performance_fault(
        self,
        device_id: str,
        fault: dict,
        timeout_seconds: float = 10,
    ) -> tuple[str, dict]:
        request_id = str(uuid.uuid4())
        self.send(
            device_id,
            {"action": "start_performance_fault", "request_id": request_id, "fault": fault},
            timeout_seconds=timeout_seconds,
        )
        event = self.wait_for_event(
            device_id,
            {"performance_fault_started", "performance_fault_failed"},
            timeout_seconds=timeout_seconds,
            request_id=request_id,
        )
        if event.get("event") == "performance_fault_failed":
            raise RuntimeError(f"ReplayBridge performance fault failed: {event.get('detail') or event}")
        return request_id, event

    def wait_performance_fault_finished(
        self,
        device_id: str,
        request_id: str,
        timeout_seconds: float,
    ) -> dict:
        return self.wait_for_event(
            device_id,
            {"performance_fault_stopped", "performance_fault_failed"},
            timeout_seconds=timeout_seconds,
            request_id=request_id,
        )

    def stop_performance_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        request_id = str(uuid.uuid4())
        self.send(
            device_id,
            {"action": "stop_performance_fault", "request_id": request_id},
            timeout_seconds=timeout_seconds,
        )
        return self.wait_for_event(
            device_id,
            {"performance_fault_stopped", "performance_fault_failed"},
            timeout_seconds=timeout_seconds,
            request_id=request_id,
        )

    def query_performance_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        request_id = str(uuid.uuid4())
        self.send(
            device_id,
            {"action": "query_performance_fault", "request_id": request_id},
            timeout_seconds=timeout_seconds,
        )
        return self.wait_for_event(
            device_id,
            {"performance_fault_state"},
            timeout_seconds=timeout_seconds,
            request_id=request_id,
        )

    def start_network_fault(
        self, device_id: str, fault: dict, timeout_seconds: float = 5
    ) -> tuple[str, dict]:
        request_id = str(uuid.uuid4())
        self.send(
            device_id,
            {"action": "start_network_fault", "request_id": request_id, "fault": fault},
            timeout_seconds=timeout_seconds,
        )
        event = self.wait_for_event(
            device_id,
            {"network_fault_started", "network_fault_failed"},
            timeout_seconds,
            request_id=request_id,
        )
        if event.get("event") == "network_fault_failed":
            raise RuntimeError(event.get("detail") or "network fault failed")
        return request_id, event

    def stop_network_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        request_id = str(uuid.uuid4())
        self.send(
            device_id,
            {"action": "stop_network_fault", "request_id": request_id},
            timeout_seconds=timeout_seconds,
        )
        event = self.wait_for_event(
            device_id,
            {"network_fault_stopped", "network_fault_failed"},
            timeout_seconds,
            request_id=request_id,
        )
        if event.get("event") == "network_fault_failed":
            raise RuntimeError(event.get("detail") or "network fault restore failed")
        return event

    def query_network_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        request_id = str(uuid.uuid4())
        self.send(
            device_id,
            {"action": "query_network_fault", "request_id": request_id},
            timeout_seconds=timeout_seconds,
        )
        return self.wait_for_event(
            device_id,
            {"network_fault_state"},
            timeout_seconds,
            request_id=request_id,
        )


class ReplayBridgeSequenceCompiler:
    """Converts platform-neutral Action IR into LyraTestAgent's runtime JSON sequence."""

    def compile(self, recording: dict) -> tuple[dict, list[str]]:
        output = []
        warnings = []
        source_schema_version = int(recording.get("schema_version") or 3)
        actions = [action for action in recording.get("actions", []) if action.get("enabled", True)]
        viewport = recording.get("viewport") or {}
        viewport_width = max(1.0, float(viewport.get("width") or viewport.get("screen_width") or 1.0))
        viewport_height = max(1.0, float(viewport.get("height") or viewport.get("screen_height") or 1.0))
        look_input_scale = recording.get("look_input_scale") or [0.5, 0.5]
        look_scale_x = float(look_input_scale[0]) if len(look_input_scale) >= 1 else 0.5
        look_scale_y = float(look_input_scale[1]) if len(look_input_scale) >= 2 else look_scale_x
        initial_pose = recording.get("initial_pose") or {}
        degree_look_actions = [
            action
            for action in actions
            if action.get("type") == "look" and action.get("units") == "degrees"
        ]
        can_reproject_legacy_moves = bool(initial_pose) and all(
            action.get("units") == "degrees"
            for action in actions
            if action.get("type") == "look"
        )
        yaw_times_ms: list[float] = []
        yaw_values: list[float] = []
        recorded_yaw = float(initial_pose.get("control_yaw", 0.0))
        for look_action in sorted(degree_look_actions, key=lambda item: float(item.get("at_ms", 0))):
            vector = look_action.get("vector") or [0, 0]
            recorded_yaw += float(vector[0])
            yaw_times_ms.append(float(look_action.get("at_ms", 0)))
            yaw_values.append(recorded_yaw)

        def yaw_at(at_ms: float) -> float:
            sample_index = bisect_right(yaw_times_ms, at_ms) - 1
            if sample_index >= 0:
                return yaw_values[sample_index]
            return float(initial_pose.get("control_yaw", 0.0))

        for index, action in enumerate(actions):
            at_seconds = max(0.0, float(action.get("at_ms", 0)) / 1000.0)
            action_type = action.get("type")
            base = {
                "type": "0",
                "game_time_sec": at_seconds,
                "wall_time_us": 0,
                "ability_class": "",
                "aim_direction": {"x": 0.0, "y": 0.0, "z": 0.0},
                "move_forward": 0.0,
                "move_right": 0.0,
                "is_sprinting": False,
                "yaw_delta": 0.0,
                "pitch_delta": 0.0,
                "duration_sec": max(0.0, float(action.get("duration_ms") or 0) / 1000.0),
                "input_name": "",
                "pressed": False,
                "camera_relative": True,
            }
            if action_type == "move":
                vector = action.get("vector") or [0, 0]
                camera_relative = action.get("camera_relative")
                if camera_relative is not False and can_reproject_legacy_moves:
                    start_ms = max(0.0, float(action.get("at_ms", 0)))
                    end_ms = start_ms + max(0.0, float(action.get("duration_ms") or 0))
                    boundaries = [start_ms]
                    if end_ms > start_ms:
                        boundaries.extend(time_ms for time_ms in yaw_times_ms if start_ms < time_ms < end_ms)
                        boundaries.append(end_ms)
                    else:
                        boundaries.append(start_ms)
                    right = float(vector[0])
                    forward = float(vector[1])
                    for segment_start, segment_end in zip(boundaries, boundaries[1:]):
                        yaw_radians = math.radians(yaw_at(segment_start))
                        world_x = forward * math.cos(yaw_radians) - right * math.sin(yaw_radians)
                        world_y = forward * math.sin(yaw_radians) + right * math.cos(yaw_radians)
                        segment = dict(base)
                        segment.update(
                            {
                                "game_time_sec": segment_start / 1000.0,
                                "duration_sec": max(0.0, segment_end - segment_start) / 1000.0,
                                "type": "2",
                                "move_forward": world_x,
                                "move_right": world_y,
                                "camera_relative": False,
                            }
                        )
                        output.append(segment)
                    continue
                base.update(
                    {
                        "type": "2",
                        "move_forward": float(vector[1]),
                        "move_right": float(vector[0]),
                        "camera_relative": True if camera_relative is None else bool(camera_relative),
                    }
                )
            elif action_type == "look":
                vector = action.get("vector") or [0, 0]
                is_degrees = action.get("units") == "degrees"
                base.update(
                    {
                        "type": "3",
                        # Look vectors are normalized mouse deltas. Lyra's Mouse2D
                        # action consumes mouse counts (then applies its X/Y
                        # sensitivity), not a percentage of a 360/180-degree turn.
                        # Reconstruct the recorded counts using the captured client
                        # area so replay follows the same input scale at any resolution.
                        "yaw_delta": float(vector[0]) if is_degrees else float(vector[0]) * viewport_width * look_scale_x,
                        "pitch_delta": float(vector[1]) if is_degrees else -float(vector[1]) * viewport_height * look_scale_y,
                    }
                )
            elif action_type in {"button", "key"}:
                base.update(
                    {
                        "type": "5",
                        "input_name": str(action.get("name", "")),
                        "pressed": action.get("state") == "press",
                    }
                )
            elif action_type == "wait":
                continue
            elif action_type == "checkpoint":
                warnings.append(f"action[{index}] checkpoint executes on host, not inside ReplayBridge")
                continue
            else:
                warnings.append(f"action[{index}] type={action_type} requires compatibility executor")
                continue
            output.append(base)

        if not output:
            raise ValueError("Recording has no ReplayBridge-compatible actions")

        state_samples = []
        if source_schema_version >= 4:
            for sample in recording.get("state_track") or []:
                location = sample.get("location") or [0.0, 0.0, 0.0]
                velocity = sample.get("velocity") or [0.0, 0.0, 0.0]
                control_rotation = sample.get("control_rotation") or [0.0, 0.0]
                camera_location = sample.get("camera_location") or [0.0, 0.0, 0.0]
                camera_rotation = sample.get("camera_rotation") or [0.0, 0.0, 0.0]

                def component(values: list, index: int) -> float:
                    return float(values[index]) if index < len(values) else 0.0

                def normalized_degrees(value: float) -> float:
                    normalized = (value + 180.0) % 360.0 - 180.0
                    return 0.0 if abs(normalized) < 1e-9 else normalized

                state_samples.append(
                    {
                        "game_time_sec": max(0.0, float(sample.get("at_ms") or 0) / 1000.0),
                        "wall_time_us": 0,
                        "location": {
                            "x": component(location, 0),
                            "y": component(location, 1),
                            "z": component(location, 2),
                        },
                        "velocity": {
                            "x": component(velocity, 0),
                            "y": component(velocity, 1),
                            "z": component(velocity, 2),
                        },
                        "control_yaw": normalized_degrees(component(control_rotation, 0)),
                        "control_pitch": normalized_degrees(component(control_rotation, 1)),
                        "camera_location": {
                            "x": component(camera_location, 0),
                            "y": component(camera_location, 1),
                            "z": component(camera_location, 2),
                        },
                        "camera_yaw": normalized_degrees(component(camera_rotation, 0)),
                        "camera_pitch": normalized_degrees(component(camera_rotation, 1)),
                        "camera_roll": normalized_degrees(component(camera_rotation, 2)),
                        "camera_fov": float(sample.get("camera_fov") or 0.0),
                        "movement_mode": int(sample.get("movement_mode") or 0),
                        "custom_movement_mode": int(sample.get("custom_movement_mode") or 0),
                    }
                )
            state_samples.sort(key=lambda sample: sample["game_time_sec"])

        runtime_schema_version = 4 if state_samples else 3
        action_end_sec = max(action["game_time_sec"] + action["duration_sec"] for action in output)
        state_end_sec = state_samples[-1]["game_time_sec"] if state_samples else 0.0
        return (
            {
                "schema_version": runtime_schema_version,
                "session_id": recording.get("id", "recording"),
                "platform": recording.get("source_platform", "windows"),
                "map_name": recording.get("map_name", ""),
                "actions": output,
                "state_samples": state_samples,
                "start_time_us": 0,
                "end_time_us": int(max(action_end_sec, state_end_sec) * 1_000_000),
                "has_initial_pose": bool(recording.get("initial_pose")),
                "initial_location": (recording.get("initial_pose") or {}).get("location", {"x": 0.0, "y": 0.0, "z": 0.0}),
                "initial_control_yaw": float((recording.get("initial_pose") or {}).get("control_yaw", 0.0)),
                "initial_control_pitch": float((recording.get("initial_pose") or {}).get("control_pitch", 0.0)),
            },
            warnings,
        )
