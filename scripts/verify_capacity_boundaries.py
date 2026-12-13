"""Sequential follow-up sweeps using only evidence from this test session."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/"data/platform_pressure"


def read(name):
    return json.loads((BASE/name/"results.json").read_text(encoding="utf-8"))["stages"]


def run(script,name,arguments):
    log=BASE/(name+"-console.log")
    print("Starting follow-up: "+name,flush=True)
    with log.open("wb") as output:
        outcome=subprocess.run([sys.executable,str(ROOT/"scripts"/script),*arguments,
            "--output",str(BASE/name)],stdout=output,stderr=subprocess.STDOUT,cwd=ROOT)
    if outcome.returncode:
        raise RuntimeError("Follow-up harness failed; inspect "+str(log))
    result=read(name)
    print(json.dumps(dict(run=name,passed=[r["passed"] for r in result])),flush=True)
    return result


def main():
    os.environ.update(PYTHONUTF8="1",PYTHONIOENCODING="utf-8",PYTHONPATH=str(ROOT/"backend"))
    reports={}
    api_results=run("benchmark_task_api.py","20261108-task-api-distributed",
        ["--stages","8,32,64,128,256","--seconds","30"])
    nodes=read("20261108-node-verified")
    passed=[r["target_workers"] for r in nodes if r["passed"]]
    if not passed:
        raise RuntimeError("No validated node baseline; investigate before continuing")
    low=max(passed)
    failed=[r["target_workers"] for r in nodes if not r["passed"] and r["target_workers"]>low]
    high=min(failed) if failed else low*2
    while not failed:
        probe=run("benchmark_node_business.py",f"20261108-node-probe-{high}",
            ["--stages",str(high),"--seconds","60"])[0]
        nodes.append(probe)
        if probe["passed"]:
            low,high=high,high*2
        else:
            failed=[high]
    while high-low>8:
        middle=((low+high)//16)*8
        r=run("benchmark_node_business.py",f"20261108-node-refine-{middle}",
            ["--stages",str(middle),"--seconds","60"])[0]
        nodes.append(r)
        if r["passed"]:
            low=middle
        else:
            high=middle
    for candidate in sorted({r["target_workers"] for r in nodes if r["passed"]},reverse=True):
        result=run("benchmark_node_business.py",f"20261108-node-soak-{candidate}",
            ["--stages",str(candidate),"--seconds","120"])[0]
        if result["passed"]:
            reports["node_verified_120s"]=result
            break
    reports["node_60s_boundary"]=dict(passed=low,failed=high,resolution=8)
    platform=read("20261108-mq-boundary")
    low=max(r["simulated_device_clients"] for r in platform if r["passed"])
    high=min(r["simulated_device_clients"] for r in platform if not r["passed"])
    if high-low>8:
        middle=((low+high)//16)*8
        r=run("benchmark_platform_pressure.py",f"20261108-platform-refine-{middle}",
            ["--performance-transport","mq","--stages",str(middle),"--seconds","90"])[0]
        platform.append(r)
        if r["passed"]:
            low=middle
        else:
            high=middle
    reports["platform_90s_boundary"]=dict(passed=low,failed=high,resolution=8)
    for candidate in sorted({r["simulated_device_clients"] for r in platform if r["passed"]},reverse=True):
        r=run("benchmark_platform_pressure.py",f"20261108-platform-soak-{candidate}",
            ["--performance-transport","mq","--stages",str(candidate),"--seconds","180"])[0]
        if r["passed"]:
            reports["platform_verified_180s"]=r
            break
    telemetry=read("20261108-telemetry")
    passed=[r["simulated_device_clients"] for r in telemetry if r["passed"]]
    if passed:
        low=max(passed)
        failed=[r["simulated_device_clients"] for r in telemetry if not r["passed"] and r["simulated_device_clients"]>low]
        high=min(failed) if failed else low*2
        while not failed:
            probe=run("benchmark_platform_pressure.py",f"20261108-telemetry-probe-{high}",
                ["--performance-transport","mq","--stages",str(high),"--report-interval","0.25",
                 "--job-seconds","120","--seconds","60"])[0]
            if probe["passed"]:
                low,high=high,high*2
            else:
                failed=[high]
        if high-low>16:
            middle=((low+high)//32)*16
            r=run("benchmark_platform_pressure.py",f"20261108-telemetry-refine-{middle}",
                ["--performance-transport","mq","--stages",str(middle),"--report-interval","0.25",
                 "--job-seconds","120","--seconds","60"])[0]
            if r["passed"]:
                low=middle
            else:
                high=middle
        r=run("benchmark_platform_pressure.py",f"20261108-telemetry-soak-{low}",
            ["--performance-transport","mq","--stages",str(low),"--report-interval","0.25",
             "--job-seconds","120","--seconds","90"])[0]
        reports["telemetry_90s"]=r
        reports["telemetry_60s_boundary"]=dict(passed=low,failed=high)
    reports["task_api_30s"]=api_results
    (BASE/"20261108-verified-boundaries.json").write_text(json.dumps(reports,indent=2),encoding="utf-8")
    print("Verified boundaries written",flush=True)


if __name__=="__main__":
    main()
