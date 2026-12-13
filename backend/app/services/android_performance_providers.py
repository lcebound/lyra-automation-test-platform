from __future__ import annotations

from app.services.device_access import subprocess
from dataclasses import dataclass, asdict

from app.services.adb import AdbService


@dataclass(frozen=True)
class ProviderCapability:
    name: str
    available: bool
    quality: str
    reason: str = ""
    active: bool = True


class AndroidPerformanceProviderRegistry:
    def probe(self, adb: AdbService, device_id: str, package_name: str) -> list[dict]:
        if adb.is_demo_device(device_id):
            return [asdict(ProviderCapability("synthetic", True, "synthetic"))]
        process_running = self._process_running(adb, device_id, package_name)
        results = [asdict(ProviderCapability(
            "application_process",
            process_running,
            "direct" if process_running else "unavailable",
            "" if process_running else f"{package_name} is installed or addressable but is not running",
            process_running,
        ))]
        probes = (
            ("gfxinfo", ["dumpsys", "gfxinfo", package_name, "framestats"], "estimated"),
            ("surface_flinger", ["dumpsys", "SurfaceFlinger", "--list"], "estimated"),
            ("process_meminfo", ["dumpsys", "meminfo", package_name], "direct"),
            ("process_cpu", ["top", "-b", "-n", "1"], "estimated"),
            ("thermal", ["dumpsys", "thermalservice"], "direct"),
            ("perfetto", ["perfetto", "--version"], "direct"),
        )
        for name, command, quality in probes:
            if name in {"gfxinfo", "process_meminfo", "process_cpu"} and not process_running:
                results.append(asdict(ProviderCapability(
                    name, False, "unavailable", f"{package_name} process is not running", False
                )))
                continue
            try:
                completed = subprocess.run(
                    [adb.adb_path, "-s", device_id, "shell", *command],
                    text=True, capture_output=True, errors="replace", timeout=8, check=False,
                )
                output = (completed.stdout or "").strip()
                available = completed.returncode == 0 and self._has_usable_data(name, output, package_name)
                reason = "" if available else (
                    completed.stderr or output or "command returned no usable data"
                ).strip()[:300]
            except (OSError, subprocess.SubprocessError) as exc:
                available, reason = False, str(exc)
            active = available and name != "perfetto"
            if name == "perfetto" and available:
                reason = "tool available; snapshot collection uses UE action-window trace instead"
            results.append(asdict(ProviderCapability(
                name, available, quality if available else "unavailable", reason, active
            )))
        return results

    @staticmethod
    def _has_usable_data(name: str, output: str, package_name: str) -> bool:
        if not output or "No process found" in output:
            return False
        if name == "gfxinfo":
            return "---PROFILEDATA---" in output or "Draw" in output or "Total frames rendered" in output
        if name == "process_meminfo":
            return "TOTAL" in output and package_name in output
        if name == "process_cpu":
            return package_name in output
        if name == "thermal":
            return "Thermal Status:" in output and "Temperature{" in output
        return True

    @staticmethod
    def _process_running(adb: AdbService, device_id: str, package_name: str) -> bool:
        try:
            completed = subprocess.run(
                [adb.adb_path, "-s", device_id, "shell", "pidof", package_name],
                text=True, capture_output=True, errors="replace", timeout=5, check=False,
            )
            return completed.returncode == 0 and bool((completed.stdout or "").strip())
        except (OSError, subprocess.SubprocessError):
            return False
