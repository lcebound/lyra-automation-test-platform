from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.services.replay_bridge import ReplayBridgeSequenceCompiler


class ChaosRecordingAdapter:
    """Load network recordings and compile only their portable replay payload."""

    def __init__(
        self,
        recording_root: Path,
        compiler: ReplayBridgeSequenceCompiler | None = None,
    ) -> None:
        self.recording_root = recording_root
        self.compiler = compiler or ReplayBridgeSequenceCompiler()

    def load(self, recording_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", recording_id) or recording_id in {".", ".."}:
            raise ValueError("recording_id is invalid")
        path = self.recording_root / f"{recording_id}.json"
        if not path.is_file():
            raise ValueError(f"recording does not exist: {recording_id}")
        recording = json.loads(path.read_text(encoding="utf-8"))
        if str(recording.get("id") or recording_id) != recording_id:
            raise ValueError(f"recording id mismatch: {recording_id}")
        if not recording.get("actions"):
            raise ValueError(f"recording has no actions: {recording_id}")
        environment = recording.get("test_environment") or {}
        if environment.get("legacy_standalone") is True:
            raise ValueError(
                "legacy standalone recording cannot be used by client/server chaos; "
                "record the case again with the current network recorder"
            )
        if not str(recording.get("map_name") or "").strip():
            raise ValueError(f"recording has no map_name: {recording_id}")
        return recording

    def compile(self, recording_id: str) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
        recording = self.load(recording_id)
        sequence, warnings = self.compiler.compile(recording)
        # The dedicated server prepares the authoritative pose. Re-applying it
        # locally would fight replication on both Windows and Android clients.
        sequence["has_initial_pose"] = False
        return sequence, warnings, recording

    def describe(self, recording_id: str) -> dict[str, Any]:
        sequence, warnings, recording = self.compile(recording_id)
        environment = recording.get("test_environment") or {}
        initial_pose = recording.get("initial_pose") or {}
        movement_actions = [
            action
            for action in recording.get("actions") or []
            if action.get("enabled", True) and action.get("type") == "move"
        ]
        movement_start_seconds = min(
            (float(action.get("at_ms") or 0) / 1000.0 for action in movement_actions),
            default=0.0,
        )
        movement_end_seconds = max(
            (
                (float(action.get("at_ms") or 0) + float(action.get("duration_ms") or 0))
                / 1000.0
                for action in movement_actions
            ),
            default=0.0,
        )
        return {
            "recording_id": recording_id,
            "name": str(recording.get("name") or recording_id),
            "map_name": str(recording["map_name"]),
            "duration_seconds": float(sequence["end_time_us"]) / 1_000_000,
            "action_count": len(sequence["actions"]),
            "action_times_seconds": [
                float(action.get("game_time_sec") or 0.0) for action in sequence["actions"]
            ],
            "warnings": warnings,
            "movement": {
                "action_count": len(movement_actions),
                "start_seconds": movement_start_seconds,
                "end_seconds": movement_end_seconds,
            },
            "environment": {
                "seed": int(environment.get("seed", 1001)),
                "bot_count": max(0, int(environment.get("bot_count", 0))),
                "team_id": int(environment.get("team_id", 1)),
                "refill_ammo": bool(environment.get("refill_ammo", True)),
                "required_game_phase": str(
                    environment.get("required_game_phase")
                    or "ShooterGame.GamePhase.Playing"
                ),
                "initial_pose": initial_pose,
            },
        }

    def semantic_timeline(self, recording_id: str) -> dict[str, Any]:
        """Return a compact, clickable view of the exact runtime replay actions.

        The UI never anchors to the compact segment itself.  Each segment carries
        the first exact runtime action index, so a selected semantic block remains
        deterministic even when one recorded move is split during compilation.
        """
        sequence, warnings, recording = self.compile(recording_id)
        actions = sequence["actions"]
        classified: list[dict[str, Any]] = []
        for index, action in enumerate(actions):
            action_type = str(action.get("type") or "0")
            input_name = str(action.get("input_name") or "").lower()
            pressed = bool(action.get("pressed"))
            if action_type == "2":
                kind, label = "move", "移动"
            elif action_type == "3":
                kind, label = "look", "转向 / 瞄准"
            elif action_type == "5" and input_name in {"fire", "primary_fire", "attack"}:
                kind, label = "fire", "射击" if pressed else "停止射击"
            elif action_type == "5" and input_name in {"ads", "aim", "secondary_fire"}:
                kind, label = "aim", "开镜" if pressed else "退出开镜"
            elif action_type == "5" and input_name in {"jump", "sprint", "crouch", "reload", "dodge", "escape"}:
                labels = {
                    "jump": "跳跃",
                    "sprint": "冲刺",
                    "crouch": "蹲伏",
                    "reload": "换弹",
                    "dodge": "闪避",
                    "escape": "菜单",
                }
                kind, label = "ability", labels[input_name]
            elif action_type == "5":
                kind, label = "input", input_name or "输入"
            else:
                kind, label = "action", "动作"
            start = max(0.0, float(action.get("game_time_sec") or 0.0))
            duration = max(0.0, float(action.get("duration_sec") or 0.0))
            classified.append(
                {
                    "action_index": index,
                    "kind": kind,
                    "label": label,
                    "start_seconds": start,
                    "end_seconds": start + duration,
                    "input_name": input_name,
                    "pressed": pressed,
                }
            )

        semantic_actions: list[dict[str, Any]] = []

        def append_action(
            category: str,
            kind: str,
            label: str,
            first: dict[str, Any],
            last: dict[str, Any],
            sample_count: int,
        ) -> None:
            ordinal = 1 + sum(1 for action in semantic_actions if action["category"] == category)
            semantic_actions.append(
                {
                    "semantic_id": f"{category}_{ordinal:03d}",
                    "category": category,
                    "kind": kind,
                    "label": f"{label} #{ordinal:02d}",
                    "start_action_index": first["action_index"],
                    "end_action_index": last["action_index"],
                    "start_seconds": first["start_seconds"],
                    "end_seconds": max(last["end_seconds"], last["start_seconds"]),
                    "sample_count": sample_count,
                }
            )

        # Movement and view are sampled frequently and may interleave.  Aggregate
        # each category independently into continuous strokes so the graph has
        # one row per meaningful action rather than one row per frame sample.
        for source_kind, category, label in (
            ("move", "movement", "移动"),
            ("look", "view", "视角"),
        ):
            strokes: list[list[dict[str, Any]]] = []
            for item in (entry for entry in classified if entry["kind"] == source_kind):
                if not strokes or item["start_seconds"] - strokes[-1][-1]["end_seconds"] > 0.45:
                    strokes.append([item])
                else:
                    strokes[-1].append(item)
            for stroke in strokes:
                append_action(category, source_kind, label, stroke[0], stroke[-1], len(stroke))

        # A press/release pair is one selectable action.  The anchor always uses
        # the exact runtime index of the press, which is what the player sees as
        # the beginning of shooting, dodge, menu input, and similar actions.
        pending: dict[str, dict[str, Any]] = {}
        for item in (entry for entry in classified if entry["kind"] not in {"move", "look"}):
            input_name = item["input_name"] or item["kind"]
            if item["pressed"]:
                previous = pending.pop(input_name, None)
                if previous is not None:
                    category = "combat" if previous["kind"] in {"fire", "aim"} else "ability"
                    append_action(category, previous["kind"], previous["label"], previous, previous, 1)
                pending[input_name] = item
                continue
            start = pending.pop(input_name, item)
            category = "combat" if start["kind"] in {"fire", "aim"} else "ability"
            label = "射击" if start["kind"] == "fire" else start["label"]
            append_action(category, start["kind"], label, start, item, 2 if start is not item else 1)
        for item in pending.values():
            category = "combat" if item["kind"] in {"fire", "aim"} else "ability"
            append_action(category, item["kind"], item["label"], item, item, 1)

        semantic_actions.sort(key=lambda item: (item["start_seconds"], item["start_action_index"]))
        category_definitions = [
            {"key": "combat", "label": "战斗", "count": 0},
            {"key": "ability", "label": "技能 / 操作", "count": 0},
            {"key": "movement", "label": "移动", "count": 0},
            {"key": "view", "label": "视角", "count": 0},
        ]
        for category in category_definitions:
            category["count"] = sum(
                1 for action in semantic_actions if action["category"] == category["key"]
            )
        category_definitions = [item for item in category_definitions if item["count"]]
        preferred = next(
            (item for item in semantic_actions if item["category"] == "combat"),
            semantic_actions[0],
        )
        return {
            "recording_id": recording_id,
            "name": str(recording.get("name") or recording_id),
            "duration_seconds": float(sequence["end_time_us"]) / 1_000_000,
            "action_count": len(actions),
            "categories": category_definitions,
            "actions": semantic_actions,
            # Compatibility for clients from the first semantic-timeline iteration.
            "segments": semantic_actions,
            "suggested_anchor_action_index": preferred["start_action_index"],
            "warnings": warnings,
        }
