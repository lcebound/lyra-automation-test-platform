from __future__ import annotations

import shutil
import os
from app.services.device_access import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.services.telemetry import runtime_metrics


@dataclass
class AndroidDevice:
    id: str
    model: str
    android_version: str
    state: str
    source: str


class AdbService:
    ANDROID_STARTUP_GUARD_ARGS = (
        "-norhithread",
        "-ClearVulkanBinaryProgramCache",
        "-r.Vulkan.PipelineCacheLoad=0",
        "-r.Vulkan.PipelineCacheFromShaderPipelineCache=0",
        "-r.Vulkan.UseChunkedPSOCache=0",
        "-r.Vulkan.MemoryMapChunkedPSOCache=0",
        "-r.ShaderPipelineCache.Enabled=0",
        "-r.PSOPrecaching=0",
    )
    ANDROID_DEFAULT_MENU_ARGS = ("-log", *ANDROID_STARTUP_GUARD_ARGS)

    STARTUP_CRASH_PATTERNS = (
        "FATAL EXCEPTION",
        "Fatal signal",
        "ANR in ",
        "Force finishing activity",
        "Process crashed",
        "am_crash",
        "AndroidRuntime",
        "Low memory killer",
    )

    def __init__(
        self,
        adb_path: str | None = None,
        allow_demo: bool | None = None,
        scrcpy_path: str | None = None,
    ) -> None:
        self.adb_path = adb_path or shutil.which("adb")
        self.scrcpy_path = scrcpy_path or self._find_scrcpy()
        self.allow_demo = (
            os.getenv("LYRA_MODE", "demo").strip().lower() == "demo"
            if allow_demo is None
            else allow_demo
        )
        self._launch_activity_cache: dict[tuple[str, str], str] = {}
        self._screen_mirror_processes: dict[str, subprocess.Popen] = {}
        self._screen_mirror_users: dict[str, int] = {}
        self._screen_mirror_lock = threading.Lock()

    def _run_command(self, *args, **kwargs):
        started = time.perf_counter()
        exit_code = "error"
        try:
            result = subprocess.run(*args, **kwargs)
            exit_code = str(result.returncode)
            return result
        except subprocess.TimeoutExpired:
            exit_code = "timeout"
            raise
        finally:
            runtime_metrics.increment(
                "lyra_external_command_exits_total",
                component="adb",
                exit_code=exit_code,
            )
            runtime_metrics.observe(
                "lyra_external_command_duration_seconds",
                time.perf_counter() - started,
                component="adb",
            )

    @staticmethod
    def _find_scrcpy() -> str | None:
        configured = os.getenv("SCRCPY_PATH", "").strip()
        if configured and Path(configured).is_file():
            return configured
        discovered = shutil.which("scrcpy")
        if discovered:
            return discovered
        if os.name != "nt":
            return None
        winget_packages = Path(os.getenv("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        if winget_packages.is_dir():
            candidates = sorted(
                winget_packages.glob("Genymobile.scrcpy_*/*/scrcpy.exe"),
                reverse=True,
            )
            if candidates:
                return str(candidates[0])
        return None

    def ensure_screen_mirror(self, device_id: str) -> str:
        """Ensure a visible, independent scrcpy window exists for a real Android device."""
        if self._is_demo_call(device_id):
            return "screen mirror skipped for demo device"
        if not self.scrcpy_path:
            return "screen mirror unavailable: scrcpy was not found"

        with self._screen_mirror_lock:
            current = self._screen_mirror_processes.get(device_id)
            if current is not None and current.poll() is None:
                self._screen_mirror_users[device_id] = self._screen_mirror_users.get(device_id, 0) + 1
                return f"screen mirror already running for {device_id}"

            command = [
                self.scrcpy_path,
                "--serial",
                device_id,
                "--window-title",
                f"Android-Test-{device_id}",
                "--always-on-top",
            ]
            if os.getenv("LYRA_EXECUTION_DISPATCH", "poll") == "central":
                command.append("--no-control")
            popen_options: dict = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                popen_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                popen_options["start_new_session"] = True
            try:
                process = subprocess.Popen(command, **popen_options)
            except OSError as exc:
                return f"screen mirror failed to start: {exc}"
            self._screen_mirror_processes[device_id] = process
            self._screen_mirror_users[device_id] = 1
            return f"screen mirror started for {device_id} (pid={process.pid})"

    def close_screen_mirror(self, device_id: str) -> str:
        """Release one test's mirror lease and close scrcpy after the final user finishes."""
        with self._screen_mirror_lock:
            process = self._screen_mirror_processes.get(device_id)
            if process is None:
                return f"screen mirror was not running for {device_id}"

            remaining_users = max(self._screen_mirror_users.get(device_id, 1) - 1, 0)
            if remaining_users:
                self._screen_mirror_users[device_id] = remaining_users
                return f"screen mirror retained for {device_id}; users={remaining_users}"

            self._screen_mirror_processes.pop(device_id, None)
            self._screen_mirror_users.pop(device_id, None)
            if process.poll() is not None:
                return f"screen mirror already exited for {device_id}"
            try:
                process.terminate()
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            except OSError as exc:
                return f"screen mirror close warning for {device_id}: {exc}"
            return f"screen mirror closed for {device_id}"

    def _fallback_devices(self) -> list[AndroidDevice]:
        return self._demo_devices() if self.allow_demo else []

    def _is_demo_call(self, device_id: str) -> bool:
        if device_id.startswith("demo-"):
            if not self.allow_demo:
                raise RuntimeError("Demo devices are disabled in production mode")
            return True
        if not self.adb_path:
            raise RuntimeError("adb is unavailable")
        return False

    def is_demo_device(self, device_id: str) -> bool:
        """Return demo status while enforcing the configured runtime mode."""
        return self._is_demo_call(device_id)

    def list_devices(self) -> list[AndroidDevice]:
        if not self.adb_path:
            return self._fallback_devices()

        try:
            output = subprocess.check_output(
                [self.adb_path, "devices"],
                text=True,
                timeout=5,
                stderr=subprocess.DEVNULL,
            )
        except (subprocess.SubprocessError, OSError):
            return self._fallback_devices()

        devices: list[AndroidDevice] = []
        for line in output.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            devices.append(
                AndroidDevice(
                    id=serial,
                    model=self._get_prop(serial, "ro.product.model") or "Unknown",
                    android_version=self._get_prop(serial, "ro.build.version.release")
                    or "Unknown",
                    state=state,
                    source="adb",
                )
            )

        return devices or self._fallback_devices()

    def launch_app(
        self,
        device_id: str,
        package_name: str,
        launch_args: list[str] | None = None,
        project_name: str = "LyraStarterGame",
    ) -> str:
        if self._is_demo_call(device_id):
            return "demo launch completed"

        launch_args = self._with_android_startup_guards(launch_args or [])
        cmdline = " ".join(launch_args).strip()
        component = self._resolve_launch_activity(device_id, package_name)
        if cmdline:
            self._push_command_line(device_id, package_name, project_name, cmdline)
        self._clear_unreal_log(device_id, package_name, project_name)
        subprocess.check_call(
            [
                self.adb_path,
                "-s",
                device_id,
                "shell",
                "am",
                "start",
                "-S",
                "-n",
                component,
            ],
            timeout=20,
        )
        return f"launch command sent with cmdline: {cmdline}" if cmdline else "launch command sent"

    def launch_app_stably(
        self,
        device_id: str,
        package_name: str,
        launch_args: list[str] | None = None,
        project_name: str = "LyraStarterGame",
        timeout_seconds: float = 60,
        attempts: int = 2,
        stable_seconds: float = 3.0,
    ) -> str:
        if self._is_demo_call(device_id):
            return "demo app ready"

        last_error = ""
        for attempt in range(1, max(1, attempts) + 1):
            try:
                self._clear_logcat(device_id)
                self._force_stop_app(device_id, package_name)
                launch_detail = self.launch_app(device_id, package_name, launch_args, project_name)
                ready_detail = self.wait_for_app_foreground(device_id, package_name, timeout_seconds)
                stable_detail = self.wait_for_app_stable(device_id, package_name, stable_seconds)
                return f"{launch_detail}; {ready_detail}; {stable_detail}; launch_attempt={attempt}"
            except Exception as exc:
                last_error = f"{exc}; {self.startup_diagnostics(device_id, package_name, project_name)}"
                if attempt < attempts:
                    time.sleep(2)
                    continue
                raise RuntimeError(
                    f"Android app {package_name} did not start stably after {attempts} attempt(s): {last_error}"
                ) from exc

    def reset_app_command_line_to_default_menu(
        self,
        device_id: str,
        package_name: str,
        project_name: str = "LyraStarterGame",
    ) -> str:
        if self._is_demo_call(device_id):
            return "demo command line reset"

        cmdline = " ".join(self.ANDROID_DEFAULT_MENU_ARGS)
        self._push_command_line(device_id, package_name, project_name, cmdline)
        return f"command line reset to default menu: {cmdline}"

    def reverse_tcp(self, device_id: str, device_port: int, host_port: int) -> None:
        """Expose a host TCP service to one real Android device through adb reverse."""
        if self._is_demo_call(device_id):
            return
        subprocess.check_call(
            [self.adb_path, "-s", device_id, "reverse", f"tcp:{int(device_port)}", f"tcp:{int(host_port)}"],
            timeout=10,
        )

    def force_stop_app(self, device_id: str, package_name: str) -> None:
        """Stop an app launched and owned by an execution runtime."""
        if self._is_demo_call(device_id):
            return
        self._force_stop_app(device_id, package_name)

    def is_package_installed(self, device_id: str, package_name: str) -> bool:
        if self._is_demo_call(device_id):
            return True
        result = self._run_command(
            [self.adb_path, "-s", device_id, "shell", "pm", "path", package_name],
            text=True,
            timeout=8,
            capture_output=True,
            check=False,
        )
        return result.returncode == 0 and "package:" in result.stdout

    def install_apk(self, device_id: str, apk_path: Path, replace: bool) -> str:
        if self._is_demo_call(device_id):
            return "demo install completed"
        if not apk_path.exists():
            raise FileNotFoundError(f"Android APK not found: {apk_path}")
        command = [self.adb_path, "-s", device_id, "install"]
        if replace:
            command.append("-r")
        command.extend(["-g", str(apk_path)])
        try:
            completed = self._run_command(
                command,
                text=True,
                timeout=180,
                capture_output=True,
                errors="replace",
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("APK 安装超时；如果手机显示 USB 安装确认，请在手机上允许后重试。") from exc
        output = "\n".join(part.strip() for part in (completed.stdout, completed.stderr) if part.strip())
        if completed.returncode != 0 or "Success" not in output:
            if "USER_RESTRICTED" in output.upper() or "CANCELED_BY_USER" in output.upper():
                raise RuntimeError(f"手机阻止了 USB 安装，请解锁手机并确认安装后重试。详情：{output}")
            raise RuntimeError(f"APK 安装失败：{output or f'adb exit code {completed.returncode}'}")
        return "APK replaced successfully" if replace else "APK installed successfully"

    def capture_screenshot(self, device_id: str, destination: Path) -> Path:
        if self._is_demo_call(device_id):
            raise RuntimeError("Screenshot requires a real adb device")
        completed = self._run_command(
            [self.adb_path, "-s", device_id, "exec-out", "screencap", "-p"],
            timeout=20,
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0 or not completed.stdout.startswith(b"\x89PNG"):
            detail = completed.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Android screenshot failed: {detail or completed.returncode}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(completed.stdout)
        return destination

    def collect_logcat(self, device_id: str, lines: int = 200) -> list[str]:
        if self._is_demo_call(device_id):
            return [
                "LogInit: Display: Running engine for game",
                "LogAndroid: Display: Vulkan RHI initialized",
                "LogAutomation: Display: Smoke case passed",
            ]

        output = subprocess.check_output(
            [self.adb_path, "-s", device_id, "logcat", "-d", "-t", str(lines)],
            text=True,
            timeout=10,
            errors="replace",
        )
        return output.splitlines()

    def wait_for_log(
        self,
        device_id: str,
        package_name: str,
        pattern: str,
        timeout_seconds: int,
        project_name: str = "LyraStarterGame",
    ) -> str:
        if self._is_demo_call(device_id):
            return f"matched log pattern: {pattern}"

        deadline = time.time() + timeout_seconds
        checks = 0
        while time.time() < deadline:
            checks += 1
            logs = self.find_unreal_log_lines(device_id, package_name, pattern, project_name, 250)
            if checks % 5 == 0:
                logs.extend(self.collect_logcat(device_id, 300))
            if any(pattern in line for line in logs):
                return f"matched log pattern: {pattern}"
            time.sleep(1)
        raise TimeoutError(f"Timed out waiting for log pattern: {pattern}")

    def find_unreal_log_lines(
        self,
        device_id: str,
        package_name: str,
        pattern: str,
        project_name: str = "LyraStarterGame",
        lines: int = 250,
    ) -> list[str]:
        if self._is_demo_call(device_id):
            return []

        log_path = self._unreal_log_path(package_name, project_name)
        shell = f"tail -n {int(lines)} {self._sh_quote(log_path)} 2>/dev/null | grep -F -- {self._sh_quote(pattern)}"
        try:
            output = subprocess.check_output(
                [self.adb_path, "-s", device_id, "shell", shell],
                text=True,
                timeout=3,
                errors="replace",
                stderr=subprocess.DEVNULL,
            )
        except (subprocess.SubprocessError, OSError):
            return []
        return output.splitlines()

    def collect_unreal_log(
        self,
        device_id: str,
        package_name: str,
        project_name: str = "LyraStarterGame",
        lines: int = 300,
    ) -> list[str]:
        if self._is_demo_call(device_id):
            return []

        log_path = self._unreal_log_path(package_name, project_name)
        try:
            output = subprocess.check_output(
                [self.adb_path, "-s", device_id, "shell", "tail", "-n", str(lines), log_path],
                text=True,
                timeout=8,
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError):
            return []
        return output.splitlines()

    def wait_for_app_foreground(
        self,
        device_id: str,
        package_name: str,
        timeout_seconds: float = 45,
    ) -> str:
        if self._is_demo_call(device_id):
            return "demo app ready"
        deadline = time.perf_counter() + timeout_seconds
        last_focus = ""
        while time.perf_counter() < deadline:
            pids = self._pidof(device_id, package_name)
            last_focus = self._current_focus(device_id) or last_focus
            if pids and package_name in last_focus:
                return f"app ready in foreground pid={pids}"
            time.sleep(0.5)
        raise RuntimeError(
            f"App did not enter foreground within {timeout_seconds:g}s. "
            f"Current focus: {last_focus or 'unknown'}. {self.startup_diagnostics(device_id, package_name)}"
        )

    def wait_for_app_stable(
        self,
        device_id: str,
        package_name: str,
        observe_seconds: float = 3.0,
    ) -> str:
        if self._is_demo_call(device_id):
            return "demo app stable"
        deadline = time.perf_counter() + max(0.5, observe_seconds)
        last_focus = ""
        last_pids = ""
        while time.perf_counter() < deadline:
            last_pids = self._pidof(device_id, package_name)
            last_focus = self._current_focus(device_id) or last_focus
            if not last_pids:
                raise RuntimeError(f"App exited during startup stabilization. {self.startup_diagnostics(device_id, package_name)}")
            if package_name not in last_focus:
                raise RuntimeError(f"App left foreground during startup stabilization. focus={last_focus or 'unknown'}")
            crash_lines = self._recent_crash_lines(device_id, package_name, lines=250)
            if crash_lines:
                raise RuntimeError("Startup crash markers found in logcat: " + " | ".join(crash_lines[:5]))
            time.sleep(0.5)
        return f"app stable for {observe_seconds:g}s pid={last_pids}"

    def assert_app_healthy(self, device_id: str, package_name: str) -> str:
        if self._is_demo_call(device_id):
            return "demo app healthy"
        focus = self._current_focus(device_id) or "unknown"
        pids = self._pidof(device_id, package_name)
        if not pids:
            raise RuntimeError(f"App exited before replay finished: {self.startup_diagnostics(device_id, package_name)}")
        if package_name not in focus:
            raise RuntimeError(f"App left foreground before replay finished: {focus}")
        crash_lines = self._recent_crash_lines(device_id, package_name, lines=250)
        if crash_lines:
            raise RuntimeError("Crash markers found while app is running: " + " | ".join(crash_lines[:5]))
        return f"app healthy in foreground pid={pids}"

    def startup_diagnostics(
        self,
        device_id: str,
        package_name: str,
        project_name: str = "LyraStarterGame",
    ) -> str:
        if self._is_demo_call(device_id):
            return "demo diagnostics unavailable"
        details = [
            f"focus={self._current_focus(device_id) or 'unknown'}",
            f"pid={self._pidof(device_id, package_name) or 'none'}",
            f"exit={self._recent_exit_detail(device_id, package_name)}",
        ]
        crash_lines = self._recent_crash_lines(device_id, package_name, lines=300)
        if crash_lines:
            details.append("logcat=" + " | ".join(crash_lines[:5]))
        unreal_tail = self.collect_unreal_log(device_id, package_name, project_name, lines=80)
        important_unreal = [
            line.strip()
            for line in unreal_tail
            if "Fatal" in line or "Error:" in line or "Ensure condition failed" in line or "LoadMap(" in line
        ][-5:]
        if important_unreal:
            details.append("unreal=" + " | ".join(important_unreal))
        return "; ".join(details)

    def _push_command_line(
        self,
        device_id: str,
        package_name: str,
        project_name: str,
        cmdline: str,
    ) -> None:
        remote_dir = f"/sdcard/Android/data/{package_name}/files/UnrealGame/{project_name}"
        subprocess.check_call(
            [self.adb_path, "-s", device_id, "shell", "mkdir", "-p", remote_dir],
            timeout=5,
        )

        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as temp:
            temp.write(cmdline)
            temp_path = Path(temp.name)

        try:
            for filename in ("UECommandLine.txt", "uecommandline.txt"):
                subprocess.check_call(
                    [
                        self.adb_path,
                        "-s",
                        device_id,
                        "push",
                        str(temp_path),
                        f"{remote_dir}/{filename}",
                    ],
                    timeout=10,
                    stdout=subprocess.DEVNULL,
                )
        finally:
            temp_path.unlink(missing_ok=True)

    def _clear_unreal_log(
        self,
        device_id: str,
        package_name: str,
        project_name: str,
    ) -> None:
        log_path = self._unreal_log_path(package_name, project_name)
        self._run_command(
            [self.adb_path, "-s", device_id, "shell", "rm", "-f", log_path],
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    def _clear_logcat(self, device_id: str) -> None:
        self._run_command(
            [self.adb_path, "-s", device_id, "logcat", "-c"],
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    def _force_stop_app(self, device_id: str, package_name: str) -> None:
        self._run_command(
            [self.adb_path, "-s", device_id, "shell", "am", "force-stop", package_name],
            timeout=8,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    def _pidof(self, device_id: str, package_name: str) -> str:
        result = self._run_command(
            [self.adb_path, "-s", device_id, "shell", "pidof", package_name],
            text=True,
            timeout=5,
            capture_output=True,
            check=False,
        )
        return result.stdout.strip()

    def _current_focus(self, device_id: str) -> str:
        focus_result = self._run_command(
            [self.adb_path, "-s", device_id, "shell", "dumpsys", "window"],
            text=True,
            timeout=8,
            capture_output=True,
            errors="replace",
            check=False,
        )
        focus_lines = [line.strip() for line in focus_result.stdout.splitlines() if "mCurrentFocus" in line]
        return focus_lines[-1] if focus_lines else ""

    def _recent_exit_detail(self, device_id: str, package_name: str) -> str:
        exit_result = self._run_command(
            [self.adb_path, "-s", device_id, "shell", "dumpsys", "activity", "exit-info", package_name],
            text=True,
            timeout=8,
            capture_output=True,
            errors="replace",
            check=False,
        )
        exit_lines = [
            line.strip()
            for line in exit_result.stdout.splitlines()
            if "reason=" in line or "description=" in line or "process=" in line
        ][:4]
        return " | ".join(exit_lines) or "no Android exit information"

    def _recent_crash_lines(self, device_id: str, package_name: str, lines: int = 300) -> list[str]:
        try:
            output = subprocess.check_output(
                [self.adb_path, "-s", device_id, "logcat", "-d", "-t", str(lines)],
                text=True,
                timeout=10,
                errors="replace",
                stderr=subprocess.DEVNULL,
            )
        except (subprocess.SubprocessError, OSError):
            return []
        matches = []
        for line in output.splitlines():
            if package_name not in line and "AndroidRuntime" not in line and "ActivityTaskManager" not in line:
                continue
            if any(pattern in line for pattern in self.STARTUP_CRASH_PATTERNS):
                matches.append(line.strip())
        return matches[-20:]

    def _get_prop(self, device_id: str, prop: str) -> str:
        if not self.adb_path:
            return ""
        try:
            return subprocess.check_output(
                [self.adb_path, "-s", device_id, "shell", "getprop", prop],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            ).strip()
        except (subprocess.SubprocessError, OSError):
            return ""

    def _resolve_launch_activity(self, device_id: str, package_name: str) -> str:
        cache_key = (device_id, package_name)
        if cache_key in self._launch_activity_cache:
            return self._launch_activity_cache[cache_key]

        output = subprocess.check_output(
            [
                self.adb_path,
                "-s",
                device_id,
                "shell",
                "cmd",
                "package",
                "resolve-activity",
                "--brief",
                package_name,
            ],
            text=True,
            timeout=5,
            errors="replace",
        )
        for line in reversed(output.splitlines()):
            line = line.strip()
            if "/" in line:
                self._launch_activity_cache[cache_key] = line
                return line
        raise RuntimeError(f"Unable to resolve launch activity for {package_name}")

    @staticmethod
    def _unreal_log_path(package_name: str, project_name: str) -> str:
        return (
            f"/sdcard/Android/data/{package_name}/files/UnrealGame/{project_name}/"
            f"{project_name}/Saved/Logs/{project_name}.log"
        )

    @staticmethod
    def _sh_quote(value: str) -> str:
        return "'" + value.replace("'", "'\"'\"'") + "'"

    @classmethod
    def _with_android_startup_guards(cls, launch_args: list[str]) -> list[str]:
        existing = {arg.split("=", 1)[0].lower(): arg for arg in launch_args}
        merged = list(launch_args)
        for arg in cls.ANDROID_STARTUP_GUARD_ARGS:
            key = arg.split("=", 1)[0].lower()
            if key not in existing:
                merged.append(arg)
        return merged

    @staticmethod
    def _demo_devices() -> list[AndroidDevice]:
        return [
            AndroidDevice(
                id="demo-device-001",
                model="Android Reference Device",
                android_version="14",
                state="device",
                source="demo",
            )
        ]
