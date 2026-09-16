from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone
from typing import Any, Protocol

from app.database import Database
from app.services.integrations.events import utc_now


class EventPublisher(Protocol):
    def publish(self, routing_key: str, payload: bytes, event_id: str) -> None: ...


class IntegrationOutbox:
    def __init__(self, database: Database) -> None:
        self.database = database

    def publish_next(self, publisher: EventPublisher, worker_id: str | None = None) -> bool:
        worker_id = worker_id or f"outbox-{uuid.uuid4()}"
        event = self._claim(worker_id)
        if event is None:
            return False
        try:
            publisher.publish(
                str(event["routing_key"]), str(event["payload"]).encode("utf-8"), str(event["event_id"])
            )
        except Exception as exc:
            self._failed(str(event["event_id"]), worker_id, int(event["attempt"]), str(exc))
            raise
        with self.database.connect() as conn:
            conn.execute(
                """
                UPDATE agent_event_outbox SET status = 'published', published_at = ?,
                  lease_owner = '', lease_expires_at = NULL, last_error = ''
                WHERE event_id = ? AND status = 'publishing' AND lease_owner = ?
                """,
                (utc_now(), event["event_id"], worker_id),
            )
        return True

    def _claim(self, worker_id: str) -> dict[str, Any] | None:
        now = utc_now()
        with self.database.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM agent_event_outbox
                WHERE (status IN ('pending', 'retry') AND next_attempt_at <= ?)
                   OR (status = 'publishing' AND lease_expires_at < ?)
                ORDER BY created_at LIMIT 1
                """,
                (now, now),
            ).fetchone()
            if row is None:
                return None
            updated = conn.execute(
                """
                UPDATE agent_event_outbox SET status = 'publishing', lease_owner = ?,
                  lease_expires_at = ?, attempt = attempt + 1
                WHERE event_id = ? AND status = ? AND attempt = ?
                """,
                (
                    worker_id,
                    datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + 60, timezone.utc).isoformat().replace("+00:00", "Z"),
                    row["event_id"], row["status"], row["attempt"],
                ),
            )
            if updated.rowcount != 1:
                return None
            value = dict(row)
            value["attempt"] = int(row["attempt"]) + 1
            return value

    def _failed(self, event_id: str, worker_id: str, attempt: int, error: str) -> None:
        terminal = attempt >= 12
        delay = min(3600, 2 ** min(attempt, 10)) + random.uniform(0, 1)
        retry_at = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() + delay, timezone.utc
        ).isoformat().replace("+00:00", "Z")
        with self.database.connect() as conn:
            conn.execute(
                """
                UPDATE agent_event_outbox SET status = ?, next_attempt_at = ?, last_error = ?,
                  lease_owner = '', lease_expires_at = NULL
                WHERE event_id = ? AND lease_owner = ?
                """,
                ("failed" if terminal else "retry", retry_at, error[:4000], event_id, worker_id),
            )


class RabbitMqPublisher:
    """Small confirm-mode RabbitMQ publisher; pika stays outside request handling."""

    def __init__(self, broker_url: str, exchange: str = "game_test.events.v1") -> None:
        self.broker_url = broker_url
        self.exchange = exchange

    def publish(self, routing_key: str, payload: bytes, event_id: str) -> None:
        import pika

        connection = pika.BlockingConnection(pika.URLParameters(self.broker_url))
        try:
            channel = connection.channel()
            channel.exchange_declare(exchange=self.exchange, exchange_type="topic", durable=True)
            channel.confirm_delivery()
            confirmed = channel.basic_publish(
                exchange=self.exchange,
                routing_key=routing_key,
                body=payload,
                mandatory=True,
                properties=pika.BasicProperties(
                    delivery_mode=2,
                    content_type="application/json",
                    message_id=event_id,
                    type="game_test.anomaly.detected",
                ),
            )
            if confirmed is False:
                raise RuntimeError("RabbitMQ did not confirm the event")
        finally:
            connection.close()
