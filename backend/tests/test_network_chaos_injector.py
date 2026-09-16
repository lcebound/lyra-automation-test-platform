from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.services.chaos import (
    ChaosCaseConfig,
    NetworkFaultParameters,
    PlannedNetworkFault,
    compile_chaos_plan,
)
from app.services.network_chaos_injector import NetworkChaosInjector


class FakeContext:
    def raise_if_cancelled(self) -> None:
        pass


class FakeBridge:
    def __init__(self) -> None:
        self.started: list[tuple[str, dict]] = []
        self.stopped: list[str] = []

    def start_network_fault(self, device_id: str, payload: dict):
        self.started.append((device_id, payload))
        return "request-start", {
            "event": "network_fault_started",
            "request_id": "request-start",
            "actual_start_ns": "100",
        }

    def stop_network_fault(self, device_id: str, timeout_seconds: float = 5):
        self.stopped.append(device_id)
        return {
            "event": "network_fault_stopped",
            "actual_start_ns": "100",
            "actual_end_ns": "200",
        }


class FakeGateway:
    def __init__(self) -> None:
        self.started: list[tuple[str, int, str]] = []
        self.stop_calls = 0

    def start_bandwidth_limit(self, fault_id: str, bandwidth_kbps: int, direction: str):
        self.started.append((fault_id, bandwidth_kbps, direction))
        return {
            "event": "bandwidth_limit_started",
            "actual_start_ns": "300",
            "applied_settings": {
                "bandwidth_kbps": bandwidth_kbps,
                "direction": direction,
                "gateway_port": 21001,
            },
        }

    def stop_bandwidth_limit(self):
        self.stop_calls += 1
        return {
            "event": "bandwidth_limit_stopped",
            "actual_start_ns": "300",
            "actual_end_ns": "400",
            "traffic": {"upstream_bytes": 1024, "downstream_bytes": 2048},
        }


def load_plan():
    path = Path(__file__).resolve().parents[2] / "examples" / "chaos_network_case.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["topology"]["roles"][1]["device_id"] = "android-001"
    return compile_chaos_plan(ChaosCaseConfig.model_validate(payload))


def handle_for(plan, gateway=None):
    nodes = {
        role.role_id: SimpleNamespace(
            role_id=role.role_id,
            ready=True,
            bridge_device_id=f"bridge-{role.role_id}",
        )
        for role in plan.topology.roles
    }
    gateways = {plan.topology.links[0].link_id: gateway} if gateway else {}
    return SimpleNamespace(nodes=nodes, gateways=gateways)


class NetworkChaosInjectorTests(unittest.TestCase):
    def test_bidirectional_packet_loss_targets_only_the_link_source_role(self):
        bridge = FakeBridge()
        injector = NetworkChaosInjector(bridge)
        plan = load_plan()
        fault = plan.faults[0]
        with tempfile.TemporaryDirectory() as temp_dir:
            artifact_dir = Path(temp_dir)

            started = injector.start_fault(
                handle_for(plan), plan, fault, artifact_dir, FakeContext()
            )
            stopped = injector.stop_fault(fault, artifact_dir, FakeContext())

            device_id, payload = bridge.started[0]
            self.assertEqual(device_id, "bridge-client_a")
            self.assertEqual(payload["settings"]["outgoing_loss_percent"], 10)
            self.assertEqual(payload["settings"]["incoming_loss_percent"], 10)
            self.assertEqual(payload["settings"]["outgoing_latency_ms"], 0)
            self.assertEqual(bridge.stopped, ["bridge-client_a"])
            self.assertEqual(started["runtime_event"]["actual_start_ns"], "100")
            self.assertEqual(stopped["runtime_event"]["actual_end_ns"], "200")
            timeline = [
                json.loads(line)
                for line in (artifact_dir / "network_fault_timeline.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual([item["phase"] for item in timeline], ["started", "stopped"])

    def test_direction_maps_to_outgoing_or_incoming_netdriver_settings(self):
        base = load_plan().faults[0]
        outgoing = base.model_copy(update={"direction": "source_to_target"})
        incoming = base.model_copy(update={"direction": "target_to_source"})

        outgoing_settings = NetworkChaosInjector._settings(outgoing)
        incoming_settings = NetworkChaosInjector._settings(incoming)

        self.assertEqual(outgoing_settings["outgoing_loss_percent"], 10)
        self.assertEqual(outgoing_settings["incoming_loss_percent"], 0)
        self.assertEqual(incoming_settings["outgoing_loss_percent"], 0)
        self.assertEqual(incoming_settings["incoming_loss_percent"], 10)

    def test_disconnect_uses_full_packet_loss_without_touching_control_channel(self):
        base = load_plan().faults[0]
        disconnect = base.model_copy(
            update={
                "type": "disconnect",
                "parameters": NetworkFaultParameters(),
            }
        )

        settings = NetworkChaosInjector._settings(disconnect)

        self.assertEqual(settings["outgoing_loss_percent"], 100)
        self.assertEqual(settings["incoming_loss_percent"], 100)

    def test_bandwidth_limit_uses_udp_gateway_and_records_traffic(self):
        bridge = FakeBridge()
        injector = NetworkChaosInjector(bridge)
        plan = load_plan()
        gateway = FakeGateway()
        bandwidth = PlannedNetworkFault(
            fault_id="bandwidth",
            type="bandwidth_limit",
            link_id="client_a_server",
            direction="bidirectional",
            planned_start_seconds=8,
            duration_seconds=5,
            parameters=NetworkFaultParameters(bandwidth_kbps=1024),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            artifact_dir = Path(temp_dir)
            started = injector.start_fault(
                handle_for(plan, gateway), plan, bandwidth, artifact_dir, FakeContext()
            )
            stopped = injector.stop_fault(bandwidth, artifact_dir, FakeContext())

        self.assertEqual(gateway.started, [("bandwidth", 1024, "bidirectional")])
        self.assertEqual(gateway.stop_calls, 1)
        self.assertEqual(started["provider"], "udp_fault_gateway")
        self.assertEqual(stopped["runtime_event"]["traffic"]["downstream_bytes"], 2048)
        self.assertEqual(bridge.started, [])

    def test_restore_all_clears_active_gateway_fault(self):
        bridge = FakeBridge()
        injector = NetworkChaosInjector(bridge)
        plan = load_plan()
        gateway = FakeGateway()
        bandwidth = PlannedNetworkFault(
            fault_id="bandwidth_cleanup",
            type="bandwidth_limit",
            link_id="client_a_server",
            direction="source_to_target",
            planned_start_seconds=8,
            duration_seconds=5,
            parameters=NetworkFaultParameters(bandwidth_kbps=128),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            artifact_dir = Path(temp_dir)
            injector.start_fault(
                handle_for(plan, gateway), plan, bandwidth, artifact_dir, FakeContext()
            )
            errors = injector.restore_all(artifact_dir)

        self.assertEqual(errors, [])
        self.assertEqual(gateway.stop_calls, 1)

    def test_restore_all_clears_active_fault_after_interrupted_run(self):
        bridge = FakeBridge()
        injector = NetworkChaosInjector(bridge)
        plan = load_plan()
        with tempfile.TemporaryDirectory() as temp_dir:
            artifact_dir = Path(temp_dir)
            injector.start_fault(
                handle_for(plan), plan, plan.faults[0], artifact_dir, FakeContext()
            )

            errors = injector.restore_all(artifact_dir)

            self.assertEqual(errors, [])
            self.assertEqual(bridge.stopped, ["bridge-client_a"])
            phases = [
                json.loads(line)["phase"]
                for line in (artifact_dir / "network_fault_timeline.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual(phases, ["started", "cleanup"])


if __name__ == "__main__":
    unittest.main()
