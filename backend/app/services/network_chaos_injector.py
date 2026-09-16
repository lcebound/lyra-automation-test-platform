from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from app.services.chaos import ChaosPlan, PlannedNetworkFault
from app.services.chaos_topology_runtime import ChaosTopologyHandle
from app.services.execution_queue import ExecutionContext
from app.services.replay_bridge import ReplayBridgeHub
from app.services.udp_fault_gateway import UdpFaultGateway


class NetworkChaosInjector:
    """Apply link faults through UE NetDriver or the per-link UDP gateway."""

    SUPPORTED_TYPES = {
        "latency",
        "jitter",
        "packet_loss",
        "disconnect",
        "bandwidth_limit",
    }

    def __init__(self, bridge: ReplayBridgeHub) -> None:
        self.bridge = bridge
        self._active: dict[str, str] = {}
        self._active_gateways: dict[str, UdpFaultGateway] = {}

    def start_fault(
        self,
        handle: ChaosTopologyHandle,
        plan: ChaosPlan,
        fault: PlannedNetworkFault,
        artifact_dir: Path,
        context: ExecutionContext,
    ) -> dict[str, Any]:
        context.raise_if_cancelled()
        if fault.type not in self.SUPPORTED_TYPES:
            raise ValueError(
                f"Network chaos type {fault.type} is not supported by the UE NetDriver injector"
            )
        link = next((item for item in plan.topology.links if item.link_id == fault.link_id), None)
        if link is None:
            raise ValueError(f"Chaos plan references unknown link: {fault.link_id}")
        if fault.fault_id in self._active or fault.fault_id in self._active_gateways:
            raise RuntimeError(f"Network fault is already active: {fault.fault_id}")

        if fault.type == "bandwidth_limit":
            gateway = handle.gateways.get(link.link_id)
            if gateway is None:
                raise RuntimeError(f"Chaos link has no UDP gateway: {link.link_id}")
            bandwidth_kbps = fault.parameters.bandwidth_kbps
            if bandwidth_kbps is None:
                raise ValueError("bandwidth_limit requires bandwidth_kbps")
            event = gateway.start_bandwidth_limit(
                fault.fault_id,
                int(bandwidth_kbps),
                fault.direction,
            )
            self._active_gateways[fault.fault_id] = gateway
            record = {
                "phase": "started",
                "fault_id": fault.fault_id,
                "fault_type": fault.type,
                "provider": "udp_fault_gateway",
                "link_id": fault.link_id,
                "source_role_id": link.source_role_id,
                "target_role_id": link.target_role_id,
                "settings": event.get("applied_settings") or {},
                "orchestrator_received_at_ns": time.time_ns(),
                "runtime_event": event,
            }
            self._append_timeline(artifact_dir, record)
            return record

        node = handle.nodes.get(link.source_role_id)
        if node is None or not node.ready:
            raise RuntimeError(f"Chaos source role is not ready: {link.source_role_id}")

        settings = self._settings(fault)
        payload = {
            "id": fault.fault_id,
            "type": fault.type,
            "link_id": fault.link_id,
            "direction": fault.direction,
            "duration_seconds": fault.duration_seconds,
            "settings": settings,
        }
        request_id, event = self.bridge.start_network_fault(
            node.bridge_device_id, payload
        )
        self._active[fault.fault_id] = node.bridge_device_id
        record = {
            "phase": "started",
            "fault_id": fault.fault_id,
            "fault_type": fault.type,
            "link_id": fault.link_id,
            "source_role_id": link.source_role_id,
            "target_role_id": link.target_role_id,
            "bridge_device_id": node.bridge_device_id,
            "request_id": request_id,
            "settings": settings,
            "orchestrator_received_at_ns": time.time_ns(),
            "runtime_event": event,
        }
        self._append_timeline(artifact_dir, record)
        return record

    def stop_fault(
        self,
        fault: PlannedNetworkFault,
        artifact_dir: Path,
        context: ExecutionContext,
    ) -> dict[str, Any]:
        context.raise_if_cancelled()
        gateway = self._active_gateways.get(fault.fault_id)
        if gateway is not None:
            event = gateway.stop_bandwidth_limit()
            if event is None:
                raise RuntimeError(f"Bandwidth fault is not active: {fault.fault_id}")
            self._active_gateways.pop(fault.fault_id, None)
            record = {
                "phase": "stopped",
                "fault_id": fault.fault_id,
                "fault_type": fault.type,
                "provider": "udp_fault_gateway",
                "orchestrator_received_at_ns": time.time_ns(),
                "runtime_event": event,
            }
            self._append_timeline(artifact_dir, record)
            return record

        device_id = self._active.get(fault.fault_id)
        if not device_id:
            raise RuntimeError(f"Network fault is not active: {fault.fault_id}")
        event = self.bridge.stop_network_fault(device_id)
        self._active.pop(fault.fault_id, None)
        record = {
            "phase": "stopped",
            "fault_id": fault.fault_id,
            "fault_type": fault.type,
            "bridge_device_id": device_id,
            "orchestrator_received_at_ns": time.time_ns(),
            "runtime_event": event,
        }
        self._append_timeline(artifact_dir, record)
        return record

    def restore_all(self, artifact_dir: Path) -> list[str]:
        errors: list[str] = []
        for fault_id, gateway in list(self._active_gateways.items()):
            try:
                event = gateway.stop_bandwidth_limit()
                self._append_timeline(
                    artifact_dir,
                    {
                        "phase": "cleanup",
                        "fault_id": fault_id,
                        "provider": "udp_fault_gateway",
                        "orchestrator_received_at_ns": time.time_ns(),
                        "runtime_event": event,
                    },
                )
            except Exception as exc:
                errors.append(f"{fault_id}: {type(exc).__name__}: {exc}")
            finally:
                self._active_gateways.pop(fault_id, None)
        for fault_id, device_id in list(self._active.items()):
            try:
                event = self.bridge.stop_network_fault(device_id, timeout_seconds=3)
                self._append_timeline(
                    artifact_dir,
                    {
                        "phase": "cleanup",
                        "fault_id": fault_id,
                        "bridge_device_id": device_id,
                        "orchestrator_received_at_ns": time.time_ns(),
                        "runtime_event": event,
                    },
                )
            except Exception as exc:
                errors.append(f"{fault_id}: {type(exc).__name__}: {exc}")
            finally:
                self._active.pop(fault_id, None)
        return errors

    @staticmethod
    def _settings(fault: PlannedNetworkFault) -> dict[str, int]:
        parameters = fault.parameters
        latency = int(round(parameters.latency_ms or 0))
        jitter = int(round(parameters.jitter_ms or 0))
        loss = int(round(parameters.packet_loss_percent or 0))
        if fault.type == "jitter" and latency == 0:
            latency = jitter
        if fault.type == "disconnect":
            loss = 100

        outgoing = fault.direction in {"source_to_target", "bidirectional"}
        incoming = fault.direction in {"target_to_source", "bidirectional"}
        return {
            "outgoing_latency_ms": latency if outgoing else 0,
            "outgoing_jitter_ms": jitter if outgoing else 0,
            "outgoing_loss_percent": loss if outgoing else 0,
            "incoming_latency_ms": latency if incoming else 0,
            "incoming_jitter_ms": jitter if incoming else 0,
            "incoming_loss_percent": loss if incoming else 0,
        }

    @staticmethod
    def _append_timeline(artifact_dir: Path, record: dict[str, Any]) -> None:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        with (artifact_dir / "network_fault_timeline.jsonl").open(
            "a", encoding="utf-8"
        ) as stream:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            stream.write("\n")
