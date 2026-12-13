from __future__ import annotations

import uuid
import threading
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from app.config import get_unreal_project_config
from app.database import Database
from app.services.adb import AdbService
from app.services.execution_queue import ExecutionCancelled, ExecutionContext, PersistentExecutionQueue
from app.services.performance import PerformanceCollector, PerformanceSample
from app.services.runtime_store import RuntimeStore

RunStatus = Literal["queued", "running", "passed", "failed", "canceled"]


class RunCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    package_name: str = Field(
        default_factory=lambda: get_unreal_project_config().package_name,
        min_length=1,
    )
    map_name: str = Field(default_factory=lambda: get_unreal_project_config().default_map)
    device_id: str
    target_platform: Literal["android", "windows_client", "windows_server"] = "android"
    case_file: str | None = None


@dataclass
class RunStep:
    name: str
    status: RunStatus
    detail: str


@dataclass
class TestRun:
    id: str
    name: str
    package_name: str
    map_name: str
    device_id: str
    target_platform: str
    status: RunStatus
    created_at: str
    finished_at: str | None = None
    steps: list[RunStep] = field(default_factory=list)
    performance: list[PerformanceSample] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    execution_source: str = "real"


class TestRunner:
    def __init__(
        self,
        adb_service: AdbService,
        db_path: Path | None = None,
        database: Database | None = None,
        job_queue: PersistentExecutionQueue | None = None,
        restore_runs: bool = True,
    ) -> None:
        self.adb_service = adb_service
        self.config = get_unreal_project_config()
        self.performance = PerformanceCollector()
        self.job_queue = job_queue
        self._lock = threading.RLock()
        self._windows_log_paths: dict[str, Path] = {}
        self.store = RuntimeStore(database or db_path) if (database or db_path) else None
        restored = self.store.load("basic_run") if self.store and restore_runs else []
        self.runs = {run.id: run for run in (self._restore(item) for item in restored)}

    def create_run(self, payload: RunCreate, background: bool = False) -> dict:
        run = TestRun(
            id=str(uuid.uuid4()),
            name=payload.name,
            package_name=payload.package_name,
            map_name=payload.map_name,
            device_id=payload.device_id,
            target_platform=payload.target_platform,
            status="queued",
            created_at=datetime.now(timezone.utc).isoformat(),
            execution_source=(
                "simulated"
                if payload.target_platform == "android" and payload.device_id.startswith("demo-")
                else "real"
            ),
        )
        with self._lock:
            self.runs[run.id] = run
            self._persist(run)
        if background and self.job_queue:
            self.job_queue.enqueue(
                "basic_run",
                {"run": self._serialize(run), "request": payload.model_dump()},
                job_key=f"basic-run:{run.id}",
                target_platform=payload.target_platform,
                target_id=payload.device_id,
            )
        elif background:
            threading.Thread(target=self._execute, args=(run, payload), daemon=True).start()
        else:
            self._execute(run, payload)
        return self._serialize(run)

    def list_runs(self) -> list[dict]:
        self._refresh()
        with self._lock:
            return [self._serialize(run) for run in self.runs.values()]

    def get_run(self, run_id: str) -> dict | None:
        self._refresh()
        with self._lock:
            run = self.runs.get(run_id)
        return self._serialize(run) if run else None

    def summary(self) -> dict:
        self._refresh()
        with self._lock:
            snapshot = list(self.runs.values())
        total = len(snapshot)
        passed = sum(1 for run in snapshot if run.status == "passed")
        failed = sum(1 for run in snapshot if run.status == "failed")
        queued = sum(1 for run in snapshot if run.status == "queued")
        running = sum(1 for run in snapshot if run.status == "running")
        canceled = sum(1 for run in snapshot if run.status == "canceled")
        latest = sorted(snapshot, key=lambda run: run.created_at, reverse=True)
        return {
            "total": total,
            "passed": passed,
            "failed": failed,
            "queued": queued,
            "running": running,
            "canceled": canceled,
            "pass_rate": round((passed / total) * 100, 2) if total else 0,
            "latest_runs": [self._serialize(run) for run in latest[:5]],
            "official_total": sum(1 for run in snapshot if run.execution_source == "real"),
            "simulated_total": sum(1 for run in snapshot if run.execution_source == "simulated"),
        }

    def execute_job(self, payload: dict, context: ExecutionContext) -> dict:
        run = self._restore(payload["run"], recover_interrupted=False)
        request = RunCreate.model_validate(payload["request"])
        with self._lock:
            self.runs[run.id] = run
        self._execute(run, request, context)
        if run.status != "passed":
            raise RuntimeError(f"Basic run failed: {run.id}")
        return {"run_id": run.id, "status": run.status}

    def mark_canceled(self, run_id: str) -> None:
        with self._lock:
            run = self.runs.get(run_id)
            if not run or run.status not in {"queued", "running"}:
                return
            run.status = "canceled"
            run.finished_at = datetime.now(timezone.utc).isoformat()
            run.steps.append(RunStep(name="cancel", status="canceled", detail="Run was canceled."))
            self._persist(run)

    def _execute(
        self,
        run: TestRun,
        payload: RunCreate,
        context: ExecutionContext | None = None,
    ) -> None:
        run.status = "running"
        self._persist(run)
        windows_process: subprocess.Popen | None = None

        cancellation: ExecutionCancelled | None = None
        try:
            case = self._load_case(self._case_file(payload))
            for step in case.get("steps", []):
                if context:
                    context.raise_if_cancelled()
                action = step.get("action", "unknown")
                if action == "launch":
                    if run.target_platform == "android":
                        detail = self.adb_service.launch_app(
                            run.device_id,
                            run.package_name,
                            step.get("launch_args"),
                        )
                    else:
                        windows_process, detail = self._launch_windows(run, step)
                elif action == "capture_performance":
                    duration = int(step.get("duration_seconds", 15))
                    run.performance = self._capture_performance(
                        run, duration, context, windows_process
                    )
                    if not run.performance:
                        raise RuntimeError(
                            f"No {run.target_platform} performance samples were captured"
                        )
                    detail = f"captured {len(run.performance)} performance samples"
                elif action in {"collect_logcat", "collect_logs"}:
                    if run.target_platform != "android":
                        run.logs = self._windows_log_lines(
                            int(step.get("lines", 300)), run
                        )
                        detail = f"collected {len(run.logs)} Windows Unreal log lines"
                        run.steps.append(RunStep(name=action, status="passed", detail=detail))
                        continue
                    run.logs = self.adb_service.collect_logcat(
                        run.device_id, int(step.get("lines", 200))
                    )
                    run.logs.extend(
                        self.adb_service.collect_unreal_log(
                            run.device_id,
                            run.package_name,
                            lines=int(step.get("unreal_log_lines", 300)),
                        )
                    )
                    detail = f"collected {len(run.logs)} log lines"
                elif action == "console_command":
                    raise ValueError(
                        "console_command is not a supported basic-run action; "
                        "put startup commands in launch_args or use a CQTest/ReplayBridge action"
                    )
                elif action == "wait":
                    seconds = float(step.get("seconds", 1))
                    if not 0 <= seconds <= 86400:
                        raise ValueError("wait seconds must be between 0 and 86400")
                    deadline = time.monotonic() + seconds
                    while time.monotonic() < deadline:
                        if context:
                            context.raise_if_cancelled()
                        time.sleep(min(0.2, max(0, deadline - time.monotonic())))
                    detail = f"waited {seconds:g} seconds"
                elif action == "wait_for_log":
                    if run.target_platform == "android":
                        detail = self.adb_service.wait_for_log(
                            run.device_id,
                            run.package_name,
                            step.get("pattern", ""),
                            int(step.get("timeout_seconds", 20)),
                        )
                    else:
                        detail = self._wait_for_windows_log(
                            step.get("pattern", ""),
                            int(step.get("timeout_seconds", 20)),
                            run,
                            windows_process,
                            context,
                        )
                else:
                    raise ValueError(f"Unsupported basic-run action: {action}")

                run.steps.append(RunStep(name=action, status="passed", detail=detail))

            run.status = "passed"
        except ExecutionCancelled as exc:
            cancellation = exc
            run.status = "canceled"
            run.steps.append(RunStep(name="cancel", status="canceled", detail=str(exc)))
        except Exception as exc:
            run.status = "failed"
            run.steps.append(RunStep(name="error", status="failed", detail=str(exc)))
        finally:
            if run.target_platform == "android":
                try:
                    self.adb_service.reset_app_command_line_to_default_menu(
                        run.device_id,
                        run.package_name,
                    )
                except Exception as exc:
                    run.steps.append(RunStep(name="reset_android_launch", status="failed", detail=str(exc)))
            elif windows_process and windows_process.poll() is None:
                windows_process.terminate()
                try:
                    windows_process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    windows_process.kill()
            self._windows_log_paths.pop(run.id, None)
            run.finished_at = datetime.now(timezone.utc).isoformat()
            self._persist(run)
        if cancellation:
            raise cancellation

    def _launch_windows(self, run: TestRun, step: dict) -> tuple[subprocess.Popen, str]:
        executable = (
            self.config.windows_server_exe
            if run.target_platform == "windows_server"
            else self.config.windows_client_exe
        )
        if not executable.exists():
            raise FileNotFoundError(f"Windows Unreal executable not found: {executable}")
        launch_args = list(step.get("launch_args") or [run.map_name, "-log", "-unattended"])
        log_dir = self.config.project_root / "Saved" / "Logs" / "AutomationPlatform"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = (log_dir / f"{run.id}.log").resolve()
        log_path.unlink(missing_ok=True)
        launch_args = [arg for arg in launch_args if not str(arg).lower().startswith("-abslog=")]
        lower_args = {str(arg).lower() for arg in launch_args}
        if "-stdout" not in lower_args:
            launch_args.append("-stdout")
        if "-fullstdoutlogoutput" not in lower_args:
            launch_args.append("-FullStdOutLogOutput")
        launch_args.append(f"-abslog={log_path}")
        with log_path.open("wb") as log_stream:
            process = subprocess.Popen(
                [str(executable), *launch_args],
                cwd=str(self.config.project_root),
                stdout=log_stream,
                stderr=subprocess.STDOUT,
            )
        self._windows_log_paths[run.id] = log_path
        time.sleep(1)
        if process.poll() is not None:
            raise RuntimeError(f"Windows Unreal process exited during launch: {process.returncode}")
        return process, f"launched {run.target_platform} pid={process.pid} log={log_path}"

    def _capture_performance(
        self,
        run: TestRun,
        duration: int,
        context: ExecutionContext | None,
        process: subprocess.Popen | None = None,
    ) -> list[PerformanceSample]:
        duration = max(1, min(duration, 300))
        if run.target_platform == "android" and self.adb_service.is_demo_device(run.device_id):
            return self.performance.capture_demo_samples(duration)
        if run.target_platform == "android":
            self.performance.reset_android_frame_stats(
                self.adb_service, run.device_id, run.package_name
            )
            samples: list[PerformanceSample] = []
            deadline = time.monotonic() + duration
            while time.monotonic() < deadline:
                if context:
                    context.raise_if_cancelled()
                samples.extend(
                    self.performance.capture_android_snapshot(
                        self.adb_service, run.device_id, run.package_name
                    )
                )
                if time.monotonic() < deadline:
                    time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
            return samples
        process_name = (
            self.config.windows_server_exe.stem
            if run.target_platform == "windows_server"
            else self.config.windows_client_exe.stem
        )
        samples = []
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            if context:
                context.raise_if_cancelled()
            if process is not None and process.poll() is not None:
                raise RuntimeError(
                    f"Windows Unreal process exited during performance capture: {process.returncode}"
                )
            remaining = deadline - time.monotonic()
            samples.extend(
                self.performance.capture_windows_process_snapshot(
                    process_name,
                    run.target_platform,
                    sample_seconds=min(1.5, max(0.1, remaining)),
                )
            )
        return samples

    def _wait_for_windows_log(
        self,
        pattern: str,
        timeout_seconds: int,
        run: TestRun,
        process: subprocess.Popen | None,
        context: ExecutionContext | None,
    ) -> str:
        if not pattern:
            raise ValueError("wait_for_log requires a non-empty pattern")
        deadline = time.monotonic() + max(1, timeout_seconds)
        while time.monotonic() < deadline:
            if context:
                context.raise_if_cancelled()
            if process and process.poll() is not None:
                raise RuntimeError(f"Windows Unreal process exited before log match: {process.returncode}")
            if any(pattern in line for line in self._windows_log_lines(1000, run)):
                return f"matched Windows Unreal log pattern: {pattern}"
            time.sleep(0.5)
        raise TimeoutError(f"Timed out waiting for Windows Unreal log pattern: {pattern}")

    def _windows_log_lines(self, lines: int, run: TestRun | None = None) -> list[str]:
        path = self._windows_log_paths.get(run.id) if run is not None else None
        if path is None:
            path = self.config.project_root / "Saved" / "Logs" / f"{self.config.name}.log"
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, lines):]

    def _persist(self, run: TestRun) -> None:
        with self._lock:
            if self.store:
                self.store.save("basic_run", run.id, self._serialize(run))

    @staticmethod
    def _restore(data: dict, recover_interrupted: bool = True) -> TestRun:
        status = data.get("status", "failed")
        steps = [RunStep(**step) for step in data.get("steps", [])]
        if recover_interrupted and status in {"queued", "running"}:
            status = "failed"
            steps.append(RunStep(name="recovery", status="failed", detail="Backend restarted before completion"))
            data["finished_at"] = datetime.now(timezone.utc).isoformat()
        return TestRun(
            id=data["id"], name=data["name"], package_name=data["package_name"],
            map_name=data["map_name"], device_id=data["device_id"],
            target_platform=data.get("target_platform", "android"), status=status,
            created_at=data["created_at"], finished_at=data.get("finished_at"), steps=steps,
            performance=[PerformanceSample(**sample) for sample in data.get("performance", [])],
            logs=list(data.get("logs", [])), execution_source=data.get("execution_source", "real"),
        )

    @staticmethod
    def _load_case(case_file: str) -> dict:
        path = Path(case_file)
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[3] / case_file
        if not path.exists():
            raise FileNotFoundError(f"Basic run case file not found: {path}")
        with path.open("r", encoding="utf-8") as file:
            case = yaml.safe_load(file) or {}
        if not isinstance(case.get("steps"), list) or not case["steps"]:
            raise ValueError(f"Basic run case has no executable steps: {path}")
        return case

    @staticmethod
    def _case_file(payload: RunCreate) -> str:
        if payload.case_file:
            return payload.case_file
        if payload.target_platform == "android":
            return "sample_tests/lyra_smoke.yaml"
        return "sample_tests/lyra_windows_smoke.yaml"

    def _refresh(self) -> None:
        if not self.store:
            return
        restored = self.store.load("basic_run")
        with self._lock:
            for item in restored:
                self.runs[item["id"]] = self._restore(
                    item,
                    recover_interrupted=self.job_queue is None,
                )

    @staticmethod
    def _serialize(run: TestRun) -> dict:
        data = asdict(run)
        data["steps"] = [asdict(step) for step in run.steps]
        data["performance"] = [asdict(sample) for sample in run.performance]
        return data
