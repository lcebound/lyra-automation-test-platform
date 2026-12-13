"""Standalone performance ingestion service; does not import the API application."""
from pathlib import Path
import os
import sys
import threading
import logging

from app.database import Database
from app.services.performance_delivery import broker_url
from app.services.performance_ingest import PerformanceIngestStore
from app.services.performance_mq import PerformanceConsumer
from app.services.performance_health import write_health
from app.services.telemetry import configure_structured_logging


def main():
    configure_structured_logging()
    url = broker_url()
    if not url:
        raise RuntimeError("Performance consumer requires a broker URL")
    database = Database(Path(__file__).resolve().parents[2] / "data" / "platform.db")
    consumer = PerformanceConsumer(PerformanceIngestStore(database), url)
    consumer.start()
    stop = threading.Event()
    if os.getenv("LYRA_PERFORMANCE_SUPERVISED") == "1":
        def watch_parent():
            sys.stdin.readline()
            stop.set()
        threading.Thread(target=watch_parent, name="consumer-parent", daemon=True).start()
    health_path = os.getenv("LYRA_PERFORMANCE_HEALTH_PATH", "")
    instance = os.getenv("LYRA_PERFORMANCE_HEALTH_INSTANCE", "external")
    try:
        while not stop.is_set():
            if health_path:
                try:
                    write_health(health_path, instance, consumer.status())
                except OSError as exc:
                    logging.getLogger(__name__).warning("Cannot write consumer health (%s)", type(exc).__name__)
            stop.wait(1)
    except KeyboardInterrupt:
        pass
    finally:
        consumer.stop()
        database.engine.dispose()


if __name__ == "__main__":
    main()
