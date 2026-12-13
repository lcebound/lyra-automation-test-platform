"""Supervise a telemetry consumer in its own interpreter and CPU/GIL domain."""
from __future__ import annotations
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid

from app.services.device_access import WindowsProcessGroup
from app.services.performance_health import read_health

LOGGER = logging.getLogger(__name__)


class PerformanceConsumerProcess:
    def __init__(self, log_root):
        self.log_root = Path(log_root)
        self.stop_event = threading.Event()
        self.thread = self.process = None
        self.restarts = 0
        self.last_error = ""
        self.health_path = self.log_root / f"consumer-{os.getpid()}.status.json"
        self.health_instance = None

    def _run(self):
        while not self.stop_event.is_set():
            group = process = log = None
            try:
                self.log_root.mkdir(parents=True, exist_ok=True)
                log = (self.log_root / f"consumer-{os.getpid()}.log").open("ab")
                env = os.environ.copy()
                backend = Path(__file__).resolve().parents[2]
                env["PYTHONPATH"] = os.pathsep.join([str(backend), str(backend.parent), env.get("PYTHONPATH", "")])
                env["LYRA_PERFORMANCE_SUPERVISED"] = "1"
                self.health_instance = uuid.uuid4().hex
                env["LYRA_PERFORMANCE_HEALTH_INSTANCE"] = self.health_instance
                env["LYRA_PERFORMANCE_HEALTH_PATH"] = str(self.health_path.resolve())
                process = subprocess.Popen([sys.executable, "-m", "app.performance_consumer"],
                    cwd=backend, env=env, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=WindowsProcessGroup.startup_flags(), start_new_session=os.name != "nt")
                self.process = process
                group = WindowsProcessGroup(process)
                group.resume_suspended()
                self.last_error = ""
                while not self.stop_event.wait(.25):
                    if process.poll() is not None:
                        raise RuntimeError(f"Consumer exited with code {process.returncode}")
            except Exception as exc:
                self.last_error = str(exc)
                self.restarts += 1
                LOGGER.warning("Performance consumer process will restart (%s)", type(exc).__name__)
            finally:
                if process is not None:
                    try:
                        if process.poll() is None and process.stdin:
                            process.stdin.write(b"stop\n")
                            process.stdin.flush()
                            process.wait(timeout=38)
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
            self.stop_event.wait(1)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="performance-consumer-supervisor", daemon=True)
        self.thread.start()

    def status(self):
        process = self.process
        running = bool(process and process.poll() is None)
        progress = read_health(self.health_path, self.health_instance) if running else dict(fresh=False, healthy=False, status="stopped")
        return dict(mode="process", pid=process.pid if running else None,
                    restarts=self.restarts, last_error=self.last_error or progress.get("last_error", ""),
                    healthy=running and progress["healthy"], progress=progress)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=45)
            if self.thread.is_alive():
                raise RuntimeError("Performance consumer supervisor has not stopped")


class PerformanceConsumerGroup:
    """Independent interpreters competing on the same durable queue.

    Stream row locks and unique batch identities in the store coordinate writes;
    each process owns its Pika channel, health generation and restart lifecycle.
    """
    def __init__(self, log_root, count):
        if type(count) is not int or not 1 <= count <= 8:
            raise ValueError("Performance consumer process count must be between 1 and 8")
        self.children = [PerformanceConsumerProcess(Path(log_root) / f"worker-{index}") for index in range(count)]

    def start(self):
        started = []
        try:
            for child in self.children:
                child.start()
                started.append(child)
        except BaseException:
            for child in reversed(started):
                child.stop()
            raise

    def stop(self):
        errors = []
        # Let every supervisor drain concurrently before joining any one of
        # them; normal shutdown need not multiply by the process count.
        for child in self.children:
            child.stop_event.set()
        for child in reversed(self.children):
            try:
                child.stop()
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise RuntimeError("One or more performance consumers have not stopped") from errors[0]

    def status(self):
        children = [child.status() for child in self.children]
        healthy = sum(bool(child["healthy"]) for child in children)
        return dict(mode="process_group", processes=len(children), healthy_processes=healthy,
            healthy=healthy == len(children), restarts=sum(child["restarts"] for child in children),
            last_error=next((child["last_error"] for child in children if child["last_error"]), ""),
            children=children)


def consumer_process_service(log_root):
    try:
        count = int(os.getenv("LYRA_PERFORMANCE_CONSUMER_PROCESSES", "1"))
    except ValueError:
        raise ValueError("LYRA_PERFORMANCE_CONSUMER_PROCESSES must be between 1 and 8") from None
    if not 1 <= count <= 8:
        raise ValueError("LYRA_PERFORMANCE_CONSUMER_PROCESSES must be between 1 and 8")
    # Keep the existing single-process status and file paths compatible.
    return PerformanceConsumerProcess(log_root) if count == 1 else PerformanceConsumerGroup(log_root, count)
