from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

WORKSPACE = Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))


def plan_packaged_client_server_run(
    config_path: Path,
    execution_plan: dict[str, object],
    execute: bool = False,
) -> dict[str, object]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not config.get("run_uat"):
        return _blocked("lyra_paths.json does not define run_uat.")
    if not config.get("project_path"):
        return _blocked("lyra_paths.json does not define project_path.")
    project_root = Path(str(config.get("project_root") or "")).resolve()
    if not config.get("project_root"):
        project_root = Path(str(config["project_path"])).resolve().parent
    output_dir = project_root / "Saved" / "LyraTestAgentExecution"
    output_dir.mkdir(parents=True, exist_ok=True)

    steps = execution_plan.get("steps") if isinstance(execution_plan.get("steps"), list) else []
    automation_name = _step_value(steps, "run_cqtest_filter", "automation_name")
    map_name = _step_value(steps, "start_dedicated_server", "map_name")
    client_count = int(_step_value(steps, "start_clients", "client_count") or 1)
    if not automation_name:
        return _blocked("Execution plan has no run_cqtest_filter.automation_name.")
    if not map_name:
        return _blocked("Execution plan has no start_dedicated_server.map_name.")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_id = _safe_name(automation_name)[:96] + "_" + stamp
    report_dir = output_dir / run_id / "report"
    graph_path = output_dir / run_id / "RunPackagedClientServer.xml"
    log_path = output_dir / run_id / "runuat.log"
    report_dir.mkdir(parents=True, exist_ok=True)
    graph_path.parent.mkdir(parents=True, exist_ok=True)
    graph_path.write_text(
        _build_graph_xml(
            project_file=str(config["project_path"]),
            target_name=str(config.get("game_target") or "LyraGame"),
            client_target=str(config.get("client_target") or "LyraClient"),
            server_target=str(config.get("server_target") or "LyraServer"),
            platform=str(config.get("packaged_platform") or "Win64"),
            configuration=str(config.get("packaged_configuration") or "Development"),
            automation_name=automation_name,
            map_name=map_name,
            report_dir=str(report_dir),
            artifact_name=run_id,
            client_count=client_count,
        ),
        encoding="utf-8",
    )

    command = [
        str(config["run_uat"]),
        "-nocompile",
        f"-ScriptsForProject={config['project_path']}",
        "BuildGraph",
        f"-Script={graph_path}",
        "-Target=Full Automation",
        "-NoP4",
        "-Unattended",
        "-UTF8Output",
    ]
    result: dict[str, object] = {
        "status": "planned",
        "executed": False,
        "runner": "packaged_client_server",
        "command": command,
        "build_graph": str(graph_path),
        "report_dir": str(report_dir),
        "log_path": str(log_path),
        "automation_name": automation_name,
        "map_name": map_name,
        "client_count": client_count,
    }
    if not execute:
        return result

    # Gauntlet's "staged" build discovery recursively scans every platform folder
    # below Saved/StagedBuilds and keeps the first build it finds for each role.
    # A stale shared Game stage (for example, Windows/LyraGame.exe) is classified
    # as a client and can therefore win over the freshly produced WindowsClient
    # stage. Keep it recoverable, but outside the discovery root for this run.
    quarantined_build = _quarantine_shared_game_stage(
        project_root,
        str(config.get("packaged_platform") or "Win64"),
        stamp,
    )
    if quarantined_build:
        result["quarantined_staged_build"] = quarantined_build

    timeout_seconds = int(config.get("packaged_runner_timeout_seconds") or 14400)
    try:
        with log_path.open("w", encoding="utf-8", errors="ignore") as log:
            completed = subprocess.run(
                command,
                text=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
            )
    except subprocess.TimeoutExpired:
        result.update(
            {
                "status": "timeout",
                "executed": True,
                "returncode": None,
                "timeout_seconds": timeout_seconds,
                "run_summary": _parse_run_log(log_path),
            }
        )
        return result
    run_summary = _parse_run_log(log_path)
    result.update(
        {
            "status": "passed" if completed.returncode == 0 else "failed",
            "executed": True,
            "returncode": completed.returncode,
            "run_summary": run_summary,
        }
    )
    return result


def _quarantine_shared_game_stage(project_root: Path, platform: str, stamp: str) -> str:
    platform_folder = {"Win64": "Windows"}.get(platform, platform)
    shared_stage = project_root / "Saved" / "StagedBuilds" / platform_folder
    if not shared_stage.exists():
        return ""

    quarantine_root = project_root / "Saved" / "LyraTestAgentQuarantine"
    quarantine_root.mkdir(parents=True, exist_ok=True)
    destination = quarantine_root / f"{platform_folder}_{stamp}"
    shared_stage.replace(destination)
    return str(destination)


def _blocked(reason: str) -> dict[str, object]:
    return {
        "status": "blocked",
        "executed": False,
        "runner": "packaged_client_server",
        "reason": reason,
    }


def _step_value(steps: list[object], step_name: str, key: str) -> object:
    for step in steps:
        if isinstance(step, dict) and step.get("name") == step_name:
            return step.get(key) or ""
    return ""


def _build_graph_xml(
    project_file: str,
    target_name: str,
    client_target: str,
    server_target: str,
    platform: str,
    configuration: str,
    automation_name: str,
    map_name: str,
    report_dir: str,
    artifact_name: str,
    client_count: int,
) -> str:
    return f"""<?xml version="1.0" ?>
<BuildGraph xmlns="http://www.epicgames.com/BuildGraph"
            xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <Agent Name="LyraTestAgent Packaged Client Server" Type="Win64">
    <Node Name="Compile Target" Produces="#BuildProducts">
      <Compile Target="{escape(target_name)}" Platform="{escape(platform)}" Configuration="{escape(configuration)}" Project="{escape(project_file)}" Tag="#BuildProducts"/>
      <Compile Target="{escape(client_target)}" Platform="{escape(platform)}" Configuration="{escape(configuration)}" Project="{escape(project_file)}" Tag="#BuildProducts"/>
      <Compile Target="{escape(server_target)}" Platform="{escape(platform)}" Configuration="{escape(configuration)}" Project="{escape(project_file)}" Tag="#BuildProducts"/>
    </Node>
    <Node Name="Cook Content" Requires="#BuildProducts">
      <Command Name="BuildCookRun" Arguments="-project=&quot;{escape(project_file)}&quot; -platform={escape(platform)} -server -serverplatform={escape(platform)} -clientconfig={escape(configuration)} -serverconfig={escape(configuration)} -target={escape(client_target)}+{escape(server_target)} -cook -iterate -skipstage -NoP4 -unattended"/>
    </Node>
    <Node Name="Stage Client" Requires="Cook Content">
      <Command Name="BuildCookRun" Arguments="-project=&quot;{escape(project_file)}&quot; -platform={escape(platform)} -clientconfig={escape(configuration)} -target={escape(client_target)} -skipcook -stage -pak -NoP4 -unattended"/>
    </Node>
    <Node Name="Stage Server" Requires="Cook Content">
      <Command Name="BuildCookRun" Arguments="-project=&quot;{escape(project_file)}&quot; -server -noclient -serverplatform={escape(platform)} -serverconfig={escape(configuration)} -target={escape(server_target)} -skipcook -stage -pak -NoP4 -unattended"/>
    </Node>
    <Node Name="Run Packaged Client Server CQTest" Requires="Stage Client;Stage Server">
      <Command Name="RunUnreal" Arguments="-ScriptsForProject=&quot;{escape(project_file)}&quot; -project=&quot;{escape(project_file)}&quot; -platform={escape(platform)} -configuration={escape(configuration)} -target={escape(target_name)} -build=staged -CustomModuleRoles=&quot;{escape(client_target)}:Client+{escape(server_target)}:Server&quot; -ArtifactName=&quot;{escape(artifact_name)}&quot; -test=&quot;AutomationPlatform.TargetAutomationWithProfiler&quot; -RunTest=&quot;{escape(automation_name)}&quot; -Map=&quot;{escape(map_name)}&quot; -WithServer=true -ClientCount={max(1, client_count)} -ServerAddress=127.0.0.1 -ReportExportPath=&quot;{escape(report_dir)}&quot; -NoP4 -Unattended -Log"/>
    </Node>
  </Agent>
  <Aggregate Name="Full Automation" Requires="Run Packaged Client Server CQTest" />
</BuildGraph>
"""


def _safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value) or "packaged_client_server"


def _parse_run_log(log_path: Path) -> dict[str, object]:
    if not log_path.exists():
        return {}

    summary: dict[str, object] = {
        "gauntlet_started": False,
        "build_discovery_succeeded": False,
        "test_ready": False,
        "launch_failed": False,
        "roles_started": [],
        "artifact_dir": "",
        "result": "",
        "errors": [],
    }
    roles_started: list[str] = []
    errors: list[str] = []
    for line in log_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = line.strip()
        if "Starting Win64" in stripped and " on LocalDevice" in stripped:
            summary["gauntlet_started"] = True
            roles_started.append(stripped)
        elif stripped.startswith("Adding Win64 StagedBuild"):
            summary["build_discovery_succeeded"] = True
        elif " is ready to run" in stripped:
            summary["test_ready"] = True
        elif stripped.startswith("Saving artifacts to "):
            summary["artifact_dir"] = stripped.removeprefix("Saving artifacts to ").strip()
        elif " result=" in stripped:
            summary["result"] = stripped
        elif (
            stripped.startswith("* Fatal Error:")
            or stripped.startswith("###### ")
            or stripped.startswith("### Error:")
            or "threw an exception during launch" in stripped
            or stripped.startswith("No build at ")
        ):
            if "threw an exception during launch" in stripped:
                summary["launch_failed"] = True
            errors.append(stripped)

    summary["roles_started"] = roles_started
    summary["errors"] = errors[:20]
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="LyraTestAgent/config/lyra_paths.json")
    parser.add_argument("--execution-plan", required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    plan = json.loads(Path(args.execution_plan).read_text(encoding="utf-8"))
    print(
        json.dumps(
            plan_packaged_client_server_run(Path(args.config), plan, args.execute),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
