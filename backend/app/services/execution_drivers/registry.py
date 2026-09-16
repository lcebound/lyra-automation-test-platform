from __future__ import annotations

from app.services.execution_drivers.base import ExecutionDriver


class ExecutionDriverRegistry:
    """Explicit registry: only trusted, application-owned drivers can be selected."""

    def __init__(self) -> None:
        self._drivers: dict[str, ExecutionDriver] = {}

    def register(self, driver: ExecutionDriver) -> None:
        driver_id = driver.id.strip()
        if not driver_id:
            raise ValueError("Execution driver id is required")
        if driver_id in self._drivers:
            raise ValueError(f"Execution driver already registered: {driver_id}")
        self._drivers[driver_id] = driver

    def get(self, driver_id: str) -> ExecutionDriver:
        try:
            return self._drivers[driver_id]
        except KeyError as exc:
            raise KeyError(f"Unknown execution driver: {driver_id}") from exc

    def list(self) -> list[ExecutionDriver]:
        return list(self._drivers.values())
