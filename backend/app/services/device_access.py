"""Fenced ADB access for a node and its per-device worker processes."""
from __future__ import annotations

from contextlib import contextmanager
import contextvars
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess as native_subprocess
import tempfile


class DeviceAccessDenied(RuntimeError):
    pass


_scope = contextvars.ContextVar("device_execution_scope", default=None)
_gateway = None
_bound_scope = None


def configure_gateway(gateway):
    global _gateway
    _gateway = gateway


@contextmanager
def device_scope(gateway, job):
    global _bound_scope
    token = _scope.set((gateway, job))
    previous_bound = _bound_scope
    # A supervised worker process executes exactly one assignment. Its sampling
    # and observer threads share that assignment without sharing other jobs.
    if os.getenv("LYRA_NODE_INSTANCE_ID") and os.getenv("LYRA_PROCESS_ROLE") == "worker":
        _bound_scope = (gateway, job)
    try:
        yield
    finally:
        _scope.reset(token)
        _bound_scope = previous_bound


@contextmanager
def device_mutex(device_id, *, timeout=None):
    if os.name == "nt":
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        name = "Global\\LyraDeviceControl-" + hashlib.sha256(device_id.encode()).hexdigest()
        handle = kernel.CreateMutexW(None, False, name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = False
        try:
            result = kernel.WaitForSingleObject(handle, 0xFFFFFFFF if timeout is None else int(timeout * 1000))
            if result not in {0, 0x80}:  # success or an abandoned old owner
                raise DeviceAccessDenied("Another node agent still holds the Windows control mutex")
            acquired = True
            yield
        finally:
            if acquired:
                kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
        return
    root = Path(tempfile.gettempdir()) / "lyra-device-control-locks"
    root.mkdir(exist_ok=True)
    path = root / (hashlib.sha256(device_id.encode()).hexdigest() + ".lock")
    with path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield
        finally:
            stream.seek(0)
            fcntl.flock(stream, fcntl.LOCK_UN)


class WindowsProcessGroup:
    """A worker starts reading tasks only after joining this kill-on-close job."""
    def __init__(self, process):
        self.handle = None
        self.process = process
        if os.name != "nt":
            return
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

        class Io(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = Extended()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not kernel.AssignProcessToJobObject(handle, int(process._handle)):
            kernel.CloseHandle(handle)
            process.kill()
            raise ctypes.WinError(ctypes.get_last_error())
        self.kernel, self.handle = kernel, handle

    @staticmethod
    def startup_flags():
        # Prevent the Windows venv launcher from creating an uncontained Python
        # child before AssignProcessToJobObject completes.
        return native_subprocess.CREATE_NO_WINDOW | 0x4 if os.name == "nt" else 0  # CREATE_SUSPENDED

    def resume_suspended(self):
        self.resume_many([self])

    @staticmethod
    def resume_many(groups):
        if os.name != "nt":
            return
        groups = list(groups)
        if not groups:
            return
        from ctypes import wintypes
        class ThreadEntry(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("tid", wintypes.DWORD),
                ("pid", wintypes.DWORD), ("priority", wintypes.LONG), ("delta", wintypes.LONG), ("flags", wintypes.DWORD)]
        processes = {group.process.pid for group in groups}
        kernel = groups[0].kernel
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
        kernel.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
        kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenThread.restype = wintypes.HANDLE
        kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel.ResumeThread.restype = wintypes.DWORD
        snapshot = kernel.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
        if snapshot == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        resumed = set()
        try:
            entry = ThreadEntry()
            entry.size = ctypes.sizeof(entry)
            more = kernel.Thread32First(snapshot, ctypes.byref(entry))
            while more:
                if entry.pid in processes:
                    thread = kernel.OpenThread(0x2, False, entry.tid)  # THREAD_SUSPEND_RESUME
                    if not thread:
                        raise ctypes.WinError(ctypes.get_last_error())
                    try:
                        previous = kernel.ResumeThread(thread)
                        if previous == 0xFFFFFFFF:
                            raise ctypes.WinError(ctypes.get_last_error())
                        if previous > 0:
                            resumed.add(entry.pid)
                    finally:
                        kernel.CloseHandle(thread)
                more = kernel.Thread32Next(snapshot, ctypes.byref(entry))
            if resumed != processes:
                raise RuntimeError("Could not resume the supervised process primary thread")
        finally:
            kernel.CloseHandle(snapshot)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class DeviceGateway:
    def __init__(self, queue, node_id: str, adb_path: str | None):
        self.queue, self.database, self.node_id, self.adb_path = queue, queue.database, node_id, adb_path
        self.agent_instance = os.getenv("LYRA_NODE_INSTANCE_ID")

    def validate(self, device_id: str, job=None):
        with self.database.connect() as conn:
            node = conn.execute("SELECT hostname, capabilities FROM worker_nodes WHERE id = ?", (self.node_id,)).fetchone()
            if node is not None:
                import socket
                instance = json.loads(node["capabilities"] or "{}").get("agent_instance")
                if node["hostname"] != socket.gethostname() or (instance and instance != self.agent_instance):
                    raise DeviceAccessDenied("Device control must go through its owning Windows node agent")
            device = conn.execute("SELECT owner_node_id FROM devices WHERE id = ?", (device_id,)).fetchone()
            if device is None or device["owner_node_id"] != self.node_id:
                raise DeviceAccessDenied(f"Android {device_id} is not owned by node {self.node_id}")
            claim = conn.execute("SELECT job_id FROM execution_resource_claims WHERE target_id = ?", (f"android:{device_id}",)).fetchone()
            if job is None:
                if claim is not None:
                    raise DeviceAccessDenied("Android is reserved for an execution worker")
                return
            token = job.get("resource_tokens", {}).get(f"android:{device_id}")
            if token is None or claim is None or claim["job_id"] != job["id"]:
                raise DeviceAccessDenied("Worker has no resource lease for this Android")
            current = conn.execute("SELECT status, lease_owner, fencing_token, lease_expires_at, cancel_requested FROM execution_jobs WHERE id = ?", (job["id"],)).fetchone()
            epoch = conn.execute("SELECT token FROM execution_resource_epochs WHERE target_id = ?", (f"android:{device_id}",)).fetchone()
            if (current is None or current["status"] != "running" or current["lease_owner"] != job["lease_owner"]
                    or int(current["fencing_token"]) != int(job["fencing_token"])
                    or current["cancel_requested"]
                    or str(current["lease_expires_at"]) < self.queue._now()
                    or epoch is None or int(epoch["token"]) != token):
                raise DeviceAccessDenied("Worker execution token or lease is no longer valid")

    def cleanup(self, job_id: str):
        """Supervisor invokes this only after the old worker/process group stopped."""
        with self.database.connect() as conn:
            sessions = conn.execute("SELECT * FROM execution_device_sessions WHERE job_id = ? AND node_id = ? AND cleaned = 0", (job_id, self.node_id)).fetchall()
            job = conn.execute("SELECT kind, status, execution_receipt FROM execution_jobs WHERE id = ?", (job_id,)).fetchone()
        if job and job["status"] == "recovering" and job["kind"] in {"chaos_run", "performance_fault_run"} and not json.loads(job["execution_receipt"] or "{}"):
            raise DeviceAccessDenied("Interrupted fault workloads require verified environment recovery before device reuse")
        for session in sessions:
            serial = session["device_id"]
            with device_mutex(serial):
                with self.database.connect() as conn:
                    owner = conn.execute("SELECT owner_node_id FROM devices WHERE id = ?", (serial,)).fetchone()
                    if owner is None or owner["owner_node_id"] != self.node_id:
                        raise DeviceAccessDenied("Only the owning Windows node may clean a device")
                if not serial.startswith("demo-"):
                    if not self.adb_path:
                        raise DeviceAccessDenied("Cannot confirm Android cleanup without ADB")
                    state = native_subprocess.run([self.adb_path, "-s", serial, "get-state"], check=True, capture_output=True, text=True, timeout=10)
                    if state.stdout.strip() != "device":
                        raise DeviceAccessDenied("Android must be reachable to confirm cleanup")
                    for package in json.loads(session["packages"]):
                        native_subprocess.run([self.adb_path, "-s", serial, "shell", "am", "force-stop", package], check=True, capture_output=True, timeout=15)
                        result = native_subprocess.run([self.adb_path, "-s", serial, "shell", "pidof", package], capture_output=True, text=True, timeout=10)
                        if result.stdout.strip() or result.returncode not in {0, 1}:
                            raise DeviceAccessDenied("Android app cleanup could not be confirmed")
                with self.database.connect() as conn:
                    conn.execute("UPDATE execution_device_sessions SET cleaned = 1 WHERE job_id = ? AND device_id = ? AND assignment_version = ?",
                                 (job_id, serial, session["assignment_version"]))


class _SubprocessFacade:
    """Intercept existing ADB call sites, including performance providers."""
    def __getattr__(self, name):
        return getattr(native_subprocess, name)

    @contextmanager
    def _access(self, args):
        command = args if isinstance(args, (list, tuple)) else []
        gateway, job = _scope.get() or _bound_scope or (_gateway, None)
        serial = None
        if command and "-s" in command:
            executable = Path(str(command[0])).stem.lower()
            if executable == "adb" or (gateway is not None and gateway.adb_path and os.path.normcase(str(command[0])) == os.path.normcase(str(gateway.adb_path))):
                serial = str(command[command.index("-s") + 1])
        if gateway is None or serial is None:
            if gateway is not None and job is not None:
                devices = [key[8:] for key in job.get("resource_tokens", {}) if key.startswith("android:")]
                serial = devices[0] if len(devices) == 1 else None
            if serial is None:
                yield
                return
        # Discovery reads do not actuate the device and precede registration.
        if job is None and "getprop" in command:
            yield
            return
        with device_mutex(serial):
            gateway.validate(serial, job)
            yield

    def run(self, args, *positional, **kwargs):
        with self._access(args):
            return native_subprocess.run(args, *positional, **kwargs)

    def check_output(self, args, *positional, **kwargs):
        with self._access(args):
            return native_subprocess.check_output(args, *positional, **kwargs)

    def check_call(self, args, *positional, **kwargs):
        with self._access(args):
            return native_subprocess.check_call(args, *positional, **kwargs)

    def Popen(self, args, *positional, **kwargs):
        # Long-lived helpers stay in the worker's Windows kill-on-close group.
        with self._access(args):
            return native_subprocess.Popen(args, *positional, **kwargs)


subprocess = _SubprocessFacade()
