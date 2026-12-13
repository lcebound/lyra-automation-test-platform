"""Isolated task admission API capacity; intentionally does not execute tasks."""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import json
import logging
import os
from pathlib import Path
import sys
import time
import subprocess
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from benchmark_capacity_matrix import PrivateMysql
from benchmark_central_capacity import ApiClient, host_memory
from benchmark_platform_pressure import cpu_seconds, p95
from app.database import Database
from app.services.adb import AndroidDevice
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.runner import RunCreate
from app.services.device_access import WindowsProcessGroup


async def load(api,payload,concurrency,seconds,*,start_at=None):
    import httpx
    events=[]
    if start_at is not None:
        await asyncio.sleep(max(0,start_at-time.monotonic()))
    began=start_at if start_at is not None else time.monotonic()
    deadline=began+seconds
    cpu_start=cpu_seconds({os.getpid()})
    async with httpx.AsyncClient(base_url=str(api.client.base_url),headers=dict(api.client.headers),
            trust_env=False,timeout=15,limits=httpx.Limits(max_connections=concurrency,
            max_keepalive_connections=concurrency)) as client:
        async def actor():
            while time.monotonic()<deadline:
                start=time.monotonic()
                status=0
                error=""
                try:
                    response=await client.post("/api/runs",json=payload)
                    status=response.status_code
                    if status==200 and not response.json().get("id"):
                        error="missing run id"
                except Exception as exc:
                    error=type(exc).__name__
                events.append(dict(start=start,elapsed=time.monotonic()-start,status=status,error=error))
        await asyncio.gather(*(actor() for _ in range(concurrency)))
    elapsed=time.monotonic()-began
    good=sum(e["status"]==200 and not e["error"] for e in events)
    return dict(concurrent_http_clients=concurrency,seconds=seconds,elapsed_including_drain=elapsed,
        requests=len(events),successful_requests=good,successful_requests_per_second=good/elapsed,
        success_rate=good/max(1,len(events)),p95_response_seconds=p95([e["elapsed"] for e in events]),
        max_response_seconds=max((e["elapsed"] for e in events),default=0),
        status_counts=dict(Counter(e["status"] for e in events)),
        errors=[e["error"] for e in events if e["error"]],
        load_generator_mean_cpu_cores=(cpu_seconds({os.getpid()})-cpu_start)/elapsed),events


def distributed_load(api,payload,concurrency,seconds,folder,processes):
    children=[]
    control=folder/"start.json"
    groups=min(processes,concurrency)
    try:
        for index in range(groups):
            directory=folder/f"generator-{index}"
            directory.mkdir()
            environment=os.environ.copy()
            environment.update(TASK_API_URL=str(api.client.base_url),TASK_API_TOKEN=api.client.headers["x-lyra-token"],
                TASK_API_PAYLOAD=json.dumps(payload),PYTHONUTF8="1")
            log=(directory/"client.log").open("wb")
            process=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"--child",
                "--concurrency",str(concurrency//groups+(index<concurrency%groups)),"--seconds",str(seconds),
                "--control",str(control),"--output",str(directory)],env=environment,stdout=log,stderr=subprocess.STDOUT,
                creationflags=WindowsProcessGroup.startup_flags())
            group=WindowsProcessGroup(process)
            children.append((process,group,log,directory))
        WindowsProcessGroup.resume_many(group for _p,group,_l,_d in children)
        deadline=time.monotonic()+40
        while not all((directory/"ready").exists() for _p,_g,_l,directory in children):
            if time.monotonic()>deadline or any(p.poll() is not None for p,_g,_l,_d in children):
                raise RuntimeError("Task API generators did not become ready")
            time.sleep(.05)
        start=time.monotonic()+1
        control.write_text(json.dumps(dict(start=start)),encoding="utf-8")
        for process,_group,_log,_directory in children:
            process.wait(timeout=seconds+25)
            if process.returncode:
                raise RuntimeError("Task API generator failed; inspect client log")
        reports=[json.loads((directory/"child-report.json").read_text()) for _p,_g,_l,directory in children]
        events=[event for _p,_g,_l,directory in children for event in json.loads((directory/"requests.json").read_text())]
        elapsed=max(event["start"]+event["elapsed"] for event in events)-start
        good=sum(event["status"]==200 and not event["error"] for event in events)
        return dict(concurrent_http_clients=concurrency,load_generator_processes=groups,seconds=seconds,
            elapsed_including_drain=elapsed,requests=len(events),successful_requests=good,
            successful_requests_per_second=good/elapsed,success_rate=good/max(1,len(events)),
            p95_response_seconds=p95([e["elapsed"] for e in events]),max_response_seconds=max(e["elapsed"] for e in events),
            status_counts=dict(Counter(e["status"] for e in events)),errors=[e["error"] for e in events if e["error"]],
            load_generator_mean_cpu_cores=sum(r["load_generator_mean_cpu_cores"] for r in reports),
            load_generator_max_process_cpu_cores=max(r["load_generator_mean_cpu_cores"] for r in reports)),events
    finally:
        for process,group,log,_directory in children:
            group.close()
            process.wait(timeout=5)
            log.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stages",default="4,8,16,32,64")
    parser.add_argument("--seconds",type=int,default=30)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--processes",type=int,default=4)
    parser.add_argument("--child",action="store_true")
    parser.add_argument("--concurrency",type=int,default=4)
    parser.add_argument("--control",type=Path)
    args=parser.parse_args()
    if args.child:
        (args.output/"ready").touch()
        deadline=time.monotonic()+45
        while not args.control.exists():
            if time.monotonic()>deadline:
                raise RuntimeError("Task API start barrier timed out")
            time.sleep(.05)
        start=json.loads(args.control.read_text())["start"]
        api=SimpleNamespace(client=SimpleNamespace(base_url=os.environ["TASK_API_URL"],headers={"x-lyra-token":os.environ["TASK_API_TOKEN"]}))
        report,events=asyncio.run(load(api,json.loads(os.environ["TASK_API_PAYLOAD"]),args.concurrency,args.seconds,start_at=start))
        (args.output/"child-report.json").write_text(json.dumps(report),encoding="utf-8")
        (args.output/"requests.json").write_text(json.dumps(events),encoding="utf-8")
        return
    output=args.output.resolve()
    output.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.WARNING)
    reports=[]
    with PrivateMysql(Path(r"D:\Program4Java\MySQL\MySQL Server 8.0\bin\mysqld.exe"),output/"mysql") as mysql:
        for index,concurrency in enumerate(map(int,args.stages.split(","))):
            folder=output/f"clients-{concurrency}"
            folder.mkdir()
            url=mysql.create_database(f"task_api_{index}_capacity_test")
            os.environ.update(DATABASE_URL=url,LYRA_MODE="demo",LYRA_WORKER_MODE="external",
                LYRA_EXECUTION_DISPATCH="central",LYRA_PERFORMANCE_TRANSPORT="direct",
                LYRA_ARTIFACT_ROOT=str(folder/"artifacts"),LYRA_DB_POOL_SIZE="32",LYRA_DB_MAX_OVERFLOW="0",
                LYRA_EXECUTION_BROKER_URL="",LYRA_PERFORMANCE_BROKER_URL="",AGENT_BROKER_URL="",PYTHONIOENCODING="utf-8")
            db=Database(folder/"unused.db",url)
            registry=ExecutionNodeRegistry(db)
            registry.register("task-api-node",max_concurrency=1,capabilities={"execution_kinds":["basic_run"]})
            registry.sync_android_devices("task-api-node",[AndroidDevice("demo-task-api","Synthetic","14","device","adb")])
            case=folder/"case.yaml"
            case.write_text("steps:\n  - action: launch\n",encoding="utf-8")
            api=None
            try:
                api=ApiClient(folder)
                # Keep node eligibility fresh; there is deliberately no scheduler
                # or Worker competing for resources during admission-only tests.
                registry.node_ttl_seconds=max(45,args.seconds+60)
                registry.heartbeat("task-api-node")
                payload=RunCreate(name="admission-pressure",device_id="demo-task-api",package_name="synthetic.api",case_file=str(case)).model_dump()
                print(f"Starting task API concurrency: {concurrency}",flush=True)
                report,events=distributed_load(api,payload,concurrency,args.seconds,folder,args.processes)
                with db.connect() as conn:
                    jobs=conn.execute("SELECT COUNT(*) FROM execution_jobs").fetchone()[0]
                    audits=conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
                report.update(persisted_jobs=jobs,persisted_audits=audits,minimum_free_mib=host_memory()[1],
                    passed=report["success_rate"]>=.999 and report["p95_response_seconds"]<=1
                        and jobs==audits==report["successful_requests"] and host_memory()[1]>=2048,
                    scope="Task creation + persistent queue admission + audit only; no execution or telemetry")
                reports.append(report)
                (folder/"requests.json").write_text(json.dumps(events),encoding="utf-8")
                (folder/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
                (output/"results.json").write_text(json.dumps(dict(mysql=mysql.info(),stages=reports),indent=2),encoding="utf-8")
                print(json.dumps(report),flush=True)
            finally:
                if api:
                    api.stop()
                db.engine.dispose()
            if not report["passed"]:
                break


if __name__=="__main__":
    main()
