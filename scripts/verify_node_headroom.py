"""Recheck single-node headroom after background memory usage changed."""
import json
from verify_capacity_boundaries import BASE,read,run


def main():
    cases=read("20261108-fixed-node-88")
    cases+=run("benchmark_node_business.py","20261108-fixed-node-expansion",
        ["--stages","128,160,192","--seconds","60"])
    low=max(r["target_workers"] for r in cases if r["passed"])
    failed=[r["target_workers"] for r in cases if not r["passed"] and r["target_workers"]>low]
    high=min(failed) if failed else low+32
    while not failed:
        probe=run("benchmark_node_business.py",f"20261108-fixed-node-probe-{high}",
            ["--stages",str(high),"--seconds","60"])[0]
        cases.append(probe)
        if probe["passed"]:
            low,high=high,high+32
        else:
            failed=[high]
    while high-low>8:
        middle=((low+high)//16)*8
        probe=run("benchmark_node_business.py",f"20261108-fixed-node-refine-{middle}",
            ["--stages",str(middle),"--seconds","60"])[0]
        cases.append(probe)
        if probe["passed"]:
            low=middle
        else:
            high=middle
    confirmation=None
    for candidate in sorted({r["target_workers"] for r in cases if r["passed"]},reverse=True):
        if candidate==88:
            confirmation=read("20261108-fixed-node-88")[0]
        else:
            confirmation=run("benchmark_node_business.py",f"20261108-fixed-node-confirm-{candidate}",
                ["--stages",str(candidate),"--seconds","120"])[0]
        if confirmation["passed"]:
            break
    (BASE/"20261108-node-headroom-summary.json").write_text(json.dumps(dict(
        passed_60s=low,failed_60s=high,resolution=8,confirmed=confirmation),indent=2),encoding="utf-8")


if __name__=="__main__":
    main()
