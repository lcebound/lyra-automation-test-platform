"""Isolated MySQL/RabbitMQ capacity tests for central dispatch on Windows.

process: production NodeRuntime and one actual Python process per demo Android.
control: bounded I/O pool and timed logical Androids, isolating the control plane.
Credentials are passed only through child environment variables, never reports.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import hashlib
import logging
import os
from pathlib import Path
import queue as local_queue
import socket
import secrets
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (name, ctypes.c_ulonglong) for name in
        ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]


class ProcessMemory(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in
        ("peak_working", "working", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "page", "peak_page", "private")]


class ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
               ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
               ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
               ("exe", wintypes.WCHAR * 260)]


def descendants(roots):
    kernel = ctypes.windll.kernel32
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    parents = {}
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[entry.pid] = entry.parent
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    # Windows retains a child's parent PID after that parent exits. PID reuse
    # can otherwise make unrelated browser/system processes appear to belong
    # to a newly spawned Worker and inflate both memory and process counts.
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
    births = {}
    def birth(pid):
        if pid not in births:
            handle = kernel.OpenProcess(0x1000, False, pid)
            value = None
            if handle:
                try:
                    times = [ctypes.c_ulonglong() for _ in range(4)]
                    if kernel.GetProcessTimes(handle, *(ctypes.byref(item) for item in times)):
                        value = times[0].value
                finally:
                    kernel.CloseHandle(handle)
            births[pid] = value
        return births[pid]
    found = {pid for pid in roots if birth(pid) is not None}
    while True:
        children = {pid for pid, parent in parents.items() if parent in found
                    and birth(pid) is not None and birth(pid) >= birth(parent)}
        if children <= found:
            return found
        found |= children


def host_memory():
    info = MemoryStatus()
    info.length = ctypes.sizeof(info)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
        raise ctypes.WinError()
    return info.total / 2**20, info.available / 2**20


def cpu_times():
    values = [ctypes.c_ulonglong() for _ in range(3)]
    ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(value) for value in values))
    return [value.value for value in values]


def worker_memory(nodes):
    rss = private = processes = 0
    get_memory = ctypes.windll.psapi.GetProcessMemoryInfo
    get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD]
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    roots = [actor.process.pid for node in nodes for actor in list(node.actors.values())
             if actor.process.poll() is None]
    for pid in descendants(roots):
        handle = kernel.OpenProcess(0x410, False, pid)
        if not handle:
            continue
        try:
            info = ProcessMemory()
            info.cb = ctypes.sizeof(info)
            if get_memory(handle, ctypes.byref(info), info.cb):
                rss += info.working
                private += info.private
                processes += 1
        finally:
            kernel.CloseHandle(handle)
    return processes, rss / 2**20, private / 2**20


def percentile(values, fraction):
    values = sorted(values)
    return values[min(len(values) - 1, int((len(values) - 1) * fraction))] if values else None


class SimulatedNode:
    """Real MQ intake, fenced accept/heartbeat/cleanup; no OS process or APK."""
    def __init__(self, queue, registry, devices, count, url, executor):
        from app.services.central_scheduler import CentralScheduler
        from app.services.device_access import DeviceGateway
        from app.services.execution_broker import NodeInbox
        self.queue, self.registry, self.devices = queue, registry, devices
        self.node_id = "capacity-" + uuid.uuid4().hex
        self.caps = {"android": True, "agent_instance": uuid.uuid4().hex, "execution_kinds": ["capacity_probe"]}
        self.count, self.executor = count, executor
        self.inbox = NodeInbox(url, self.node_id, count)
        self.scheduler = CentralScheduler(queue)
        self.gateway = DeviceGateway(queue, self.node_id, None)
        self.active, self.pending = {}, []
        self.refresh_at = 0
        self.started = 0

    def start(self):
        self.refresh()
        self.registry.sync_android_devices(self.node_id, self.devices)
        self.inbox.start()

    def refresh(self):
        self.registry.register(self.node_id, hostname=socket.gethostname(), capabilities=self.caps, max_concurrency=self.count)
        self.refresh_at = time.monotonic() + 10

    def accept(self, envelope):
        serials = [key[8:] for key in envelope.message["resource_tokens"] if key.startswith("android:")]
        job = self.scheduler.accept(envelope.message, node_id=self.node_id,
            worker_id="sim-" + uuid.uuid4().hex, device_id=serials[0] if serials else None)
        envelope.finish()
        return job

    def finish(self, job):
        self.gateway.cleanup(job["id"])
        return self.queue.complete(job["id"], job["lease_owner"], {"simulated": True}, fencing_token=job["fencing_token"])

    def tick(self):
        now = time.monotonic()
        if now >= self.refresh_at:
            self.refresh()
        for _ in range(64):
            try:
                envelope = self.inbox.pending.get_nowait()
            except local_queue.Empty:
                break
            self.pending.append(("accept", self.executor.submit(self.accept, envelope)))
        rest = []
        for kind, future in self.pending:
            if not future.done():
                rest.append((kind, future))
                continue
            value = future.result()
            if kind == "accept" and value:
                self.active[value["id"]] = (value, now + value["payload"]["seconds"], now + 20)
                self.started += 1
        self.pending = rest
        for key, (job, finish_at, heartbeat_at) in list(self.active.items()):
            if now >= finish_at:
                self.pending.append(("finish", self.executor.submit(self.finish, job)))
                del self.active[key]
            elif now >= heartbeat_at:
                self.pending.append(("heartbeat", self.executor.submit(self.queue.heartbeat,
                    job["id"], job["lease_owner"], job["fencing_token"])))
                self.active[key] = (job, finish_at, now + 20)

    def stop(self):
        self.inbox.stop()
        self.registry.heartbeat(self.node_id, status="offline")


class ApiClient:
    """An actual local Uvicorn/FastAPI server, isolated with the test database."""
    def __init__(self, directory):
        import httpx
        from app.services.device_access import WindowsProcessGroup
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = os.environ.copy()
        token = secrets.token_hex(24)
        env.update(LYRA_API_TOKEN=token, LYRA_ADMIN_TOKEN=token, LYRA_PROCESS_ROLE="api",
                   PYTHONPATH=os.pathsep.join((str(ROOT / "backend"), str(ROOT), env.get("PYTHONPATH", ""))))
        self.log = (directory / "api.log").open("wb")
        self.process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
            "--port", str(port), "--no-access-log"], cwd=ROOT / "backend", env=env, stdout=self.log,
            stderr=subprocess.STDOUT, creationflags=WindowsProcessGroup.startup_flags())
        self.group = None
        try:
            self.group = WindowsProcessGroup(self.process)
            self.group.resume_suspended()
        except BaseException:
            if self.group:
                self.group.close()
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=5)
            self.log.close()
            raise
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"x-lyra-token":token}, timeout=30)
        self.submit_latencies = []
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError("Private API server exited; inspect api.log")
                try:
                    if self.client.get("/api/health", timeout=1).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(.2)
            raise RuntimeError("Private API server readiness timed out")
        except BaseException:
            self.stop()
            raise

    def create(self, request):
        start = time.monotonic()
        response = self.client.post("/api/runs", json=request.model_dump())
        response.raise_for_status()
        self.submit_latencies.append(time.monotonic() - start)
        return response.json()

    def results(self):
        response = self.client.get("/api/runs")
        response.raise_for_status()
        return response.json()

    def stop(self):
        self.client.close()
        self.group.close()
        self.process.wait(timeout=5)
        self.log.close()


def stage(args):
    from app.database import Database
    from app.services.adb import AdbService, AndroidDevice
    from app.services.central_scheduler import CentralScheduler, SchedulerService
    from app.services.execution_broker import ExecutionPublisher
    from app.services.execution_nodes import ExecutionNodeRegistry
    from app.services.execution_queue import PersistentExecutionQueue
    from app.services.node_runtime import NodeRuntime
    from app.services.runner import RunCreate, TestRunner
    directory = args.output.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    os.environ.update(LYRA_MODE="demo", LYRA_WORKER_MODE="external", LYRA_EXECUTION_DISPATCH="central",
                      LYRA_ARTIFACT_ROOT=str(directory / "artifacts"), PYTHONIOENCODING="utf-8")
    db = Database(directory / "unused.db", os.environ["DATABASE_URL"])
    queue = PersistentExecutionQueue(db, enqueue_mode="scheduler")
    if args.baseline:
        queue.get_many = lambda ids: {key:queue.get(key) for key in ids}
    registry = ExecutionNodeRegistry(db)
    service = SchedulerService(CentralScheduler(queue), ExecutionPublisher(os.environ["LYRA_EXECUTION_BROKER_URL"]))
    nodes, samples = [], []
    api = None
    api_runs, http_result_counts = [], {}
    executor = ThreadPoolExecutor(max_workers=24)
    case = directory / "case.yaml"
    case.write_text(f"steps:\n  - action: launch\n  - action: wait\n    seconds: {args.seconds}\n  - action: collect_logcat\n", encoding="utf-8")
    runner = TestRunner(AdbService(allow_demo=True), database=db, job_queue=queue) if args.mode == "process" else None
    before_memory = host_memory()
    source_hashes = {name:hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
        "backend/app/device_worker.py", "backend/app/services/node_runtime.py",
        "backend/app/services/central_scheduler.py", "backend/app/services/execution_queue.py", "backend/app/database.py",
        "backend/app/services/device_access.py", "backend/app/services/runner.py", "backend/app/main.py")}
    reason = ""
    try:
        if args.http_submit:
            api = ApiClient(directory)
        for index in range(args.nodes):
            devices = [AndroidDevice(f"demo-capacity-{index}-{j}", "Synthetic", "14", "device", "adb")
                       for j in range(args.count // args.nodes + (index < args.count % args.nodes))]
            if args.mode == "process":
                class Adb:
                    adb_path = None
                    def list_devices(self, entries=devices):
                        return list(entries)
                node = NodeRuntime(queue, registry, Adb(), node_id=f"capacity-{uuid.uuid4().hex}",
                    broker_url=os.environ["LYRA_EXECUTION_BROKER_URL"], artifact_root=directory / "artifacts",
                    worker_count=len(devices), execution_kinds=["basic_run"], coordinator_kinds=[])
                if args.baseline:
                    source = ("import json,os,sys; m=json.loads(sys.stdin.readline()); "
                              "from app.main import adb_service,create_execution_worker,execution_queue; "
                              "from app.device_worker import execute_one; from app.services.device_access import DeviceGateway,configure_gateway; "
                              "w=create_execution_worker(node_id=os.environ['LYRA_NODE_ID']); "
                              "g=DeviceGateway(execution_queue,w.node_id,adb_service.adb_path); configure_gateway(g); "
                              "execute_one(w,m,g,device_id=os.environ.get('LYRA_BOUND_ANDROID'))")
                    node.worker_command = lambda code=source: [sys.executable, "-c", code]
            else:
                node = SimulatedNode(queue, registry, devices, len(devices), os.environ["LYRA_EXECUTION_BROKER_URL"], executor)
            node.start()
            nodes.append(node)
            for device in devices:
                if runner:
                    request = RunCreate(name="capacity", device_id=device.id, package_name="example.game", case_file=str(case))
                    if api:
                        api_runs.append(api.create(request)["id"])
                    else:
                        runner.create_run(request, background=True)
                else:
                    queue.enqueue("capacity_probe", {"seconds": args.seconds}, job_key=f"capacity:{device.id}",
                                  target_platform="android", target_id=device.id)
        start = time.monotonic()
        dispatch_started_at = datetime.now(timezone.utc)
        previous_cpu, sample_at = cpu_times(), start
        service.start()
        deadline = start + args.timeout
        while time.monotonic() < deadline:
            if args.mode == "control":
                for node in nodes:
                    node.tick()
            now = time.monotonic()
            if now >= sample_at:
                with db.connect() as conn:
                    counts = {row["status"]: row["n"] for row in conn.execute(
                        "SELECT status, COUNT(*) AS n FROM execution_jobs GROUP BY status").fetchall()}
                    connections = int(conn.execute("SHOW GLOBAL STATUS LIKE 'Threads_connected'").fetchone()[1]) if db.dialect == "mysql" else None
                total_memory, free_memory = host_memory()
                current_cpu = cpu_times()
                delta = [a-b for a, b in zip(current_cpu, previous_cpu)]
                cpu = 100 * (1 - delta[0] / max(1, delta[1] + delta[2]))
                previous_cpu = current_cpu
                processes, rss, private = worker_memory(nodes) if args.mode == "process" else (0, 0, 0)
                samples.append(dict(t=now-start, counts=counts, free_mib=free_memory, cpu_percent=cpu,
                                    processes=processes, bound_workers=sum(len(n.actors) for n in nodes) if args.mode == "process" else 0,
                                    mysql_connections=connections,
                                    worker_rss_mib=rss, worker_private_mib=private))
                (directory / "progress.json").write_text(json.dumps(samples[-1]), encoding="utf-8")
                if free_memory < args.min_free_mib:
                    reason = "minimum_free_memory_guard"
                    break
                if sum(counts.get(status, 0) for status in ("passed", "failed", "canceled")) == args.count:
                    break
                sample_at = now + .5
            time.sleep(.02 if args.mode == "control" else .1)
        else:
            reason = "timeout"
    finally:
        service.stop()
        for node in reversed(nodes):
            node.stop()
        executor.shutdown(wait=True, cancel_futures=True)
        if api:
            try:
                runs = {run["id"]:run for run in api.results()}
                for run_id in api_runs:
                    status = runs.get(run_id, {}).get("status", "missing")
                    http_result_counts[status] = http_result_counts.get(status, 0) + 1
            finally:
                api.stop()
    with db.connect() as conn:
        rows = [dict(row) for row in conn.execute("SELECT id, status, attempt, created_at, started_at, finished_at, error FROM execution_jobs").fetchall()]
        events = [dict(row) for row in conn.execute("SELECT created_at, published_at FROM execution_dispatch_outbox").fetchall()]
        claims = conn.execute("SELECT COUNT(*) AS n FROM execution_resource_claims").fetchone()["n"]
        dirty = conn.execute("SELECT COUNT(*) AS n FROM execution_device_sessions WHERE cleaned = 0").fetchone()["n"]
    def seconds(a, b):
        return (datetime.fromisoformat(str(a)) - datetime.fromisoformat(str(b))).total_seconds()
    startup = [seconds(row["started_at"], row["created_at"]) for row in rows if row["started_at"]]
    ready_startup = [max(0, (datetime.fromisoformat(str(row["started_at"])) - dispatch_started_at).total_seconds())
                     for row in rows if row["started_at"]]
    publish = [seconds(row["published_at"], row["created_at"]) for row in events if row["published_at"]]
    # Time weighted averages, including a fixed best 30-second steady window.
    intervals = [(a["t"], b["t"], a["counts"].get("running", 0)) for a, b in zip(samples, samples[1:])]
    def average(left, right):
        return sum(max(0, min(b, right) - max(a, left)) * n for a, b, n in intervals) / max(.001, right-left)
    window = args.window
    valid = [sample["t"] for sample in samples if samples and sample["t"] + window <= samples[-1]["t"]]
    best_start = max(valid, key=lambda t: average(t, t+window)) if valid else None
    steady = average(best_start, best_start+window) if best_start is not None else 0
    peak = max((s["counts"].get("running", 0) for s in samples), default=0)
    all_passed = len(rows) == args.count and all(row["status"] == "passed" and row["attempt"] == 1 for row in rows)
    p95 = percentile(ready_startup, .95)
    result = dict(mode=args.mode, baseline=args.baseline, target=args.count, logical_nodes=args.nodes, seconds=args.seconds,
        peak_running=peak, average_running=average(0, samples[-1]["t"]) if samples else 0,
        steady_window_seconds=window, best_window_start=best_start, steady_average_running=steady,
        p95_ready_to_start_seconds=p95, p95_enqueue_to_start_seconds=percentile(startup, .95),
        p95_outbox_publish_seconds=percentile(publish, .95),
        min_free_mib=min((s["free_mib"] for s in samples), default=before_memory[1]),
        max_worker_rss_mib=max((s["worker_rss_mib"] for s in samples), default=0),
        max_worker_private_mib=max((s["worker_private_mib"] for s in samples), default=0),
        max_worker_processes=max((s["processes"] for s in samples), default=0),
        max_bound_workers=max((s.get("bound_workers", 0) for s in samples), default=0),
        max_mysql_connections=max((s.get("mysql_connections", 0) or 0 for s in samples), default=0),
        mean_host_cpu_percent=sum(s["cpu_percent"] for s in samples)/max(1,len(samples)),
        total_physical_mib=before_memory[0], initial_free_mib=before_memory[1], stop_reason=reason,
        jobs=rows, resource_claims_remaining=claims, dirty_sessions_remaining=dirty,
        http_submission=args.http_submit, http_result_counts=http_result_counts,
        p95_http_submit_seconds=percentile(api.submit_latencies, .95) if api else None,
        source_hashes=source_hashes,
        elapsed_seconds=samples[-1]["t"] if samples else 0,
        completed_tasks_per_second=sum(row["status"] == "passed" for row in rows) / max(1, samples[-1]["t"] if samples else 1),
        passed=not reason and all_passed and (not api or http_result_counts == {"passed":args.count})
               and steady >= args.count*.9 and p95 is not None and p95 <= args.start_slo
               and not claims and not dirty,
        criteria=dict(minimum_steady_fraction=.9, window_seconds=window, p95_ready_to_start_slo=args.start_slo,
                      all_jobs_pass_first_attempt=True, min_free_mib=args.min_free_mib))
    (directory / "samples.json").write_text(json.dumps(samples, indent=2), encoding="utf-8")
    (directory / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k != "jobs"}, ensure_ascii=True), flush=True)
    db.engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", action="store_true")
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--e2e", action="store_true")
    parser.add_argument("--http-submit", action="store_true")
    parser.add_argument("--mode", choices=["process", "control"], default="process")
    parser.add_argument("--stages", default="4,8,16,32,64")
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--nodes", type=int, default=1)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--window", type=float, default=30)
    parser.add_argument("--timeout", type=float, default=240)
    parser.add_argument("--start-slo", type=float, default=30)
    parser.add_argument("--min-free-mib", type=float, default=2048)
    parser.add_argument("--keep-going", action="store_true")
    parser.add_argument("--bisect-low", type=int)
    parser.add_argument("--bisect-high", type=int)
    parser.add_argument("--resolution", type=int, default=128)
    parser.add_argument("--mysqld", type=Path, default=Path(r"D:\Program4Java\MySQL\MySQL Server 8.0\bin\mysqld.exe"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.http_submit and args.mode != "process":
        parser.error("--http-submit requires --mode process")
    if ((args.bisect_low is None) != (args.bisect_high is None) or args.resolution < 1
            or (args.bisect_low is not None and not 0 < args.bisect_low < args.bisect_high)):
        parser.error("Bisection requires positive low < high and positive resolution")
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("pika").setLevel(logging.ERROR)
    if args.stage:
        return stage(args)
    from benchmark_capacity_matrix import PrivateMysql
    from benchmark_mq_comparison import PrivateRabbit
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    with PrivateMysql(args.mysqld, args.output / "mysql") as mysql, PrivateRabbit(args.output / "rabbit") as rabbit:
        if args.e2e:
            env = os.environ.copy()
            env.update(CENTRAL_TEST_DATABASE_URL=mysql.create_database("capacity_runtime_central_test"),
                       CENTRAL_TEST_AMQP_URL=rabbit.url, PYTHONPATH=str(ROOT / "backend"), PYTHONIOENCODING="utf-8")
            with (args.output / "e2e.log").open("w", encoding="utf-8") as log:
                subprocess.run([sys.executable, "-m", "unittest", "backend.tests.test_central_e2e", "-v"],
                               env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
            print("Real MySQL + RabbitMQ + Windows process end-to-end tests passed", flush=True)
        def counts_to_test():
            if args.bisect_low is None:
                yield from (int(value) for value in args.stages.split(","))
                return
            low, high = args.bisect_low, args.bisect_high
            while high-low > args.resolution:
                count = (low+high)//2
                yield count
                if results[-1]["passed"]:
                    low = count
                else:
                    high = count
        for index, count in enumerate(counts_to_test()):
            name = f"central_{index}_capacity_test"
            directory = args.output / f"{args.mode}-{count}"
            env = os.environ.copy()
            env.update(DATABASE_URL=mysql.create_database(name), LYRA_EXECUTION_BROKER_URL=rabbit.url,
                       PYTHONIOENCODING="utf-8", LYRA_DB_POOL_SIZE="16", LYRA_DB_MAX_OVERFLOW="32")
            command = [sys.executable, str(Path(__file__).resolve()), "--stage", "--mode", args.mode,
                       "--count", str(count), "--nodes", str(args.nodes), "--seconds", str(args.seconds),
                       "--window", str(args.window), "--timeout", str(args.timeout), "--start-slo", str(args.start_slo),
                       "--min-free-mib", str(args.min_free_mib), "--output", str(directory)]
            if args.baseline:
                command.append("--baseline")
            if args.http_submit:
                command.append("--http-submit")
            before = mysql.status()
            print(f"Starting {args.mode}: {count} simulated Androids, {args.nodes} logical Windows nodes", flush=True)
            with (args.output / f"{args.mode}-{count}.log").open("w", encoding="utf-8") as log:
                completed = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
            if not (directory / "report.json").exists():
                raise RuntimeError(f"Stage did not report; inspect {directory}.log")
            result = json.loads((directory / "report.json").read_text(encoding="utf-8"))
            result["exit_code"] = completed.returncode
            after = mysql.status()
            result["mysql_status_delta"] = {key:after[key]-before[key] for key in before}
            result["mysql_profile"] = mysql.profile(name)
            results.append(result)
            summary = dict(mysql=mysql.info(), stages=results)
            if args.bisect_low is not None:
                summary["search"] = dict(seed_passed=args.bisect_low, seed_failed=args.bisect_high,
                    resolution=args.resolution,
                    verified_lower_bound=max([args.bisect_low]+[s["target"] for s in results if s["passed"]]),
                    failed_upper_bound=min([args.bisect_high]+[s["target"] for s in results if not s["passed"]]))
            (args.output / "results.json").write_text(json.dumps(summary,
                ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({k:v for k,v in result.items() if k not in {"jobs", "mysql_profile"}}, ensure_ascii=True), flush=True)
            if not result["passed"] and not args.keep_going and args.bisect_low is None:
                break


if __name__ == "__main__":
    main()
