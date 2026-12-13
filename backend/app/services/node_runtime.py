"""One Windows node ingress supervising replaceable, device-bound worker processes."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import queue as local_queue
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

from app.services.central_scheduler import CentralScheduler
from app.services.device_access import DeviceGateway, WindowsProcessGroup, configure_gateway, device_mutex
from app.services.execution_broker import NodeInbox
from app.services.execution_nodes import ExecutionNodeMonitor
from app.services.performance_delivery import (
    PerformanceSpool, SpoolPublisher, broker_url as performance_broker_url,
    enabled as performance_delivery_enabled, spool_path,
)
from app.services.telemetry import measure_stage, runtime_metrics
from app.services.node_leases import NodeLeaseServer


LOGGER = logging.getLogger(__name__)


@dataclass
class DeviceProcess:
    process: object
    group: WindowsProcessGroup
    log: object
    job_id: str
    version: int
    device_id: str | None
    envelopes: list
    pending_message: dict | None = None
    lease_ticket: str = ""

    def stop(self):
        self.group.close()
        if self.process.poll() is None:
            if os.name == "nt":
                self.process.kill()
            else:
                os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(timeout=5)
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        self.log.close()


class NodeRuntime:
    _live_nodes = set()
    _live_nodes_guard = threading.Lock()

    def __init__(self, execution_queue, registry, adb, *, node_id, broker_url, artifact_root,
                 worker_count, execution_kinds, coordinator_kinds, coordinator_slots=1):
        self.queue, self.database, self.registry, self.adb = execution_queue, execution_queue.database, registry, adb
        self.node_id, self.artifact_root = node_id, Path(artifact_root)
        self.scheduler = CentralScheduler(execution_queue)
        self.gateway = DeviceGateway(execution_queue, node_id, adb.adb_path)
        total_slots = worker_count + (coordinator_slots if coordinator_kinds else 0)
        self.inbox = NodeInbox(broker_url, node_id, total_slots)
        self.instance = uuid.uuid4().hex
        self.capabilities = {"agent_instance": self.instance, "execution_kinds": sorted(execution_kinds),
                             "coordinator_kinds": sorted(coordinator_kinds), "coordinator_slots": coordinator_slots}
        self.monitor = ExecutionNodeMonitor(registry, adb, node_id=node_id, max_concurrency=total_slots,
                                           artifact_root=self.artifact_root, extra_capabilities=self.capabilities)
        self.actors: dict[str, DeviceProcess] = {}
        self.stop_event = threading.Event()
        self.thread = None
        self.node_lock = None
        self.performance_spool = None
        self.performance_publisher = None
        self._job_snapshot = {}
        self._snapshot_actors = ()
        self._next_status_refresh = 0.0
        self.status_refresh_seconds = max(.1, min(5.0,
            float(os.getenv("LYRA_NODE_STATUS_REFRESH_SECONDS", "1"))))
        self._telemetry_paused = False
        self.lease_transport = os.getenv("LYRA_WORKER_LEASE_TRANSPORT", "node").strip().lower()
        if self.lease_transport not in {"node", "direct"}:
            raise ValueError("LYRA_WORKER_LEASE_TRANSPORT must be node or direct")
        self.lease_server = None

    def _forget_actor(self, key):
        actor = self.actors.pop(key)
        if self.lease_server:
            self.lease_server.unregister(getattr(actor, "lease_ticket", ""))
        return actor

    def refresh_performance_status(self):
        if self.performance_spool is None:
            return
        status = self.performance_spool.status()
        # Hysteresis prevents rapidly alternating admission around one limit.
        if self._telemetry_paused:
            self._telemetry_paused = status["utilization"] > .5 or status["oldest_age_seconds"] > 10
        else:
            self._telemetry_paused = status["utilization"] >= .8 or status["oldest_age_seconds"] >= 30
        self.capabilities["performance_delivery"] = {
            **status, "pause_new_tasks": self._telemetry_paused,
            "publisher_error": self.performance_publisher.last_error if self.performance_publisher else "",
            "publisher": self.performance_publisher.status() if self.performance_publisher else None}

    def start(self):
        with self._live_nodes_guard:
            if self.node_id in self._live_nodes:
                raise RuntimeError("This Windows node already has an active supervisor")
            self._live_nodes.add(self.node_id)
        self.node_lock = device_mutex(f"node-agent:{self.node_id}", timeout=1)
        try:
            self.node_lock.__enter__()
        except BaseException:
            with self._live_nodes_guard:
                self._live_nodes.discard(self.node_id)
            self.node_lock = None
            raise
        monitor_started = False
        try:
            previous = self.registry.get(self.node_id)
            if previous and previous["hostname"] == socket.gethostname():
                # The local OS node lock proves the previous supervisor exited.
                self.registry.update_node_status(self.node_id, "offline")
            if performance_delivery_enabled():
                self.performance_spool = PerformanceSpool(spool_path("node:" + self.node_id))
                self.performance_publisher = SpoolPublisher(self.performance_spool, performance_broker_url())
                self.refresh_performance_status()
            if self.lease_transport == "node":
                self.lease_server = NodeLeaseServer(self.queue, self.node_id, self.instance)
                self.lease_server.start()
                self.capabilities["lease_service"] = self.lease_server.status()
            else:
                self.capabilities["lease_service"] = dict(mode="direct", healthy=True)
            self.monitor.start()
            monitor_started = True
            self.gateway.agent_instance = self.instance
            configure_gateway(self.gateway)
            self.recover_orphans()
            if self.performance_publisher:
                self.performance_publisher.start()
            self.inbox.start()
            self.thread = threading.Thread(target=self.run_forever, name=f"node-supervisor-{self.node_id}", daemon=True)
            self.thread.start()
        except BaseException:
            self.inbox.stop()
            if self.lease_server:
                self.lease_server.stop()
            if self.performance_publisher:
                self.performance_publisher.stop()
            if monitor_started:
                self.monitor.stop()
            self.node_lock.__exit__(None, None, None)
            self.node_lock = None
            with self._live_nodes_guard:
                self._live_nodes.discard(self.node_id)
            raise

    def _spawn(self, job, envelope):
        with self.database.connect() as conn:
            resources = conn.execute("SELECT target_id FROM execution_job_resources WHERE job_id = ?", (job["id"],)).fetchall()
        android = [row["target_id"][8:] for row in resources if row["target_id"].startswith("android:")]
        device = android[0] if len(android) == 1 else None
        key = device or job["id"]
        if key in self.actors:
            actor = self.actors[key]
            if actor.job_id == job["id"] and actor.version == int(job["assignment_version"]):
                actor.envelopes.append(envelope)
            else:
                envelope.finish(requeue=True)
            return
        env = os.environ.copy()
        backend = Path(__file__).resolve().parents[2]
        env["PYTHONPATH"] = os.pathsep.join([str(backend), str(backend.parent), env.get("PYTHONPATH", "")])
        env.update(LYRA_PROCESS_ROLE="worker", LYRA_WORKER_MODE="external", LYRA_EXECUTION_DISPATCH="central",
                   LYRA_NODE_ID=self.node_id, LYRA_NODE_INSTANCE_ID=self.instance, LYRA_BOUND_ANDROID=device or "")
        env.pop("LYRA_NODE_LEASE_ADDRESS", None)
        env.pop("LYRA_NODE_LEASE_TICKET", None)
        if self.performance_spool:
            env["LYRA_PERFORMANCE_SPOOL_PATH"] = str(self.performance_spool.path.resolve())
        else:
            env.pop("LYRA_PERFORMANCE_SPOOL_PATH", None)
        log_dir = self.artifact_root / "workers" / hashlib.sha256(self.node_id.encode()).hexdigest()[:16]
        log_dir.mkdir(parents=True, exist_ok=True)
        log = (log_dir / f"{job['id']}-{job['assignment_version']}.log").open("ab")
        process = subprocess.Popen(self.worker_command(), cwd=str(Path(__file__).resolve().parents[2]),
            env=env, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
            creationflags=WindowsProcessGroup.startup_flags(), start_new_session=os.name != "nt")
        group = None
        try:
            group = WindowsProcessGroup(process)
        except BaseException:
            if group is not None:
                group.close()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            log.close()
            raise
        bootstrap = {key: value for key, value in envelope.message.items()
                     if key not in {"node_lease_address", "node_lease_ticket"}}
        actor = DeviceProcess(process, group, log, job["id"], int(job["assignment_version"]), device, [envelope], bootstrap)
        self.actors[key] = actor
        if self.lease_server:
            try:
                actor.lease_ticket = self.lease_server.register(job["id"], actor.version,
                    lambda actor=actor: actor.process.poll() is None)
            except BaseException:
                actor.stop()
                self._forget_actor(key)
                raise
            # The bootstrap travels over the existing private stdin pipe, after
            # containment in the Job Object; it is never put on RabbitMQ.
            actor.pending_message = dict(bootstrap, node_lease_address="%s:%s" % self.lease_server.address,
                                         node_lease_ticket=actor.lease_ticket)

    def start_pending_workers(self):
        pending = [(key, actor) for key, actor in self.actors.items() if actor.pending_message is not None]
        try:
            # One OS thread snapshot per intake batch, rather than scanning all
            # host threads once for every device process during a startup burst.
            WindowsProcessGroup.resume_many(actor.group for _, actor in pending)
            for _, actor in pending:
                actor.process.stdin.write((json.dumps(actor.pending_message) + "\n").encode())
                actor.process.stdin.close()
                actor.pending_message = None
        except BaseException:
            for key, actor in pending:
                actor.stop()
                for envelope in actor.envelopes:
                    envelope.finish(requeue=True)
                self._forget_actor(key)
            raise

    def worker_command(self):
        return [sys.executable, "-m", "app.device_worker"]

    def receive_once(self):
        if self.lease_server and not self.lease_server.status()["healthy"]:
            return False
        try:
            envelope = self.inbox.pending.get_nowait()
        except local_queue.Empty:
            return False
        try:
            job = self.queue.get(envelope.message["job_id"])
            if (job is None or job["assigned_node_id"] != self.node_id
                    or int(job["assignment_version"]) != envelope.message["assignment_version"]
                    or job["status"] != "dispatch_pending"):
                envelope.finish()  # Duplicate takeover, obsolete version or terminal state.
            else:
                self._spawn(job, envelope)
        except Exception:
            envelope.finish(requeue=True)
            raise
        return True

    def poll_workers(self):
        actors = list(self.actors.items())
        fingerprint = tuple(sorted((actor.job_id, actor.version) for _, actor in actors))
        # Local OS liveness is checked on every tick. Only remote state reads
        # are cached; takeover ACKs, new actors and exits force a fresh snapshot.
        needs_refresh = (fingerprint != self._snapshot_actors
            or time.monotonic() >= self._next_status_refresh
            or any(actor.envelopes or actor.process.poll() is not None for _, actor in actors))
        if needs_refresh:
            with measure_stage("node_status_query"):
                self._job_snapshot = self.queue.get_many((actor.job_id for _, actor in actors), supervisor_only=True)
            self._snapshot_actors = fingerprint
            self._next_status_refresh = time.monotonic() + self.status_refresh_seconds
        jobs = self._job_snapshot
        for key, actor in actors:
            job = jobs.get(actor.job_id)
            if job is None:
                actor.stop()
                self._forget_actor(key)
                continue
            if int(job["assignment_version"]) != actor.version or job["status"] == "queued":
                actor.stop()
                for envelope in actor.envelopes:
                    envelope.finish()
                self._forget_actor(key)
                continue
            if job["status"] in {"running", "recovering", "passed", "failed", "canceled"}:
                for envelope in actor.envelopes:
                    envelope.finish()  # Durable takeover, not completion ACK.
                actor.envelopes.clear()
            if job["status"] == "recovering" or job["cancel_requested"]:
                actor.stop()
                self.scheduler.worker_lost(job["id"], self.node_id, job["lease_owner"])
                self._forget_actor(key)
                self.gateway.cleanup(job["id"])
                self.scheduler.cleanup_confirmed(job["id"], self.node_id)
                continue
            if actor.process.poll() is None:
                continue
            actor.stop()  # Closes the Job Object and terminates all owned helpers.
            self._forget_actor(key)
            # The child may have committed its receipt and exited AFTER the
            # batch snapshot. Observe its exit first, then read durable state;
            # otherwise a successful child is intermittently treated as lost.
            job = self.queue.get(actor.job_id)
            if job is None or int(job["assignment_version"]) != actor.version or job["status"] in {"queued", "passed", "failed", "canceled"}:
                for envelope in actor.envelopes:
                    envelope.finish()
                continue
            if job["status"] == "dispatch_pending":
                for envelope in actor.envelopes:
                    envelope.finish(requeue=True)
                continue
            receipt = json.loads(job["execution_receipt"] or "{}")
            if not receipt:
                self.scheduler.worker_lost(job["id"], self.node_id, job["lease_owner"])
            try:
                self.queue.heartbeat(job["id"], job["lease_owner"], job["fencing_token"])
                self.gateway.cleanup(job["id"])
                current = self.queue.get(job["id"])
                if current["status"] == "recovering":
                    self.scheduler.cleanup_confirmed(job["id"], self.node_id)
                elif receipt:
                    if receipt["error"]:
                        self.queue.fail(job["id"], job["lease_owner"], receipt["error"],
                            retryable=receipt["retryable"], fencing_token=job["fencing_token"])
                    else:
                        self.queue.complete(job["id"], job["lease_owner"], receipt["result"], fencing_token=job["fencing_token"])
            except Exception:
                self.scheduler.worker_lost(job["id"], self.node_id, job["lease_owner"])
                LOGGER.exception("Device cleanup failed; allocation remains quarantined")

    def recover_orphans(self):
        active = {actor.job_id for actor in self.actors.values()}
        with self.database.connect() as conn:
            rows = conn.execute("SELECT id, status, lease_owner FROM execution_jobs WHERE assigned_node_id = ? AND dispatch_mode = 'scheduler' AND status IN ('running', 'recovering')", (self.node_id,)).fetchall()
        for row in rows:
            if row["id"] in active:
                continue
            if row["status"] == "running":
                self.scheduler.worker_lost(row["id"], self.node_id, row["lease_owner"])
            try:
                self.gateway.cleanup(row["id"])
                self.scheduler.cleanup_confirmed(row["id"], self.node_id)
            except Exception:
                LOGGER.warning("Device remains quarantined awaiting verified cleanup", exc_info=True)

    def process_transfers(self):
        with self.database.connect() as conn:
            rows = conn.execute("SELECT device_id FROM device_ownership_transfers WHERE source_node_id = ? AND status = 'requested'", (self.node_id,)).fetchall()
        for row in rows:
            serial = row["device_id"]
            if serial in self.actors:
                continue  # Let the current test finish; no new assignments are allowed.
            with device_mutex(serial):
                self.registry.release_transferred_device(serial, self.node_id)

    def run_forever(self):
        maintenance_at = 0.0
        while not self.stop_event.is_set():
            try:
                self.poll_workers()
                for _ in range(32):
                    if not self.receive_once():
                        break
                self.start_pending_workers()
                if time.monotonic() >= maintenance_at:
                    if self.lease_server:
                        self.capabilities["lease_service"] = self.lease_server.status()
                    self.capabilities["pipeline_stages"] = runtime_metrics.stage_summary()
                    if self.performance_spool is not None:
                        self.refresh_performance_status()
                    self.recover_orphans()
                    self.process_transfers()
                    maintenance_at = time.monotonic() + 5
            except Exception:
                LOGGER.exception("Node supervisor iteration failed")
            self.stop_event.wait(0.1)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=30)
            if self.thread.is_alive():
                raise RuntimeError("Node supervisor is still stopping; its control lock remains held")
        for actor in list(self.actors.values()):
            actor.stop()
        self.actors.clear()
        self.inbox.stop()
        self.monitor.stop()
        if self.lease_server:
            self.lease_server.stop()
        if self.performance_publisher:
            self.performance_publisher.stop()
        self.recover_orphans()
        if self.node_lock:
            self.node_lock.__exit__(None, None, None)
            self.node_lock = None
        with self._live_nodes_guard:
            self._live_nodes.discard(self.node_id)
        configure_gateway(None)
