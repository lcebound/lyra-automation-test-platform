from __future__ import annotations

import json
import math
import os
import socket
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.services.load_testing.metrics import LatencyHistogram
from app.services.load_testing.runtime import LocalLoadNodeRuntime
from app.services.load_testing.schemas import LoadScenarioDefinition


class LoadNodeApi:
    def __init__(self, base_url: str, token: str, *, timeout_seconds: float = 10) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_seconds = timeout_seconds

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
                "User-Agent": "LyraRemoteLoadNode/1.0",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read(1024 * 1024 + 1)
        except HTTPError as exc:
            detail = exc.read(8192).decode("utf-8", errors="replace")
            raise RuntimeError(f"LoadNode API {exc.code}: {detail}") from exc
        if len(raw) > 1024 * 1024:
            raise RuntimeError("LoadNode API response is too large")
        return json.loads(raw.decode("utf-8")) if raw else {}


class RemoteLoadNodeAgent:
    def __init__(
        self,
        api: LoadNodeApi,
        *,
        node_id: str,
        name: str,
        max_bots: int,
        artifact_root: Path,
        client_executable: Path | None = None,
        sample_sleep=time.sleep,
    ) -> None:
        self.api = api
        self.node_id = node_id
        self.name = name
        self.max_bots = max_bots
        self.artifact_root = artifact_root
        self.client_executable = client_executable
        self.sample_sleep = sample_sleep

    def register(self) -> dict[str, Any]:
        return self.api.request(
            "POST",
            "/api/load-nodes/register",
            {
                "node_id": self.node_id,
                "name": self.name,
                "host": socket.gethostname(),
                "agent_version": "1.0.0",
                # The bundled standalone agent is honest about its current capability.
                # Real Headless mode additionally requires a node-local ReplayBridge host.
                "max_bots": self.max_bots,
                "capabilities": ["simulated"],
                "metadata": {"agent": "bundled-python"},
            },
        )

    def heartbeat(self, status: str = "ready", active_bots: int = 0) -> dict[str, Any]:
        return self.api.request(
            "POST",
            f"/api/load-nodes/{quote(self.node_id, safe='')}/heartbeat",
            {"status": status, "active_bots": active_bots},
        )

    def run_once(self) -> bool:
        assignments = self.api.request(
            "GET", f"/api/load-nodes/{quote(self.node_id, safe='')}/assignments"
        )
        if not assignments:
            self.heartbeat()
            return False
        self._execute(assignments[0])
        return True

    def _execute(self, assignment: dict[str, Any]) -> None:
        run_id = str(assignment["run_id"])
        shard_id = str(assignment["id"])
        token = str(assignment["assignment_token"])
        base = f"/api/load-nodes/runs/{quote(run_id, safe='')}/shards/{quote(shard_id, safe='')}"
        runtime: LocalLoadNodeRuntime | None = None
        try:
            snapshot = assignment["config_snapshot"]
            definition = LoadScenarioDefinition.model_validate(snapshot["definition"])
            if definition.executor != "simulated":
                raise RuntimeError(
                    "Bundled remote LoadNode supports simulated mode only; use the platform-local "
                    "LoadNode for ReplayBridge-confirmed Headless Bot capacity"
                )
            artifact_dir = self.artifact_root / run_id / shard_id
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / "scenario.snapshot.json").write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            runtime = LocalLoadNodeRuntime(
                artifact_dir, definition, default_client_executable=self.client_executable
            )
            self.api.request("POST", f"{base}/start", {"assignment_token": token})
            self.heartbeat("busy")
            sequence = 0
            for phase in definition.phases:
                interval = definition.safety.sample_interval_seconds
                windows = max(1, math.ceil(phase.duration_seconds / interval))
                start_users = phase.start_users or 0
                previous_sample_at = time.monotonic()
                previous_sample_wall_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                for index in range(windows):
                    fraction = (index + 1) / windows
                    desired = round(start_users + (phase.target_users - start_users) * fraction)
                    runtime.set_target(desired)
                    window_seconds = min(interval, phase.duration_seconds - index * interval)
                    self.sample_sleep(window_seconds)
                    sample = runtime.sample(desired)
                    sampled_at = time.monotonic()
                    observed_duration = max(window_seconds, sampled_at - previous_sample_at)
                    self.heartbeat("busy", sample.active_users)
                    histogram = LatencyHistogram()
                    for value in sample.latencies_ms:
                        histogram.observe(value)
                    self.api.request(
                        "POST",
                        f"{base}/metrics",
                        {
                            "assignment_token": token,
                            "sequence_number": sequence,
                            "phase_name": phase.name,
                            "window_started_at": previous_sample_wall_at,
                            "window_seconds": observed_duration,
                            "target_users": sample.target_users,
                            "active_users": sample.active_users,
                            "started_users": sample.started_users,
                            "stopped_users": sample.stopped_users,
                            "success_count": sample.success_count,
                            "failure_count": sample.failure_count,
                            "latency_histogram": histogram.as_dict(),
                            "node_metrics": sample.node_metrics,
                        },
                    )
                    previous_sample_at = sampled_at
                    previous_sample_wall_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    sequence += 1
            runtime.stop_all()
            runtime = None
            self.api.request(
                "POST", f"{base}/complete", {"assignment_token": token, "status": "completed"}
            )
        except Exception as exc:
            try:
                self.api.request(
                    "POST",
                    f"{base}/complete",
                    {
                        "assignment_token": token,
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
            except Exception:
                pass
            raise
        finally:
            if runtime is not None:
                runtime.stop_all()
            self.heartbeat()


def main() -> None:
    base_url = os.getenv("LYRA_PLATFORM_URL", "http://127.0.0.1:18080").strip()
    token = os.getenv("LYRA_LOAD_NODE_TOKEN", "").strip()
    if not token:
        raise RuntimeError("LYRA_LOAD_NODE_TOKEN is required")
    node_id = os.getenv("LYRA_LOAD_NODE_ID", socket.gethostname()).strip()
    max_bots = int(os.getenv("LYRA_LOAD_NODE_MAX_BOTS", "32"))
    agent = RemoteLoadNodeAgent(
        LoadNodeApi(base_url, token),
        node_id=node_id,
        name=os.getenv("LYRA_LOAD_NODE_NAME", node_id),
        max_bots=max_bots,
        artifact_root=Path(os.getenv("LYRA_LOAD_NODE_ARTIFACT_ROOT", "data/load-node-runs")),
    )
    agent.register()
    poll_seconds = max(0.5, float(os.getenv("LYRA_LOAD_NODE_POLL_SECONDS", "2")))
    while True:
        if not agent.run_once():
            time.sleep(poll_seconds)


if __name__ == "__main__":
    main()
