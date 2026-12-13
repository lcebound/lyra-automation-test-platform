"""Run telemetry recovery checks and real supervised-worker tests on private services."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.database import Database
from app.services.performance import PerformanceSample
from app.services.performance_delivery import PerformanceSpool, SpoolPublisher, WorkerSampleSink
from app.services.performance_ingest import PerfBatch, PerformanceIngestStore
from app.services.performance_mq import PerformanceConsumer, PerformancePublisher, QUEUE, INVALID, declare
from app.services.execution_broker import connect
from app.services.performance_process import PerformanceConsumerProcess
from benchmark_capacity_matrix import PrivateMysql
from benchmark_mq_comparison import PrivateRabbit


def wait(predicate, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.05)
    raise AssertionError("Telemetry condition timed out")


def soak(store, url, root, clients, seconds):
    """Exercise real sampling transport, not Android execution or overall platform capacity."""
    from sqlalchemy import func, select
    from app.storage.schema import performance_worker_batches
    consumer = PerformanceConsumer(store, url)
    spools = [PerformanceSpool(root / f"node-{n}.db") for n in range(4)]
    publishers = [SpoolPublisher(spool, url) for spool in spools]
    start = time.monotonic() + .5
    latencies, lateness = [], []
    def produce(node):
        local_times, late = [], []
        sinks = [(index, WorkerSampleSink(spools[node], dict(id=f"pressure-job-{index}", fencing_token=1,
                  payload={"run_id": f"pressure-session-{index}"}), f"node-{node}", f"simulated-{index}"))
                 for index in range(node, clients, 4)]
        for cycle in range(seconds):
            for index, sink in sinks:
                target = start + cycle + index / clients
                time.sleep(max(0, target - time.monotonic()))
                began = time.monotonic()
                late.append(max(0, began-target))
                stamp = datetime.now(timezone.utc).isoformat()
                sink.emit([PerformanceSample(stamp, "android", "simulated-platform-load", 60, 16.67, 40, 512, 38)
                           for _ in range(20)])
                local_times.append(time.monotonic()-began)
        for _, sink in sinks:
            sink.finish()
        return local_times, late
    def persisted():
        with store.database.engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(performance_worker_batches)).scalar_one()
    try:
        consumer.start()
        for publisher in publishers:
            publisher.start()
        with ThreadPoolExecutor(max_workers=4) as pool:
            for local_times, late in pool.map(produce, range(4)):
                latencies.extend(local_times)
                lateness.extend(late)
        finished = time.monotonic()
        expected = clients * (seconds + 1)
        wait(lambda: persisted() == expected and all(spool.status()["pending"] == 0 for spool in spools), seconds=60)
        drained = time.monotonic()
        statuses = [store.worker_delivery_status(f"pressure-session-{n}") for n in range(clients)]
        samples = sum(stream["persisted_samples"] for status in statuses for stream in status["streams"])
        assert samples == clients * seconds * 20
        assert all(status["complete"] for status in statuses)
        def p95(values):
            return sorted(values)[max(0, int(len(values)*.95)-1)]
        return dict(scope="Performance transport only; simulated samples, real local spool/RabbitMQ/MySQL. No Android or overall platform capacity claim.",
                    reporters=clients, node_spools=4, planned_seconds=seconds, frames_per_batch=20,
                    generated_data_batches=clients*seconds, persisted_data_batches=expected-clients,
                    persisted_final_markers=clients, persisted_samples=samples,
                    generation_seconds=finished-start, drain_seconds=drained-finished,
                    local_append_p95_seconds=p95(latencies), generation_lateness_p95_seconds=p95(lateness),
                    remaining_spool_messages=sum(s.status()["pending"] for s in spools),
                    all_streams_complete=all(status["complete"] for status in statuses))
    finally:
        for publisher in publishers:
            publisher.stop()
        consumer.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mysqld", type=Path, default=Path(r"D:\Program4Java\MySQL\MySQL Server 8.0\bin\mysqld.exe"))
    parser.add_argument("--skip-worker-tests", action="store_true")
    parser.add_argument("--soak-clients", type=int, default=0)
    parser.add_argument("--soak-seconds", type=int, default=30)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("pika").setLevel(logging.CRITICAL)
    results = {}
    with PrivateMysql(args.mysqld, args.output / "mysql") as mysql, PrivateRabbit(args.output / "rabbit") as rabbit:
        url = mysql.create_database("performance_delivery_test")
        db = Database(args.output / "unused.db", url)
        store = PerformanceIngestStore(db)
        spool = PerformanceSpool(args.output / "spool.db")
        sample = PerfBatch(session_id="recovery", platform="android", device_id="simulated",
                           batch_time_us=time.time_ns()//1000, memory={},
                           frames=[dict(fps=60, frame_time_ms=16.67, timestamp_us=123)])
        spool.accept_batch(sample)
        publisher = SpoolPublisher(spool, rabbit.url)
        consumer = PerformanceConsumer(store, rabbit.url)
        try:
            # Simulate restart before publishing: reopen the durable file.
            publisher.spool = PerformanceSpool(spool.path)
            publisher.start()
            wait(lambda: spool.status()["pending"] == 0)
            assert store.samples_for_session("recovery") == []
            results["consumer_offline_broker_retains_message"] = True
            original = store.ingest_many
            with patch.object(store, "ingest_many", side_effect=RuntimeError("injected database outage")):
                consumer.start()
                wait(lambda: consumer.last_error == "RuntimeError")
                assert store.samples_for_session("recovery") == []
            wait(lambda: len(store.samples_for_session("recovery")) == 1)
            results["database_failure_redelivered_after_recovery"] = True
            # Repeat a broker-confirmed event after its local spool row was removed.
            spool.accept_batch(sample)
            wait(lambda: consumer.committed >= 2)
            assert len(store.samples_for_session("recovery")) == 1
            results["duplicate_redelivery_deduplicated"] = True
            # Pause only our disposable broker, preserving its persisted queue.
            subprocess.run(["docker", "pause", rabbit.name], check=True, stdout=subprocess.PIPE)
            try:
                sample.session_id = "broker-pause-recovery"
                spool.accept_batch(sample)
                wait(lambda: bool(publisher.last_error), seconds=35)
                assert spool.status()["pending"] == 1
            finally:
                subprocess.run(["docker", "unpause", rabbit.name], check=True, stdout=subprocess.PIPE)
            wait(lambda: len(store.samples_for_session("broker-pause-recovery")) == 1, seconds=45)
            results["broker_pause_keeps_spool_until_confirm"] = True
            results["broker_heartbeat_loss_reconnects"] = True
            # Poison JSON is sent to a distinct dead-letter queue.
            raw = PerformancePublisher(rabbit.url)
            try:
                raw.publish(b"[]", "poison-test")
            finally:
                raw.close()
            wait(lambda: consumer.invalid == 1)
            connection = connect(rabbit.url)
            try:
                count = connection.channel().queue_declare(queue=INVALID, passive=True).method.message_count
                assert count == 1
            finally:
                connection.close()
            results["invalid_message_isolated_in_dlq"] = True
        finally:
            publisher.stop()
            consumer.stop()
        # Exercise the deployed separate interpreter and its restart supervisor.
        with patch.dict(os.environ, {"DATABASE_URL": url, "LYRA_PERFORMANCE_BROKER_URL": rabbit.url}):
            process_consumer = PerformanceConsumerProcess(args.output / "consumer-process")
            process_publisher = SpoolPublisher(spool, rabbit.url)
            process_consumer.start()
            process_publisher.start()
            try:
                sample.session_id = "separate-process"
                spool.accept_batch(sample)
                wait(lambda: len(store.samples_for_session("separate-process")) == 1)
                original_pid = process_consumer.status()["pid"]
                process_consumer.process.kill()
                wait(lambda: process_consumer.status()["pid"] not in {None, original_pid} and process_consumer.restarts >= 1)
                sample.session_id = "after-consumer-process-crash"
                spool.accept_batch(sample)
                wait(lambda: len(store.samples_for_session("after-consumer-process-crash")) == 1)
                results["separate_consumer_process_crash_restarts_and_ingests"] = True
            finally:
                process_publisher.stop()
                process_consumer.stop()
                db.engine.dispose()
        if args.soak_clients:
            soak_db = Database(args.output / "unused-soak.db", mysql.create_database("performance_soak_test"))
            try:
                results["soak"] = soak(PerformanceIngestStore(soak_db), rabbit.url,
                                        args.output / "soak", args.soak_clients, args.soak_seconds)
            finally:
                soak_db.engine.dispose()
        if args.skip_worker_tests:
            (args.output / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
            print(json.dumps(results), flush=True)
            return
        print("Recovery checks passed; running real Windows supervisor/worker tests", flush=True)
        env = os.environ.copy()
        env.update(PYTHONPATH=str(ROOT / "backend"), CENTRAL_TEST_AMQP_URL=rabbit.url,
                   CENTRAL_TEST_DATABASE_URL=mysql.create_database("performance_worker_central_test"),
                   LYRA_PERFORMANCE_TRANSPORT="mq", LYRA_PERFORMANCE_BROKER_URL=rabbit.url,
                   PYTHONIOENCODING="utf-8")
        with (args.output / "worker-tests.log").open("wb") as log:
            run = subprocess.run([sys.executable, "-m", "unittest", "backend.tests.test_central_e2e", "-v"],
                                 cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        results["real_worker_tests_exit_code"] = run.returncode
        (args.output / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(json.dumps(results), flush=True)
        if run.returncode:
            raise SystemExit(run.returncode)


if __name__ == "__main__":
    main()
