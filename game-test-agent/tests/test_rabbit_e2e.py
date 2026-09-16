from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

import pytest

from game_test_agent.events import RabbitPublisher, _consume_once
from game_test_agent.storage import AgentStore


@pytest.mark.skipif(
    os.getenv("RUN_RABBIT_E2E", "false").lower() != "true",
    reason="RabbitMQ integration lane is disabled",
)
def test_invalid_intake_is_dead_lettered_by_real_rabbit(tmp_path: Path, monkeypatch) -> None:
    import pika

    suffix = uuid.uuid4().hex
    broker = os.getenv("AGENT_RABBITMQ_URL", "amqp://guest:guest@127.0.0.1:5672/%2F")
    exchange = f"game_test.events.test.{suffix}"
    queue = f"game-test-agent.intake.{suffix}"
    dead_exchange = f"game_test.dead.test.{suffix}"
    dead_queue = f"game-test-agent.dead.{suffix}"
    monkeypatch.setenv("AGENT_RABBITMQ_URL", broker)
    monkeypatch.setenv("AGENT_EVENT_EXCHANGE", exchange)
    monkeypatch.setenv("AGENT_INTAKE_QUEUE", queue)
    monkeypatch.setenv("AGENT_DEAD_EXCHANGE", dead_exchange)
    monkeypatch.setenv("AGENT_DEAD_QUEUE", dead_queue)
    store = AgentStore(f"sqlite:///{tmp_path / 'rabbit.db'}")
    store.create_schema()
    thread = threading.Thread(target=_consume_once, args=(store,), daemon=True)
    thread.start()

    connection = pika.BlockingConnection(pika.URLParameters(broker))
    channel = connection.channel()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            channel.queue_declare(queue=queue, passive=True)
            break
        except pika.exceptions.ChannelClosedByBroker:
            channel = connection.channel()
            time.sleep(0.1)
    RabbitPublisher(broker, exchange).publish("anomaly.invalid", f"bad-{suffix}", {"not": "an event"})
    message = None
    while time.monotonic() < deadline and message is None:
        _method, _properties, body = channel.basic_get(dead_queue, auto_ack=True)
        if body:
            message = json.loads(body)
            break
        time.sleep(0.1)
    connection.close()
    assert message == {"not": "an event"}
