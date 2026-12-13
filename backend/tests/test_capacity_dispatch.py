from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from app.database import Database
from app.services.adb import AndroidDevice
from app.services.capacity_dispatch import DirectIdDispatch, RabbitMqDispatch
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import ExecutionWorker, PersistentExecutionQueue
from app.services.platform_capacity import CapacityConfig, run_capacity_stage


class TargetedDispatchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Database.for_sqlite(Path(self.directory.name) / "dispatch.db")

    def tearDown(self):
        self.database.engine.dispose()
        self.directory.cleanup()

    def test_targeted_delivery_keeps_node_kind_health_and_resource_checks(self):
        registry = ExecutionNodeRegistry(self.database)
        for node in ("node-a", "node-b"):
            registry.register(node)
            registry.sync_android_devices(node, [AndroidDevice(f"device-{node}", "Synthetic", "14", "device", "adb")])
        queue = PersistentExecutionQueue(self.database)

        def enqueue(key, node):
            return queue.enqueue("execute", {}, job_key=key, target_platform="android", target_id=f"device-{node}")

        a, b = enqueue("a", "node-a"), enqueue("b", "node-b")
        self.assertIsNone(queue.claim("worker", {"wrong-kind"}, node_id="node-a", job_id=a["id"]))
        self.assertIsNone(queue.claim("worker", {"execute"}, node_id="node-a", job_id=b["id"]))
        self.assertIsNone(queue.claim("worker", {"execute"}, node_id="node-a", job_id="missing"))
        registry.update_device_scheduling("device-node-a", health_status="quarantined", schedulable=False)
        self.assertIsNone(queue.claim("worker", {"execute"}, node_id="node-a", job_id=a["id"]))
        registry.update_device_scheduling("device-node-a", health_status="healthy", schedulable=True)
        claimed = queue.claim("worker", {"execute"}, node_id="node-a", job_id=a["id"])
        waiting = enqueue("waiting", "node-a")
        self.assertIsNone(queue.claim("other", {"execute"}, node_id="node-a", job_id=waiting["id"]))
        queue.complete(a["id"], "worker", fencing_token=claimed["fencing_token"])
        self.assertIsNone(queue.claim("worker", {"execute"}, node_id="node-a", job_id=a["id"]))
        executed = []
        worker = ExecutionWorker(queue, node_id="node-a")
        worker.register("execute", lambda payload, context: executed.append(context.job_id))
        self.assertTrue(worker.run_once(job_id=waiting["id"]))
        self.assertEqual(executed, [waiting["id"]])

    def test_duplicate_id_deliveries_do_not_execute_a_job_twice(self):
        publish = DirectIdDispatch.publish

        def duplicate(dispatch, node_id, job_id):
            publish(dispatch, node_id, job_id)
            publish(dispatch, node_id, job_id)

        with patch.object(DirectIdDispatch, "publish", duplicate):
            report = run_capacity_stage(self.database, CapacityConfig(
                devices=4, nodes=2, workers_per_node=2, jobs_per_device=2,
                job_seconds=0.05, preload=True, dispatch="direct",
            ))
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["dispatch_stats"]["counters"]["acknowledged"], 16)
        self.assertEqual(report["duplicate_executions"], 0)
        self.assertEqual(report["device_overlap_violations"], 0)


@unittest.skipUnless(os.getenv("CAPACITY_TEST_AMQP_URL"), "CAPACITY_TEST_AMQP_URL is not configured")
class RabbitDispatchIntegrationTests(unittest.TestCase):
    setUp = TargetedDispatchTests.setUp
    tearDown = TargetedDispatchTests.tearDown
    def test_real_broker_duplicate_delivery_commits_once(self):
        publish = RabbitMqDispatch.publish

        def duplicate(dispatch, node_id, job_id):
            publish(dispatch, node_id, job_id)
            publish(dispatch, node_id, job_id)

        with patch.object(RabbitMqDispatch, "publish", duplicate):
            report = run_capacity_stage(self.database, CapacityConfig(
                devices=4, nodes=2, workers_per_node=2, jobs_per_device=2,
                job_seconds=0.05, preload=True, dispatch="rabbitmq",
            ), broker_url=os.environ["CAPACITY_TEST_AMQP_URL"])
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["dispatch_stats"]["counters"]["acknowledged"], 16)
        self.assertEqual(report["duplicate_executions"], 0)

    def test_unacknowledged_message_is_redelivered_after_consumer_disconnect(self):
        dispatch = RabbitMqDispatch(os.environ["CAPACITY_TEST_AMQP_URL"], ["node"],
                                    prefix=f"capacity-{uuid.uuid4().hex}", prefetch=2)
        try:
            dispatch.publish("node", "durable-job")
            dispatch.publish("node", "prefetched-job")
            dispatch.close_publisher()
            dispatch.start()

            def receive():
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    delivery = dispatch.get("node")
                    if delivery is not None:
                        return delivery
                self.fail("Broker did not deliver the message")

            self.assertEqual(receive().job_id, "durable-job")
            deadline = time.monotonic() + 10
            while dispatch.pending["node"].empty() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(dispatch.pending["node"].empty())
            dispatch.stop_consumers()
            self.assertTrue(dispatch.pending["node"].empty())
            dispatch.start()
            repeated = [receive(), receive()]
            self.assertEqual({message.job_id for message in repeated}, {"durable-job", "prefetched-job"})
            for message in repeated:
                dispatch.finish(message, requeue=False)
            self.assertGreaterEqual(dispatch.stats()["counters"].get("redelivered", 0), 2)
        finally:
            dispatch.close()


if __name__ == "__main__":
    unittest.main()
