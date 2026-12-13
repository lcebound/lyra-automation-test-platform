"""Run synthetic Android scheduling load without importing/starting the API."""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import inspect
from sqlalchemy.engine import make_url

from app.database import Database
from app.services.platform_capacity import CapacityConfig, run_capacity_stage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--devices", default="10,50,100", help="Comma-separated device counts")
    parser.add_argument("--nodes", type=int, default=2)
    parser.add_argument("--workers-per-node", type=int, default=4)
    parser.add_argument("--jobs-per-device", type=int, default=3)
    parser.add_argument("--job-seconds", type=float, default=0.25)
    parser.add_argument("--result-bytes", type=int, default=1024)
    parser.add_argument("--timeout-seconds", type=float, default=120, help="Per-stage workload deadline; DB calls may outlast it")
    parser.add_argument("--preload", action="store_true", help="Submit all tasks before starting workers; throughput excludes preload time")
    parser.add_argument("--dispatch", choices=("poll", "direct", "rabbitmq"), default="poll")
    parser.add_argument("--rabbitmq-url-env", help="Environment variable containing an AMQP URL; never written into reports")
    parser.add_argument("--mysql-url-env", help="Environment variable containing a dedicated, empty MySQL database URL")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        stages = [CapacityConfig(devices=int(value), nodes=args.nodes, workers_per_node=args.workers_per_node,
                                 jobs_per_device=args.jobs_per_device, job_seconds=args.job_seconds,
                                 result_bytes=args.result_bytes, timeout_seconds=args.timeout_seconds,
                                 preload=args.preload, dispatch=args.dispatch)
                  for value in args.devices.split(",")]
    except ValueError as exc:
        parser.error(str(exc))

    output = (args.output or ROOT / "data" / "platform_capacity" /
              datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")).resolve()
    output.mkdir(parents=True, exist_ok=False)
    url = os.environ.get(args.mysql_url_env, "") if args.mysql_url_env else ""
    broker_url = os.environ.get(args.rabbitmq_url_env, "") if args.rabbitmq_url_env else ""
    if args.dispatch == "rabbitmq" and not broker_url:
        parser.error("RabbitMQ requires --rabbitmq-url-env with a nonempty URL")
    if args.mysql_url_env:
        if not url:
            parser.error("The MySQL URL environment variable is empty")
        parsed = make_url(url)
        if parsed.drivername != "mysql+pymysql" or not (parsed.database or "").endswith("_capacity_test"):
            parser.error("Use mysql+pymysql and a dedicated database ending in _capacity_test")
    database = Database(output / "capacity.db", url) if url else Database.for_sqlite(output / "capacity.db")
    try:
        if inspect(database.engine).get_table_names():
            parser.error("Capacity database must be empty; existing platform data is never reused")
        results = []
        for config in stages:
            result = run_capacity_stage(database, config, broker_url=broker_url)
            results.append(result)
            report = {"scope": "synthetic persistence and scheduler benchmark",
                      "limitations": ["One load-generator process and one shared DB connection pool",
                                      "No HTTP, network, APK, ADB, emulator or artifact-upload load",
                                      "Burst-and-drain workload; no sustained-load capacity certification",
                                      "Stages retain prior rows; SQLite results do not establish MySQL capacity"],
                      "stages": results}
            (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({key: result[key] for key in (
                "backend", "config", "passed", "statuses", "peak_active_handlers",
                "completed_jobs_per_second", "queue_wait_ms", "operation_errors")}, ensure_ascii=False), flush=True)
            if result["timed_out"] or result["interrupted"]:
                break
        print(f"Report: {output / 'report.json'}")
        return 0 if len(results) == len(stages) and all(result["passed"] for result in results) else 1
    finally:
        database.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
