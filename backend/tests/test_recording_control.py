from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.input_recording import InputRecordingService, RecordingSession, RecordingStartCreate, RecordingStopCreate
from app.services.recording_control import (
    RecordingController, RecordingControlRequest, RemoteRecordingControl,
    create_recording_control_router, recording_control_for_process,
)


class RecordingControlTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.local = InputRecordingService(SimpleNamespace(adb_path=None), recording_dir=Path(self.folder.name),
            evidence_root=Path(self.folder.name) / "evidence")
        self.records = {}
        self.owner = Mock()
        self.owner.recording_path.side_effect = self.local.recording_path
        self.owner.status.side_effect = lambda: list(self.records.values())
        def start(payload):
            self.records["record-1"] = dict(id="record-1", name=payload.name, status="recording")
            return self.records["record-1"].copy()
        def stop(recording_id, _payload):
            record = self.records[recording_id]
            record["status"] = "saved"
            return record.copy()
        self.owner.start.side_effect = start
        self.owner.stop.side_effect = stop
        app = FastAPI()
        app.include_router(create_recording_control_router(self.owner, worker_token="unit-secret"))
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.folder.cleanup()

    def opener(self, request, timeout):
        response = self.client.post(urlparse(request.full_url).path, content=request.data, headers=request.headers)
        body = response.content
        if response.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, response.status_code, "RPC error", {}, io.BytesIO(body))
        return io.BytesIO(body)

    def remote(self, local=None):
        return RemoteRecordingControl(local or self.local, "http://recording.test", "unit-secret", opener=self.opener)

    def test_two_api_facades_share_one_live_recording_owner(self):
        local_a, local_b = Mock(), Mock()
        first, second = self.remote(local_a), self.remote(local_b)
        started = first.start(RecordingStartCreate(name="unit", launch_game=False))
        self.assertEqual(second.status()[0]["id"], started["id"])
        self.assertEqual(second.stop(started["id"], RecordingStopCreate())["status"], "saved")
        self.assertEqual(first.status()[0]["status"], "saved")
        local_a.start.assert_not_called()
        local_b.stop.assert_not_called()
        self.owner.start.assert_called_once()

    def test_internal_rpc_requires_worker_token_and_rejects_unlisted_operations(self):
        request = dict(operation="status")
        self.assertEqual(self.client.post("/api/internal/recording/rpc", json=request).status_code, 401)
        self.assertEqual(self.client.post("/api/internal/recording/rpc", json=dict(operation="replay_android"),
            headers={"X-Lyra-Worker-Token": "unit-secret"}).status_code, 422)
        with self.assertRaises(RuntimeError):
            create_recording_control_router(self.owner, worker_token="")

    def test_gateway_owns_host_lock_and_shuts_down_only_its_service(self):
        from app.recording_gateway import create_app
        events = []
        @contextmanager
        def host_lock(key, timeout):
            self.assertEqual(key, "recording-control-owner")
            events.append("locked")
            yield
            events.append("released")
        service = Mock()
        service.shutdown.side_effect = lambda: events.append("shutdown")
        with patch.dict(os.environ, dict(LYRA_MODE="production", LYRA_WORKER_TOKEN="unit-secret",
                LYRA_REPLAY_BRIDGE_GATEWAY_URL="http://gateway.test", LYRA_ARTIFACT_ROOT=self.folder.name)), \
             patch("app.recording_gateway.InputRecordingService", return_value=service), \
             patch("app.recording_gateway.AdbService"), \
             patch("app.recording_gateway.device_mutex", side_effect=host_lock):
            app = create_app()
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/health").status_code, 200)
                self.assertEqual(events, ["locked"])
            self.assertEqual(events, ["locked", "shutdown", "released"])

    def test_gateway_production_configuration_fails_before_creating_recorder(self):
        from app.recording_gateway import create_app
        with patch.dict(os.environ, dict(LYRA_MODE="production", LYRA_WORKER_TOKEN="",
                LYRA_REPLAY_BRIDGE_GATEWAY_URL="")), \
             patch("app.recording_gateway.InputRecordingService") as recorder:
            with self.assertRaisesRegex(RuntimeError, "worker token"):
                create_app()
        recorder.assert_not_called()

    def test_parallel_start_requests_create_only_one_host_recording(self):
        controller = RecordingController(self.owner)
        request = RecordingControlRequest(operation="start", payload=dict(launch_game=False))
        def start(_index):
            try:
                return controller.execute(request)["id"]
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(start, range(2)))
        self.assertEqual(results.count("record-1"), 1)
        self.owner.start.assert_called_once()

    def test_conflicts_and_missing_recordings_preserve_client_error_types(self):
        remote = self.remote()
        remote.start(RecordingStartCreate(launch_game=False))
        with self.assertRaises(ValueError):
            remote.start(RecordingStartCreate(launch_game=False))
        with self.assertRaises(KeyError):
            remote.stop("missing", RecordingStopCreate())
        with self.assertRaises(ValueError):
            remote.get_recording("../outside")

    def test_replay_and_preflight_remain_on_the_local_device_worker(self):
        local = Mock()
        local.replay_android.return_value = {"executed": "locally"}
        remote = self.remote(local)
        self.assertEqual(remote.replay_android("file", device_id="device"), {"executed": "locally"})
        local.replay_android.assert_called_once_with("file", device_id="device")
        remote.preflight("recording", "request")
        local.preflight.assert_called_once()
        self.owner.replay_android.assert_not_called()

    def test_worker_and_scheduler_never_use_recording_gateway_for_execution(self):
        with patch.dict("os.environ", {"LYRA_RECORDING_GATEWAY_URL": "http://recording.test", "LYRA_PROCESS_ROLE": "worker"}):
            self.assertIs(recording_control_for_process(self.local), self.local)
        with patch.dict("os.environ", {"LYRA_RECORDING_GATEWAY_URL": "http://recording.test", "LYRA_PROCESS_ROLE": "api"}):
            self.assertIsInstance(recording_control_for_process(self.local), RemoteRecordingControl)

    def test_gateway_configuration_rejects_credentials_and_fragments(self):
        for url in ("http://user:password@host", "file:///tmp/recording", "http://host/#fragment"):
            with patch.dict("os.environ", {"LYRA_RECORDING_GATEWAY_URL": url}), self.assertRaises(ValueError):
                recording_control_for_process(self.local)

    def session(self):
        session = RecordingSession(id="unit-recording", name="unit", description="", map_name="/Game/Unit",
            started_at="2026-11-08T00:00:00+00:00", native_recording_started=True, actual_bot_count=0,
            events=[dict(t=0, type="key_down", key="W"), dict(t=200, type="key_up", key="W")])
        self.local._sessions[session.id] = session
        return session

    def test_successful_stop_releases_raw_session_memory_and_remains_idempotent(self):
        session = self.session()
        result = self.local.stop(session.id, RecordingStopCreate())
        self.assertEqual(result["status"], "saved")
        self.assertNotIn(session.id, self.local._sessions)
        self.assertEqual(self.local.status()[0]["event_count"], 2)
        self.assertEqual(self.local.stop(session.id, RecordingStopCreate())["status"], "saved")

    def test_failed_atomic_save_can_be_retried_without_losing_capture(self):
        session = self.session()
        with patch.object(self.local, "_atomic_write_recording", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.local.stop(session.id, RecordingStopCreate())
        self.assertEqual(session.status, "recording")
        self.assertIn(session.id, self.local._sessions)
        self.assertEqual(self.local.stop(session.id, RecordingStopCreate())["status"], "saved")

    def test_running_capture_thread_is_not_saved_as_a_finished_recording(self):
        session = self.session()
        session.thread = Mock()
        session.thread.is_alive.return_value = True
        with self.assertRaises(ValueError):
            self.local.stop(session.id, RecordingStopCreate())
        self.assertFalse(self.local.recording_path(session.id).exists())
        self.assertIn(session.id, self.local._sessions)

    def test_shutdown_only_terminates_processes_owned_by_recording_sessions(self):
        session = self.session()
        session.process, session.server_process = Mock(), Mock()
        session.process.poll.return_value = session.server_process.poll.return_value = None
        self.local.shutdown()
        session.process.terminate.assert_called_once()
        session.server_process.terminate.assert_called_once()
        self.assertTrue(session.stop_event.is_set())
        self.assertEqual(session.status, "interrupted")


if __name__ == "__main__":
    unittest.main()
