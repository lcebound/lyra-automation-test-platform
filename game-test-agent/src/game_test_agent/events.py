from __future__ import annotations

import json
import os
import time
import uuid

from game_test_agent.storage import AgentStore


class RabbitPublisher:
    def __init__(self, broker_url: str, exchange: str = "game_test.events.v1") -> None:
        self.broker_url = broker_url
        self.exchange = exchange

    def publish(self, routing_key: str, event_id: str, payload: dict) -> None:
        import pika
        connection = pika.BlockingConnection(pika.URLParameters(self.broker_url))
        try:
            channel = connection.channel()
            channel.exchange_declare(exchange=self.exchange, exchange_type="topic", durable=True)
            channel.confirm_delivery()
            confirmed = channel.basic_publish(
                exchange=self.exchange, routing_key=routing_key,
                body=json.dumps(payload, ensure_ascii=False).encode(), mandatory=True,
                properties=pika.BasicProperties(delivery_mode=2, content_type="application/json", message_id=event_id),
            )
            if confirmed is False:
                raise RuntimeError("RabbitMQ publish was not confirmed")
        finally:
            connection.close()


def publish_once(store: AgentStore, publisher: RabbitPublisher, worker_id: str | None = None) -> bool:
    owner = worker_id or f"publisher-{uuid.uuid4()}"
    event = store.claim_event(owner)
    if not event:
        return False
    try:
        publisher.publish(event["routing_key"], event["event_id"], event["payload"])
        store.mark_event(event["event_id"], published=True, worker_id=owner)
    except Exception as exc:
        store.mark_event(event["event_id"], published=False, error=str(exc), worker_id=owner)
        raise
    return True


def _consume_once(store: AgentStore) -> None:
    import pika
    broker = os.environ["AGENT_RABBITMQ_URL"]
    connection = pika.BlockingConnection(pika.URLParameters(broker))
    channel = connection.channel()
    exchange = os.getenv("AGENT_EVENT_EXCHANGE", "game_test.events.v1")
    queue = os.getenv("AGENT_INTAKE_QUEUE", "game-test-agent.anomalies.v1")
    dead_exchange = os.getenv("AGENT_DEAD_EXCHANGE", "game_test.dead.v1")
    dead_queue = os.getenv("AGENT_DEAD_QUEUE", "game-test-agent.dead.v1")
    channel.exchange_declare(exchange=exchange, exchange_type="topic", durable=True)
    channel.exchange_declare(exchange=dead_exchange, exchange_type="topic", durable=True)
    channel.queue_declare(queue=dead_queue, durable=True, arguments={"x-queue-type": "quorum"})
    channel.queue_bind(queue=dead_queue, exchange=dead_exchange, routing_key="#")
    channel.queue_declare(queue=queue, durable=True, arguments={
        "x-queue-type": "quorum", "x-dead-letter-exchange": dead_exchange,
        "x-dead-letter-routing-key": "invalid.agent-intake",
    })
    channel.queue_bind(queue=queue, exchange=exchange, routing_key="anomaly.#")
    channel.queue_bind(queue=queue, exchange=exchange, routing_key="evidence.#")
    channel.basic_qos(prefetch_count=8)

    def callback(ch, method, _properties, body):
        try:
            store.accept_event(json.loads(body))
        except ValueError:
            ch.basic_reject(method.delivery_tag, requeue=False)
            return
        except Exception:
            # Leave the delivery unacked and reconnect. This avoids a hot poison
            # loop while retaining transient database failures for redelivery.
            ch.stop_consuming()
            return
        ch.basic_ack(method.delivery_tag)

    channel.basic_consume(queue=queue, on_message_callback=callback, auto_ack=False)
    try:
        channel.start_consuming()
    finally:
        connection.close()


def consume_forever(store: AgentStore) -> None:
    while True:
        try:
            _consume_once(store)
            time.sleep(2)
        except Exception:
            time.sleep(2)
