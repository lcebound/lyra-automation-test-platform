"""Supervise one persistent Android observer per Windows node."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

from app.services.device_access import WindowsProcessGroup
from app.services.device_health import DeviceMonitorTransportError
from app.services.device_health_http import RemoteDeviceHealthStore, monitor_platform_url

LOGGER = logging.getLogger(__name__)


class DeviceMonitorProcess:
    def __init__(self, node_id, adb_path, log_root, *, node_instance="", platform_url=None, worker_token=None):
        self.node_id, self.adb_path = node_id, adb_path
        self.log_root = Path(log_root)
        self.platform_url = platform_url or monitor_platform_url()
        self.worker_token = worker_token if worker_token is not None else os.getenv("LYRA_WORKER_TOKEN", "")
        self.node_instance = node_instance
        self.store = RemoteDeviceHealthStore(self.platform_url, self.worker_token, node_instance=node_instance)
        self.instance_id = uuid.uuid4().hex
        self.stop_event = threading.Event()
        self.thread = self.process = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="device-monitor-supervisor", daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop_event.is_set():
            process = group = log = None
            try:
                self.store.begin(self.node_id, self.instance_id)
                self.log_root.mkdir(parents=True, exist_ok=True)
                log = (self.log_root / f"device-monitor-{os.getpid()}.log").open("ab")
                env = os.environ.copy()
                backend = Path(__file__).resolve().parents[2]
                env.update(PYTHONPATH=os.pathsep.join([str(backend), str(backend.parent), env.get("PYTHONPATH", "")]),
                           LYRA_NODE_ID=self.node_id, LYRA_DEVICE_MONITOR_INSTANCE=self.instance_id,
                           LYRA_DEVICE_MONITOR_PLATFORM_URL=self.platform_url,
                           LYRA_DEVICE_MONITOR_NODE_INSTANCE=self.node_instance,
                           LYRA_WORKER_TOKEN=self.worker_token,
                           LYRA_DEVICE_MONITOR_ADB=self.adb_path or "", LYRA_PROCESS_ROLE="device_monitor")
                # Health reporting has no database dependency or credentials.
                for name in ("DATABASE_URL", "MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD"):
                    env.pop(name, None)
                process = subprocess.Popen([sys.executable, "-m", "app.device_monitor"], cwd=backend, env=env,
                    stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=WindowsProcessGroup.startup_flags(), start_new_session=os.name != "nt")
                self.process = process
                group = WindowsProcessGroup(process)
                group.resume_suspended()
                last_sequence = 0
                last_progress = time.monotonic()
                next_check = last_progress + 2
                while not self.stop_event.wait(.25):
                    if process.poll() is not None:
                        raise RuntimeError(f"Device monitor exited with code {process.returncode}")
                    if time.monotonic() >= next_check:
                        try:
                            progress = self.store.state(self.node_id, self.instance_id)
                        except DeviceMonitorTransportError:
                            # A platform outage should not repeatedly kill a
                            # healthy local observer. Platform TTL fails closed.
                            last_progress = time.monotonic()
                            next_check = last_progress + 2
                            continue
                        if progress["sequence"] > last_sequence:
                            last_sequence = progress["sequence"]
                            last_progress = time.monotonic()
                        elif time.monotonic() - last_progress > 35:
                            raise RuntimeError("Device monitor stopped publishing progress")
                        next_check = time.monotonic() + 2
            except Exception:
                LOGGER.exception("Device monitor will restart")
            finally:
                if process:
                    try:
                        if process.poll() is None and process.stdin:
                            process.stdin.write(b"stop\n")
                            process.stdin.flush()
                            process.wait(timeout=15)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                    if group:
                        group.close()
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=5)
                    if process.stdin:
                        process.stdin.close()
                    self.process = None
                if log:
                    log.close()
            if not self.stop_event.wait(1):
                if process is not None:
                    self.instance_id = uuid.uuid4().hex

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=25)
            if self.thread.is_alive():
                raise RuntimeError("Device monitor supervisor has not stopped")
        try:
            self.store.stop(self.node_id, self.instance_id)
        except (DeviceMonitorTransportError, RuntimeError):
            LOGGER.warning("Monitor stop could not be delivered; platform TTL will expire it")
