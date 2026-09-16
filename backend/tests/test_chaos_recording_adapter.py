from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.services.chaos_recording_adapter import ChaosRecordingAdapter


class ChaosRecordingAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_recording(self, recording_id: str, environment: dict) -> None:
        payload = {
            "schema_version": 4,
            "id": recording_id,
            "name": "Network movement",
            "map_name": "/Game/RecordedMap",
            "viewport": {"width": 1280, "height": 720},
            "initial_pose": {
                "location": {"x": 1, "y": 2, "z": 3},
                "control_yaw": 10,
                "control_pitch": 0,
            },
            "test_environment": environment,
            "actions": [
                {
                    "at_ms": 0,
                    "type": "move",
                    "vector": [0, 1],
                    "duration_ms": 2000,
                    "camera_relative": False,
                }
            ],
            "state_track": [],
        }
        (self.root / f"{recording_id}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

    def test_describe_compiles_actions_and_preserves_network_environment(self):
        self.write_recording("network-1", {"seed": 8, "bot_count": 0, "team_id": 2})

        description = ChaosRecordingAdapter(self.root).describe("network-1")

        self.assertEqual(description["action_count"], 1)
        self.assertEqual(description["duration_seconds"], 2)
        self.assertEqual(description["movement"]["action_count"], 1)
        self.assertEqual(description["environment"]["bot_count"], 0)
        self.assertEqual(description["environment"]["initial_pose"]["location"]["x"], 1)

    def test_rejects_legacy_standalone_recording(self):
        self.write_recording("legacy-1", {"legacy_standalone": True})

        with self.assertRaisesRegex(ValueError, "standalone recording"):
            ChaosRecordingAdapter(self.root).describe("legacy-1")

    def test_semantic_timeline_compacts_samples_but_keeps_runtime_anchor(self):
        self.write_recording("semantic-1", {"seed": 8, "bot_count": 0, "team_id": 2})
        payload = json.loads((self.root / "semantic-1.json").read_text(encoding="utf-8"))
        payload["actions"] = [
            {"at_ms": 100, "type": "look", "vector": [1, 0], "units": "degrees"},
            {"at_ms": 150, "type": "look", "vector": [2, 0], "units": "degrees"},
            {"at_ms": 500, "type": "button", "name": "fire", "state": "press"},
            {"at_ms": 650, "type": "button", "name": "fire", "state": "release"},
        ]
        (self.root / "semantic-1.json").write_text(json.dumps(payload), encoding="utf-8")

        timeline = ChaosRecordingAdapter(self.root).semantic_timeline("semantic-1")

        self.assertEqual(timeline["action_count"], 4)
        self.assertEqual(len(timeline["segments"]), 2)
        self.assertEqual(timeline["segments"][0]["sample_count"], 2)
        self.assertEqual(timeline["categories"], [
            {"key": "combat", "label": "战斗", "count": 1},
            {"key": "view", "label": "视角", "count": 1},
        ])
        self.assertEqual(timeline["suggested_anchor_action_index"], 2)


if __name__ == "__main__":
    unittest.main()
