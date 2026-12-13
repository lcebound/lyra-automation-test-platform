from pathlib import Path
from contextlib import contextmanager
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.database import Database
from app.services.adb import AndroidDevice
from app.services.central_scheduler import CentralScheduler
from app.services.device_health import AndroidHealthProbe, DeviceHealthMonitor, DeviceHealthStore, utcnow
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import PersistentExecutionQueue


@contextmanager
def running_health_api(registry):
    import uvicorn
    from fastapi import FastAPI
    from app.api.device_health import create_device_health_router
    app = FastAPI()
    app.include_router(create_device_health_router(registry, worker_token="test-monitor-token"))
    from app.api.system import create_system_router
    app.include_router(create_system_router(None, None, registry))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(.01)
        if not server.started:
            raise RuntimeError("Test HTTP server failed to start")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        sock.close()


class DeviceHealthTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = Database.for_sqlite(Path(self.folder.name) / "health.db")
        self.registry = ExecutionNodeRegistry(self.db)
        self.registry.register("pc", max_concurrency=2, capabilities={"execution_kinds": ["test"]})
        self.registry.register("other", max_concurrency=1)
        self.registry.sync_android_devices("pc", [AndroidDevice("phone", "Phone", "14", "device", "adb")])
        self.store = DeviceHealthStore(self.db)
        self.store.begin("pc", "instance")

    def tearDown(self):
        self.db.engine.dispose()
        self.folder.cleanup()

    def publish(self, status="healthy", sequence=1):
        return self.store.publish("pc", "instance", sequence,
                                  {"phone": dict(status=status, reason="probe", checked_at=utcnow().isoformat())})

    def test_samples_gate_dispatch_and_administrative_quarantine_survives_recovery(self):
        queue = PersistentExecutionQueue(self.db, enqueue_mode="scheduler")
        queue.enqueue("test", {}, job_key="job", target_platform="android", target_id="phone")
        scheduler = CentralScheduler(queue)
        self.assertIsNone(scheduler.assign_once())
        self.publish("suspect")
        self.assertIsNone(scheduler.assign_once())
        self.publish(sequence=2)
        self.assertTrue(self.registry.get_device("phone")["schedulable"])
        self.registry.update_device_scheduling("phone", health_status="quarantined")
        self.publish(sequence=3)
        self.assertFalse(self.registry.get_device("phone")["schedulable"])
        self.assertIsNone(scheduler.assign_once())
        self.registry.update_device_scheduling("phone", health_status="healthy", schedulable=True)
        self.assertIsNotNone(scheduler.assign_once())

    def test_device_api_exposes_live_monitor_state(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.system import create_system_router
        app = FastAPI()
        app.include_router(create_system_router(None, None, self.registry))
        self.publish("unauthorized")
        with TestClient(app) as client:
            response = client.get("/api/devices")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["monitor"]["status"], "unauthorized")
        self.assertFalse(response.json()[0]["schedulable"])

    @unittest.skipUnless(shutil.which("adb"), "ADB is needed for the read-only process smoke test")
    def test_independent_process_reports_and_restarts_after_exit(self):
        from app.services.device_monitor_process import DeviceMonitorProcess
        import os
        api = running_health_api(self.registry)
        url = api.__enter__()
        supervisor = DeviceMonitorProcess("pc", shutil.which("adb"), Path(self.folder.name) / "logs",
                                          platform_url=url, worker_token="test-monitor-token")
        supervisor.start()
        try:
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                with self.db.connect() as conn:
                    row = conn.execute("SELECT sequence FROM device_monitor_nodes WHERE node_id='pc'").fetchone()
                if row["sequence"] >= 2:
                    break
                time.sleep(.1)
            self.assertGreaterEqual(row["sequence"], 2)
            self.assertNotEqual(supervisor.process.pid, os.getpid())
            original = supervisor.instance_id
            supervisor.process.kill()
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                if supervisor.instance_id != original and supervisor.process and supervisor.process.poll() is None:
                    break
                time.sleep(.1)
            self.assertNotEqual(supervisor.instance_id, original)
            self.assertIsNotNone(supervisor.process)
        finally:
            supervisor.stop()
            api.__exit__(None, None, None)
        self.assertIsNone(supervisor.process)

    def test_required_monitor_blocks_dispatch_before_http_session_exists(self):
        self.registry.register("pc", max_concurrency=2, capabilities={"execution_kinds": ["test"]}, device_monitor_required=True)
        with self.db.connect() as conn:
            conn.execute("DELETE FROM device_monitor_nodes")
        queue = PersistentExecutionQueue(self.db, enqueue_mode="scheduler")
        queue.enqueue("test", {}, job_key="not-started", target_platform="android", target_id="phone")
        self.assertIsNone(CentralScheduler(queue).assign_once())
        self.assertFalse(self.registry.get_device("phone")["schedulable"])

    def test_http_authorization_validation_ownership_and_replay(self):
        from datetime import timedelta
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.device_health import create_device_health_router
        app = FastAPI()
        app.include_router(create_device_health_router(self.registry, worker_token="secret"))
        session = dict(node_id="pc", instance_id="http-instance", node_instance="")
        headers = {"X-Lyra-Worker-Token": "secret"}
        with TestClient(app) as client:
            prefix = "/api/internal/device-monitor/"
            self.assertEqual(client.post(prefix + "begin", json=session).status_code, 401)
            self.assertEqual(client.post(prefix + "begin", json=session, headers=headers).status_code, 200)
            sample = dict(status="healthy", checked_at=utcnow().isoformat())
            body = dict(**session, sequence=1, samples={"foreign-phone": sample})
            self.assertEqual(client.post(prefix + "report", json=body, headers=headers).status_code, 403)
            body["samples"] = {"phone": sample}
            self.assertTrue(client.post(prefix + "report", json=body, headers=headers).json()["accepted"])
            self.assertFalse(client.post(prefix + "report", json=body, headers=headers).json()["accepted"])
            self.assertEqual(self.registry.get_device("phone")["monitor"]["status"], "healthy")
            # Retrying session creation cannot reset the sequence/renew samples.
            client.post(prefix + "begin", json=session, headers=headers)
            self.assertEqual(client.post(prefix + "state", json=session, headers=headers).json()["sequence"], 1)
            body["sequence"] = 2
            body["samples"]["phone"]["checked_at"] = (utcnow() - timedelta(minutes=1)).isoformat()
            self.assertTrue(client.post(prefix + "report", json=body, headers=headers).json()["accepted"])
            self.assertEqual(self.registry.get_device("phone")["monitor"]["status"], "unknown")
            body["sequence"] = 3
            body["samples"]["phone"]["status"] = "invented-status"
            self.assertEqual(client.post(prefix + "report", json=body, headers=headers).status_code, 422)

    def test_http_transport_and_sse_deliver_platform_snapshot(self):
        from app.services.device_health_http import RemoteDeviceHealthStore
        from urllib.request import urlopen
        with running_health_api(self.registry) as url:
            remote = RemoteDeviceHealthStore(url, "test-monitor-token")
            remote.begin("pc", "http")
            remote.publish("pc", "http", 1, {"phone": dict(status="unauthorized", checked_at=utcnow().isoformat())})
            self.assertEqual(remote.owned_devices("pc"), ["phone"])
            with urlopen(url + "/api/devices/events", timeout=3) as stream:
                self.assertEqual(stream.headers.get_content_type(), "text/event-stream")
                self.assertEqual(stream.readline().strip(), b"event: devices")
                self.assertIn(b'"status":"unauthorized"', stream.readline())
                stream.readline()
                remote.publish("pc", "http", 2, {"phone": dict(status="healthy", checked_at=utcnow().isoformat())})
                for _ in range(10):
                    line = stream.readline()
                    if b'"status":"healthy"' in line:
                        break
                self.assertIn(b'"status":"healthy"', line)
                with self.db.connect() as conn:
                    conn.execute("UPDATE device_health_samples SET expires_at='2000'")
                for _ in range(10):
                    line = stream.readline()
                    if b'"status":"stale"' in line:
                        break
                self.assertIn(b'"status":"stale"', line)

    def test_http_rejects_missing_server_credential_and_stale_node_identity(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.device_health import create_device_health_router
        session = dict(node_id="pc", instance_id="http", node_instance="old")
        app = FastAPI()
        app.include_router(create_device_health_router(self.registry, worker_token=""))
        with TestClient(app) as client:
            self.assertEqual(client.post("/api/internal/device-monitor/begin", json=session).status_code, 503)
        self.registry.register("pc", capabilities={"agent_instance": "current"})
        app = FastAPI()
        app.include_router(create_device_health_router(self.registry, worker_token="secret"))
        with TestClient(app) as client:
            self.assertEqual(client.post("/api/internal/device-monitor/begin", json=session,
                                        headers={"X-Lyra-Worker-Token": "secret"}).status_code, 403)

    def test_parent_does_not_forward_database_credentials(self):
        from app.services.device_monitor_process import DeviceMonitorProcess
        from unittest.mock import Mock
        supervisor = DeviceMonitorProcess("pc", "adb", Path(self.folder.name), platform_url="http://localhost:1")
        supervisor.store.begin = Mock()
        captured = {}
        def spawn(*args, **kwargs):
            captured.update(kwargs["env"])
            supervisor.stop_event.set()
            raise OSError("stop test after capturing environment")
        with patch.dict("os.environ", {"DATABASE_URL": "secret-db", "MYSQL_PASSWORD": "secret-pass"}), \
             patch("app.services.device_monitor_process.subprocess.Popen", side_effect=spawn):
            supervisor._run()
        self.assertNotIn("DATABASE_URL", captured)
        self.assertNotIn("MYSQL_PASSWORD", captured)

    def test_accept_rechecks_health_after_dispatch(self):
        queue = PersistentExecutionQueue(self.db, enqueue_mode="scheduler")
        queue.enqueue("test", {}, job_key="job", target_platform="android", target_id="phone")
        self.publish()
        scheduler = CentralScheduler(queue)
        job = scheduler.assign_once()
        with self.db.connect() as conn:
            import json
            row = conn.execute("SELECT payload FROM execution_dispatch_outbox WHERE job_id=?", (job["id"],)).fetchone()
            message = json.loads(row["payload"])
        self.publish("unresponsive", sequence=2)
        self.assertIsNone(scheduler.accept(message, node_id="pc", worker_id="worker", device_id="phone"))

    def test_monitor_heartbeat_does_not_refresh_stale_device_samples(self):
        self.publish()
        with self.db.connect() as conn:
            conn.execute("UPDATE device_health_samples SET expires_at='2000'")
        self.store.publish("pc", "instance", 2, {})
        device = self.registry.get_device("phone")
        self.assertEqual(device["monitor"]["status"], "stale")
        self.assertFalse(device["schedulable"])
        with self.assertRaisesRegex(ValueError, "No healthy"):
            self.registry.select_device()

    def test_monitor_expiry_and_new_session_fail_closed(self):
        self.publish()
        self.store.stop("pc", "instance")
        self.assertEqual(self.registry.get_device("phone")["monitor"]["status"], "stale")
        self.store.begin("pc", "replacement")
        self.assertFalse(self.publish(sequence=100))
        self.store.publish("pc", "replacement", 1, {})
        self.store.stop("pc", "instance")
        self.assertEqual(self.registry.get_device("phone")["monitor"]["status"], "unknown")
        self.assertFalse(self.registry.get_device("phone")["schedulable"])

    def test_duplicate_or_reordered_batch_and_wrong_owner_cannot_overwrite(self):
        self.publish()
        self.assertFalse(self.publish("unresponsive", sequence=1))
        self.store.begin("other", "foreign")
        self.store.publish("other", "foreign", 1, {"phone": dict(status="unresponsive")})
        self.assertEqual(self.registry.get_device("phone")["monitor"]["status"], "healthy")

    def test_monitor_continues_publishing_while_one_device_probe_waits(self):
        self.registry.sync_android_devices("pc", [
            AndroidDevice(serial, "Phone", "14", "device", "adb") for serial in ("phone", "slow")])
        started, release = threading.Event(), threading.Event()

        def check(serial, state):
            if serial == "slow":
                started.set()
                release.wait(8)
            return dict(status="healthy", checked_at=utcnow().isoformat(), reason="ok")

        probe = SimpleNamespace(inventory=lambda: {"phone": "device", "slow": "device"}, check=check)
        monitor = DeviceHealthMonitor(self.store, probe, "pc", "instance", interval_seconds=1, max_workers=3)
        thread = threading.Thread(target=monitor.run)
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                device = self.registry.get_device("phone")
                if device["monitor"]["status"] == "healthy":
                    break
                time.sleep(.1)
            self.assertTrue(started.is_set())
            self.assertEqual(device["monitor"]["status"], "healthy")
            self.assertFalse(self.registry.get_device("slow")["schedulable"])
        finally:
            monitor.stop_event.set()
            release.set()
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())


class ProbeTests(unittest.TestCase):
    def make_probe(self, *, shell_timeout=False, window="mCurrentFocus=Window game", boot="1", boot_id_denied=False):
        def run(args, **kwargs):
            self.assertFalse(kwargs["check"])
            self.assertEqual(kwargs["timeout"], 3)
            if "echo" in args:
                if shell_timeout:
                    raise subprocess.TimeoutExpired(args, 3)
                output = args[-1]
            elif "getprop" in args:
                output = boot
            elif "dumpsys" in args:
                output = window
            elif "cat" in args:
                if boot_id_denied:
                    return SimpleNamespace(returncode=1, stdout="", stderr="Permission denied")
                output = "boot-one"
            else:
                output = "List of devices attached\nphone\tdevice\nlocked\tunauthorized\n"
            return SimpleNamespace(returncode=0, stdout=output, stderr="")
        return AndroidHealthProbe("adb", run=run)

    def test_probe_checks_live_shell_boot_and_framework(self):
        probe = self.make_probe()
        self.assertEqual(probe.inventory(), {"phone": "device", "locked": "unauthorized"})
        result = probe.check("phone", "device")
        self.assertEqual(result["status"], "healthy")
        self.assertEqual(result["checks"]["window"], "ok")
        self.assertEqual(self.make_probe(boot_id_denied=True).check("phone", "device")["status"], "healthy")

    def test_transport_boot_and_framework_failures_are_distinguished(self):
        self.assertEqual(self.make_probe().check("phone", "unauthorized")["status"], "unauthorized")
        self.assertEqual(self.make_probe().check("phone", "missing")["status"], "disconnected")
        self.assertEqual(self.make_probe(boot="").check("phone", "device")["status"], "booting")
        self.assertEqual(self.make_probe(shell_timeout=True).check("phone", "device")["status"], "suspect")
        self.assertEqual(self.make_probe(window="DUMP TIMEOUT").check("phone", "device")["status"], "suspect")

    def test_recovery_debounce_and_reboot_detection(self):
        monitor = DeviceHealthMonitor(None, None, "pc", "instance")
        def sample(status, boot="one"):
            return dict(status=status, boot_id=boot, checked_at=utcnow().isoformat())
        self.assertEqual(monitor.classify("phone", sample("healthy"))["status"], "recovering")
        self.assertEqual(monitor.classify("phone", sample("healthy"))["status"], "healthy")
        reboot = monitor.classify("phone", sample("healthy", "two"))
        self.assertTrue(reboot["reboot_detected"])
        for expected in ("suspect", "suspect", "unresponsive"):
            self.assertEqual(monitor.classify("phone", sample("suspect"))["status"], expected)


if __name__ == "__main__":
    unittest.main()
