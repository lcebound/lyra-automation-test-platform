from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scripts.prepare_visual_training_dataset import materialize, prepare


class VisualDatasetPreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.dataset = Path(self.temporary.name)
        (self.dataset / "images").mkdir()
        for name in ("normal.png", "anomaly.png", "other.png"):
            Image.new("RGB", (32, 32), "white").save(self.dataset / "images" / name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def row(self, sample_id: str, image: str, label: str, run_id: str = "run-1") -> dict[str, str]:
        return {
            "sample_id": sample_id,
            "relative_path": f"images/{image}",
            "capture_validity": "valid_game",
            "label": label,
            "defect_type": "other" if label == "anomaly" else "",
            "severity": "major" if label == "anomaly" else "",
            "roi_x": "",
            "roi_y": "",
            "roi_width": "",
            "roi_height": "",
            "case_id": "case-1",
            "run_id": run_id,
            "device_id": "device-1",
            "build_id": "build-1",
        }

    def test_incomplete_rows_are_not_ready_but_are_not_validation_errors(self) -> None:
        row = self.row("visual-1", "normal.png", "")
        row["capture_validity"] = ""

        manifest = prepare(self.dataset, [row])

        self.assertFalse(manifest["ready"])
        self.assertEqual(manifest["summary"]["incomplete_count"], 1)
        self.assertEqual(manifest["errors"], [])

    def test_anomaly_keeps_the_entire_run_out_of_training(self) -> None:
        rows = [
            self.row("visual-1", "normal.png", "normal"),
            self.row("visual-2", "anomaly.png", "anomaly"),
        ]

        manifest = prepare(self.dataset, rows)

        self.assertTrue(manifest["ready"])
        self.assertNotIn("train", {sample["split"] for sample in manifest["samples"]})

    def test_invalid_capture_cannot_be_used_as_normal(self) -> None:
        row = self.row("visual-1", "other.png", "normal")
        row["capture_validity"] = "wrong_app_or_desktop"

        manifest = prepare(self.dataset, [row])

        self.assertFalse(manifest["ready"])
        self.assertIn("only valid_game screenshots", manifest["errors"][0])

    def test_materialize_copies_images_into_split_and_label_directories(self) -> None:
        manifest = prepare(self.dataset, [self.row("visual-1", "normal.png", "normal")])
        destination = self.dataset / "prepared"

        materialize(self.dataset, destination, manifest)

        copied = list(destination.glob("*/normal/visual-1_normal.png"))
        self.assertEqual(len(copied), 1)
        self.assertTrue((destination / "training_manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
