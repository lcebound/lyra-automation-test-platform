"""HTTP-only transport used by the Android monitoring process."""
from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler

from app.services.device_health import DeviceMonitorTransportError


def monitor_platform_url():
    value = (os.getenv("LYRA_DEVICE_MONITOR_PLATFORM_URL", "").strip()
             or os.getenv("LYRA_PLATFORM_URL", "").strip()
             or os.getenv("LYRA_REPLAY_BRIDGE_CONTROL_URL", "").strip()
             or f"http://127.0.0.1:{os.getenv('LYRA_BACKEND_PORT', '18080')}").rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Device monitor platform URL must be an http(s) URL without credentials, query or fragment")
    return value


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward the worker credential to a redirected host.
        return None


class RemoteDeviceHealthStore:
    def __init__(self, platform_url, worker_token, *, node_instance="", opener=None):
        self.url = platform_url.rstrip("/") + "/api/internal/device-monitor"
        self.worker_token, self.node_instance = worker_token, node_instance
        self.opener = opener or build_opener(_NoRedirect()).open
        self.devices = None

    def request(self, operation, node_id, instance_id, **data):
        payload = dict(node_id=node_id, instance_id=instance_id, node_instance=self.node_instance, **data)
        request = Request(self.url + "/" + operation, data=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json", "X-Lyra-Worker-Token": self.worker_token}, method="POST")
        try:
            with self.opener(request, timeout=3) as response:
                return json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
        except HTTPError as exc:
            if exc.code == 409:
                raise RuntimeError("Device monitor instance is no longer current") from exc
            raise DeviceMonitorTransportError(f"Device monitor HTTP {exc.code}") from exc
        except (URLError, OSError, ValueError) as exc:
            raise DeviceMonitorTransportError("Device monitor platform request failed") from exc

    def begin(self, node_id, instance_id):
        response = self.request("begin", node_id, instance_id)
        self.devices = response["device_ids"]

    def state(self, node_id, instance_id):
        response = self.request("state", node_id, instance_id)
        self.devices = response["device_ids"]
        return response

    def owned_devices(self, node_id):
        return self.devices or []

    def publish(self, node_id, instance_id, sequence, samples, *, ttl_seconds=20):
        samples = {serial: sample for serial, sample in samples.items() if serial in (self.devices or [])}
        try:
            response = self.request("report", node_id, instance_id, sequence=sequence, samples=samples)
        except DeviceMonitorTransportError:
            # A device may have moved to another node since the last response.
            # Refresh ownership so one removed serial cannot poison all batches.
            try:
                self.state(node_id, instance_id)
            except DeviceMonitorTransportError:
                pass
            raise
        self.devices = response["device_ids"]
        return True  # Duplicate batches are harmless; a replaced session is HTTP 409.

    def stop(self, node_id, instance_id):
        self.request("stop", node_id, instance_id)
