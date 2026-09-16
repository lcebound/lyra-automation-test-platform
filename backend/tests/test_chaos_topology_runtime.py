from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from app.config import UnrealProjectConfig
from app.services.chaos import ChaosCaseConfig, compile_chaos_plan
from app.services.chaos_topology_runtime import ChaosTopologyRuntime


class FakeContext:
    def __init__(self) -> None:
        self.checks = 0

    def raise_if_cancelled(self) -> None:
        self.checks += 1


class FakeBridge:
    def __init__(self) -> None:
        self.connected: set[str] = set()

    def connected_devices(self) -> list[dict]:
        return [{"device_id": item} for item in sorted(self.connected)]

    def query_network_fault(self, device_id: str, timeout_seconds: float = 5) -> dict:
        return {
            "event": "network_fault_state",
            "capabilities": {
                "latency": True,
                "jitter": True,
                "packet_loss": True,
                "disconnect": True,
                "bandwidth_limit": False,
            },
        }


class FakeProcess:
    def __init__(self, args: list[str], termination_order: list[str]) -> None:
        self.args = args
        self.returncode = None
        self.termination_order = termination_order
        self.bridge_id = next(
            value.split("=", 1)[1]
            for value in args
            if value.startswith("-ReplayBridgeDeviceId=")
        )
        self.terminate_calls = 0
        self.kill_calls = 0

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminate_calls += 1
        self.termination_order.append(self.bridge_id)
        self.returncode = 0

    def wait(self, timeout: float):
        return self.returncode

    def kill(self) -> None:
        self.kill_calls += 1
        self.returncode = -9


class FakeProcessFactory:
    def __init__(self, bridge: FakeBridge, connect_clients: bool = True) -> None:
        self.bridge = bridge
        self.connect_clients = connect_clients
        self.calls: list[list[str]] = []
        self.processes: list[FakeProcess] = []
        self.termination_order: list[str] = []

    def __call__(self, args, **_kwargs):
        values = list(args)
        process = FakeProcess(values, self.termination_order)
        self.calls.append(values)
        self.processes.append(process)
        if self.connect_clients or process.bridge_id.endswith("-server"):
            self.bridge.connected.add(process.bridge_id)
        return process


class FakeAdb:
    adb_path = "adb"

    def __init__(self, bridge: FakeBridge, installed: bool = True) -> None:
        self.bridge = bridge
        self.installed = installed
        self.reverse_calls: list[tuple[str, int, int]] = []
        self.launch_calls: list[dict] = []
        self.reset_calls: list[str] = []
        self.force_stop_calls: list[str] = []

    def list_devices(self):
        return [SimpleNamespace(id="android-001", state="device")]

    def is_package_installed(self, _device_id: str, _package_name: str) -> bool:
        return self.installed

    def reverse_tcp(self, device_id: str, device_port: int, host_port: int) -> None:
        self.reverse_calls.append((device_id, device_port, host_port))

    def launch_app_stably(
        self,
        device_id: str,
        package_name: str,
        launch_args: list[str],
        project_name: str,
        timeout_seconds: float,
    ) -> str:
        self.launch_calls.append(
            {
                "device_id": device_id,
                "package_name": package_name,
                "launch_args": list(launch_args),
                "project_name": project_name,
                "timeout_seconds": timeout_seconds,
            }
        )
        bridge_id = next(
            value.split("=", 1)[1]
            for value in launch_args
            if value.startswith("-ReplayBridgeDeviceId=")
        )
        self.bridge.connected.add(bridge_id)
        return "ready"

    def reset_app_command_line_to_default_menu(
        self, device_id: str, _package_name: str, _project_name: str
    ) -> None:
        self.reset_calls.append(device_id)

    def force_stop_app(self, device_id: str, _package_name: str) -> None:
        self.force_stop_calls.append(device_id)


class FakePortReservation:
    def __init__(self, port: int = 19001) -> None:
        self.port = port
        self.handoff_calls = 0
        self.release_calls = 0

    def handoff(self) -> None:
        self.handoff_calls += 1

    def release(self) -> None:
        self.release_calls += 1


class FakeGateway:
    next_port = 20001

    def __init__(self, server_host: str, server_port: int) -> None:
        self.server_host = server_host
        self.server_port = server_port
        self.listen_port = FakeGateway.next_port
        FakeGateway.next_port += 1
        self.start_calls = 0
        self.stop_calls = 0

    def start(self) -> None:
        self.start_calls += 1

    def stop(self) -> None:
        self.stop_calls += 1


def load_plan():
    path = Path(__file__).resolve().parents[2] / "examples" / "chaos_network_case.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["topology"]["roles"][1]["device_id"] = "android-001"
    return compile_chaos_plan(ChaosCaseConfig.model_validate(payload))


class ChaosTopologyRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.server_exe = self.root / "LyraServer.exe"
        self.client_exe = self.root / "LyraClient.exe"
        self.server_exe.touch()
        self.client_exe.touch()
        self.config = UnrealProjectConfig(
            name="LyraStarterGame",
            engine_root=self.root,
            project_root=self.root,
            uproject_path=self.root / "LyraStarterGame.uproject",
            package_name="com.example.lyra",
            default_map="/Game/Default",
            android_apk=self.root / "Lyra.apk",
            windows_client_exe=self.client_exe,
            windows_server_exe=self.server_exe,
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def runtime(self, *, connect_clients: bool = True, installed: bool = True):
        FakeGateway.next_port = 20001
        bridge = FakeBridge()
        adb = FakeAdb(bridge, installed=installed)
        factory = FakeProcessFactory(bridge, connect_clients=connect_clients)
        reservation = FakePortReservation()
        runtime = ChaosTopologyRuntime(
            self.config,
            adb,
            bridge,
            process_factory=factory,
            port_reserver=lambda: reservation,
            gateway_factory=FakeGateway,
            android_server_address=lambda _device_id: "192.168.1.10",
        )
        return runtime, bridge, adb, factory, reservation

    def test_prepare_starts_server_and_all_clients_with_one_dynamic_port(self):
        runtime, _bridge, adb, factory, reservation = self.runtime()
        artifact_dir = self.root / "artifacts"

        handle = runtime.prepare(
            load_plan(), "run-001", artifact_dir, FakeContext(), ready_timeout_seconds=1
        )

        self.assertEqual(handle.game_port, 19001)
        self.assertEqual(set(handle.nodes), {"server", "client_a", "client_b"})
        self.assertTrue(all(node.ready for node in handle.nodes.values()))
        self.assertEqual(reservation.handoff_calls, 1)
        self.assertGreaterEqual(reservation.release_calls, 1)
        server_args, windows_args = factory.calls
        self.assertIn("-port=19001", server_args)
        self.assertIn("/ShooterMaps/Maps/L_Expanse?NumBots=0", server_args)
        self.assertIn("-FixedSeed=1001", server_args)
        self.assertIn("127.0.0.1:20002", windows_args)
        self.assertIn("-ExecCmds=p.NetShowCorrections 1", windows_args)
        self.assertIn("192.168.1.10:20001", adb.launch_calls[0]["launch_args"])
        self.assertIn(
            "-ExecCmds=p.NetShowCorrections 1",
            adb.launch_calls[0]["launch_args"],
        )
        self.assertEqual(len(adb.reverse_calls), 1)

        manifest = json.loads(
            (artifact_dir / "topology_runtime.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["game_port"], 19001)
        self.assertEqual(
            [(item["link_id"], item["listen_port"]) for item in manifest["gateways"]],
            [("client_a_server", 20001), ("client_b_server", 20002)],
        )
        self.assertEqual(len(manifest["nodes"]), 3)
        self.assertTrue(all(item["ready"] for item in manifest["nodes"]))

    def test_staged_bootstrap_resolves_to_owned_inner_binary(self):
        bootstrap = self.root / "WindowsClient" / "LyraClient.exe"
        inner = (
            bootstrap.parent
            / self.config.name
            / "Binaries"
            / "Win64"
            / bootstrap.name
        )
        inner.parent.mkdir(parents=True)
        bootstrap.touch()
        inner.touch()
        self.config = replace(self.config, windows_client_exe=bootstrap)
        runtime, _bridge, _adb, _factory, _reservation = self.runtime()
        role = load_plan().topology.roles[1]

        self.assertEqual(runtime._role_executable(role, bootstrap), inner)

    def test_stop_is_idempotent_and_stops_clients_before_server(self):
        runtime, _bridge, adb, factory, _reservation = self.runtime()
        handle = runtime.prepare(
            load_plan(), "run-002", self.root / "stop", FakeContext(), ready_timeout_seconds=1
        )

        runtime.stop(handle)
        runtime.stop(handle)

        self.assertEqual(adb.reset_calls, ["android-001"])
        self.assertEqual(adb.force_stop_calls, ["android-001"])
        self.assertEqual([item.terminate_calls for item in factory.processes], [1, 1])
        self.assertTrue(factory.termination_order[0].endswith("-client_b"))
        self.assertTrue(factory.termination_order[-1].endswith("-server"))
        self.assertTrue(all(item.stop_calls == 1 for item in handle.gateways.values()))

    def test_readiness_failure_cleans_up_every_started_role(self):
        runtime, _bridge, adb, factory, reservation = self.runtime(connect_clients=False)

        with self.assertRaisesRegex(RuntimeError, "client_b did not connect ReplayBridge"):
            runtime.prepare(
                load_plan(),
                "run-003",
                self.root / "failed",
                FakeContext(),
                ready_timeout_seconds=0.01,
            )

        self.assertEqual(adb.force_stop_calls, ["android-001"])
        self.assertTrue(all(item.terminate_calls == 1 for item in factory.processes))
        self.assertGreaterEqual(reservation.release_calls, 1)

    def test_android_cleanup_failure_is_reported_without_skipping_other_resources(self):
        runtime, _bridge, adb, factory, _reservation = self.runtime()
        handle = runtime.prepare(load_plan(), "cleanup-failure", self.root / "cleanup-failure",
                                 FakeContext(), ready_timeout_seconds=1)
        def fail(*args):
            raise RuntimeError("ADB unavailable")
        adb.force_stop_app = fail
        with self.assertRaisesRegex(RuntimeError, "ADB unavailable"):
            runtime.stop(handle)
        self.assertFalse(handle.stopped)
        self.assertTrue(all(item.terminate_calls == 1 for item in factory.processes))
        self.assertTrue(all(item.stop_calls == 1 for item in handle.gateways.values()))

    def test_preflight_rejects_missing_android_package_before_starting_processes(self):
        runtime, _bridge, _adb, factory, reservation = self.runtime(installed=False)
        report = runtime.preflight(load_plan())

        self.assertFalse(report["ready"])
        package_check = next(item for item in report["checks"] if item["kind"] == "package")
        self.assertEqual(package_check["status"], "failed")
        self.assertIn("is not installed", package_check["detail"])

        with self.assertRaisesRegex(RuntimeError, "Android package is not installed"):
            runtime.prepare(
                load_plan(),
                "run-004",
                self.root / "preflight",
                FakeContext(),
                ready_timeout_seconds=1,
            )

        self.assertEqual(factory.calls, [])
        self.assertEqual(reservation.handoff_calls, 0)
        self.assertEqual(reservation.release_calls, 0)


if __name__ == "__main__":
    unittest.main()
