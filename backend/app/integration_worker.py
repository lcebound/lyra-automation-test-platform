from __future__ import annotations

import argparse
import json
import logging
import os
import time
import threading
from pathlib import Path

from app.database import Database
from app.services.integrations.events import platform_id
from app.services.integrations.outbox import IntegrationOutbox, RabbitMqPublisher
from app.services.integrations.report_consumer import InvestigationReportStore, ReportMessageError
from app.services.integrations.store import IntegrationEventStore


LOGGER = logging.getLogger("lyra.integration_worker")


class IntegrationWorker:
    def __init__(self, database: Database) -> None:
        self.events = IntegrationEventStore(database)
        self.outbox = IntegrationOutbox(database)
        self.broker_url = os.getenv("AGENT_BROKER_URL", "").strip()
        self.publisher = RabbitMqPublisher(self.broker_url) if self.broker_url else None
        self._last_reconcile = 0.0

    def run_once(self) -> bool:
        now = time.monotonic()
        if now - self._last_reconcile >= 30:
            repaired = self.events.reconcile_terminal_results()
            self._last_reconcile = now
            if repaired:
                LOGGER.info("Reconciled %d missing integration terminal snapshots", repaired)
        did_work = self.events.process_next_trigger() is not None
        if self.publisher is not None:
            try:
                did_work = self.outbox.publish_next(self.publisher) or did_work
            except Exception:
                LOGGER.exception("Outbox publication failed; the immutable event remains retryable")
        return did_work

    def drain(self, maximum: int = 1000) -> int:
        processed = 0
        while processed < maximum and self.run_once():
            processed += 1
        return processed


class RabbitMqReportConsumer:
    def __init__(self, database: Database, broker_url: str) -> None:
        self.store = InvestigationReportStore(database)
        self.broker_url = broker_url

    def run_forever(self) -> None:
        import pika

        connection = pika.BlockingConnection(pika.URLParameters(self.broker_url))
        channel = connection.channel()
        exchange = "game_test.events.v1"
        dead_exchange = "game_test.dead.v1"
        queue = f"platform.{platform_id()}.agent-reports.v1"
        channel.exchange_declare(exchange=exchange, exchange_type="topic", durable=True)
        channel.exchange_declare(exchange=dead_exchange, exchange_type="topic", durable=True)
        channel.queue_declare(
            queue=queue,
            durable=True,
            arguments={"x-queue-type": "quorum", "x-dead-letter-exchange": dead_exchange},
        )
        dead_queue = f"{queue}.dead"
        channel.queue_declare(queue=dead_queue, durable=True, arguments={"x-queue-type": "quorum"})
        channel.queue_bind(queue=dead_queue, exchange=dead_exchange, routing_key="#")
        channel.queue_bind(queue=queue, exchange=exchange, routing_key=f"investigation.updated.{platform_id()}")
        channel.queue_bind(queue=queue, exchange=exchange, routing_key=f"investigation.completed.{platform_id()}")
        channel.basic_qos(prefetch_count=10)

        def receive(ch, method, _properties, body: bytes) -> None:
            try:
                message = json.loads(body.decode("utf-8"))
                self.store.consume(message)
            except (UnicodeDecodeError, json.JSONDecodeError, ReportMessageError):
                LOGGER.exception("Rejecting invalid Agent report event")
                ch.basic_nack(method.delivery_tag, requeue=False)
            except Exception:
                LOGGER.exception("Report persistence failed; reconnecting without ACK")
                ch.stop_consuming()
            else:
                ch.basic_ack(method.delivery_tag)

        channel.basic_consume(queue=queue, on_message_callback=receive, auto_ack=False)
        try:
            channel.start_consuming()
        finally:
            connection.close()


def consume_reports_forever(database: Database, broker_url: str) -> None:
    while True:
        try:
            RabbitMqReportConsumer(database, broker_url).run_forever()
        except Exception:
            LOGGER.exception("Report consumer disconnected; retrying with backoff")
            time.sleep(5.0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Process game-test trigger jobs and reliable events")
    parser.add_argument("--once", action="store_true", help="Process at most one trigger and one outbox event")
    parser.add_argument("--drain", action="store_true", help="Drain currently available trigger/outbox work")
    args = parser.parse_args()
    logging.basicConfig(level=os.getenv("LYRA_LOG_LEVEL", "INFO"))
    path = Path(os.getenv("LYRA_DB_PATH", str(Path(__file__).resolve().parents[2] / "data" / "platform.db")))
    database = Database(path)
    database.initialize_schema()
    worker = IntegrationWorker(database)
    if args.once:
        return 0 if worker.run_once() else 2
    if args.drain:
        LOGGER.info("Drained %d integration work items", worker.drain())
        return 0
    if worker.broker_url:
        threading.Thread(
            target=consume_reports_forever,
            args=(database, worker.broker_url),
            name="agent-report-consumer",
            daemon=True,
        ).start()
    while True:
        if not worker.run_once():
            time.sleep(1.0)


if __name__ == "__main__":
    raise SystemExit(main())
