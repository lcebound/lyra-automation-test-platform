from __future__ import annotations

import socket
import threading
import unittest

from app.services.udp_fault_gateway import UdpFaultGateway


class UdpEchoServer:
    def __init__(self) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.settimeout(0.1)
        self.port = int(self.socket.getsockname()[1])
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.socket.close()
        self.thread.join(timeout=1)

    def _serve(self) -> None:
        while not self.stop_event.is_set():
            try:
                payload, address = self.socket.recvfrom(65535)
                self.socket.sendto(payload, address)
            except socket.timeout:
                continue
            except OSError:
                return


class UdpFaultGatewayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.echo = UdpEchoServer()
        self.echo.start()
        self.gateway = UdpFaultGateway("127.0.0.1", self.echo.port, bind_host="127.0.0.1")
        self.gateway.start()
        self.client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.client.settimeout(2)

    def tearDown(self) -> None:
        self.client.close()
        self.gateway.stop()
        self.echo.stop()

    def test_transparently_relays_udp_in_both_directions(self):
        self.client.sendto(b"lyra-probe", ("127.0.0.1", self.gateway.listen_port))

        payload, _address = self.client.recvfrom(1024)

        self.assertEqual(payload, b"lyra-probe")

    def test_bandwidth_fault_records_directional_traffic_and_restores(self):
        started = self.gateway.start_bandwidth_limit(
            "limit-1", 256, "bidirectional"
        )
        self.client.sendto(b"x" * 512, ("127.0.0.1", self.gateway.listen_port))
        payload, _address = self.client.recvfrom(1024)
        stopped = self.gateway.stop_bandwidth_limit()

        self.assertEqual(payload, b"x" * 512)
        self.assertEqual(started["applied_settings"]["bandwidth_kbps"], 256)
        self.assertIsNotNone(stopped)
        assert stopped is not None
        self.assertEqual(stopped["traffic"]["upstream_bytes"], 512)
        self.assertEqual(stopped["traffic"]["downstream_bytes"], 512)
        self.assertEqual(stopped["traffic"]["upstream_observed_bytes"], 512)
        self.assertEqual(stopped["traffic"]["downstream_observed_bytes"], 512)

        self.client.sendto(b"restored", ("127.0.0.1", self.gateway.listen_port))
        restored, _address = self.client.recvfrom(1024)
        self.assertEqual(restored, b"restored")

    def test_low_limit_does_not_deadlock_a_datagram_larger_than_bucket_burst(self):
        self.gateway.start_bandwidth_limit("large-packet", 64, "source_to_target")
        payload = b"z" * 2048

        self.client.sendto(payload, ("127.0.0.1", self.gateway.listen_port))
        echoed, _address = self.client.recvfrom(4096)

        self.assertEqual(echoed, payload)
        stopped = self.gateway.stop_bandwidth_limit()
        self.assertIsNotNone(stopped)
        assert stopped is not None
        self.assertEqual(stopped["traffic"]["upstream_delayed_packets"], 1)
        self.assertGreater(stopped["traffic"]["upstream_wait_seconds"], 0)


if __name__ == "__main__":
    unittest.main()
