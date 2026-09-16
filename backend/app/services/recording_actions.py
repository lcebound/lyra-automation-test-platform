from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


RecordingProfile = str


class InputProfileConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: int = Field(default=1, ge=1)
    display_name: str
    mode: Literal["gameplay", "ui"]
    movement_keys: dict[str, list[float]] = Field(default_factory=dict)
    key_actions: dict[str, str] = Field(default_factory=dict)
    mouse_buttons: dict[str, str] = Field(default_factory=dict)
    look_group_gap_ms: int = Field(default=120, ge=16, le=2000)
    look_noise_threshold: float = Field(default=0.002, ge=0.0, le=1.0)
    ui_tap_distance: float = Field(default=0.025, ge=0.0, le=1.0)


class ViewportInfo(BaseModel):
    x: int = 0
    y: int = 0
    width: int = Field(default=1, ge=1)
    height: int = Field(default=1, ge=1)
    dpi_scale: float = Field(default=1.0, gt=0)
    dpi: int = Field(default=96, ge=48, le=960)
    screen_width: int = Field(default=1, ge=1)
    screen_height: int = Field(default=1, ge=1)
    orientation: Literal["landscape", "portrait", "square"] = "landscape"


class VisualCheckpointContract(BaseModel):
    """Versioned visual expectation attached to a state checkpoint."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    required: bool = False
    detector: Literal["rules", "baseline", "rules_and_baseline"] = "rules_and_baseline"
    roi: dict[str, float] | None = None
    policy: dict[str, Any] = Field(default_factory=dict)
    model_version: str = ""
    camera: str = ""
    quality: str = ""
    rhi: str = ""
    language: str = ""
    ui_scale: float = Field(default=1.0, gt=0, le=10)
    scene_version: str = ""
    scene_ready_verified: bool = False
    stability_mode: Literal["full_frame", "roi", "semantic"] = "full_frame"
    stability_timeout_ms: int = Field(default=3000, ge=200, le=30000)
    stability_poll_interval_ms: int = Field(default=250, ge=100, le=5000)
    stability_difference_threshold: float = Field(default=0.01, ge=0, le=1)
    stable_pairs_required: int = Field(default=2, ge=1, le=10)
    # Kept for schema-v4 compatibility. Runtime evidence, not this flag, is
    # authoritative for new analyses.
    stability_verified: bool = False


class ReplayAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at_ms: int = Field(ge=0)
    type: Literal["move", "look", "button", "key", "ui_tap", "ui_swipe", "wait", "checkpoint"]
    name: str | None = None
    state: Literal["press", "release"] | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    vector: list[float] | None = None
    units: Literal["normalized_mouse", "degrees"] | None = None
    # None keeps legacy keyboard recordings camera-relative. Native UE movement
    # samples explicitly set False because GetPendingMovementInputVector is
    # already expressed in world space.
    camera_relative: bool | None = None
    position: list[float] | None = None
    start: list[float] | None = None
    end: list[float] | None = None
    condition: str | None = None
    operator: Literal[
        "equals",
        "not_equals",
        "contains",
        "greater_than",
        "greater_than_or_equal",
        "less_than",
        "less_than_or_equal",
    ] | None = None
    expected: Any | None = None
    timeout_ms: int | None = Field(default=None, ge=0)
    poll_interval_ms: int | None = Field(default=None, ge=50, le=5000)
    selector: dict[str, Any] | None = None
    enabled: bool = True
    notes: str | None = None
    capture_screenshot: bool = True
    visual_inspection: VisualCheckpointContract | None = None

    @model_validator(mode="after")
    def validate_payload(self) -> "ReplayAction":
        if self.type in {"move", "look"} and (self.vector is None or self.duration_ms is None):
            raise ValueError(f"{self.type} requires vector and duration_ms")
        if self.type in {"button", "key"} and (not self.name or not self.state):
            raise ValueError(f"{self.type} requires name and state")
        if self.type == "ui_tap" and self.position is None:
            raise ValueError("ui_tap requires position")
        if self.type == "ui_swipe" and (self.start is None or self.end is None or self.duration_ms is None):
            raise ValueError("ui_swipe requires start, end, and duration_ms")
        if self.type == "wait" and self.duration_ms is None:
            raise ValueError("wait requires duration_ms")
        if self.type == "checkpoint" and not self.name:
            raise ValueError("checkpoint requires name")
        if self.visual_inspection is not None and self.type != "checkpoint":
            raise ValueError("visual_inspection is only valid for checkpoint actions")
        if self.visual_inspection is not None and not self.capture_screenshot:
            raise ValueError("visual_inspection requires capture_screenshot=true")
        if self.type == "checkpoint" and self.condition == "assert_actor_exists":
            selector = self.selector or {}
            if not any(str(selector.get(key) or "").strip() for key in ("actor_tag", "class_name", "name")):
                raise ValueError("assert_actor_exists requires actor_tag, class_name, or name")
        return self


class StateTrackSample(BaseModel):
    """Authoritative UE state sample used by schema-v4 closed-loop replay."""

    model_config = ConfigDict(extra="forbid")

    at_ms: int = Field(ge=0)
    location: list[float] = Field(min_length=3, max_length=3)
    velocity: list[float] = Field(min_length=3, max_length=3)
    control_rotation: list[float] = Field(min_length=2, max_length=2)
    camera_location: list[float] = Field(min_length=3, max_length=3)
    camera_rotation: list[float] = Field(min_length=3, max_length=3)
    camera_fov: float = 0.0
    movement_mode: int = Field(default=0, ge=0, le=255)
    custom_movement_mode: int = Field(default=0, ge=0, le=255)


class RecordingDocument(BaseModel):
    schema_version: Literal[3, 4] = 4
    id: str
    name: str
    description: str = ""
    map_name: str
    started_at: str
    saved_at: str
    source_platform: Literal["windows"] = "windows"
    profile: RecordingProfile = "lyra_gameplay"
    profile_version: int = Field(default=1, ge=1)
    coordinate_space: Literal["normalized_viewport"] = "normalized_viewport"
    viewport: ViewportInfo
    # Low-level Windows hook coordinates have already passed through the OS
    # pointer acceleration curve, while UE Mouse2D uses raw mouse counts.
    # Persist the capture-to-raw calibration so Android and Windows replay use
    # the same input magnitude. The current recorder host uses 2x acceleration.
    look_input_scale: list[float] = Field(default_factory=lambda: [0.5, 0.5], min_length=2, max_length=2)
    initial_pose: dict[str, Any] | None = None
    test_environment: dict[str, Any] = Field(
        default_factory=lambda: {"seed": 1001, "bot_count": 0, "team_id": 1}
    )
    raw_events: list[dict[str, Any]] = Field(default_factory=list)
    actions: list[ReplayAction] = Field(default_factory=list)
    state_track: list[StateTrackSample] = Field(default_factory=list)
    conversion_warnings: list[str] = Field(default_factory=list)
    modified_at: str | None = None


class InputActionCompiler:
    """Converts platform input into deterministic, platform-neutral replay actions."""

    def __init__(self, profile_dir: Path | None = None) -> None:
        self.profile_dir = profile_dir or Path(__file__).resolve().parents[1] / "profiles"

    def list_profiles(self) -> list[dict[str, Any]]:
        profiles = []
        for path in sorted(self.profile_dir.glob("*.json")):
            try:
                profile = InputProfileConfig.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            profiles.append(profile.model_dump(mode="json"))
        return profiles

    def load_profile(self, profile_id: RecordingProfile) -> InputProfileConfig:
        path = self.profile_dir / f"{profile_id}.json"
        if not path.exists():
            raise ValueError(f"Unknown input profile: {profile_id}")
        return InputProfileConfig.model_validate_json(path.read_text(encoding="utf-8"))

    def compile(self, events: list[dict[str, Any]], profile: RecordingProfile) -> list[dict[str, Any]]:
        actions, _warnings = self.compile_with_diagnostics(events, profile)
        return actions

    def compile_with_diagnostics(
        self,
        events: list[dict[str, Any]],
        profile: RecordingProfile,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        ordered = sorted(events, key=lambda event: int(event.get("t", 0)))
        config = self.load_profile(profile)
        if config.mode == "ui":
            actions = self._compile_ui(ordered, config)
        else:
            actions = [
                *self._compile_movement(ordered, config),
                *self._compile_look(ordered, config),
                *self._compile_gameplay_buttons(ordered, config),
            ]
        actions.sort(key=lambda action: (action["at_ms"], self._priority(action["type"])))
        validated = [ReplayAction.model_validate(action).model_dump(exclude_none=True, exclude_defaults=True) for action in actions]
        return validated, self._conversion_warnings(ordered, config)

    def upgrade_legacy(self, data: dict[str, Any]) -> dict[str, Any]:
        if data.get("schema_version") in {3, 4}:
            return RecordingDocument.model_validate(data).model_dump(mode="json")

        events = list(data.get("events") or data.get("raw_events") or [])
        profile: RecordingProfile = str(data.get("profile") or "lyra_gameplay")
        width, height = self._legacy_viewport(events)
        actions, warnings = self.compile_with_diagnostics(events, profile)
        profile_version = int(data.get("profile_version") or 1)
        if profile == "lyra_gameplay" and profile_version == 1:
            # The original Lyra gameplay profile mapped Shift to sprint. Do
            # not reinterpret already-recorded input with the newer dodge
            # mapping merely because the profile file changed later.
            for action in actions:
                if action.get("type") == "button" and action.get("name") == "dodge":
                    action["name"] = "sprint"
        test_environment = data.get("test_environment")
        if not isinstance(test_environment, dict):
            # Legacy Windows recordings were captured and replayed in a local
            # standalone world. Mark that topology explicitly instead of
            # inventing a dedicated-server environment during migration.
            test_environment = {"legacy_standalone": True}
        existing_viewport = data.get("viewport") or {}
        upgraded = {
            "schema_version": 3,
            "id": str(data.get("id", "legacy-recording")),
            "name": str(data.get("name", "Legacy recording")),
            "description": str(data.get("description", "")),
            "map_name": str(data.get("map_name", "")),
            "started_at": str(data.get("started_at", data.get("saved_at", ""))),
            "saved_at": str(data.get("saved_at", data.get("started_at", ""))),
            "source_platform": "windows",
            "profile": profile,
            "profile_version": profile_version,
            "coordinate_space": "normalized_viewport",
            "viewport": {
                "x": int(existing_viewport.get("x", 0)),
                "y": int(existing_viewport.get("y", 0)),
                "width": int(existing_viewport.get("width", width)),
                "height": int(existing_viewport.get("height", height)),
                "dpi_scale": float(existing_viewport.get("dpi_scale", 1.0)),
                "dpi": int(existing_viewport.get("dpi", 96)),
                "screen_width": int(existing_viewport.get("screen_width", width)),
                "screen_height": int(existing_viewport.get("screen_height", height)),
                "orientation": existing_viewport.get("orientation", "landscape" if width >= height else "portrait"),
            },
            "look_input_scale": data.get("look_input_scale") or [0.5, 0.5],
            "initial_pose": data.get("initial_pose"),
            "test_environment": test_environment,
            "raw_events": events,
            "actions": data.get("actions") or actions,
            "conversion_warnings": data.get("conversion_warnings") or warnings,
            "modified_at": data.get("modified_at"),
        }
        return RecordingDocument.model_validate(upgraded).model_dump(mode="json")

    def _compile_movement(self, events: list[dict[str, Any]], config: InputProfileConfig) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        pressed: set[str] = set()
        segment_start: int | None = None
        previous_vector = (0.0, 0.0)

        for event in events:
            key = str(event.get("key", ""))
            if key not in config.movement_keys or event.get("type") not in {"key_down", "key_up"}:
                continue
            timestamp = int(event.get("t", 0))
            if segment_start is not None and timestamp > segment_start and previous_vector != (0.0, 0.0):
                actions.append(
                    {
                        "at_ms": segment_start,
                        "type": "move",
                        "vector": list(previous_vector),
                        "duration_ms": timestamp - segment_start,
                    }
                )
            if event["type"] == "key_down":
                pressed.add(key)
            else:
                pressed.discard(key)
            previous_vector = self._movement_vector(pressed, config)
            segment_start = timestamp if previous_vector != (0.0, 0.0) else None

        last_t = max((int(event.get("t", 0)) for event in events), default=0)
        if segment_start is not None and last_t > segment_start and previous_vector != (0.0, 0.0):
            actions.append(
                {
                    "at_ms": segment_start,
                    "type": "move",
                    "vector": list(previous_vector),
                    "duration_ms": last_t - segment_start,
                }
            )
        return actions

    def _compile_look(self, events: list[dict[str, Any]], config: InputProfileConfig) -> list[dict[str, Any]]:
        groups: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        for event in events:
            if event.get("type") != "mouse_move":
                continue
            timestamp = int(event.get("t", 0))
            if current and timestamp - int(current[-1].get("t", 0)) > config.look_group_gap_ms:
                groups.append(current)
                current = []
            current.append(event)
        if current:
            groups.append(current)

        actions = []
        for group in groups:
            dx = sum(float(event.get("ndx", 0.0)) for event in group)
            dy = sum(float(event.get("ndy", 0.0)) for event in group)
            if abs(dx) + abs(dy) < config.look_noise_threshold:
                continue
            first_t = int(group[0].get("t", 0))
            last_t = int(group[-1].get("t", first_t))
            actions.append(
                {
                    "at_ms": first_t,
                    "type": "look",
                    "vector": [round(dx, 6), round(dy, 6)],
                    "duration_ms": max(16, last_t - first_t),
                }
            )
        return actions

    def _compile_gameplay_buttons(self, events: list[dict[str, Any]], config: InputProfileConfig) -> list[dict[str, Any]]:
        actions = []
        for event in events:
            event_type = event.get("type")
            timestamp = int(event.get("t", 0))
            if event_type in {"key_down", "key_up"}:
                name = config.key_actions.get(str(event.get("key", "")))
                if name:
                    actions.append(
                        {
                            "at_ms": timestamp,
                            "type": "button",
                            "name": name,
                            "state": "press" if event_type == "key_down" else "release",
                        }
                    )
            elif event_type in {"mouse_down", "mouse_up"}:
                name = config.mouse_buttons.get(str(event.get("button", "")))
                if name:
                    actions.append(
                        {
                            "at_ms": timestamp,
                            "type": "button",
                            "name": name,
                            "state": "press" if event_type == "mouse_down" else "release",
                        }
                    )
        return actions

    def _compile_ui(self, events: list[dict[str, Any]], config: InputProfileConfig) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        down: dict[str, Any] | None = None
        for event in events:
            event_type = event.get("type")
            if event_type == "mouse_down" and event.get("button") == "left":
                down = event
            elif event_type == "mouse_up" and event.get("button") == "left" and down:
                start = [self._ratio(down.get("nx")), self._ratio(down.get("ny"))]
                end = [self._ratio(event.get("nx")), self._ratio(event.get("ny"))]
                duration = max(0, int(event.get("t", 0)) - int(down.get("t", 0)))
                distance = abs(end[0] - start[0]) + abs(end[1] - start[1])
                if distance < config.ui_tap_distance:
                    actions.append({"at_ms": int(down.get("t", 0)), "type": "ui_tap", "position": end})
                else:
                    actions.append(
                        {
                            "at_ms": int(down.get("t", 0)),
                            "type": "ui_swipe",
                            "start": start,
                            "end": end,
                            "duration_ms": max(80, duration),
                        }
                    )
                down = None
            elif event_type in {"key_down", "key_up"}:
                actions.append(
                    {
                        "at_ms": int(event.get("t", 0)),
                        "type": "key",
                        "name": str(event.get("key", "")),
                        "state": "press" if event_type == "key_down" else "release",
                    }
                )
        return actions

    @staticmethod
    def _movement_vector(pressed: set[str], config: InputProfileConfig) -> tuple[float, float]:
        x = sum(float(config.movement_keys[key][0]) for key in pressed)
        y = sum(float(config.movement_keys[key][1]) for key in pressed)
        length = (x * x + y * y) ** 0.5
        if not length:
            return 0.0, 0.0
        return round(x / length, 6), round(y / length, 6)

    @staticmethod
    def _legacy_viewport(events: list[dict[str, Any]]) -> tuple[int, int]:
        widths = []
        heights = []
        for event in events:
            nx, ny = float(event.get("nx", 0) or 0), float(event.get("ny", 0) or 0)
            if nx > 0 and event.get("x") is not None:
                widths.append(round(float(event["x"]) / nx))
            if ny > 0 and event.get("y") is not None:
                heights.append(round(float(event["y"]) / ny))
        return (max(1, widths[0]) if widths else 1920, max(1, heights[0]) if heights else 1080)

    @staticmethod
    def _ratio(value: Any) -> float:
        return round(max(0.0, min(1.0, float(value or 0.0))), 6)

    @staticmethod
    def _priority(action_type: str) -> int:
        return {
            "move": 0,
            "look": 1,
            "button": 2,
            "key": 2,
            "ui_tap": 3,
            "ui_swipe": 3,
            "wait": 4,
            "checkpoint": 5,
        }.get(action_type, 9)

    @staticmethod
    def _conversion_warnings(events: list[dict[str, Any]], config: InputProfileConfig) -> list[str]:
        warnings: list[str] = []
        supported_types = {"key_down", "key_up", "mouse_down", "mouse_up", "mouse_move"}
        for index, event in enumerate(events):
            event_type = str(event.get("type", ""))
            if event_type not in supported_types:
                warnings.append(f"event[{index}] unsupported type={event_type or 'missing'}")
            elif event_type == "key_down":
                key = str(event.get("key", ""))
                if config.mode == "gameplay" and key not in config.movement_keys and key not in config.key_actions:
                    warnings.append(f"event[{index}] unmapped key={key}")
            elif event_type == "mouse_down":
                button = str(event.get("button", ""))
                if config.mode == "gameplay" and button not in config.mouse_buttons:
                    warnings.append(f"event[{index}] unmapped mouse button={button}")
                if config.mode == "ui" and button != "left":
                    warnings.append(f"event[{index}] UI profile ignores mouse button={button}")
        return list(dict.fromkeys(warnings))
