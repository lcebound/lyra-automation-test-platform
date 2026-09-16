from __future__ import annotations

import ctypes
import os
from pathlib import Path
from typing import Any


class NodeResourceSampler:
    """Small stdlib-only system sampler for LoadNode saturation evidence."""

    def __init__(self) -> None:
        self._previous_cpu: tuple[int, int] | None = None

    def sample(self) -> dict[str, Any]:
        output: dict[str, Any] = {"logical_cpu_count": os.cpu_count() or 1}
        cpu = self._cpu_times()
        if cpu is not None:
            idle, total = cpu
            if self._previous_cpu is not None:
                idle_delta = max(0, idle - self._previous_cpu[0])
                total_delta = max(0, total - self._previous_cpu[1])
                if total_delta:
                    output["cpu_percent"] = round(
                        max(0.0, min(100.0, (1 - idle_delta / total_delta) * 100)), 3
                    )
            self._previous_cpu = cpu
        output.update(self._memory())
        return output

    @staticmethod
    def _cpu_times() -> tuple[int, int] | None:
        if os.name == "nt":
            class FileTime(ctypes.Structure):
                _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

            idle = FileTime()
            kernel = FileTime()
            user = FileTime()
            if not ctypes.windll.kernel32.GetSystemTimes(  # type: ignore[attr-defined]
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None

            def value(item: FileTime) -> int:
                return (int(item.high) << 32) | int(item.low)

            return value(idle), value(kernel) + value(user)
        try:
            fields = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:]
            values = [int(item) for item in fields]
            return values[3] + (values[4] if len(values) > 4 else 0), sum(values)
        except (OSError, ValueError, IndexError):
            return None

    @staticmethod
    def _memory() -> dict[str, float]:
        if os.name == "nt":
            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_ulong),
                    ("memory_load", ctypes.c_ulong),
                    ("total_physical", ctypes.c_ulonglong),
                    ("available_physical", ctypes.c_ulonglong),
                    ("total_page_file", ctypes.c_ulonglong),
                    ("available_page_file", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong),
                    ("available_virtual", ctypes.c_ulonglong),
                    ("available_extended_virtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return {
                    "memory_percent": float(status.memory_load),
                    "memory_used_mb": round(
                        (status.total_physical - status.available_physical) / 1024 / 1024, 3
                    ),
                    "memory_available_mb": round(status.available_physical / 1024 / 1024, 3),
                }
            return {}
        try:
            rows = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                key, value = line.split(":", 1)
                rows[key] = float(value.strip().split()[0])
            total = rows["MemTotal"]
            available = rows.get("MemAvailable", rows.get("MemFree", 0.0))
            return {
                "memory_percent": round((1 - available / total) * 100, 3),
                "memory_used_mb": round((total - available) / 1024, 3),
                "memory_available_mb": round(available / 1024, 3),
            }
        except (OSError, ValueError, KeyError):
            return {}
