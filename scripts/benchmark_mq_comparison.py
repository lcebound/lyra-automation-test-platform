"""Isolated, alternating MySQL polling / RabbitMQ / direct-ID dispatch comparison."""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote

import pika

from benchmark_capacity_matrix import PrivateMysql

ROOT = Path(__file__).resolve().parents[1]


class PrivateRabbit:
    def __init__(self, directory: Path, image="rabbitmq:4.1-management"):
        self.directory = directory
        self.image = image
        self.name = f"codex-capacity-rabbit-{secrets.token_hex(6)}"
        self.started = False
        self.url = ""

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=False)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = os.environ.copy()
        user, password = "capacity", secrets.token_hex(24)
        env["RABBITMQ_DEFAULT_USER"], env["RABBITMQ_DEFAULT_PASS"] = user, password
        command = ["docker", "run", "--detach", "--rm", "--name", self.name,
                   "--hostname", self.name, "--memory", "1g", "--cpus", "2",
                   "--publish", f"127.0.0.1:{port}:5672", "--env", "RABBITMQ_DEFAULT_USER",
                   "--env", "RABBITMQ_DEFAULT_PASS", self.image]
        subprocess.run(command, env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.started = True
        self.url = f"amqp://{quote(user)}:{quote(password)}@127.0.0.1:{port}/%2F"
        previous_level = logging.getLogger("pika").level
        logging.getLogger("pika").setLevel(logging.CRITICAL)
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                try:
                    parameters = pika.URLParameters(self.url)
                    parameters.socket_timeout = 2
                    parameters.stack_timeout = 3
                    connection = pika.BlockingConnection(parameters)
                    connection.close()
                    return self
                except pika.exceptions.AMQPError:
                    time.sleep(0.5)
            raise RuntimeError("Private RabbitMQ startup timed out")
        except BaseException:
            self.__exit__(None, None, None)
            raise
        finally:
            logging.getLogger("pika").setLevel(previous_level)

    def __exit__(self, *_args):
        if self.started:
            logs = subprocess.run(["docker", "logs", self.name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            (self.directory / "rabbitmq.log").write_bytes(logs.stdout)
            subprocess.run(["docker", "stop", "--time", "15", self.name], check=True, stdout=subprocess.PIPE)
            self.started = False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysqld", type=Path, default=shutil.which("mysqld"))
    parser.add_argument("--rabbit-image", default="rabbitmq:4.1-management")
    parser.add_argument("--devices", type=int, default=1000)
    parser.add_argument("--nodes", type=int, default=4)
    parser.add_argument("--workers-per-node", default="32,64")
    parser.add_argument("--modes", default="poll,rabbitmq,direct")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--jobs-per-device", type=int, default=1)
    parser.add_argument("--job-seconds", type=float, default=2)
    parser.add_argument("--timeout-seconds", type=float, default=180)
    parser.add_argument("--pool-size", type=int, default=10)
    parser.add_argument("--max-overflow", type=int, default=20)
    parser.add_argument("--concurrent-submit", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    modes = args.modes.split(",")
    workers = [int(value) for value in args.workers_per_node.split(",")]
    if not args.mysqld or not Path(args.mysqld).is_file():
        parser.error("An existing mysqld executable is required")
    if set(modes) - {"poll", "direct", "rabbitmq"} or args.repeats < 1 or min(workers) < 1:
        parser.error("Invalid modes, repeats or worker counts")
    output = (args.output or ROOT / "data" / "platform_capacity" /
              (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-mq-comparison")).resolve()
    output.mkdir(parents=True, exist_ok=False)
    summary = {"devices": args.devices, "nodes": args.nodes, "jobs_per_device": args.jobs_per_device,
               "job_seconds": args.job_seconds, "repeats": args.repeats,
               "pool_size": args.pool_size, "max_overflow": args.max_overflow,
               "rabbit_image": args.rabbit_image, "rabbit_limits": {"cpus": 2, "memory_mib": 1024},
               "preload": not args.concurrent_submit, "fresh_database_per_stage": True,
               "limitations": ["Single load-generator process; nodes and Android devices are synthetic",
                               "Direct-ID is an in-memory diagnostic, not a reliable production transport",
                               "RabbitMQ uses durable classic queues, persistent messages, publisher confirms and manual ACK",
                               "MySQL stores all states, results and resource claims in every mode",
                               "No transactional outbox or broker/worker crash certification in this experiment"],
               "stages": []}
    print("Starting private MySQL and RabbitMQ instances", flush=True)
    with PrivateMysql(Path(args.mysqld), output / "mysql") as mysql, PrivateRabbit(output / "rabbit", args.rabbit_image) as rabbit:
        summary["mysql_server"] = mysql.info()
        for repeat in range(args.repeats):
            order = modes if repeat % 2 == 0 else list(reversed(modes))
            for count in workers:
                for mode in order:
                    index = len(summary["stages"])
                    name = f"r{repeat + 1}-{count * args.nodes}-{mode}"
                    stage = output / name
                    env = os.environ.copy()
                    env["LYRA_DB_POOL_SIZE"] = str(args.pool_size)
                    env["LYRA_DB_MAX_OVERFLOW"] = str(args.max_overflow)
                    database_name = f"stage_{index}_capacity_test"
                    env["LYRA_MQ_AB_DATABASE_URL"] = mysql.create_database(database_name)
                    env["LYRA_MQ_AB_RABBIT_URL"] = rabbit.url
                    command = [sys.executable, str(ROOT / "scripts" / "benchmark_platform_capacity.py"),
                               "--devices", str(args.devices), "--nodes", str(args.nodes),
                               "--workers-per-node", str(count), "--jobs-per-device", str(args.jobs_per_device),
                               "--job-seconds", str(args.job_seconds), "--timeout-seconds", str(args.timeout_seconds),
                               "--dispatch", mode, "--mysql-url-env", "LYRA_MQ_AB_DATABASE_URL",
                               "--rabbitmq-url-env", "LYRA_MQ_AB_RABBIT_URL", "--output", str(stage)]
                    if not args.concurrent_submit:
                        command.append("--preload")
                    before = mysql.status()
                    print(f"Starting {name}: {args.devices} devices", flush=True)
                    completed = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               encoding="utf-8", errors="replace")
                    (output / f"{name}.log").write_text(completed.stdout, encoding="utf-8")
                    report = stage / "report.json"
                    if not report.exists():
                        raise RuntimeError(f"Stage failed before reporting: {output / f'{name}.log'}")
                    result = json.loads(report.read_text(encoding="utf-8"))["stages"][0]
                    result.update({"repeat": repeat + 1, "dispatch": mode, "exit_code": completed.returncode})
                    after = mysql.status()
                    result["mysql_status_delta_including_setup"] = {key: after[key] - value for key, value in before.items()}
                    result["mysql_statement_profile_including_setup"] = mysql.profile(database_name)
                    summary["stages"].append(result)
                    (output / "comparison.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
                    print(json.dumps({key: result[key] for key in (
                        "dispatch", "worker_slots", "passed", "peak_active_handlers", "average_active_handlers",
                        "completed_jobs_per_second", "transaction_retries", "operation_errors")}), flush=True)
        print(f"Report: {output / 'comparison.json'}", flush=True)
    return 0 if all(stage["passed"] for stage in summary["stages"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
