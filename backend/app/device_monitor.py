"""Lightweight child entry point; never imports the API or test services."""
from __future__ import annotations

import logging
import os
import sys
import threading

from app.services.device_access import device_mutex
from app.services.device_health import AndroidHealthProbe, DeviceHealthMonitor
from app.services.device_health_http import RemoteDeviceHealthStore, monitor_platform_url


def main():
    logging.basicConfig(level=logging.INFO)
    node_id = os.environ["LYRA_NODE_ID"]
    store = RemoteDeviceHealthStore(monitor_platform_url(), os.getenv("LYRA_WORKER_TOKEN", ""),
                                  node_instance=os.getenv("LYRA_DEVICE_MONITOR_NODE_INSTANCE", ""))
    instance_id = os.environ["LYRA_DEVICE_MONITOR_INSTANCE"]
    store.state(node_id, instance_id)
    monitor = DeviceHealthMonitor(store,
        AndroidHealthProbe(os.environ.get("LYRA_DEVICE_MONITOR_ADB")), node_id,
        instance_id,
        interval_seconds=float(os.getenv("LYRA_DEVICE_MONITOR_INTERVAL_SECONDS", "5")),
        max_workers=int(os.getenv("LYRA_DEVICE_MONITOR_CONCURRENCY", "8")))

    def wait_for_parent():
        # Stop on a shutdown request OR closed pipe (parent died).
        sys.stdin.readline()
        monitor.stop_event.set()

    threading.Thread(target=wait_for_parent, daemon=True).start()
    with device_mutex(f"device-monitor:{node_id}", timeout=1):
        monitor.run()


if __name__ == "__main__":
    main()
