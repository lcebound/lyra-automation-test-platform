from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from app.database import Database
from app.services.adb import AndroidDevice
from app.services.central_scheduler import CentralScheduler
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import ExecutionWorker, LeaseRenewal, PersistentExecutionQueue
from app.services.node_leases import NodeLeaseClient, NodeLeaseServer


class NodeLeaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.database = Database.for_sqlite(Path(self.folder.name) / "leases.db")
        self.queue = PersistentExecutionQueue(self.database, lease_seconds=15)
        self.registry = ExecutionNodeRegistry(self.database)
        self.registry.register("node", max_concurrency=3, capabilities={"execution_kinds": ["probe"], "agent_instance": "instance"})
        self.registry.sync_android_devices("node", [AndroidDevice(f"demo-lease-{i}", "Demo", "14", "device", "adb") for i in range(3)])
        self.scheduler = CentralScheduler(self.queue)
        self.jobs = []
        for index in range(3):
            job = self.queue.enqueue("probe", {}, job_key=f"job-{index}", target_platform="android", target_id=f"demo-lease-{index}")
            self.scheduler.assign_once()
            with self.database.connect() as conn:
                row = conn.execute("SELECT payload FROM execution_dispatch_outbox WHERE job_id=?", (job["id"],)).fetchone()
            self.jobs.append(self.scheduler.accept(json.loads(row["payload"]), node_id="node", worker_id=f"worker-{index}",
                device_id=f"demo-lease-{index}"))
        self.server = None

    def tearDown(self):
        if self.server:
            self.server.stop()
        self.database.engine.dispose()
        self.folder.cleanup()

    def renewal(self, index=0):
        job = self.jobs[index]
        return LeaseRenewal(job["id"], job["lease_owner"], job["fencing_token"], job["assignment_version"])

    def start_server(self):
        self.server = NodeLeaseServer(self.queue, "node", "instance", flush_seconds=.05)
        self.server.start()
        return self.server

    def client(self, index=0, alive=lambda: True):
        job = self.jobs[index]
        ticket = self.server.register(job["id"], job["assignment_version"], alive)
        return NodeLeaseClient("%s:%s" % self.server.address, ticket, job["assignment_version"], timeout=1.5)

    def test_three_leases_share_one_transaction_and_extend_resource_claims(self):
        with patch.object(self.database, "connect", wraps=self.database.connect) as connect:
            accepted = self.queue.heartbeat_many([self.renewal(i) for i in range(3)], node_id="node", node_instance="instance")
        self.assertEqual(len(accepted), 3)
        self.assertEqual(connect.call_count, 1)
        with self.database.connect() as conn:
            for job in self.jobs:
                claim = conn.execute("SELECT expires_at FROM execution_resource_claims WHERE job_id=?", (job["id"],)).fetchone()
                current = self.queue.get(job["id"])
                self.assertEqual(claim["expires_at"], current["lease_expires_at"])

    def test_invalid_owner_fence_version_and_node_instance_do_not_renew(self):
        good = self.renewal()
        wrong = [LeaseRenewal(good.job_id, "wrong", good.fencing_token, good.assignment_version),
                 LeaseRenewal(good.job_id, good.worker_id, good.fencing_token + 1, good.assignment_version),
                 LeaseRenewal(good.job_id, good.worker_id, good.fencing_token, good.assignment_version + 1)]
        self.assertEqual(self.queue.heartbeat_many(wrong, node_id="node", node_instance="instance"), set())
        self.assertEqual(self.queue.heartbeat_many([good], node_id="node", node_instance="old-instance"), set())
        self.assertEqual(self.queue.heartbeat_many([good], node_id="node", node_instance="instance"), {good})

    def test_canceled_and_expired_assignments_cannot_be_revived(self):
        self.queue.request_cancel(self.jobs[0]["id"])
        with self.database.connect() as conn:
            conn.execute("UPDATE execution_jobs SET lease_expires_at='2000' WHERE id=?", (self.jobs[1]["id"],))
        accepted = self.queue.heartbeat_many([self.renewal(i) for i in range(3)], node_id="node", node_instance="instance")
        self.assertEqual(accepted, {self.renewal(2)})

    def test_draining_node_keeps_running_work_leased_but_offline_node_does_not(self):
        item = self.renewal()
        self.registry.update_node_status("node", "draining")
        self.assertEqual(self.queue.heartbeat_many([item], node_id="node", node_instance="instance"), {item})
        self.registry.update_node_status("node", "offline")
        self.assertEqual(self.queue.heartbeat_many([item], node_id="node", node_instance="instance"), set())

    def test_lost_response_retries_same_nonce_without_a_second_database_write(self):
        self.start_server()
        original = self.server._socket
        calls = []
        def send(body, address):
            calls.append(body)
            return len(body) if len(calls) == 1 else original.sendto(body, address)
        proxy = Mock(wraps=original)
        proxy.sendto.side_effect = send
        self.server._socket = proxy
        client, item = self.client(), self.renewal()
        with patch.object(self.queue, "heartbeat_many", wraps=self.queue.heartbeat_many) as submit:
            self.assertTrue(client.renew(item.job_id, item.worker_id, item.fencing_token))
        self.assertEqual(submit.call_count, 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(calls[0])["request_id"], json.loads(calls[1])["request_id"])

    def test_loopback_clients_are_merged_before_database_submission(self):
        self.start_server()
        clients = [self.client(i) for i in range(3)]
        barrier = threading.Barrier(3)
        def renew(index):
            barrier.wait()
            item = self.renewal(index)
            return clients[index].renew(item.job_id, item.worker_id, item.fencing_token)
        with patch.object(self.queue, "heartbeat_many", wraps=self.queue.heartbeat_many) as submit:
            with ThreadPoolExecutor(max_workers=3) as pool:
                self.assertEqual(list(pool.map(renew, range(3))), [True, True, True])
        self.assertEqual(submit.call_count, 1)
        self.assertEqual(self.server.status()["renewed"], 3)

    def test_dead_child_and_unregistered_ticket_do_not_touch_database(self):
        self.start_server()
        alive = [True]
        client = self.client(alive=lambda: alive[0])
        item = self.renewal()
        self.assertTrue(client.renew(item.job_id, item.worker_id, item.fencing_token))
        alive[0] = False
        with patch.object(self.queue, "heartbeat_many", wraps=self.queue.heartbeat_many) as submit:
            self.assertFalse(client.renew(item.job_id, item.worker_id, item.fencing_token))
            self.server.unregister(client.ticket)
            self.assertFalse(client.renew(item.job_id, item.worker_id, item.fencing_token))
        submit.assert_not_called()

    def test_repeated_request_is_cached_but_liveness_is_rechecked(self):
        self.start_server()
        alive = [True]
        client = self.client(alive=lambda: alive[0])
        item = self.renewal()
        request = json.dumps(dict(request_id="a" * 32, ticket=client.ticket, job_id=item.job_id,
            worker_id=item.worker_id, fencing_token=item.fencing_token, assignment_version=item.assignment_version)).encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection, \
             patch.object(self.queue, "heartbeat_many", wraps=self.queue.heartbeat_many) as submit:
            connection.bind(("127.0.0.1", 0))
            connection.settimeout(1)
            for expected in (True, True, False):
                if not expected:
                    alive[0] = False
                connection.sendto(request, self.server.address)
                reply, _address = connection.recvfrom(4096)
                self.assertIs(json.loads(reply)["renewed"], expected)
        self.assertEqual(submit.call_count, 1)

    def test_database_failure_fails_closed_without_exposing_details(self):
        self.start_server()
        client = self.client()
        item = self.renewal()
        with patch.object(self.queue, "heartbeat_many", side_effect=RuntimeError("private database URL")):
            self.assertFalse(client.renew(item.job_id, item.worker_id, item.fencing_token))
        self.assertEqual(self.server.status()["last_error"], "RuntimeError")
        self.assertNotIn(client.ticket, str(self.server.status()))

    def test_bad_datagrams_do_not_kill_server_or_extend_a_lease(self):
        self.start_server()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
            for body in (b"[]", b"not-json", b"x" * 5000):
                connection.sendto(body, self.server.address)
        client = self.client()
        item = self.renewal()
        self.assertTrue(client.renew(item.job_id, item.worker_id, item.fencing_token))
        self.assertTrue(self.server.status()["healthy"])

    def test_child_closing_udp_socket_before_response_does_not_stop_other_renewals(self):
        self.start_server()
        client, item = self.client(), self.renewal()
        packet = json.dumps(dict(request_id="b" * 32, ticket=client.ticket, job_id=item.job_id,
            worker_id=item.worker_id, fencing_token=item.fencing_token, assignment_version=item.assignment_version)).encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as departed:
            departed.bind(("127.0.0.1", 0))
            departed.sendto(packet, self.server.address)
        # Windows reports the resulting ICMP port-unreachable on the server's
        # next recvfrom. It concerns that departed client, not all other peers.
        threading.Event().wait(.2)
        self.assertTrue(client.renew(item.job_id, item.worker_id, item.fencing_token))
        self.assertTrue(self.server.status()["healthy"])
        self.assertEqual(self.server.status()["last_error"], "")

    def test_worker_heartbeat_uses_local_transport_and_sets_lost_on_rejection(self):
        worker = ExecutionWorker(self.queue, worker_id="worker")
        worker.lease_renewal = Mock(return_value=False)
        stop, lost = Mock(), threading.Event()
        stop.wait.return_value = False
        with patch.object(self.queue, "heartbeat", side_effect=AssertionError("direct heartbeat")):
            worker._heartbeat_loop("job", 1, stop, lost)
        self.assertTrue(lost.is_set())
        worker.lease_renewal.assert_called_once_with("job", "worker", 1)

    def test_client_rejects_nonlocal_endpoint_and_closed_server(self):
        with self.assertRaises(ValueError):
            NodeLeaseClient("192.0.2.1:80", "t" * 64, 1)
        self.start_server()
        client = self.client()
        self.server.stop()
        item = self.renewal()
        self.assertFalse(client.renew(item.job_id, item.worker_id, item.fencing_token))


if __name__ == "__main__":
    unittest.main()
