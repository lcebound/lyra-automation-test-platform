from __future__ import annotations

from app.config import UnrealProjectConfig
from app.services.execution_drivers.base import ExecutionDriver
from app.services.execution_drivers.editor_cqtest import EditorCqTestDriver
from app.services.execution_drivers.editor_pie_profiled import EditorPieProfiledDriver
from app.services.execution_drivers.native_gauntlet import NativeGauntletDriver
from app.services.execution_drivers.profiled_cqtest import ProfiledCqTestDriver
from app.services.execution_drivers.registry import ExecutionDriverRegistry
from app.services.execution_drivers.target_automation import TargetAutomationDriver
from app.services.performance import PerformanceCollector


def create_default_driver_registry(
    config: UnrealProjectConfig,
    performance: PerformanceCollector,
) -> ExecutionDriverRegistry:
    registry = ExecutionDriverRegistry()
    registry.register(EditorCqTestDriver(config))
    registry.register(EditorPieProfiledDriver(config, performance))
    registry.register(NativeGauntletDriver(config, performance))
    registry.register(TargetAutomationDriver(config, performance))
    registry.register(ProfiledCqTestDriver(config, performance))
    return registry


__all__ = [
    "ExecutionDriver",
    "EditorCqTestDriver",
    "EditorPieProfiledDriver",
    "ExecutionDriverRegistry",
    "NativeGauntletDriver",
    "ProfiledCqTestDriver",
    "TargetAutomationDriver",
    "create_default_driver_registry",
]
