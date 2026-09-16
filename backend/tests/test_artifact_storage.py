from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from app.services.artifact_storage import ArtifactStorage


class ArtifactStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "artifacts"
        self.storage = ArtifactStorage(self.root)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_resolve_rejects_path_traversal(self) -> None:
        outside = Path(self.temp_dir.name) / "secret.txt"
        outside.write_text("secret", encoding="utf-8")

        with self.assertRaises(ValueError):
            self.storage.resolve("../secret.txt", require_file=True)

    def test_manifest_can_include_file_digest(self) -> None:
        run_dir = self.root / "runs" / "run-1"
        run_dir.mkdir(parents=True)
        artifact = run_dir / "result.json"
        artifact.write_text('{"ok": true}', encoding="utf-8")

        manifest = self.storage.manifest("runs/run-1", include_sha256=True)

        self.assertEqual(len(manifest["items"]), 1)
        self.assertEqual(manifest["items"][0]["artifact_id"], "runs/run-1/result.json")
        self.assertEqual(manifest["items"][0]["relative_path"], "runs/run-1/result.json")
        self.assertNotIn("path", manifest["items"][0])
        self.assertNotIn("root", manifest)
        self.assertIn("artifact_id=runs/run-1/result.json", manifest["items"][0]["download_url"])
        self.assertEqual(len(manifest["items"][0]["sha256"]), 64)

    def test_logical_keys_resolve_without_exposing_physical_root(self) -> None:
        artifact = self.root / "runs" / "run-2" / "result.json"
        artifact.parent.mkdir(parents=True)
        artifact.write_text("result", encoding="utf-8")

        self.assertEqual(self.storage.resolve_key("runs/run-2/result.json"), artifact.resolve())
        with self.assertRaises(ValueError):
            self.storage.resolve_key(str(artifact.resolve()))
        health = self.storage.health()
        self.assertEqual(health["backend"], "filesystem")
        self.assertNotIn("root", health)

    def test_retention_defaults_to_preview_and_only_removes_selected_run_directories(self) -> None:
        old_run = self.root / "runs" / "old-run"
        fresh_run = self.root / "runs" / "fresh-run"
        old_run.mkdir(parents=True)
        fresh_run.mkdir(parents=True)
        old_file = old_run / "result.json"
        old_file.write_text("old", encoding="utf-8")
        old_timestamp = time.time() - 40 * 24 * 60 * 60
        os.utime(old_file, (old_timestamp, old_timestamp))
        os.utime(old_run, (old_timestamp, old_timestamp))

        preview = self.storage.cleanup(older_than_days=30, namespaces=["runs"])

        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["candidates"], ["runs/old-run"])
        self.assertTrue(old_run.exists())
        removed = self.storage.cleanup(
            older_than_days=30,
            namespaces=["runs"],
            dry_run=False,
        )
        self.assertEqual(removed["removed"], ["runs/old-run"])
        self.assertFalse(old_run.exists())
        self.assertTrue(fresh_run.exists())

    def test_retention_marker_protects_old_run(self) -> None:
        protected = self.root / "runs" / "protected-run"
        protected.mkdir(parents=True)
        marker = protected / ".retain"
        marker.write_text("legal hold", encoding="utf-8")
        old_timestamp = time.time() - 90 * 24 * 60 * 60
        os.utime(marker, (old_timestamp, old_timestamp))
        os.utime(protected, (old_timestamp, old_timestamp))

        preview = self.storage.cleanup(older_than_days=30, namespaces=["runs"])

        self.assertEqual(preview["candidates"], [])
        self.assertTrue(protected.exists())


if __name__ == "__main__":
    unittest.main()
