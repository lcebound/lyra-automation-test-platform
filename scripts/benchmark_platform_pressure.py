"""Platform-only pressure: independent device clients generate real HTTP/DB/MQ work.

No Android, ADB or per-device OS process. Each client cycles actual queued jobs,
consumes node MQ assignments, CAS accepts, renews leases and sends HTTP telemetry.
Device count, actual in-flight HTTP calls and database operations are separate metrics.
"""
from __future__ import annotations
import argparse
import asyncio
import ctypes
from ctypes import wintypes
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import math
import os
from pathlib import Path
from queue import Empty
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
from types import SimpleNamespace

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.database import Database
from app.services.adb import AndroidDevice
from app.services.central_scheduler import CentralScheduler, SchedulerService
from app.services.device_access import DeviceGateway, WindowsProcessGroup
from app.services.execution_broker import ExecutionPublisher, NodeInbox
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import PersistentExecutionQueue
from app.services.node_leases import NodeLeaseClient, NodeLeaseServer
from app.services.runner import RunCreate
from app.services.performance_delivery import PerformanceSpool, SpoolPublisher, WorkerSampleSink
from app.services.performance import PerformanceSample
from datetime import datetime, timezone
from benchmark_capacity_matrix import PrivateMysql
from benchmark_mq_comparison import PrivateRabbit
from benchmark_central_capacity import ApiClient, host_memory, cpu_times, descendants


def cpu_seconds(pids):
    kernel=ctypes.windll.kernel32
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.GetProcessTimes.argtypes=[wintypes.HANDLE]+[ctypes.POINTER(ctypes.c_ulonglong)]*4
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    total=0
    for pid in pids:
        handle=kernel.OpenProcess(0x1000,False,pid)
        if not handle:
            continue
        try:
            values=[ctypes.c_ulonglong() for _ in range(4)]
            if kernel.GetProcessTimes(handle,*(ctypes.byref(v) for v in values)):
                total+=(values[2].value+values[3].value)/10_000_000
        finally:
            kernel.CloseHandle(handle)
    return total


def p95(values):
    values = sorted(values)
    return values[max(0, math.ceil(.95*len(values))-1)] if values else None


def http_slo_passed(events, latency, success_rate, slo):
    # A telemetry-only steady window may legitimately contain no HTTP requests.
    # That metric is inapplicable, not a zero-percent success rate. Creation
    # before the window is still checked by errors and durable audit counts.
    return not events or (latency is not None and latency <= slo and success_rate >= .999)


def prepare_observation_index(database):
    """Test-only covering index: production paging indexes begin with session_id.

    The global measurement probe has no session predicate. Without this index
    its history scan becomes the load as the test grows. Extra index write cost
    remains included in measured work; no production database is altered.
    """
    with database.connect() as connection:
        connection.execute("CREATE INDEX pressure_observe_recent ON performance_worker_batches "
            "(received_at, stream_id, sequence, is_final)")
        return [{key: float(value) if hasattr(value, "as_tuple") else value for key,value in dict(row).items()}
            for row in connection.execute("EXPLAIN SELECT stream_id, sequence, is_final "
            "FROM performance_worker_batches WHERE received_at >= ?", (datetime.now(timezone.utc).isoformat(),)).fetchall()]


async def pressure(args, directory, db, queue, registry, api, broker_url, count):
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(max_workers=args.io_workers)
    lock = threading.Lock()
    db_active = db_peak = 0
    db_ops, db_errors = Counter(), []
    http_events, performance_events, errors, samples = [], [], [], []
    http_active = http_peak = active_jobs = peak_jobs = 0
    cpu_groups={"load_generator":{os.getpid()},"api":descendants([api.process.pid]),"mysql":descendants([args.mysql_pid])}
    steady_cpu_start={}
    accepted_jobs = completed_jobs = perf_ok = 0
    stop, drained = asyncio.Event(), asyncio.Event()
    queues, node_for, nodes, ready_devices = {}, {}, [], set()
    scheduler = CentralScheduler(queue)
    service = SchedulerService(scheduler, ExecutionPublisher(broker_url))
    performance_spools, performance_publishers = {}, []
    lease_servers, live_jobs = {}, set()

    async def database_call(label, function, *positional, **keywords):
        def work():
            nonlocal db_active, db_peak
            with lock:
                db_active += 1
                db_peak = max(db_peak, db_active)
                db_ops[label] += 1
            try:
                return function(*positional, **keywords)
            except Exception as exc:
                with lock:
                    db_errors.append(dict(operation=label, error=type(exc).__name__+": "+str(exc)[:300]))
                raise
            finally:
                with lock:
                    db_active -= 1
        return await loop.run_in_executor(executor, work)

    for index in range(args.nodes):
        serials = [f"demo-pressure-{args.group}-{j}" for j in range(index, count, args.nodes)]
        if not serials:
            continue
        node_id = "pressure-"+uuid.uuid4().hex
        caps = {"android":True, "agent_instance":uuid.uuid4().hex, "execution_kinds":["basic_run"]}
        registry.register(node_id, hostname=socket.gethostname(), capabilities=caps, max_concurrency=len(serials))
        leases = NodeLeaseServer(queue, node_id, caps["agent_instance"])
        leases.start()
        lease_servers[node_id] = leases
        registry.sync_android_devices(node_id, [AndroidDevice(s,"Synthetic","14","device","adb") for s in serials])
        inbox = NodeInbox(broker_url, node_id, len(serials))
        inbox.start()
        gateway = DeviceGateway(queue, node_id, None)
        nodes.append((node_id, inbox, gateway))
        if args.performance_transport == "mq":
            spool = PerformanceSpool(directory / f"telemetry-node-{index}.db")
            performance_spools[node_id] = spool
            publisher = SpoolPublisher(spool, broker_url)
            publisher.start()
            performance_publishers.append(publisher)
        for serial in serials:
            queues[serial] = asyncio.Queue()
            node_for[serial] = (node_id, gateway)

    async def pump():
        while not drained.is_set():
            for _, inbox, _ in nodes:
                for _ in range(128):
                    try:
                        envelope = inbox.pending.get_nowait()
                    except Empty:
                        break
                    serials = [key[8:] for key in envelope.message["resource_tokens"] if key.startswith("android:")]
                    if len(serials) != 1 or serials[0] not in queues:
                        errors.append(dict(operation="mq_route", error="unexpected device allocation"))
                        await database_call("ack_obsolete", envelope.finish)
                    else:
                        await queues[serials[0]].put(envelope)
            await asyncio.sleep(.02)

    shared_tls=ssl.create_default_context()
    http_clients={serial:httpx.AsyncClient(base_url=str(api.client.base_url),headers=dict(api.client.headers),
        timeout=10,trust_env=False,verify=shared_tls,
        limits=httpx.Limits(max_connections=1,max_keepalive_connections=1,keepalive_expiry=2)) for serial in queues}

    async def request(label, method, path, payload):
        nonlocal http_active, http_peak
        began = time.monotonic()
        http_active += 1
        http_peak = max(http_peak, http_active)
        status, good = 0, False
        phases={}
        async def trace(name, info):
            phases[name]=time.monotonic()
        try:
            response = await http_clients[payload["device_id"]].request(method,path,json=payload,extensions={"trace":trace})
            status = response.status_code
            response.raise_for_status()
            good = True
            return response.json()
        finally:
            http_active -= 1
            http_events.append(dict(operation=label,device=payload["device_id"],start=began,end=time.monotonic(),status=status,success=good,phases=phases))

    case = directory / "synthetic-case.yaml"
    case.write_text("steps: []\n", encoding="utf-8")

    async def device(serial, index):
        nonlocal active_jobs, peak_jobs, accepted_jobs, completed_jobs, perf_ok
        node_id, gateway = node_for[serial]
        job = None
        telemetry_sink = None
        lease_ticket = None
        sequence = 0
        try:
            # Explicitly stagger the one-Hz reporters, avoiding an artificial
            # once-per-second global barrier while allowing requests to overlap.
            await asyncio.sleep((index/count)*args.report_interval)
            while not stop.is_set():
                run = await request("create_task", "POST", "/api/runs", RunCreate(name="platform pressure",
                    device_id=serial, package_name="synthetic.platform.pressure", case_file=str(case)).model_dump())
                deadline = time.monotonic()+60
                while True:
                    envelope = await asyncio.wait_for(queues[serial].get(), timeout=max(.01,deadline-time.monotonic()))
                    job = await database_call("accept", scheduler.accept, envelope.message, node_id=node_id,
                        worker_id="pressure-client-"+serial, device_id=serial)
                    await database_call("mq_ack", envelope.finish)
                    if job:
                        break
                if job["payload"]["run"]["id"] != run["id"]:
                    raise RuntimeError("device received a different active task")
                accepted_jobs += 1
                live_jobs.add(job["id"])
                lease_service = lease_servers[node_id]
                lease_ticket = lease_service.register(job["id"], job["assignment_version"],
                    lambda job_id=job["id"]: job_id in live_jobs)
                lease_client = NodeLeaseClient("%s:%s" % lease_service.address, lease_ticket, job["assignment_version"])
                if args.performance_transport == "mq":
                    telemetry_sink = WorkerSampleSink(performance_spools[node_id], job, node_id, serial)
                active_jobs += 1
                peak_jobs = max(peak_jobs, active_jobs)
                ready_devices.add(serial)
                began = time.monotonic()
                next_report, next_heartbeat = began, began+args.heartbeat_interval
                while not stop.is_set() and time.monotonic()-began < args.job_seconds:
                    now = time.monotonic()
                    if now >= next_heartbeat:
                        ok = await database_call("local_heartbeat", lease_client.renew, job["id"], job["lease_owner"], job["fencing_token"])
                        if not ok:
                            raise RuntimeError("heartbeat rejected")
                        next_heartbeat = time.monotonic()+args.heartbeat_interval
                    if now >= next_report:
                        sequence += 1
                        timestamp = time.time_ns()//1000
                        payload = dict(session_id=job["id"], platform="synthetic-android", device_id=serial,
                            batch_time_us=timestamp, is_final=False, memory={"process_pss_mb":512,"timestamp_us":timestamp},
                            frames=[dict(fps=60,frame_time_ms=16.67,timestamp_us=timestamp+j,frame_number=sequence*args.frames+j)
                                    for j in range(args.frames)])
                        report_start, report_ok = time.monotonic(), False
                        message_key = [job["id"], serial, str(timestamp)]
                        try:
                            if args.performance_transport == "mq":
                                stamp = datetime.fromtimestamp(timestamp/1_000_000, timezone.utc).isoformat()
                                points = [PerformanceSample(stamp, "android", "simulated-platform-pressure",
                                    60, 16.67, 40, 512, 38) for _ in range(args.frames)]
                                message_key = [telemetry_sink.stream_id, telemetry_sink.sequence+1]
                                await database_call("local_telemetry_spool", telemetry_sink.emit, points)
                                reply = {"accepted": True}
                            else:
                                reply = await request("performance_report", "POST", "/api/perf/batch", payload)
                            if not reply.get("accepted") or reply.get("duplicate"):
                                raise RuntimeError("performance report not accepted")
                            report_ok = True
                        finally:
                            performance_events.append(dict(device=serial, start=report_start, end=time.monotonic(), success=report_ok,
                                                           message_key=message_key, issued_wall=timestamp/1_000_000))
                        perf_ok += 1
                        next_report += args.report_interval
                        # Do not send catch-up floods if this client falls behind.
                        if next_report < time.monotonic()-args.report_interval:
                            next_report = time.monotonic()+args.report_interval
                    await asyncio.sleep(.05)
                if telemetry_sink is not None:
                    await database_call("telemetry_final", telemetry_sink.finish)
                    telemetry_sink = None
                await database_call("cleanup", gateway.cleanup, job["id"])
                await database_call("complete", queue.complete, job["id"], job["lease_owner"],
                    {"simulated_device":True,"reports_sent":sequence}, fencing_token=job["fencing_token"])
                terminal = await database_call("verify_result", queue.get, job["id"])
                if terminal["status"] != "passed":
                    raise RuntimeError("result commit rejected")
                completed_jobs += 1
                active_jobs -= 1
                live_jobs.discard(job["id"])
                lease_servers[node_id].unregister(lease_ticket)
                lease_ticket = None
                job = None
        except Exception as exc:
            errors.append(dict(device=serial, error=repr(exc), cause=repr(exc.__cause__)))
            if job:
                active_jobs -= 1
                try:
                    await database_call("failed_cleanup", gateway.cleanup, job["id"])
                    await database_call("fail", queue.fail, job["id"], job["lease_owner"], str(exc)[:300], fencing_token=job["fencing_token"])
                except Exception:
                    pass
        finally:
            if job:
                live_jobs.discard(job["id"])
            if lease_ticket:
                lease_servers[node_id].unregister(lease_ticket)

    async def node_heartbeats():
        while not drained.is_set():
            for node_id, _, _ in nodes:
                await database_call("node_heartbeat", registry.heartbeat, node_id)
            try:
                await asyncio.wait_for(drained.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

    if not args.child:
        service.start()
    background = [asyncio.create_task(pump()), asyncio.create_task(node_heartbeats())]
    actors = [asyncio.create_task(device(serial,index)) for index,serial in enumerate(queues)]
    start = time.monotonic()
    steady_start = None
    reason = ""
    group_ready = False
    previous_cpu = cpu_times()
    try:
        while True:
            now = time.monotonic()
            if args.child:
                if len(ready_devices)==count and not group_ready:
                    with db.connect() as conn:
                        conn.execute("UPDATE pressure_groups SET ready = 1 WHERE id = ?",(args.group,))
                    group_ready=True
                with db.connect() as conn:
                    control=conn.execute("SELECT start_at,stop_at FROM pressure_control WHERE id = 1").fetchone()
                if steady_start is None and control["start_at"] and now>=control["start_at"]:
                    steady_start=control["start_at"]
                    steady_cpu_start={name:cpu_seconds(pids) for name,pids in cpu_groups.items()}
            elif steady_start is None and len(ready_devices)==count:
                steady_start = now
                steady_cpu_start={name:cpu_seconds(pids) for name,pids in cpu_groups.items()}
            free = host_memory()[1]
            current_cpu = cpu_times()
            delta = [a-b for a,b in zip(current_cpu,previous_cpu)]
            previous_cpu = current_cpu
            sample = dict(t=now-start, active_device_jobs=active_jobs, ready_devices=len(ready_devices),
                http_inflight=http_active, database_inflight=db_active, free_mib=free,
                cpu_percent=100*(1-delta[0]/max(1,delta[1]+delta[2])), completed_jobs=completed_jobs, reports=perf_ok)
            samples.append(sample)
            (directory / "progress.json").write_text(json.dumps(sample), encoding="utf-8")
            if free < 2048:
                reason="memory_guard"
                break
            if steady_start is not None and now-steady_start >= args.seconds:
                break
            if steady_start is None and now-start > args.ramp_timeout:
                reason="ramp_timeout"
                break
            if all(actor.done() for actor in actors):
                reason="clients_failed"
                break
            await asyncio.sleep(.25)
        steady_end = (control["stop_at"] if args.child and control["stop_at"] else time.monotonic())
        steady_cpu_end={name:cpu_seconds(pids) for name,pids in cpu_groups.items()}
    finally:
        stop.set()
        await asyncio.gather(*actors, return_exceptions=True)
        drained.set()
        background_results = await asyncio.gather(*background, return_exceptions=True)
        for outcome in background_results:
            if isinstance(outcome, BaseException):
                errors.append(dict(operation="background",error=repr(outcome)))
        await asyncio.gather(*(client.aclose() for client in http_clients.values()))
        deadline = time.monotonic() + 30
        while any(spool.status()["pending"] for spool in performance_spools.values()) and time.monotonic() < deadline:
            await asyncio.sleep(.1)
        if any(spool.status()["pending"] for spool in performance_spools.values()):
            errors.append(dict(operation="performance_drain", error="Local spool still has unconfirmed messages"))
        for publisher in performance_publishers:
            publisher.stop()
        if not args.child:
            service.stop()
        for node_id,inbox,_ in nodes:
            inbox.stop()
            registry.heartbeat(node_id,status="offline")
        lease_health_before_stop = {node_id: service.status() for node_id, service in lease_servers.items()}
        for lease_service in lease_servers.values():
            lease_service.stop()
        executor.shutdown(wait=True)
    with db.connect() as conn:
        performance_table = "performance_worker_batches WHERE is_final = 0" if args.performance_transport == "mq" else "performance_ingest_batches"
        persisted = conn.execute(f"SELECT COUNT(*) AS n FROM {performance_table}").fetchone()[0]
        job_counts = {r["status"]:r["n"] for r in conn.execute("SELECT status,COUNT(*) AS n FROM execution_jobs GROUP BY status").fetchall()}
        claims = conn.execute("SELECT COUNT(*) AS n FROM execution_resource_claims").fetchone()[0]
        audits = conn.execute("SELECT COUNT(*) AS n FROM audit_events").fetchone()[0]
    measured = [event for event in http_events if steady_start is not None and steady_start <= event["start"] < steady_end]
    duration = steady_end-steady_start if steady_start is not None else 0
    successes = sum(event["success"] for event in measured)
    success_rate = successes/len(measured) if measured else None
    latency = p95([e["end"]-e["start"] for e in measured])
    measured_performance = [e for e in performance_events if steady_start is not None and steady_start <= e["start"] < steady_end]
    report_count = sum(e["success"] for e in measured_performance)
    report_rps = report_count/max(1,duration)
    ss = [s for s in samples if steady_start is not None and s["t"] >= steady_start-start]
    active_mean = sum(s["active_device_jobs"] for s in ss)/max(1,len(ss))
    trace_summary={}
    for label,left,right in [("before_send",None,"http11.send_request_headers.started"),
                            ("response_headers","http11.receive_response_headers.started","http11.receive_response_headers.complete"),
                            ("response_body","http11.receive_response_body.started","http11.receive_response_body.complete")]:
        values=[]
        for event in measured:
            phases=event["phases"]
            if right in phases and (left is None or left in phases):
                values.append(phases[right]-(event["start"] if left is None else phases[left]))
        trace_summary[label+"_p95_seconds"]=p95(values)
    report = dict(simulated_device_clients=count, node_identities=len(nodes), duration_seconds=duration,
        warmup_seconds=steady_start-start if steady_start else None,
        workload=dict(report_interval=args.report_interval, frames_per_report=args.frames,
            performance_transport=args.performance_transport, mq_payload="worker_samples" if args.performance_transport=="mq" else None,
            heartbeat_interval=args.heartbeat_interval, task_seconds=args.job_seconds, database_io_pool=args.io_workers),
        steady_http_requests=len(measured), http_rps=len(measured)/max(1,duration), performance_report_rps=report_rps,
        http_success_rate=success_rate, http_slo_applicable=bool(measured), http_p95_seconds=latency, peak_http_inflight=http_peak,
        steady_peak_http_inflight=max((s["http_inflight"] for s in ss),default=0),
        peak_database_operations=db_peak, database_operations=dict(db_ops), database_errors=db_errors,
        peak_active_device_jobs=peak_jobs, mean_active_device_jobs=active_mean, accepted_jobs=accepted_jobs,
        completed_jobs=completed_jobs, job_status_counts=job_counts, persisted_performance_batches=persisted,
        acknowledged_performance_batches=perf_ok, resource_claims_remaining=claims, errors=errors,
        persisted_audit_events=audits, acknowledged_http_writes=sum(e["success"] for e in http_events),
        http_phase_trace=trace_summary,
        mean_cpu_cores={name:(steady_cpu_end.get(name,0)-value)/max(1,duration) for name,value in steady_cpu_start.items()},
        minimum_free_mib=min(s["free_mib"] for s in samples), stop_reason=reason,
        lease_services_before_stop=lease_health_before_stop,
        passed=not reason and not errors and not db_errors and http_slo_passed(measured,latency,success_rate,args.http_slo)
            and all(state["healthy"] and not state["last_error"] for state in lease_health_before_stop.values())
            and report_rps >= .9*count/args.report_interval and active_mean>=.9*count
            and (args.child or (persisted==perf_ok and audits==sum(e["success"] for e in http_events)
                 and not claims and set(job_counts)<={"passed"})),
        steady_start=steady_start,steady_end=steady_end,
        scope="platform pressure only; one load generator, real API/MySQL/RabbitMQ, no Android or per-device OS process")
    (directory / "report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    (directory / "requests.json").write_text(json.dumps(http_events),encoding="utf-8")
    (directory / "samples.json").write_text(json.dumps(samples,indent=2),encoding="utf-8")
    (directory / "performance-events.json").write_text(json.dumps(performance_events),encoding="utf-8")
    return report


def distributed_pressure(args,directory,db,queue,registry,api,broker_url,count):
    groups=min(args.processes,count)
    with db.connect() as conn:
        conn.execute("CREATE TABLE pressure_groups (id INTEGER PRIMARY KEY, ready INTEGER NOT NULL)")
        conn.execute("CREATE TABLE pressure_control (id INTEGER PRIMARY KEY, start_at DOUBLE NOT NULL, stop_at DOUBLE NOT NULL)")
        conn.execute("INSERT INTO pressure_control VALUES (1,0,0)")
        for index in range(groups):
            conn.execute("INSERT INTO pressure_groups VALUES (?,0)",(index,))
    children=[]
    service=SchedulerService(CentralScheduler(queue),ExecutionPublisher(broker_url))
    began=time.monotonic()
    coordinator_cpu=cpu_seconds({os.getpid()})
    steady_start=steady_end=None
    observed_performance = {}
    observed_final_markers = set()
    probe_query_seconds = []
    def observe_persistence(*, full=False):
        # First visibility after a committed transaction is a conservative
        # latency measurement, including our ~250 ms observation interval.
        # Bound the returned rows during measurement. Fetching the entire
        # history on every tick adds growing PyMySQL/network/observer overhead.
        # A 5 s overlap exceeds the 1 s SLO; final full scans reconcile every
        # accepted key, including arbitrarily late commits, without hiding loss.
        cutoff = datetime.fromtimestamp(time.time()-5, timezone.utc).isoformat()
        began_query = time.perf_counter()
        with db.connect() as conn:
            if args.performance_transport == "mq":
                sql = "SELECT stream_id, sequence, is_final FROM performance_worker_batches"
            else:
                sql = "SELECT session_id, device_id, batch_time_us FROM performance_ingest_batches"
            rows = conn.execute(sql if full else sql + " WHERE received_at >= ?", () if full else (cutoff,)).fetchall()
        if not full:
            probe_query_seconds.append(time.perf_counter()-began_query)
        visible_at = time.time()
        for row in rows:
            if args.performance_transport == "mq":
                key = (row["stream_id"], row["sequence"])
                if row["is_final"]:
                    observed_final_markers.add(key)
                    continue
            else:
                key = tuple(row.values())
            observed_performance.setdefault(key, visible_at)
    try:
        for index in range(groups):
            child_dir=directory/f"generator-{index}"
            child_dir.mkdir()
            env=os.environ.copy()
            env.update(PRESSURE_API_URL=str(api.client.base_url),PRESSURE_API_TOKEN=api.client.headers["x-lyra-token"],
                LYRA_DB_POOL_SIZE="16",LYRA_DB_MAX_OVERFLOW="0")
            command=[sys.executable,str(Path(__file__).resolve()),"--child","--group",str(index),
                "--count",str(count//groups+(index<count%groups)),"--nodes","1","--seconds",str(args.seconds),
                "--report-interval",str(args.report_interval),"--frames",str(args.frames),
                "--heartbeat-interval",str(args.heartbeat_interval),"--job-seconds",str(args.job_seconds),
                "--io-workers",str(args.io_workers),"--ramp-timeout",str(args.ramp_timeout),
                "--http-slo",str(args.http_slo),"--api-pid",str(api.process.pid),"--mysql-pid",str(args.mysql_pid),
                "--performance-transport",args.performance_transport,
                "--output",str(child_dir)]
            log=(child_dir/"client.log").open("wb")
            process=subprocess.Popen(command,env=env,stdout=log,stderr=subprocess.STDOUT,creationflags=WindowsProcessGroup.startup_flags())
            group=WindowsProcessGroup(process)
            children.append((process,group,log,child_dir))
        WindowsProcessGroup.resume_many(group for _,group,_,_ in children)
        service.start()
        while any(process.poll() is None for process,_,_,_ in children):
            observe_persistence()
            with db.connect() as conn:
                ready=conn.execute("SELECT COUNT(*) AS n FROM pressure_groups WHERE ready = 1").fetchone()[0]
                if steady_start is None and ready==groups:
                    steady_start=time.monotonic()+1
                    steady_end=steady_start+args.seconds
                    coordinator_cpu=cpu_seconds({os.getpid()})
                    conn.execute("UPDATE pressure_control SET start_at = ?, stop_at = ? WHERE id = 1",(steady_start,steady_end))
            progress=[]
            for _,_,_,folder in children:
                try:
                    progress.append(json.loads((folder/"progress.json").read_text(encoding="utf-8")))
                except (OSError,ValueError):pass
            (directory/"progress.json").write_text(json.dumps(dict(elapsed=time.monotonic()-began,
                ready_groups=ready,active_jobs=sum(p["active_device_jobs"] for p in progress),
                http_inflight=sum(p["http_inflight"] for p in progress),
                completed_jobs=sum(p["completed_jobs"] for p in progress),reports=sum(p["reports"] for p in progress))),encoding="utf-8")
            if time.monotonic()-began > args.ramp_timeout+args.seconds+120:
                raise RuntimeError("Distributed clients did not drain; inspect client logs")
            time.sleep(.25)
    finally:
        service.stop()
        for process,group,log,_ in children:
            group.close()
            process.wait(timeout=10)
            log.close()
    reports=[json.loads((folder/"report.json").read_text(encoding="utf-8")) for _,_,_,folder in children]
    events=[e for _,_,_,folder in children for e in json.loads((folder/"requests.json").read_text(encoding="utf-8"))]
    performance_events=[e for _,_,_,folder in children for e in json.loads((folder/"performance-events.json").read_text(encoding="utf-8"))]
    expected_batches=sum(r["acknowledged_performance_batches"] for r in reports)
    drain_began=time.monotonic()
    observe_persistence(full=True)
    while time.monotonic()-drain_began < 30:
        observe_persistence()
        if len(observed_performance) == expected_batches and (args.performance_transport != "mq"
                or len(observed_final_markers) == sum(r["completed_jobs"] for r in reports)):
            break
        time.sleep(.1)
    observe_persistence(full=True)
    samples=[json.loads((folder/"samples.json").read_text(encoding="utf-8")) for _,_,_,folder in children]
    if steady_start is None:
        steady_start=steady_end=time.monotonic()
    duration=steady_end-steady_start
    measured=[e for e in events if steady_start<=e["start"]<steady_end]
    bounds=[]
    for event in events:
        a,b=max(event["start"],steady_start),min(event["end"],steady_end)
        if b>a:bounds.extend(((a,1),(b,-1)))
    active=peak=0
    area=0
    previous=steady_start
    for at,delta in sorted(bounds):
        area+=(at-previous)*active
        active+=delta
        peak=max(peak,active)
        previous=at
    activity=[]
    for index,(r,ss) in enumerate(zip(reports,samples)):
        base=r["steady_start"]-r["warmup_seconds"] if r["steady_start"] is not None else began
        activity.extend((base+s["t"],index,s["active_device_jobs"]) for s in ss)
    latest=[0]*groups
    job_area=0
    previous=steady_start
    job_peak=0
    for at,index,value in sorted(activity):
        if at<steady_start:
            latest[index]=value
            continue
        if at>steady_end:break
        job_area+=(at-previous)*sum(latest)
        latest[index]=value
        job_peak=max(job_peak,sum(latest))
        previous=at
    job_area+=max(0,steady_end-previous)*sum(latest)
    per_device=Counter(e["device"] for e in performance_events if steady_start<=e["start"]<steady_end and e["success"])
    steady_wall=time.time()-(time.monotonic()-steady_start)
    durable_lags=[max(0,observed_performance[tuple(event["message_key"])]-event["issued_wall"])
                 for event in performance_events if event["success"] and steady_start<=event["start"]<steady_end
                 and tuple(event["message_key"]) in observed_performance]
    durable_p95=p95(durable_lags)
    with db.connect() as conn:
        performance_table = "performance_worker_batches WHERE is_final = 0" if args.performance_transport == "mq" else "performance_ingest_batches"
        persisted=conn.execute(f"SELECT COUNT(*) AS n FROM {performance_table}").fetchone()[0]
        final_markers=(conn.execute("SELECT COUNT(*) AS n FROM performance_worker_batches WHERE is_final = 1").fetchone()[0]
                       if args.performance_transport == "mq" else None)
        audits=conn.execute("SELECT COUNT(*) AS n FROM audit_events").fetchone()[0]
        claims=conn.execute("SELECT COUNT(*) AS n FROM execution_resource_claims").fetchone()[0]
        dirty=conn.execute("SELECT COUNT(*) AS n FROM execution_device_sessions WHERE cleaned = 0").fetchone()[0]
        job_counts={r["status"]:r["n"] for r in conn.execute("SELECT status,COUNT(*) AS n FROM execution_jobs GROUP BY status").fetchall()}
    success=sum(e["success"] for e in measured)/len(measured) if measured else None
    latency=p95([e["end"]-e["start"] for e in measured])
    perf_rps=sum(per_device.values())/max(1,duration)
    errors=[e for r in reports for e in r["errors"]]
    database_errors=[e for r in reports for e in r["database_errors"]]
    result=dict(simulated_device_clients=count,load_generator_processes=groups,node_queue_consumers=groups,
        duration_seconds=duration,workload=reports[0]["workload"],
        http_rps=len(measured)/max(1,duration),performance_report_rps=perf_rps,http_success_rate=success,
        http_slo_applicable=bool(measured),http_p95_seconds=latency,
        performance_persist_visibility_p95_seconds=durable_p95,
        performance_persist_visibility_max_seconds=max(durable_lags,default=None),
        persistence_drain_seconds=time.monotonic()-drain_began,
        persistence_probe_query_p95_seconds=p95(probe_query_seconds),
        persistence_probe_query_max_seconds=max(probe_query_seconds,default=None),
        exact_peak_http_inflight=peak,mean_http_inflight=area/max(1,duration),
        peak_active_device_jobs=job_peak,mean_active_device_jobs=job_area/max(1,duration),
        devices_actually_reporting=len(per_device),minimum_reports_per_device=min(per_device.values(),default=0),
        completed_jobs=sum(r["completed_jobs"] for r in reports),job_status_counts=job_counts,
        persisted_performance_batches=persisted,acknowledged_performance_batches=sum(r["acknowledged_performance_batches"] for r in reports),
        persisted_worker_final_markers=final_markers,
        persisted_audit_events=audits,acknowledged_http_writes=sum(e["success"] for e in events),
        resource_claims_remaining=claims,dirty_sessions_remaining=dirty,errors=errors,database_errors=database_errors,
        lease_services_before_stop={node:state for r in reports for node,state in r["lease_services_before_stop"].items()},
        mean_cpu_cores={"load_generators":sum(r["mean_cpu_cores"].get("load_generator",0) for r in reports),
            "api":sum(r["mean_cpu_cores"].get("api",0) for r in reports)/groups,
            "mysql":sum(r["mean_cpu_cores"].get("mysql",0) for r in reports)/groups,
            "scheduler_coordinator":(cpu_seconds({os.getpid()})-coordinator_cpu)/max(1,duration)},
        minimum_free_mib=min(r["minimum_free_mib"] for r in reports),
        passed=all(r["passed"] for r in reports) and not errors and not database_errors
            and http_slo_passed(measured,latency,success,args.http_slo) and perf_rps>=.9*count/args.report_interval
            and durable_p95 is not None and durable_p95<=args.http_slo
            and job_area/max(1,duration)>=.9*count and len(per_device)==count and persisted==sum(r["acknowledged_performance_batches"] for r in reports)
            and all(tuple(event["message_key"]) in observed_performance for event in performance_events if event["success"])
            and (final_markers is None or final_markers == sum(r["completed_jobs"] for r in reports))
            and audits==sum(e["success"] for e in events) and not claims and not dirty and set(job_counts)<={"passed"},
        scope="Platform pressure only, independent HTTP client per simulated device, real API/MySQL/MQ; no Android/ADB")
    (directory/"requests.json").write_text(json.dumps(events),encoding="utf-8")
    (directory/"report.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stages",default="16,64,128,256,512")
    parser.add_argument("--nodes",type=int,default=4)
    parser.add_argument("--seconds",type=float,default=45)
    parser.add_argument("--report-interval",type=float,default=1)
    parser.add_argument("--performance-transport",choices=["http","mq"],default="http")
    parser.add_argument("--frames",type=int,default=20)
    parser.add_argument("--heartbeat-interval",type=float,default=5)
    parser.add_argument("--job-seconds",type=float,default=10)
    parser.add_argument("--io-workers",type=int,default=64)
    parser.add_argument("--ramp-timeout",type=float,default=60)
    parser.add_argument("--http-slo",type=float,default=1)
    parser.add_argument("--keep-going",action="store_true")
    parser.add_argument("--processes",type=int,default=4)
    parser.add_argument("--bisect-low",type=int)
    parser.add_argument("--bisect-high",type=int)
    parser.add_argument("--resolution",type=int,default=16)
    parser.add_argument("--child",action="store_true")
    parser.add_argument("--group",type=int,default=0)
    parser.add_argument("--count",type=int,default=16)
    parser.add_argument("--api-pid",type=int,default=0)
    parser.add_argument("--mysql-pid",type=int,default=0)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--mysqld",type=Path,default=Path(r"D:\Program4Java\MySQL\MySQL Server 8.0\bin\mysqld.exe"))
    args=parser.parse_args()
    if (args.processes<1 or args.nodes<1 or args.io_workers<1 or args.count<1 or args.seconds<=0
            or args.report_interval<=0 or args.heartbeat_interval<=0 or args.job_seconds<=0
            or not 1<=args.frames<=600):
        parser.error("Counts and intervals must be positive; frames must be between 1 and 600")
    if ((args.bisect_low is None)!=(args.bisect_high is None) or args.resolution<1
            or (args.bisect_low is not None and not 0<args.bisect_low<args.bisect_high)):
        parser.error("Bisection requires positive low < high and positive resolution")
    if args.child:
        args.output.mkdir(parents=True,exist_ok=True)
        db=Database(args.output/"unused.db",os.environ["DATABASE_URL"])
        db.require_current_schema()
        queue=PersistentExecutionQueue(db,enqueue_mode="scheduler")
        registry=ExecutionNodeRegistry(db)
        api=SimpleNamespace(process=SimpleNamespace(pid=args.api_pid),client=SimpleNamespace(
            base_url=os.environ["PRESSURE_API_URL"],headers={"x-lyra-token":os.environ["PRESSURE_API_TOKEN"]}))
        logging.basicConfig(level=logging.WARNING)
        logging.getLogger("pika").setLevel(logging.ERROR)
        report=asyncio.run(pressure(args,args.output,db,queue,registry,api,os.environ["LYRA_EXECUTION_BROKER_URL"],args.count))
        db.engine.dispose()
        return
    args.output.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("pika").setLevel(logging.ERROR)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    reports=[]
    def counts_to_test():
        if args.bisect_low is None:
            yield from (int(value) for value in args.stages.split(","))
            return
        low,high=args.bisect_low,args.bisect_high
        while high-low>args.resolution:
            count=(low+high)//2
            yield count
            if reports[-1]["passed"]:low=count
            else:high=count
    with PrivateMysql(args.mysqld,args.output/"mysql") as mysql, PrivateRabbit(args.output/"rabbit") as rabbit:
        args.mysql_pid=mysql.process.pid
        for index,count in enumerate(counts_to_test()):
            directory=(args.output/f"clients-{count}").resolve()
            directory.mkdir()
            url=mysql.create_database(f"pressure_{index}_capacity_test")
            os.environ.update(DATABASE_URL=url,LYRA_MODE="demo",LYRA_WORKER_MODE="external",LYRA_EXECUTION_DISPATCH="central",
                LYRA_PERFORMANCE_TRANSPORT="mq" if args.performance_transport=="mq" else "direct",
                LYRA_PERFORMANCE_CONSUMER="process",LYRA_PERFORMANCE_SPOOL_ROOT=str(directory/"api-spool"),
                LYRA_EXECUTION_BROKER_URL=rabbit.url,LYRA_ARTIFACT_ROOT=str(directory/"artifacts"),
                LYRA_DB_POOL_SIZE="32",LYRA_DB_MAX_OVERFLOW="0",PYTHONIOENCODING="utf-8")
            db=Database(directory/"unused.db",url)
            queue=PersistentExecutionQueue(db,enqueue_mode="scheduler")
            probe_plan=prepare_observation_index(db) if args.performance_transport=="mq" else None
            registry=ExecutionNodeRegistry(db)
            api=ApiClient(directory)
            before=mysql.status()
            print(f"Starting platform pressure: {count} device clients",flush=True)
            try:
                report=distributed_pressure(args,directory,db,queue,registry,api,rabbit.url,count)
            finally:
                api.stop()
                db.engine.dispose()
            after=mysql.status()
            report["mysql_status_delta"]={k:after[k]-before[k] for k in before}
            report["observation_index_enabled"]=bool(probe_plan)
            report["observation_query_plan"]=probe_plan
            report["mysql_profile"]=mysql.profile(f"pressure_{index}_capacity_test")
            reports.append(report)
            summary=dict(mysql=mysql.info(),stages=reports)
            if args.bisect_low is not None:
                summary["search"]=dict(seed_passed=args.bisect_low,seed_failed=args.bisect_high,resolution=args.resolution,
                    verified_lower_bound=max([args.bisect_low]+[r["simulated_device_clients"] for r in reports if r["passed"]]),
                    failed_upper_bound=min([args.bisect_high]+[r["simulated_device_clients"] for r in reports if not r["passed"]]))
            (args.output/"results.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
            print(json.dumps({k:v for k,v in report.items() if k not in {"mysql_profile","errors","database_errors"}},ensure_ascii=True),flush=True)
            if not report["passed"] and not args.keep_going and args.bisect_low is None:
                break


if __name__=="__main__":
    main()
