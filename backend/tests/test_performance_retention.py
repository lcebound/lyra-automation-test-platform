import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.database import Database
from app.performance_export import export_worker_session
from app.performance_retention import WorkerTelemetryRetention
from app.services.execution_queue import PersistentExecutionQueue
from app.services.performance import PerformanceSample
from app.services.performance_ingest import InvalidPerformanceStream, PerformanceIngestStore
from app.services.performance_mq import WorkerSamples


class PerformanceRetentionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = Database.for_sqlite(self.root / "retention.db")
        self.store = PerformanceIngestStore(self.database)
        queue = PersistentExecutionQueue(self.database)
        self.job = queue.enqueue("probe", {}, job_key="archive-job", target_platform="analysis", target_id="cpu")
        self.stream = self.job["id"] + ":1"
        self.messages = [self.message(index, final=index == 3) for index in range(1, 4)]
        self.store.ingest_many(self.messages)
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_jobs SET status='passed' WHERE id=?", (self.job["id"],))
            conn.execute("UPDATE performance_worker_batches SET received_at='2020-01-01T00:00:00+00:00'")
        export_worker_session(self.store, "session", self.root / "archive")
        self.manifest_path = self.root / "archive" / "manifest.json"
        self.retention = WorkerTelemetryRetention(self.database)

    def tearDown(self):
        self.database.engine.dispose()
        self.folder.cleanup()

    def message(self, sequence, *, final=False):
        sample = PerformanceSample(timestamp="2020-01-01T00:00:00+00:00", platform="android", source="unit",
            fps=60, frame_time_ms=16, cpu_percent=1, memory_mb=1, temperature_c=1)
        return "worker_samples", WorkerSamples(stream_id=self.stream, session_id="session", job_id=self.job["id"],
            node_id="node", device_id="device", sequence=sequence, samples=[] if final else [sample],
            is_final=final, expected_batches=sequence - 1 if final else None)

    def count_raw(self):
        with self.database.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM performance_worker_batches").fetchone()[0]

    def replace_archive(self, payloads):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        archive = self.manifest_path.parent / manifest["archive"]
        with gzip.open(archive, "wt", encoding="utf-8") as target:
            for payload in payloads:
                target.write(json.dumps(payload) + "\n")
        manifest["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_default_is_read_only_and_verifies_eligibility(self):
        result = self.retention.prune(self.manifest_path)
        self.assertFalse(result["applied"])
        self.assertTrue(result["streams"][0]["eligible"])
        self.assertEqual(self.count_raw(), 3)
        self.assertEqual(self.store.worker_archives("session"), [])

    def test_prune_preserves_delivery_status_and_permanent_duplicate_detection(self):
        result = self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(result["streams"][0]["deleted_now"], 3)
        self.assertEqual(self.count_raw(), 0)
        state = self.store.worker_delivery_status("session")
        self.assertTrue(state["complete"])
        self.assertEqual(state["archived_streams"], [self.stream])
        self.store.ingest_many(self.messages + self.messages)
        self.assertEqual(self.count_raw(), 0)
        self.assertEqual(self.store.worker_delivery_status("session")["streams"][0]["persisted_batches"], 2)
        archive = self.store.worker_archives("session")[0]
        self.assertEqual(archive["cleanup_complete"], 1)
        self.assertEqual(archive["deleted_batches"], 3)
        with self.assertRaises(InvalidPerformanceStream):
            self.store.ingest_many([self.message(4)])
        wrong = self.message(1)[1].model_copy(update={"session_id": "another-session"})
        with self.assertRaisesRegex(InvalidPerformanceStream, "session"):
            self.store.ingest_many([("worker_samples", wrong)])

    def test_active_job_and_recent_data_are_not_pruned(self):
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_jobs SET status='running' WHERE id=?", (self.job["id"],))
        with self.assertRaisesRegex(ValueError, "terminal"):
            self.retention.prune(self.manifest_path, apply=True)
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_jobs SET status='passed' WHERE id=?", (self.job["id"],))
            conn.execute("UPDATE performance_worker_batches SET received_at='2999-01-01T00:00:00+00:00'")
        with self.assertRaisesRegex(ValueError, "cutoff"):
            self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(self.count_raw(), 3)
        self.assertEqual(self.store.worker_archives("session"), [])

    def test_corrupt_archive_cannot_seal_or_delete_data(self):
        archive = self.manifest_path.parent / "worker-batches.jsonl.gz"
        archive.write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(self.count_raw(), 3)
        self.assertEqual(self.store.worker_archives("session"), [])

    def test_forged_matching_checksum_still_must_match_database_payload(self):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        with gzip.open(self.manifest_path.parent / manifest["archive"], "rt", encoding="utf-8") as source:
            payloads = [json.loads(line) for line in source]
        next(payload for payload in payloads if not payload["is_final"])["samples"][0]["fps"] = 999
        self.replace_archive(payloads)
        with self.assertRaisesRegex(ValueError, "payload"):
            self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(self.count_raw(), 3)

    def test_partial_cleanup_can_resume_without_reinserting_duplicate_messages(self):
        self.retention.CHUNK_SIZE = 2
        original = self.retention._delete_chunk
        calls = [0]
        def interrupt(*args):
            calls[0] += 1
            if calls[0] == 2:
                raise RuntimeError("interrupted")
            return original(*args)
        with patch.object(self.retention, "_delete_chunk", side_effect=interrupt):
            with self.assertRaises(RuntimeError):
                self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(self.count_raw(), 1)
        self.assertEqual(self.store.worker_archives("session")[0]["deleted_batches"], 2)
        self.store.ingest_many(self.messages)
        self.assertEqual(self.count_raw(), 1)
        resumed = self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(resumed["streams"][0]["deleted_now"], 1)
        self.assertEqual(self.store.worker_archives("session")[0]["cleanup_complete"], 1)
        self.assertEqual(self.count_raw(), 0)

    def test_execution_changed_after_verification_prevents_sealing(self):
        original = self.retention._verify_stream
        def change(*args):
            state = original(*args)
            with self.database.connect() as conn:
                conn.execute("UPDATE execution_jobs SET status='running' WHERE id=?", (self.job["id"],))
            return state
        with patch.object(self.retention, "_verify_stream", side_effect=change), self.assertRaises(ValueError):
            self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(self.store.worker_archives("session"), [])
        self.assertEqual(self.count_raw(), 3)

    def test_new_batch_during_verification_prevents_sealing(self):
        original = self.retention._verify_stream
        def change(*args):
            state = original(*args)
            self.store.ingest_many([self.message(4)])
            return state
        with patch.object(self.retention, "_verify_stream", side_effect=change), self.assertRaises(ValueError):
            self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(self.store.worker_archives("session"), [])
        self.assertEqual(self.count_raw(), 4)

    def test_invalid_retention_policy_cannot_apply(self):
        for days in (0, -1, 4000, True):
            with self.assertRaises(ValueError):
                self.retention.prune(self.manifest_path, apply=True, retention_days=days)
        with self.assertRaises(ValueError):
            self.retention.prune(self.manifest_path, apply="false")
        self.assertEqual(self.count_raw(), 3)

    def test_incomplete_manifest_and_duplicate_archive_rows_are_rejected(self):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        manifest["delivery_complete"] = False
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.retention.prune(self.manifest_path, apply=True)
        manifest["delivery_complete"] = True
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        payloads = [payload.model_dump(exclude_none=True) for _kind, payload in self.messages]
        self.replace_archive(payloads + payloads[:1])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.retention.prune(self.manifest_path, apply=True)
        self.assertEqual(self.count_raw(), 3)


if __name__ == "__main__":
    unittest.main()
