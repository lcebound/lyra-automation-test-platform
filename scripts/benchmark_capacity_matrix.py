"""Compare worker counts with fresh databases; optionally start a private MySQL instance."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

import pymysql
from sqlalchemy.engine import URL


ROOT = Path(__file__).resolve().parents[1]


class PrivateMysql:
    def __init__(self, executable: Path, directory: Path):
        self.executable = executable.resolve()
        self.directory = directory
        self.process = None
        self.log = None
        self.password = ""
        self.port = 0
        self.data_directory = None

    def connect(self):
        return pymysql.connect(host="127.0.0.1", port=self.port, user="root", password=self.password,
                               connect_timeout=2, read_timeout=10, write_timeout=10, autocommit=True)

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=False)
        # Native Windows MySQL truncates non-ASCII datadir command-line paths.
        # Keep server data in a unique ASCII temp path; reports stay in the workspace.
        self.data_directory = Path(tempfile.mkdtemp(prefix="codex-capacity-mysql-")).resolve()
        data = self.data_directory / "mysql-data"
        base = [str(self.executable), "--no-defaults", f"--basedir={self.executable.parent.parent}",
                f"--datadir={data}"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.log = (self.directory / "mysql-console.log").open("w", encoding="utf-8")
        try:
            subprocess.run([*base, "--initialize-insecure", "--console"], stdout=self.log, stderr=subprocess.STDOUT,
                           check=True, timeout=90, creationflags=flags)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                self.port = listener.getsockname()[1]
            self.process = subprocess.Popen([
                *base, f"--port={self.port}", "--bind-address=127.0.0.1", "--mysqlx=OFF",
                "--skip-log-bin", "--innodb-buffer-pool-size=268435456", "--max-connections=200",
                "--console",
            ], stdout=self.log, stderr=subprocess.STDOUT, creationflags=flags)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError("Private MySQL exited; inspect mysql-console.log")
                try:
                    with self.connect() as connection, connection.cursor() as cursor:
                        password = secrets.token_hex(24)
                        cursor.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (password,))
                        self.password = password
                    return self
                except pymysql.OperationalError:
                    time.sleep(0.25)
            raise RuntimeError("Private MySQL startup timed out; inspect mysql-console.log")
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_args):
        if self.process is not None and self.process.poll() is None:
            try:
                with self.connect() as connection, connection.cursor() as cursor:
                    cursor.execute("SHUTDOWN")
            except pymysql.Error:
                pass
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=10)
        if self.log is not None:
            self.log.close()
        if self.data_directory is not None:
            target = self.data_directory.resolve()
            temp_root = Path(tempfile.gettempdir()).resolve()
            if target.parent != temp_root or not target.name.startswith("codex-capacity-mysql-"):
                raise RuntimeError("Refusing to clean an unexpected MySQL data directory")
            shutil.rmtree(target)
            self.data_directory = None

    def status(self):
        with self.connect() as connection, connection.cursor() as cursor:
            cursor.execute("SHOW GLOBAL STATUS")
            wanted = {"Innodb_row_lock_waits", "Innodb_row_lock_time", "Innodb_deadlocks", "Questions",
                      "Created_tmp_disk_tables", "Innodb_buffer_pool_reads", "Innodb_buffer_pool_read_requests",
                      "Innodb_data_fsyncs", "Connections", "Com_rollback", "Com_commit"}
            result = {name: int(value) for name, value in cursor.fetchall() if name in wanted}
            cursor.execute("SELECT NAME, COUNT FROM information_schema.INNODB_METRICS WHERE NAME IN ('lock_deadlocks', 'lock_timeouts')")
            result.update({name: int(value) for name, value in cursor.fetchall()})
            return result

    def info(self):
        with self.connect() as connection, connection.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute("""SELECT VERSION() AS version, @@innodb_buffer_pool_size AS buffer_pool_bytes,
                @@max_connections AS max_connections, @@innodb_flush_log_at_trx_commit AS flush_log_at_commit,
                @@transaction_isolation AS transaction_isolation""")
            return cursor.fetchone()

    def errors(self):
        with self.connect() as connection, connection.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute("""SELECT ERROR_NUMBER, ERROR_NAME, SUM_ERROR_RAISED
                FROM performance_schema.events_errors_summary_global_by_error
                WHERE SUM_ERROR_RAISED > 0 AND ERROR_NUMBER IN (1205, 1213, 1062)""")
            return cursor.fetchall()

    def deadlock(self):
        with self.connect() as connection, connection.cursor() as cursor:
            cursor.execute("SHOW ENGINE INNODB STATUS")
            text = cursor.fetchone()[2]
            if "LATEST DETECTED DEADLOCK" not in text:
                return ""
            return text.split("LATEST DETECTED DEADLOCK", 1)[1].split("TRANSACTIONS", 1)[0]

    def create_database(self, name):
        with self.connect() as connection, connection.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs")
        return URL.create("mysql+pymysql", username="root", password=self.password, host="127.0.0.1",
                          port=self.port, database=name, query={"charset": "utf8mb4"}).render_as_string(hide_password=False)

    def profile(self, name):
        with self.connect() as connection, connection.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute("""SELECT DIGEST_TEXT AS statement, COUNT_STAR AS calls,
                ROUND(SUM_TIMER_WAIT / 1000000000000, 3) AS total_seconds,
                ROUND(AVG_TIMER_WAIT / 1000000000, 3) AS average_ms,
                SUM_ERRORS AS errors, SUM_ROWS_EXAMINED AS rows_examined
                FROM performance_schema.events_statements_summary_by_digest
                WHERE SCHEMA_NAME = %s ORDER BY SUM_TIMER_WAIT DESC LIMIT 10""", (name,))
            return [{key: float(value) if hasattr(value, "as_tuple") else value for key, value in row.items()}
                    for row in cursor.fetchall()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("sqlite", "mysql"), default="mysql")
    parser.add_argument("--mysqld", type=Path, default=shutil.which("mysqld"))
    parser.add_argument("--workers-per-node", default="8,16,32,64", help="Comma-separated steps")
    parser.add_argument("--nodes", type=int, default=2)
    parser.add_argument("--devices", type=int, default=256)
    parser.add_argument("--jobs-per-device", type=int, default=2)
    parser.add_argument("--job-seconds", type=float, default=0.5)
    parser.add_argument("--timeout-seconds", type=float, default=120)
    parser.add_argument("--pool-size", type=int, default=10)
    parser.add_argument("--max-overflow", type=int, default=20)
    parser.add_argument("--concurrent-submit", action="store_true", help="Include task production in measured runtime")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        workers = [int(value) for value in args.workers_per_node.split(",")]
        if not workers or min(workers) < 1 or args.nodes < 1 or args.devices < 1:
            raise ValueError("Worker, node and device counts must be positive")
    except ValueError as exc:
        parser.error(str(exc))
    if args.backend == "mysql" and (args.mysqld is None or not Path(args.mysqld).is_file()):
        parser.error("MySQL requires an existing mysqld executable")
    output = (args.output or ROOT / "data" / "platform_capacity" /
              (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-matrix")).resolve()
    output.mkdir(parents=True, exist_ok=False)

    def run(server=None):
        summary = {"backend": args.backend, "fresh_database_per_stage": True,
                   "pool_size": args.pool_size, "max_overflow": args.max_overflow,
                   "workload_mode": "concurrent_submit_and_drain" if args.concurrent_submit else "preloaded_drain",
                   "logical_cpus": os.cpu_count(), "stages": []}
        if server:
            summary["mysql_server"] = server.info()
        for index, count in enumerate(workers):
            stage_dir = output / f"stage-{index:02d}-slots-{count * args.nodes}"
            env = os.environ.copy()
            env["LYRA_DB_POOL_SIZE"] = str(args.pool_size)
            env["LYRA_DB_MAX_OVERFLOW"] = str(args.max_overflow)
            command = [sys.executable, str(ROOT / "scripts" / "benchmark_platform_capacity.py"),
                       "--devices", str(args.devices), "--nodes", str(args.nodes),
                       "--workers-per-node", str(count), "--jobs-per-device", str(args.jobs_per_device),
                       "--job-seconds", str(args.job_seconds), "--timeout-seconds", str(args.timeout_seconds),
                       "--output", str(stage_dir)]
            if not args.concurrent_submit:
                command.append("--preload")
            before = None
            database_name = f"stage_{index}_capacity_test"
            if server:
                env["LYRA_CAPACITY_MATRIX_DATABASE_URL"] = server.create_database(database_name)
                command += ["--mysql-url-env", "LYRA_CAPACITY_MATRIX_DATABASE_URL"]
                before = server.status()
            print(f"Starting {args.backend}: {args.devices} devices, {count * args.nodes} worker slots", flush=True)
            completed = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       encoding="utf-8", errors="replace")
            (output / f"stage-{index:02d}.log").write_text(completed.stdout, encoding="utf-8")
            report_path = stage_dir / "report.json"
            if not report_path.exists():
                raise RuntimeError(f"Stage failed before reporting; inspect {output / f'stage-{index:02d}.log'}")
            result = json.loads(report_path.read_text(encoding="utf-8"))["stages"][0]
            result["exit_code"] = completed.returncode
            if server:
                after = server.status()
                result["mysql_status_delta_including_setup"] = {key: after[key] - value for key, value in before.items()}
                result["mysql_statement_profile_including_setup"] = server.profile(database_name)
                result["mysql_error_counters"] = server.errors()
                (output / f"stage-{index:02d}-latest-deadlock.txt").write_text(server.deadlock(), encoding="utf-8")
            summary["stages"].append(result)
            (output / "matrix-report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({key: result[key] for key in (
                "worker_slots", "passed", "peak_active_handlers", "average_active_handlers", "slot_utilization_rate",
                "completed_jobs_per_second", "operation_errors")}), flush=True)
            if result["timed_out"] or result["interrupted"]:
                break
        print(f"Report: {output / 'matrix-report.json'}", flush=True)
        return 0 if len(summary["stages"]) == len(workers) and all(row["passed"] for row in summary["stages"]) else 1

    if args.backend == "mysql":
        with PrivateMysql(Path(args.mysqld), output / "private-mysql") as server:
            return run(server)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
