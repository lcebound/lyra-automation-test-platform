"""Read-only Android health probes and durable, fenced platform observations.

This module deliberately uses native subprocess, not the execution gateway: only
the fixed read-only commands below may run while a test owns a device lease.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
import secrets
import subprocess
import threading
import time

LOGGER = logging.getLogger(__name__)


def utcnow():
    return datetime.now(timezone.utc)


def health_guard_sql(device_alias="scheduled_device"):
    """Legacy nodes stay compatible; monitored nodes must have a fresh OK sample.

Bind the server's current time twice. Never clear administrative quarantine to
represent a probe failure or recovery.
    """
    return f"""NOT EXISTS (
        SELECT 1 FROM worker_nodes AS required_monitor_node
        WHERE required_monitor_node.id = {device_alias}.owner_node_id
          AND required_monitor_node.device_monitor_required = 1
          AND NOT EXISTS (SELECT 1 FROM device_monitor_nodes AS started_monitor
                          WHERE started_monitor.node_id = required_monitor_node.id)) AND NOT EXISTS (
        SELECT 1 FROM device_monitor_nodes AS dm
        WHERE dm.node_id = {device_alias}.owner_node_id AND (
            dm.expires_at < ? OR NOT EXISTS (
                SELECT 1 FROM device_health_samples AS dh
                WHERE dh.device_id = {device_alias}.id AND dh.node_id = dm.node_id
                  AND dh.instance_id = dm.instance_id AND dh.status = 'healthy'
                  AND dh.expires_at >= ?)))"""


class DeviceHealthStore:
    def __init__(self, database):
        self.database = database

    def begin(self, node_id, instance_id):
        now = utcnow().isoformat()
        with self.database.connect() as conn:
            existing = conn.execute("SELECT instance_id FROM device_monitor_nodes WHERE node_id=?", (node_id,)).fetchone()
            if existing and existing["instance_id"] == instance_id:
                return
            conn.execute("""INSERT INTO device_monitor_nodes
                (node_id, instance_id, sequence, heartbeat_at, expires_at) VALUES (?, ?, 0, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET instance_id=excluded.instance_id,
                sequence=0, heartbeat_at=excluded.heartbeat_at, expires_at=excluded.expires_at""",
                (node_id, instance_id, now, now))

    def publish(self, node_id, instance_id, sequence, samples, *, ttl_seconds=20):
        # Time is assigned on ingestion; replayed observations cannot extend their
        # validity. Samples contain only probes completed since the last publish.
        now = utcnow()
        expires = (now + timedelta(seconds=ttl_seconds)).isoformat()
        with self.database.connect() as conn:
            updated = conn.execute("""UPDATE device_monitor_nodes SET sequence=?, heartbeat_at=?, expires_at=?
                WHERE node_id=? AND instance_id=? AND sequence < ?""",
                (sequence, now.isoformat(), expires, node_id, instance_id, sequence))
            if updated.rowcount != 1:
                return False
            for serial, sample in samples.items():
                owner = conn.execute("SELECT owner_node_id FROM devices WHERE id=?", (serial,)).fetchone()
                if owner is None or owner["owner_node_id"] != node_id:
                    continue
                conn.execute("""INSERT INTO device_health_samples
                    (device_id, node_id, instance_id, status, payload, received_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET
                    node_id=excluded.node_id, instance_id=excluded.instance_id, status=excluded.status,
                    payload=excluded.payload, received_at=excluded.received_at, expires_at=excluded.expires_at""",
                    (serial, node_id, instance_id, sample["status"], json.dumps(sample, ensure_ascii=False),
                     now.isoformat(), expires))
        return True

    def stop(self, node_id, instance_id):
        with self.database.connect() as conn:
            conn.execute("UPDATE device_monitor_nodes SET expires_at=? WHERE node_id=? AND instance_id=?",
                         (utcnow().isoformat(), node_id, instance_id))

    def owned_devices(self, node_id):
        with self.database.connect() as conn:
            return [row["id"] for row in conn.execute("SELECT id FROM devices WHERE owner_node_id=? AND source='adb'", (node_id,)).fetchall()]

    def decorate(self, devices):
        now = utcnow().isoformat()
        with self.database.connect() as conn:
            nodes = {row["node_id"]: dict(row) for row in conn.execute("SELECT * FROM device_monitor_nodes").fetchall()}
            samples = {row["device_id"]: dict(row) for row in conn.execute("SELECT * FROM device_health_samples").fetchall()}
            required = {row["id"] for row in conn.execute("SELECT id FROM worker_nodes WHERE device_monitor_required=1").fetchall()}
        for device in devices:
            node = nodes.get(device.get("owner_node_id"))
            sample = samples.get(device["id"])
            monitor = dict(status="not_monitored", fresh=False, reason="尚未启用设备巡检")
            if node or device.get("owner_node_id") in required:
                monitor = dict(status="unknown", fresh=False, reason="等待首次设备检查")
                if node and node["expires_at"] < now:
                    monitor = dict(status="stale", fresh=False, reason="设备监控进程失联")
                elif node and sample and sample["node_id"] == node["node_id"] and sample["instance_id"] == node["instance_id"]:
                    monitor = json.loads(sample["payload"])
                    monitor.update(received_at=sample["received_at"], expires_at=sample["expires_at"], fresh=sample["expires_at"] >= now)
                    if not monitor["fresh"]:
                        monitor.update(status="stale", reason="设备检查结果已过期")
                device["configured_schedulable"] = bool(device.get("schedulable"))
                device["schedulable"] = bool(device.get("schedulable")) and monitor["status"] == "healthy" and monitor["fresh"]
            device["monitor"] = monitor
        return devices


class AndroidHealthProbe:
    def __init__(self, adb_path, *, timeout_seconds=3, run=None):
        self.adb_path = adb_path
        self.timeout_seconds = timeout_seconds
        self.run = run or subprocess.run

    def command(self, *args):
        if not self.adb_path:
            raise RuntimeError("adb is unavailable")
        result = self.run([self.adb_path, *args], capture_output=True, text=True,
                          errors="replace", timeout=self.timeout_seconds, check=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout or f"adb exit {result.returncode}").strip()[:500])
        return result.stdout.strip()

    def inventory(self):
        # A failing ADB server is not an empty device list.
        output = self.command("devices")
        if "List of devices attached" not in output:
            raise RuntimeError("Invalid adb device inventory")
        return {parts[0]: parts[1] for line in output.splitlines()[1:]
                if len(parts := line.split()) >= 2}

    def check(self, serial, state):
        sample = dict(status="unknown", connection=state, checked_at=utcnow().isoformat(), checks={})
        if state != "device":
            sample.update(status="unauthorized" if state == "unauthorized" else "disconnected",
                          reason="USB 调试未授权" if state == "unauthorized" else f"ADB 连接状态：{state}")
            return sample
        try:
            marker = secrets.token_hex(12)
            echo = self.command("-s", serial, "shell", "echo", marker)
            if echo != marker:
                raise RuntimeError("设备响应标记不匹配")
            sample["checks"]["shell"] = "ok"
            boot = self.command("-s", serial, "shell", "getprop", "sys.boot_completed")
            sample["checks"]["boot_completed"] = boot
            if boot != "1":
                sample.update(status="booting", reason="Android 尚未确认启动完成")
                return sample
            output = self.command("-s", serial, "shell", "dumpsys", "-t", "2", "window", "windows")
            if not output or any(marker in output.lower() for marker in ("dump timeout", "dump timed out", "can't find service", "permission denial")):
                raise RuntimeError("Window 服务没有返回有效状态")
            sample["checks"]["window"] = "ok"
            sample["focus"] = next((line.strip()[:300] for line in output.splitlines() if "mCurrentFocus=" in line), "")
            # boot_id is optional: some production ROMs deny reading /proc.
            try:
                sample["boot_id"] = self.command("-s", serial, "shell", "cat", "/proc/sys/kernel/random/boot_id")[:100]
            except (OSError, RuntimeError, subprocess.SubprocessError):
                sample["boot_id"] = ""
            sample.update(status="healthy", reason="ADB、shell、启动状态及 Window 服务检查通过")
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            sample.update(status="suspect", reason=f"设备响应检查失败：{str(exc)[:500]}")
        return sample


class DeviceHealthMonitor:
    """Bounded per-device probes; publishing and heartbeat never wait for a phone."""
    def __init__(self, store, probe, node_id, instance_id, *, interval_seconds=5, max_workers=8, ttl_seconds=20):
        self.store, self.probe = store, probe
        self.node_id, self.instance_id = node_id, instance_id
        self.interval = max(1, interval_seconds)
        self.max_workers = max(1, min(64, max_workers))
        self.ttl_seconds = max(20, ttl_seconds)
        self.stop_event = threading.Event()
        self.pending = {}
        self.next_due = {}
        self.history = {}
        self.sequence = 0

    def classify(self, serial, sample):
        old = self.history.get(serial, {})
        healthy = sample["status"] == "healthy"
        previous_boot = old.get("boot_id", "")
        boot_id = sample.get("boot_id", "")
        rebooted = bool(previous_boot and boot_id and previous_boot != boot_id)
        success = old.get("successes", 0) + 1 if healthy else 0
        if rebooted:
            success = 1 if healthy else 0
        failures = old.get("failures", 0) + 1 if sample["status"] == "suspect" else 0
        if sample["status"] == "suspect" and failures >= 3:
            sample["status"] = "unresponsive"
        if healthy and success < 2:
            sample.update(status="recovering", reason="检查通过，等待连续成功确认")
        sample.update(consecutive_failures=failures, consecutive_successes=success,
                      last_success_at=sample["checked_at"] if healthy else old.get("last_success_at"),
                      reboot_detected=rebooted)
        self.history[serial] = dict(successes=success, failures=failures,
                                    boot_id=boot_id or previous_boot, last_success_at=sample["last_success_at"])
        return sample

    def run(self):
        executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="android-health")
        inventory_future = None
        states = {}
        inventory_valid = False
        next_inventory = 0
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                completed = {}
                if inventory_future is not None and inventory_future.done():
                    try:
                        states = inventory_future.result()
                        inventory_valid = True
                    except Exception:
                        inventory_valid = False
                        LOGGER.warning("ADB discovery failed; device state is unknown", exc_info=True)
                    inventory_future = None
                if inventory_future is None and now >= next_inventory:
                    inventory_future = executor.submit(self.probe.inventory)
                    next_inventory = now + 2
                for serial, future in list(self.pending.items()):
                    if future.done():
                        try:
                            result = future.result()
                            if not inventory_valid:
                                result.update(status="unknown", reason="ADB 设备列表查询失败或尚未完成")
                            completed[serial] = self.classify(serial, result)
                        except Exception as exc:
                            completed[serial] = self.classify(serial, dict(status="suspect", reason=str(exc)[:500], checked_at=utcnow().isoformat()))
                        del self.pending[serial]
                        self.next_due[serial] = now + self.interval
                owned = self.store.owned_devices(self.node_id)
                for serial in sorted(owned, key=lambda key: self.next_due.get(key, 0)):
                    if serial in self.pending or now < self.next_due.get(serial, 0):
                        continue
                    if not inventory_valid:
                        # ADB discovery failure must invalidate old green results.
                        completed[serial] = self.classify(serial, dict(status="unknown", reason="ADB 设备列表查询失败或尚未完成", checked_at=utcnow().isoformat()))
                        self.next_due[serial] = now + self.interval
                    elif len(self.pending) < self.max_workers - 1 or (self.max_workers == 1 and not self.pending):
                        self.pending[serial] = executor.submit(self.probe.check, serial, states.get(serial, "missing"))
                self.sequence += 1
                try:
                    if not self.store.publish(self.node_id, self.instance_id, self.sequence, completed, ttl_seconds=self.ttl_seconds):
                        raise RuntimeError("Device monitor session was superseded")
                except DeviceMonitorTransportError:
                    # Keep probing. Never replay a previous healthy batch after a
                    # network outage; only the next newly completed probes send.
                    LOGGER.warning("Device health HTTP report failed; will retry with fresh observations")
                self.stop_event.wait(1)
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
            try:
                self.store.stop(self.node_id, self.instance_id)
            except (DeviceMonitorTransportError, RuntimeError):
                LOGGER.warning("Could not send monitor stop; platform TTL will expire the session")


class DeviceMonitorTransportError(RuntimeError):
    pass
