"""One real NodeRuntime, one OS worker per synthetic device, continuous business IO.

No Android OS, ADB command, rendering or emulator is involved. Unlike an idle
task count, every worker validates its authorization and emits 20 samples/s.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]


def percentile(values, fraction=.95):
    import math
    values = sorted(values)
    return values[max(0, math.ceil(len(values)*fraction)-1)] if values else None


def worker_main():
    from app.device_worker import create_device_execution_worker, execute_one
    from app.services.device_access import configure_gateway
    from app.services.performance import PerformanceSample
    from app.services.performance_delivery import emit_samples
    message = json.loads(sys.stdin.readline())
    worker, gateway = create_device_execution_worker(message)
    configure_gateway(gateway)
    output = Path(os.environ["LYRA_PRESSURE_DIRECTORY"])
    control = output / "control.json"
    events = output / "worker-events" / (message["job_id"] + ".jsonl")
    device = os.environ["LYRA_BOUND_ANDROID"]

    def work(payload, context):
        total = 0
        assignment = worker.queue.get(message["job_id"])
        assignment["resource_tokens"] = message["resource_tokens"]
        deadline = time.monotonic() + 240
        # Stagger reporters while leaving the actual worker startup untouched.
        next_report = time.monotonic() + int(hashlib.sha256(device.encode()).hexdigest()[:8], 16) / 2**32
        with events.open("w", encoding="utf-8") as log:
            while time.monotonic() < deadline:
                now = time.monotonic()
                if now < next_report:
                    time.sleep(min(.05, next_report-now))
                    continue
                if control.exists():
                    state = json.loads(control.read_text(encoding="utf-8"))
                    if now >= state["stop_at"]:
                        break
                began, wall = time.monotonic(), time.time()
                context.raise_if_cancelled()
                gateway.validate(device, assignment)
                points = [PerformanceSample(datetime.fromtimestamp(wall, timezone.utc).isoformat(),
                    "android", "synthetic-platform-node", 60, 16.67, 40, 512, 38) for _ in range(20)]
                emit_samples(points)
                total += 1
                log.write(json.dumps(dict(sequence=total, issued_wall=wall, start=began,
                    elapsed=time.monotonic()-began, device=device)) + "\n")
                log.flush()
                next_report += 1
                if next_report < time.monotonic()-1:
                    next_report = time.monotonic()+1  # No catch-up floods.
        return dict(run_id=payload["run"]["id"], simulated_platform_device=True, reports=total)
    # Keep the production factory/bootstrap/accept/lease/receipt path; replace
    # only the Android workload with continuous synthetic business operations.
    worker._handlers["basic_run"] = work
    try:
        execute_one(worker, message, gateway, device_id=device)
    finally:
        worker.queue.database.engine.dispose()


def stage(args, directory, url, broker, count):
    from benchmark_central_capacity import ApiClient, cpu_times, host_memory, worker_memory
    from benchmark_platform_pressure import prepare_observation_index
    from app.database import Database
    from app.services.adb import AndroidDevice
    from app.services.central_scheduler import CentralScheduler, SchedulerService
    from app.services.execution_broker import ExecutionPublisher
    from app.services.execution_nodes import ExecutionNodeRegistry
    from app.services.execution_queue import PersistentExecutionQueue
    from app.services.node_runtime import NodeRuntime
    from app.services.runner import RunCreate
    from app.services.performance_ingest import PerformanceIngestStore
    directory.mkdir()
    (directory / "worker-events").mkdir()
    os.environ.update(DATABASE_URL=url, LYRA_EXECUTION_BROKER_URL=broker,
        LYRA_PERFORMANCE_BROKER_URL=broker, LYRA_MODE="demo", LYRA_WORKER_MODE="external",
        LYRA_EXECUTION_DISPATCH="central", LYRA_WORKER_LEASE_TRANSPORT="node",
        LYRA_PERFORMANCE_TRANSPORT="mq", LYRA_PERFORMANCE_CONSUMER="process",
        LYRA_ARTIFACT_ROOT=str(directory / "artifacts"), LYRA_PERFORMANCE_SPOOL_ROOT=str(directory / "spool"),
        LYRA_PRESSURE_DIRECTORY=str(directory), LYRA_DB_POOL_SIZE="4", LYRA_DB_MAX_OVERFLOW="0",
        PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    db = Database(directory / "unused.db", url)
    queue = PersistentExecutionQueue(db, enqueue_mode="scheduler")
    probe_plan = prepare_observation_index(db)
    registry = ExecutionNodeRegistry(db)
    serials = [f"demo-node-business-{index}" for index in range(count)]
    class Adb:
        adb_path = None
        def list_devices(self):
            return [AndroidDevice(serial, "Synthetic", "14", "device", "adb") for serial in serials]
    node = NodeRuntime(queue, registry, Adb(), node_id="node-business-"+uuid.uuid4().hex,
        broker_url=broker, artifact_root=directory / "artifacts", worker_count=count,
        execution_kinds=["basic_run"], coordinator_kinds=[])
    node.worker_command = lambda: [sys.executable, str(Path(__file__).resolve()), "--worker"]
    service = SchedulerService(CentralScheduler(queue), ExecutionPublisher(broker))
    samples, visible = [], {}
    api = None
    steady_start = steady_end = None
    reason = ""
    start = time.monotonic()
    previous_cpu = cpu_times()
    def write_control(stop_at):
        temporary=directory / "control.tmp"
        temporary.write_text(json.dumps(dict(stop_at=stop_at)),encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(temporary,directory / "control.json")
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(.01)
    case = directory / "case.yaml"
    case.write_text("steps:\n  - action: launch\n", encoding="utf-8")
    try:
        api = ApiClient(directory)
        node.start()
        for serial in serials:
            api.create(RunCreate(name="node continuous platform IO", device_id=serial,
                package_name="synthetic.node.business", case_file=str(case)))
        start = time.monotonic()
        service.start()
        deadline = start + args.ramp_seconds + args.seconds + 70
        while time.monotonic() < deadline:
            now = time.monotonic()
            with db.connect() as connection:
                jobs = [dict(row) for row in connection.execute(
                    "SELECT id,status,started_at,created_at,fencing_token,error FROM execution_jobs").fetchall()]
                cutoff = datetime.fromtimestamp(time.time()-5, timezone.utc).isoformat()
                for row in connection.execute("SELECT stream_id,sequence FROM performance_worker_batches WHERE received_at>=?", (cutoff,)).fetchall():
                    visible.setdefault((row["stream_id"], row["sequence"]), time.time())
            statuses = {status:sum(job["status"] == status for job in jobs) for status in
                        ("queued", "dispatch_pending", "running", "recovering", "passed", "failed", "canceled")}
            _total, free = host_memory()
            cpu = cpu_times()
            busy = 100*(1-(cpu[0]-previous_cpu[0])/max(1,(cpu[1]-previous_cpu[1])+(cpu[2]-previous_cpu[2])))
            previous_cpu = cpu
            processes, rss, private = worker_memory([node])
            sample = dict(t=now, since_dispatch=now-start, free_mib=free, cpu_percent=busy,
                **statuses, worker_processes=processes, worker_rss_mib=rss, worker_private_mib=private,
                bound_worker_actors=len(node.actors), spool=node.performance_spool.status())
            samples.append(sample)
            (directory / "progress.json").write_text(json.dumps(sample), encoding="utf-8")
            if free < args.min_free_mib:
                reason = "host_memory_reserve"
                break
            if statuses["failed"] or statuses["recovering"]:
                reason = "worker_failure_or_lease_loss"
                break
            if steady_start is None:
                if statuses["running"] == count:
                    steady_start = now+1
                    steady_end = steady_start+args.seconds
                    write_control(steady_end)
                elif now-start > args.ramp_seconds:
                    reason = "ramp_timeout"
                    break
            if steady_end is not None and now > steady_end and statuses["passed"] == count:
                break
            time.sleep(.25)
        else:
            reason = "stage_timeout"
        # Stop business loops normally before supervising final cleanup.
        write_control(time.monotonic())
        drain_deadline = time.monotonic()+40
        while time.monotonic() < drain_deadline:
            with db.connect() as conn:
                pending = conn.execute("SELECT COUNT(*) FROM execution_jobs WHERE status NOT IN ('passed','failed','canceled')").fetchone()[0]
                committed_complete = conn.execute("SELECT COUNT(*) FROM performance_worker_streams WHERE has_final=1 AND persisted_batches=expected_batches").fetchone()[0]
            if pending == 0 and node.performance_spool.status()["pending"] == 0 and committed_complete == count:
                break
            time.sleep(.2)
        with db.connect() as conn:
            jobs = [dict(row) for row in conn.execute("SELECT id,status,started_at,created_at,fencing_token,error FROM execution_jobs").fetchall()]
            persisted = [dict(row) for row in conn.execute("SELECT stream_id,sequence,is_final FROM performance_worker_batches").fetchall()]
            claims = conn.execute("SELECT COUNT(*) FROM execution_resource_claims").fetchone()[0]
            dirty = conn.execute("SELECT COUNT(*) FROM execution_device_sessions WHERE cleaned=0").fetchone()[0]
        for row in persisted:
            visible.setdefault((row["stream_id"], row["sequence"]), time.time())
        events = []
        for job in jobs:
            path = directory / "worker-events" / (job["id"]+".jsonl")
            if path.exists():
                events.extend(dict(json.loads(line), stream_id=f"{job['id']}:{job['fencing_token']}")
                    for line in path.read_text(encoding="utf-8").splitlines())
        measured = [event for event in events if steady_start is not None and steady_start <= event["start"] < steady_end]
        counts = {serial:sum(event["device"] == serial for event in measured) for serial in serials}
        latencies = [max(0, visible[(e["stream_id"], e["sequence"])]-e["issued_wall"]) for e in measured
                     if (e["stream_id"],e["sequence"]) in visible]
        observed = [s for s in samples if steady_start is not None and steady_start <= s["t"] < steady_end]
        starts = [datetime.fromisoformat(job["started_at"]).timestamp() for job in jobs if job["started_at"]]
        # monotonic/epoch offset is captured together here; only durations use it.
        dispatch_epoch = time.time() - (time.monotonic()-start)
        startup = [value-dispatch_epoch for value in starts]
        rate = len(measured)/args.seconds
        latency = percentile(latencies)
        mean_active = sum(s["running"] for s in observed)/max(1,len(observed))
        expected_keys = {(e["stream_id"],e["sequence"]) for e in events}
        actual_keys = {(r["stream_id"],r["sequence"]) for r in persisted if not r["is_final"]}
        finals = sum(bool(row["is_final"]) for row in persisted)
        store = PerformanceIngestStore(db)
        # Worker samples use run.id as session ID; resolve that from payload.
        with db.connect() as conn:
            sessions = [json.loads(row[0])["run"]["id"] for row in conn.execute("SELECT payload FROM execution_jobs").fetchall()]
        complete = sum(store.worker_delivery_status(session)["complete"] for session in sessions)
        passed = (not reason and len(jobs)==count and all(j["status"]=="passed" for j in jobs)
            and mean_active >= .9*count and rate >= .9*count and min(counts.values()) >= .9*args.seconds
            and latency is not None and latency <= 1 and percentile(startup) <= 30
            and expected_keys == actual_keys and finals == count and complete == count and claims == dirty == 0
            and node.performance_spool.status()["pending"] == 0)
        report = dict(target_workers=count, actual_worker_processes=True, duration_seconds=args.seconds,
            observation_index_enabled=True, observation_query_plan=probe_plan,
            scope="Single physical Windows platform worker supervision + continuous synthetic device business IO; no Android/ADB/game",
            passed=bool(passed), stop_reason=reason, job_status_counts={s:sum(j["status"]==s for j in jobs) for s in set(j["status"] for j in jobs)},
            steady_average_running=mean_active, steady_report_rps=rate, target_report_rps=count,
            minimum_reports_per_device=min(counts.values()), p95_ready_to_start_seconds=percentile(startup),
            performance_visible_p95_seconds=latency, business_step_p95_seconds=percentile([e["elapsed"] for e in measured]),
            minimum_free_mib=min(s["free_mib"] for s in samples), mean_cpu_percent=sum(s["cpu_percent"] for s in observed)/max(1,len(observed)),
            peak_worker_processes=max(s["worker_processes"] for s in samples),
            peak_bound_worker_actors=max(s["bound_worker_actors"] for s in samples),
            generated_batches=len(events), persisted_batches=len(actual_keys), exact_batch_keys_match=expected_keys==actual_keys,
            final_markers=finals, complete_streams=complete, remaining_claims=claims, dirty_sessions=dirty,
            lease_service=node.lease_server.status(), spool=node.performance_spool.status(),
            errors=[j["error"] for j in jobs if j["error"]], criteria=dict(start_p95_seconds=30,visible_p95_seconds=1,
                minimum_running_fraction=.9,minimum_report_fraction=.9,min_free_mib=args.min_free_mib))
        (directory / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (directory / "samples.json").write_text(json.dumps(samples), encoding="utf-8")
        return report
    finally:
        try:
            node.stop()
        finally:
            service.stop()
            if api:
                api.stop()
            db.engine.dispose()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--stages", default="8,32,64,96")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--ramp-seconds", type=int, default=60)
    parser.add_argument("--min-free-mib", type=float, default=2048)
    parser.add_argument("--output", type=Path)
    args=parser.parse_args()
    if args.worker:
        return worker_main()
    if args.output is None or args.seconds < 10:
        parser.error("An output directory and at least 10 seconds are required")
    output=args.output.resolve()
    output.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("pika").setLevel(logging.ERROR)
    reports=[]
    from benchmark_capacity_matrix import PrivateMysql
    from benchmark_mq_comparison import PrivateRabbit
    with PrivateMysql(Path(r"D:\Program4Java\MySQL\MySQL Server 8.0\bin\mysqld.exe"),output/"mysql") as mysql, PrivateRabbit(output/"rabbit") as rabbit:
        for index,count in enumerate(map(int,args.stages.split(","))):
            print(f"Starting actual node workers: {count}",flush=True)
            report=stage(args,output/f"workers-{count}",mysql.create_database(f"node_{index}_capacity_test"),rabbit.url,count)
            reports.append(report)
            (output/"results.json").write_text(json.dumps(dict(mysql=mysql.info(),stages=reports),indent=2),encoding="utf-8")
            print(json.dumps(report),flush=True)
            if not report["passed"]:
                break


if __name__=="__main__":
    main()
