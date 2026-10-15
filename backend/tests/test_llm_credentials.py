from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time
import subprocess
import sys
import unittest
from unittest.mock import patch

from app.database import Database
from app.services.llm_credentials import LlmCredentialStore
from LyraTestAgent.tools.llm_client import LlmConfigurationError


class LlmCredentialTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Database.for_sqlite(Path(self.directory.name) / "credentials.db")
        self.store = LlmCredentialStore(self.database)
        environment = patch.dict("os.environ", {"LYRA_WORKER_TOKEN": "shared-random-worker-token-for-credential-tests"})
        environment.start()
        self.addCleanup(environment.stop)

    def tearDown(self):
        self.database.engine.dispose()
        self.directory.cleanup()

    def test_secrets_are_encrypted_and_restored_by_another_instance(self):
        config = {"model": "writer", "api_key": "root-private-key",
                  "stages": {"reviewer": {"model": "reviewer", "api_key": "stage-private-key"}}}
        self.store.save("test-design:job-1", config, required=True)
        with self.database.connect() as connection:
            rows = connection.execute("SELECT payload FROM runtime_tasks").fetchall()
        self.assertNotIn("root-private-key", str(rows))
        self.assertNotIn("stage-private-key", str(rows))
        profile = {"model": "writer", "stages": {"reviewer": {"model": "reviewer"}}}
        restored = LlmCredentialStore(self.database).restore("test-design:job-1", profile)
        self.assertEqual(restored, config)
        self.assertNotIn("api_key", profile["stages"]["reviewer"])

    def test_wrong_worker_token_does_not_disclose_the_key(self):
        self.store.save("scope", {"api_key": "private-key"})
        with patch.dict("os.environ", {"LYRA_WORKER_TOKEN": "another-worker-token"}):
            with self.assertRaises(LlmConfigurationError) as error:
                self.store.restore("scope", {})
        self.assertNotIn("private-key", str(error.exception))

    def test_separate_python_process_reads_the_shared_encrypted_credentials(self):
        self.store.save("process-scope", {"api_key": "subprocess-test-key"}, required=True)
        root = Path(__file__).resolve().parents[2]
        source = """
import os, sys
from pathlib import Path
from app.database import Database
from app.services.llm_credentials import LlmCredentialStore
database = Database.for_sqlite(Path(sys.argv[1]))
assert LlmCredentialStore(database).restore('process-scope', {})['api_key'] == os.environ['EXPECTED_TEST_KEY']
database.engine.dispose()
print('RESTORED')
"""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(root), str(root / "backend"))),
               "EXPECTED_TEST_KEY": "subprocess-test-key"}
        result = subprocess.run([sys.executable, "-c", source, str(self.database.sqlite_path)],
                                env=env, capture_output=True, text=True, timeout=15, check=True)
        self.assertEqual(result.stdout.strip(), "RESTORED")

    def test_missing_shared_token_is_rejected_when_handoff_is_required(self):
        with patch.dict("os.environ", {"LYRA_WORKER_TOKEN": ""}):
            with self.assertRaises(LlmConfigurationError):
                self.store.save("scope", {"api_key": "private-key"}, required=True)

    def test_expired_credentials_are_rejected(self):
        self.store.save("scope", {"api_key": "private-key"})
        future = time.time() + self.store.ttl_seconds + 61
        with patch("cryptography.fernet.time.time", return_value=future):
            with self.assertRaises(LlmConfigurationError):
                self.store.restore("scope", {})

    def test_ciphertext_cannot_be_reassigned_to_another_task(self):
        self.store.save("original", {"api_key": "private-key"})
        with self.database.connect() as connection:
            row = connection.execute("SELECT payload FROM runtime_tasks WHERE namespace = ? AND id = ?",
                                     (self.store.namespace, "original")).fetchone()
        self.store.store.save(self.store.namespace, "another-task", json.loads(row[0]))
        with self.assertRaises(LlmConfigurationError):
            self.store.restore("another-task", {})

    def test_delete_removes_secrets_without_affecting_other_runtime_data(self):
        self.store.save("scope", {"api_key": "private-key"})
        self.store.store.save("other-namespace", "scope", {"ok": True})
        self.store.delete("scope")
        self.assertEqual(self.store.restore("scope", {"model": "m"}), {"model": "m"})
        self.assertEqual(self.store.store.load("other-namespace"), [{"ok": True}])

    def test_saving_new_credentials_purges_expired_entries(self):
        self.store.save("old", {"api_key": "old-key"})
        with self.database.connect() as connection:
            connection.execute("UPDATE runtime_tasks SET updated_at = ? WHERE namespace = ? AND id = ?",
                               ("2000-01-01T00:00:00+00:00", self.store.namespace, "old"))
        self.store.save("new", {"api_key": "new-key"})
        self.assertEqual(self.store.restore("old", {}), {})
        self.assertEqual(self.store.restore("new", {})["api_key"], "new-key")
