from __future__ import annotations

import json
import hashlib
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape

from pydantic import BaseModel, Field, field_validator
from PIL import Image

from app.config import get_unreal_project_config
from app.database import Database, DatabaseConnection, DatabaseRow
from app.services.adb import AdbService, AndroidDevice
from app.services.automation import AutomationService, PerformanceTool
from app.services.execution_nodes import ExecutionNodeRegistry
from app.services.execution_queue import ExecutionCancelled, ExecutionContext, PersistentExecutionQueue
from app.services.input_recording import InputRecordingService
from app.services.performance import PerformanceCollector, PerformanceSample
from app.services.performance_baseline import PerformanceBaselineStore
from app.services.performance_diagnosis import PerformanceDiagnosisService
from app.services.performance_ingest import PerformanceIngestStore
from app.services.visual_inspection.schemas import InspectionCreate, ScreenshotMetadata, VisualPolicy

CaseRunStatus = Literal["queued", "running", "passed", "failed", "skipped", "canceled"]


DEFAULT_PERFORMANCE_BUDGET = {
    "target_fps": None,
    "frame_time_statunit_ms": None,
    "game_thread_ms": None,
    "render_thread_ms": None,
    "gpu_ms": None,
    "hitch_threshold_ms": None,
    "max_hitches_per_minute": None,
}

DEFAULT_TEST_CASE_CATEGORIES = [
    {
        "id": "functional",
        "name": "功能测试",
        "description": "验证玩法、输入、武器、动画、生命值等具体功能行为。",
        "sort_order": 20,
    },
    {
        "id": "basic",
        "name": "基础测试",
        "description": "使用无地图或 MinimalWorld 快速验证核心组件、状态机和规则。",
        "sort_order": 15,
    },
    {
        "id": "network",
        "name": "联机验证",
        "description": "验证客户端、服务器、复制状态和多人联机行为。",
        "sort_order": 30,
    },
    {
        "id": "server_load",
        "name": "服务器压测",
        "description": "用多客户端、长时间运行或性能采集验证服务器压力和稳定性。",
        "sort_order": 40,
    },
    {
        "id": "recorded",
        "name": "录制回放",
        "description": "通过录制输入和回放验证人工操作流程。",
        "sort_order": 50,
    },
    {
        "id": "uncategorized",
        "name": "未分类",
        "description": "尚未归入明确测试目的的测试用例。",
        "sort_order": 999,
    },
]


def default_performance_budget() -> dict:
    return dict(DEFAULT_PERFORMANCE_BUDGET)


def default_category_id() -> str:
    return "uncategorized"


class TestCaseRunCreate(BaseModel):
    device_id: str = Field(min_length=1)
    device_selector: dict[str, Any] | None = None
    target_platform: Literal["android", "windows", "windows_client", "windows_server"] = "android"
    package_name: str = Field(default_factory=lambda: get_unreal_project_config().package_name)
    performance_tool: PerformanceTool = "csv_profiler"
    install_policy: Literal["never", "if_missing", "replace"] = "never"
    execution_mode: Literal["replay_bridge", "compatibility"] = "replay_bridge"
    assumption_failure_reason: str | None = None
    build_path: str | None = None
    lease_owner: str | None = None
    scene_layer_experiment: dict[str, Any] | None = None

    @field_validator("target_platform")
    @classmethod
    def normalize_legacy_windows_platform(cls, value: str) -> str:
        # Recorded cases created before the execution-driver migration store
        # "windows" in their catalog rows. Keep those cases runnable while all
        # new jobs and resource leases use the canonical windows_client value.
        return "windows_client" if value == "windows" else value


class TestCaseMatrixRunCreate(BaseModel):
    device_ids: list[str] = Field(default_factory=lambda: ["demo-device-001"])
    target_platforms: list[str] = Field(default_factory=lambda: ["android"])
    map_names: list[str] = Field(default_factory=list)
    package_name: str = Field(default_factory=lambda: get_unreal_project_config().package_name)
    performance_tool: PerformanceTool = "csv_profiler"
    install_policy: Literal["never", "if_missing", "replace"] = "never"
    execution_mode: Literal["replay_bridge", "compatibility"] = "replay_bridge"


class TestCaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    framework: str | None = Field(default=None, min_length=1)
    suite: str | None = Field(default=None, min_length=1)
    description: str | None = None
    target_platforms: list[str] | None = None
    automation_path: str | None = None
    run_filter: str | None = None
    map_name: str | None = None
    tags: list[str] | None = None
    status: str | None = None
    priority: int | None = None
    category_id: str | None = None
    skip_reason: str | None = None
    assumptions: list[str] | None = None
    performance_budget: dict | None = None


class TestCaseCreate(BaseModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    framework: str = Field(min_length=1)
    suite: str = Field(min_length=1)
    description: str
    target_platforms: list[str] = Field(default_factory=list)
    automation_path: str
    run_filter: str
    map_name: str
    tags: list[str] = Field(default_factory=list)
    status: str = "ready"
    priority: int = 50
    skip_reason: str = ""
    assumptions: list[str] = Field(default_factory=list)
    performance_budget: dict = Field(default_factory=default_performance_budget)
    category_id: str = Field(default_factory=default_category_id)


class TestCaseExecutionConfigUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    suite_id: str | None = Field(default=None, min_length=1)
    map_name: str | None = None
    automation_path: str | None = None
    run_filter: str | None = None
    client_count: int | None = None
    server_address: str | None = None
    profile_seconds: int | None = None
    profile_server: bool | None = None
    client_random_walk: bool | None = None
    random_walk_change_seconds: float | None = None
    extra_args: list[str] | None = None


@dataclass(frozen=True)
class AutomationTestLaunch:
    map_name: str
    automation_path: str
    run_filter: str


@dataclass(frozen=True)
class TestCaseExecutionConfig:
    id: str
    case_id: str
    name: str
    target_platform: str
    suite_id: str
    map_name: str
    automation_path: str
    run_filter: str
    client_count: int | None
    server_address: str
    profile_seconds: int | None
    profile_server: bool
    client_random_walk: bool
    random_walk_change_seconds: float | None
    extra_args: list[str]


class TestCatalogService:
    def __init__(
        self,
        adb_service: AdbService,
        db_path: Path | None = None,
        recording_service: InputRecordingService | None = None,
        automation_service: AutomationService | None = None,
        database: Database | None = None,
        job_queue: PersistentExecutionQueue | None = None,
        node_registry: ExecutionNodeRegistry | None = None,
        artifact_root: Path | None = None,
        visual_inspection_service: Any | None = None,
        terminal_result_sink: Any | None = None,
        initialize_catalog: bool = True,
    ) -> None:
        self.adb_service = adb_service
        self.config = get_unreal_project_config()
        self.performance = PerformanceCollector()
        self.job_queue = job_queue
        self.node_registry = node_registry
        self.artifact_root = artifact_root or Path(__file__).resolve().parents[3] / "data"
        self.visual_inspection_service = visual_inspection_service
        self.terminal_result_sink = terminal_result_sink
        self.recording_service = recording_service or InputRecordingService(adb_service, self.config)
        self.automation_service = automation_service or AutomationService(self.config, adb_service)
        default_path = Path(__file__).resolve().parents[3] / "data" / "platform.db"
        self.db_path = db_path or (database.sqlite_path if database is not None else default_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.database = database or (Database.for_sqlite(self.db_path) if db_path is not None else Database(self.db_path))
        self._init_db()
        self.performance_ingest = PerformanceIngestStore(self.database)
        self.performance_baselines = PerformanceBaselineStore(self.database)
        self.performance_diagnosis = PerformanceDiagnosisService()
        if initialize_catalog:
            self._seed_categories()
            self._migrate_functional_cases_to_cqtest()
            self._classify_existing_cases()
            self._seed_cases()
            self._normalize_native_cqtest_registration_paths()
            self._normalize_seed_cqtest_run_filters()
            self._ensure_execution_configs_for_existing_cases()
            self._normalize_execution_config_names()
            self._normalize_minimal_world_execution_configs()
            self._normalize_windows_server_execution_configs()
        if not self.job_queue:
            self._mark_stale_runs_failed()

    def list_categories(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, description, sort_order, created_at, updated_at
                FROM test_case_categories
                ORDER BY sort_order ASC, name ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def list_cases(
        self,
        category_id: str | None = None,
        framework: str | None = None,
        status: str | None = None,
        target_platform: str | None = None,
        query: str | None = None,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[str] = []
        if category_id and category_id != "all":
            clauses.append("tc.category_id = ?")
            params.append(category_id)
        if framework:
            clauses.append("tc.framework = ?")
            params.append(framework)
        if status:
            clauses.append("tc.status = ?")
            params.append(status)
        if target_platform:
            clauses.append("tc.target_platforms LIKE ?")
            params.append(f'%"{target_platform}"%')
        if query:
            clauses.append("(tc.name LIKE ? OR tc.description LIKE ? OR tc.suite LIKE ? OR tc.tags LIKE ?)")
            needle = f"%{query}%"
            params.extend([needle, needle, needle, needle])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT tc.id, tc.name, tc.framework, tc.suite, tc.description, tc.target_platforms,
                       tc.automation_path, tc.run_filter, tc.map_name, tc.tags, tc.status, tc.priority,
                       tc.category_id, cat.name AS category_name, cat.description AS category_description,
                       tc.skip_reason, tc.assumptions, tc.performance_budget, tc.created_at, tc.updated_at
                FROM test_cases tc
                LEFT JOIN test_case_categories cat ON cat.id = tc.category_id
                {where}
                ORDER BY tc.priority DESC, tc.created_at ASC
                """,
                tuple(params),
            ).fetchall()
        return [self._case_with_execution_configs(self._case_from_row(row)) for row in rows]

    def get_case(self, case_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT tc.id, tc.name, tc.framework, tc.suite, tc.description, tc.target_platforms,
                       tc.automation_path, tc.run_filter, tc.map_name, tc.tags, tc.status, tc.priority,
                       tc.category_id, cat.name AS category_name, cat.description AS category_description,
                       tc.skip_reason, tc.assumptions, tc.performance_budget, tc.created_at, tc.updated_at
                FROM test_cases tc
                LEFT JOIN test_case_categories cat ON cat.id = tc.category_id
                WHERE tc.id = ?
                """,
                (case_id,),
            ).fetchone()
        return self._case_with_execution_configs(self._case_from_row(row)) if row else None

    def list_execution_configs(self, case_id: str) -> list[dict] | None:
        if self.get_case(case_id) is None:
            return None
        return self._execution_configs_for_case(case_id)

    def update_execution_config(
        self,
        case_id: str,
        target_platform: str,
        payload: TestCaseExecutionConfigUpdate,
    ) -> dict | None:
        case = self.get_case(case_id)
        if case is None:
            return None
        if target_platform not in case["target_platforms"]:
            raise ValueError(f"Target platform is not enabled for this test case: {target_platform}")
        current = self._execution_config_for_target(case, target_platform)
        updates = payload.model_dump(exclude_unset=True)
        if "name" in updates and updates["name"] is not None:
            current["name"] = self._clean_required_text(updates["name"], "name")
        if "suite_id" in updates and updates["suite_id"] is not None:
            current["suite_id"] = self._clean_required_text(updates["suite_id"], "suite_id")
        for key in ("map_name", "automation_path", "run_filter", "server_address"):
            if key in updates:
                current[key] = self._clean_text(updates[key])
        for key in (
            "client_count",
            "profile_seconds",
            "profile_server",
            "client_random_walk",
            "random_walk_change_seconds",
        ):
            if key in updates:
                current[key] = updates[key]
        if "extra_args" in updates:
            current["extra_args"] = self._normalize_string_list(updates["extra_args"] or [], "extra_args")

        now = self._now()
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT created_at
                FROM test_case_execution_configs
                WHERE case_id = ? AND target_platform = ?
                """,
                (case_id, target_platform),
            ).fetchone()
            conn.execute(
                """
                INSERT OR REPLACE INTO test_case_execution_configs (
                  id, case_id, name, target_platform, suite_id, map_name,
                  automation_path, run_filter, client_count, server_address,
                  profile_seconds, profile_server, client_random_walk,
                  random_walk_change_seconds, extra_args, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    current["id"],
                    case_id,
                    current["name"],
                    target_platform,
                    current["suite_id"],
                    current["map_name"],
                    current["automation_path"],
                    current["run_filter"],
                    current["client_count"],
                    current["server_address"],
                    current["profile_seconds"],
                    int(bool(current["profile_server"])),
                    int(bool(current["client_random_walk"])),
                    current["random_walk_change_seconds"],
                    json.dumps(current["extra_args"], ensure_ascii=False),
                    existing["created_at"] if existing else now,
                    now,
                ),
            )
        return self._execution_config_for_target(case, target_platform)

    def delete_case(self, case_id: str) -> bool:
        case = self.get_case(case_id)
        if case is None:
            return False
        runs = self._runs_for_delete(case_id)
        if any(run["status"] in {"queued", "running"} for run in runs):
            raise ValueError("An active test case run must be canceled before deleting the case.")
        if case["framework"] == "recorded_input":
            recording_path = Path(case["automation_path"]).resolve()
            recording_root = self.recording_service.recording_dir.resolve()
            if recording_path.parent != recording_root or recording_path.suffix.lower() != ".json":
                raise ValueError(f"Recorded-input path is outside the recording directory: {recording_path}")
            self.recording_service.delete_recording(recording_path.stem)
        for run in runs:
            self._delete_run_artifacts(run)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO deleted_seed_test_cases (id, deleted_at) VALUES (?, ?)",
                (case_id, self._now()),
            )
            conn.execute("DELETE FROM performance_samples WHERE run_id IN (SELECT id FROM test_case_runs WHERE case_id = ?)", (case_id,))
            conn.execute("DELETE FROM test_case_runs WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM test_case_execution_configs WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM test_cases WHERE id = ?", (case_id,))
        return True

    def update_case(self, case_id: str, payload: TestCaseUpdate) -> dict | None:
        case = self.get_case(case_id)
        if case is None:
            return None
        payload_category_id = self._clean_text(payload.category_id) if payload.category_id is not None else None
        if payload_category_id is not None:
            self._ensure_category_exists(payload_category_id)
        updates = {
            "name": self._clean_required_text(payload.name if payload.name is not None else case["name"], "name"),
            "framework": self._clean_required_text(payload.framework if payload.framework is not None else case["framework"], "framework"),
            "suite": self._clean_required_text(payload.suite if payload.suite is not None else case["suite"], "suite"),
            "description": self._clean_text(payload.description if payload.description is not None else case["description"]),
            "target_platforms": payload.target_platforms if payload.target_platforms is not None else case["target_platforms"],
            "automation_path": self._clean_text(payload.automation_path if payload.automation_path is not None else case["automation_path"]),
            "run_filter": self._clean_text(payload.run_filter if payload.run_filter is not None else case["run_filter"]),
            "map_name": self._clean_text(payload.map_name if payload.map_name is not None else case["map_name"]),
            "tags": payload.tags if payload.tags is not None else case["tags"],
            "status": self._clean_required_text(payload.status if payload.status is not None else case["status"], "status"),
            "priority": payload.priority if payload.priority is not None else case["priority"],
            "category_id": payload_category_id if payload_category_id is not None else case["category_id"],
            "skip_reason": self._clean_text(payload.skip_reason if payload.skip_reason is not None else case["skip_reason"]),
            "assumptions": payload.assumptions if payload.assumptions is not None else case["assumptions"],
            "performance_budget": (
                payload.performance_budget
                if payload.performance_budget is not None
                else case["performance_budget"]
            ),
        }
        updates["target_platforms"] = self._normalize_string_list(updates["target_platforms"], "target_platforms")
        updates["tags"] = self._normalize_string_list(updates["tags"], "tags")
        updates["assumptions"] = self._normalize_string_list(updates["assumptions"], "assumptions")
        updates["priority"] = self._normalize_priority(updates["priority"])
        updates["performance_budget"] = self._normalize_performance_budget(updates["performance_budget"])
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE test_cases
                SET name = ?, framework = ?, suite = ?, description = ?, target_platforms = ?,
                    automation_path = ?, run_filter = ?, map_name = ?, tags = ?, status = ?,
                    priority = ?, category_id = ?, skip_reason = ?, assumptions = ?,
                    performance_budget = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    updates["name"],
                    updates["framework"],
                    updates["suite"],
                    updates["description"],
                    json.dumps(updates["target_platforms"], ensure_ascii=False),
                    updates["automation_path"],
                    updates["run_filter"],
                    updates["map_name"],
                    json.dumps(updates["tags"], ensure_ascii=False),
                    updates["status"],
                    updates["priority"],
                    updates["category_id"],
                    updates["skip_reason"],
                    json.dumps(updates["assumptions"], ensure_ascii=False),
                    json.dumps(updates["performance_budget"], ensure_ascii=False),
                    self._now(),
                    case_id,
                ),
            )
            self._sync_execution_configs(conn, {**case, **updates, "id": case_id}, self._now(), insert_only=True)
            if updates["target_platforms"]:
                placeholders = ", ".join("?" for _ in updates["target_platforms"])
                conn.execute(
                    f"""
                    DELETE FROM test_case_execution_configs
                    WHERE case_id = ? AND target_platform NOT IN ({placeholders})
                    """,
                    (case_id, *updates["target_platforms"]),
                )
            else:
                conn.execute("DELETE FROM test_case_execution_configs WHERE case_id = ?", (case_id,))
        return self.get_case(case_id)

    def create_recorded_case(self, name: str, recording_path: str, map_name: str, description: str) -> dict:
        now = self._now()
        case_id = self.recording_service.case_id(Path(recording_path).stem)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO test_cases (
                  id, name, framework, suite, description, target_platforms,
                  automation_path, run_filter, map_name, tags, status, priority,
                  category_id, skip_reason, assumptions, performance_budget,
                  created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    name,
                    "recorded_input",
                    "Recorder",
                    description,
                    json.dumps(["windows", "android"], ensure_ascii=False),
                    recording_path,
                    "recorded_input",
                    map_name,
                    json.dumps(["recorded", "windows", "android"], ensure_ascii=False),
                    "ready",
                    60,
                    "recorded",
                    "",
                    json.dumps([], ensure_ascii=False),
                    json.dumps(default_performance_budget(), ensure_ascii=False),
                    now,
                    now,
                ),
            )
            case_for_config = {
                "id": case_id,
                "name": name,
                "target_platforms": ["windows", "android"],
                "map_name": map_name,
                "automation_path": recording_path,
                "run_filter": "recorded_input",
            }
            self._sync_execution_configs(conn, case_for_config, now)
        case = self.get_case(case_id)
        assert case is not None
        return case

    def create_case(self, payload: TestCaseCreate, replace: bool = False) -> dict:
        category_id = self._clean_required_text(payload.category_id, "category_id")
        self._ensure_category_exists(category_id)
        values = self._case_create_values(payload)
        values["category_id"] = category_id
        now = self._now()
        sql = "INSERT OR REPLACE" if replace else "INSERT"
        with self._connect() as conn:
            conn.execute(
                f"""
                {sql} INTO test_cases (
                  id, name, framework, suite, description, target_platforms,
                  automation_path, run_filter, map_name, tags, status, priority,
                  category_id, skip_reason, assumptions, performance_budget,
                  created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    values["id"],
                    values["name"],
                    values["framework"],
                    values["suite"],
                    values["description"],
                    json.dumps(values["target_platforms"], ensure_ascii=False),
                    values["automation_path"],
                    values["run_filter"],
                    values["map_name"],
                    json.dumps(values["tags"], ensure_ascii=False),
                    values["status"],
                    values["priority"],
                    values["category_id"],
                    values["skip_reason"],
                    json.dumps(values["assumptions"], ensure_ascii=False),
                    json.dumps(values["performance_budget"], ensure_ascii=False),
                    now,
                    now,
                ),
            )
            self._sync_execution_configs(conn, values, now)
            if values["target_platforms"]:
                placeholders = ", ".join("?" for _ in values["target_platforms"])
                conn.execute(
                    f"""
                    DELETE FROM test_case_execution_configs
                    WHERE case_id = ? AND target_platform NOT IN ({placeholders})
                    """,
                    (values["id"], *values["target_platforms"]),
                )
            else:
                conn.execute("DELETE FROM test_case_execution_configs WHERE case_id = ?", (values["id"],))
        case = self.get_case(values["id"])
        assert case is not None
        return case

    def run_case(
        self,
        case_id: str,
        payload: TestCaseRunCreate,
        *,
        connection: DatabaseConnection | None = None,
    ) -> dict:
        case = self.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        return self._start_case_run(case, payload, connection=connection)

    def run_cqtest_group(
        self,
        items: list[dict],
        payload: TestCaseRunCreate,
        context: ExecutionContext | None = None,
    ) -> list[dict]:
        """Run compatible Windows CQTests in one Gauntlet Editor/client session.

        Gauntlet and the Automation Controller own the shared process lifetime. Each
        catalog case still gets an independent run row, report verdict, trace and
        performance summary.
        """
        if len(items) < 2:
            raise ValueError("A shared CQTest session requires at least two test cases")
        if payload.target_platform != "windows_client":
            raise ValueError("Shared CQTest sessions currently support Windows client only")
        if not self.automation_service:
            raise RuntimeError("Gauntlet automation service is not configured.")

        prepared: list[tuple[dict, dict, str]] = []
        now = self._now()
        for item in items:
            case = self.get_case(str(item["case_id"]))
            if case is None:
                raise KeyError(item["case_id"])
            if case["status"] != "ready" or case["framework"] != "cqtest":
                raise ValueError(f"Case is not a runnable CQTest: {case['id']}")
            execution_config = dict(item.get("execution_config") or {})
            test_path = str(
                execution_config.get("automation_path")
                or item.get("automation_path")
                or execution_config.get("run_filter")
                or item.get("run_filter")
                or case.get("automation_path")
                or case.get("run_filter")
            ).strip()
            if not test_path:
                raise ValueError(f"CQTest has no automation path: {case['id']}")
            run_id = str(uuid.uuid4())
            self._insert_run(
                {
                    "id": run_id,
                    "case_id": case["id"],
                    "case_name": case["name"],
                    "device_id": payload.device_id,
                    "target_platform": payload.target_platform,
                    "package_name": payload.package_name,
                    "status": "running",
                    "started_at": now,
                    "finished_at": None,
                    "result_summary": "CQTest is running in a shared Gauntlet session.",
                    "log_excerpt": "",
                    "performance_summary": json.dumps(
                        {
                            "tool": payload.performance_tool,
                            "assumptions": case.get("assumptions", []),
                            "performance_budget": case.get(
                                "performance_budget", default_performance_budget()
                            ),
                            "execution_config": execution_config,
                            "shared_session": True,
                        },
                        ensure_ascii=False,
                    ),
                }
            )
            prepared.append((case, execution_config, run_id))

        first_config = prepared[0][1]
        combined_filter = "+".join(
            str(
                config.get("automation_path")
                or item.get("automation_path")
                or config.get("run_filter")
                or item.get("run_filter")
            ).strip()
            for item, (_case, config, _run_id) in zip(items, prepared)
        )
        shared_run: dict | None = None
        try:
            shared_run = self.automation_service.run_target_automation(
                target_platform=payload.target_platform,
                device_id=payload.device_id,
                run_test=combined_filter,
                map_name=str(first_config.get("map_name") or items[0].get("map_name") or self.config.default_map),
                performance_tool=payload.performance_tool,
                client_count=first_config.get("client_count"),
                server_address=first_config.get("server_address") or None,
                profile_seconds=first_config.get("profile_seconds"),
                profile_server=first_config.get("profile_server"),
                client_random_walk=first_config.get("client_random_walk"),
                random_walk_change_seconds=first_config.get("random_walk_change_seconds"),
                extra_args=first_config.get("extra_args") or None,
                build_path=payload.build_path,
                context=context,
                suite_id=str(first_config.get("suite_id") or "automation_platform_cqtest"),
            )
            report_tests = self._shared_report_tests(shared_run)
            trace_map = self._shared_trace_map(shared_run)
            artifacts_base = self._gauntlet_run_artifacts(shared_run, payload)
            output_tail = shared_run.get("output_tail") or []
            excerpt = "\n".join(output_tail[-40:])
            for item, (case, _config, run_id) in zip(items, prepared):
                expected = str(item.get("automation_path") or item.get("run_filter") or "")
                report_test = self._match_shared_entry(report_tests, expected)
                report_state = str((report_test or {}).get("state") or "NotRun")
                status: CaseRunStatus = (
                    "passed" if report_state.lower() in {"success", "successwithwarnings"} else "failed"
                )
                trace_file = self._match_shared_trace(trace_map, expected)
                artifacts = dict(artifacts_base)
                artifacts["trace_files"] = [trace_file] if trace_file else []
                artifacts["shared_automation_run_id"] = shared_run.get("id", "")
                samples: list[PerformanceSample] = []
                if payload.performance_tool == "unreal_insights" and trace_file:
                    samples = self.performance.samples_from_unreal_traces(
                        payload.target_platform,
                        [trace_file],
                        engine_root=self.config.engine_root,
                        export_root=self.config.project_root / "Saved" / "TraceExports",
                    )
                duration = (report_test or {}).get("duration")
                summary = (
                    f"Shared Gauntlet session {shared_run.get('id', '')}; "
                    f"state={report_state}; duration={duration if duration is not None else 'unknown'}s; "
                    f"RunTest={expected}"
                )
                self._finish_run(
                    run_id,
                    status,
                    summary,
                    excerpt,
                    samples,
                    performance_tool=payload.performance_tool,
                    artifact_summary=artifacts,
                )
        except BaseException as exc:
            for _case, _config, run_id in prepared:
                current = self.get_run(run_id)
                if current and current["status"] in {"queued", "running"}:
                    self._finish_run(
                        run_id,
                        "canceled" if isinstance(exc, ExecutionCancelled) else "failed",
                        "Shared CQTest session was canceled." if isinstance(exc, ExecutionCancelled) else str(exc),
                        "",
                        [],
                        performance_tool=payload.performance_tool,
                        artifact_summary={"platform": payload.target_platform},
                    )
            raise
        return [self.get_run(run_id) for _case, _config, run_id in prepared]

    @staticmethod
    def _shared_report_tests(run: dict) -> list[dict]:
        report_file = Path(str(run.get("report_path") or "")) / "TestReport" / "index.json"
        if not report_file.is_file():
            return []
        try:
            data = json.loads(report_file.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return []
        return [entry for entry in data.get("tests", []) if isinstance(entry, dict)]

    @staticmethod
    def _shared_trace_map(run: dict) -> dict[str, str]:
        manifest = Path(str(run.get("trace_store_path") or "")) / "trace_manifest.jsonl"
        result: dict[str, str] = {}
        if manifest.is_file():
            for line in manifest.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                test_name = str(entry.get("test_name") or "")
                trace_file = str(entry.get("trace_file") or "")
                if test_name and trace_file and Path(trace_file).is_file():
                    result[TestCatalogService._normalize_test_name(test_name)] = trace_file
        return result

    @staticmethod
    def _normalize_test_name(value: str) -> str:
        return re.sub(r"\s+", "", value).replace("\\", "/").lower()

    @classmethod
    def _match_shared_entry(cls, entries: list[dict], expected: str) -> dict | None:
        normalized = cls._normalize_test_name(expected)
        for entry in entries:
            if cls._normalize_test_name(str(entry.get("fullTestPath") or "")) == normalized:
                return entry
        leaf = normalized.rsplit(".", 1)[-1]
        return next(
            (
                entry
                for entry in entries
                if cls._normalize_test_name(str(entry.get("fullTestPath") or "")).rsplit(".", 1)[-1]
                == leaf
            ),
            None,
        )

    @classmethod
    def _match_shared_trace(cls, trace_map: dict[str, str], expected: str) -> str:
        normalized = cls._normalize_test_name(expected)
        if normalized in trace_map:
            return trace_map[normalized]
        leaf = normalized.rsplit(".", 1)[-1]
        return next((path for name, path in trace_map.items() if name.rsplit(".", 1)[-1] == leaf), "")

    def run_case_matrix(self, case_id: str, payload: TestCaseMatrixRunCreate) -> dict:
        case = self.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        target_platforms = payload.target_platforms or case["target_platforms"] or ["android"]
        device_ids = payload.device_ids or ["demo-device-001"]
        is_minimal_world = self._is_minimal_world_case(case)
        map_names = [""] if is_minimal_world else (payload.map_names or [case["map_name"]])
        runs = []
        for target_platform in target_platforms:
            selected_devices = device_ids if target_platform == "android" else [self._device_id_for_platform(target_platform, "")]
            for device_id in selected_devices:
                for map_name in map_names:
                    matrix_case = dict(case)
                    matrix_case["_map_override"] = map_name
                    runs.append(
                        self._start_case_run(
                            matrix_case,
                            TestCaseRunCreate(
                                device_id=device_id,
                                target_platform=target_platform,
                                package_name=payload.package_name,
                                performance_tool="none" if is_minimal_world else payload.performance_tool,
                                install_policy=payload.install_policy,
                                execution_mode=payload.execution_mode,
                            ),
                        )
                    )
        return {
            "count": len(runs),
            "matrix": {
                "case_id": case_id,
                "target_platforms": target_platforms,
                "device_ids": device_ids,
                "map_names": map_names,
            },
            "runs": runs,
        }

    def _start_case_run(
        self,
        case: dict,
        payload: TestCaseRunCreate,
        *,
        connection: DatabaseConnection | None = None,
    ) -> dict:
        if case["status"] != "ready":
            raise ValueError(f"Test case is not ready to run: {case['id']} status={case['status']}")

        is_minimal_world = self._is_minimal_world_case(case)
        if is_minimal_world and payload.target_platform not in {"windows", "windows_client"}:
            raise ValueError("MinimalWorld Editor CQTest only supports the local Windows Editor")
        selected_device_id = payload.device_id
        if (
            payload.target_platform == "android"
            and self.node_registry is not None
            and (payload.device_id == "auto" or payload.device_selector)
        ):
            selected_device_id = self.node_registry.select_device(payload.device_selector)["id"]
        payload = TestCaseRunCreate(
            device_id=self._device_id_for_platform(payload.target_platform, selected_device_id),
            device_selector=payload.device_selector,
            target_platform=payload.target_platform,
            package_name=payload.package_name,
            performance_tool="none" if is_minimal_world else payload.performance_tool,
            install_policy=payload.install_policy if payload.target_platform == "android" else "never",
            execution_mode=payload.execution_mode,
            assumption_failure_reason=payload.assumption_failure_reason,
            build_path=payload.build_path,
            lease_owner=payload.lease_owner,
            scene_layer_experiment=payload.scene_layer_experiment,
        )
        if payload.scene_layer_experiment:
            if case["framework"] != "recorded_input" or payload.target_platform != "windows_client":
                raise ValueError("Scene Layer runs require a recorded-input case on Windows Client")
            if not str(payload.scene_layer_experiment.get("matrix_id") or "").strip():
                raise ValueError("Scene Layer runs require scene_layer_experiment.matrix_id")
            if not str(payload.scene_layer_experiment.get("variant") or "").strip():
                raise ValueError("Scene Layer runs require scene_layer_experiment.variant")
        android_device = None
        if payload.target_platform == "android":
            android_device = self.get_android_device(payload.device_id)
            if case["framework"] == "recorded_input" and (
                android_device is None
                or android_device.source != "adb"
                or android_device.state != "device"
            ):
                raise ValueError(
                    "Recorded Android replay requires an online real ADB device; "
                    f"received device_id={payload.device_id}."
                )
        self._assert_device_lease(payload)
        skip_reason = (payload.assumption_failure_reason or case.get("skip_reason") or "").strip()
        if skip_reason:
            return self._create_skipped_case_run(
                case,
                payload,
                skip_reason,
                assumption_failed=bool(payload.assumption_failure_reason),
                connection=connection,
            )

        if payload.target_platform == "android":
            if (
                android_device
                and android_device.state == "device"
                and self._device_is_local(payload.device_id)
            ):
                host_address = self.recording_service._android_server_address(payload.device_id)
                host_port = 7777 if case["framework"] == "recorded_input" else 6666
                try:
                    self.recording_service._assert_android_can_reach_server(
                        payload.device_id, host_address, port=host_port
                    )
                except RuntimeError as exc:
                    raise ValueError(str(exc)) from exc

        execution_config = self._execution_config_for_target(case, payload.target_platform)
        if case.get("_map_override") and not is_minimal_world:
            execution_config = {**execution_config, "map_name": case["_map_override"]}
        case = {
            **case,
            "map_name": execution_config["map_name"],
            "automation_path": execution_config["automation_path"],
            "run_filter": execution_config["run_filter"],
            "execution_config": execution_config,
        }
        run_id = str(uuid.uuid4())
        now = self._now()
        self._insert_run(
            {
                "id": run_id,
                "case_id": case["id"],
                "case_name": case["name"],
                "device_id": payload.device_id,
                "target_platform": payload.target_platform,
                "package_name": payload.package_name,
                "status": "queued" if self.job_queue else "running",
                "started_at": now,
                "finished_at": None,
                "result_summary": (
                    f"Automation test is queued for {case['map_name'] or 'MinimalWorld Editor context'}."
                    if self.job_queue
                    else f"Automation test is running in {case['map_name'] or 'MinimalWorld Editor context'}."
                ),
                "log_excerpt": "",
                "performance_summary": json.dumps(
                    {
                        "tool": payload.performance_tool,
                        "assumptions": case.get("assumptions", []),
                        "performance_budget": case.get("performance_budget", default_performance_budget()),
                        "execution_config": execution_config,
                        "scene_layer_experiment": payload.scene_layer_experiment,
                    },
                    ensure_ascii=False,
                ),
            },
            connection=connection,
        )

        if self.job_queue:
            self.job_queue.enqueue(
                "test_case_run",
                {
                    "run_id": run_id,
                    "case": case,
                    "request": payload.model_dump(),
                },
                job_key=f"test-case-run:{run_id}",
                target_platform=payload.target_platform,
                target_id=payload.device_id,
                connection=connection,
            )
        else:
            threading.Thread(
                target=self._execute_case_run,
                args=(run_id, case, payload),
                daemon=True,
            ).start()
        if connection is not None:
            row = connection.execute(
                "SELECT * FROM test_case_runs WHERE id = ?", (run_id,)
            ).fetchone()
            run = (
                self._standardize_run_performance_summary(self._run_from_row(row))
                if row is not None
                else None
            )
        else:
            run = self.get_run(run_id)
        assert run is not None
        return run

    def get_android_device(self, device_id: str) -> AndroidDevice | None:
        if self.node_registry is not None:
            registered = self.node_registry.get_device(device_id)
            if registered is not None:
                state = registered["state"]
                if (
                    state == "device"
                    and (
                        not registered["schedulable"]
                        or registered["health_status"] != "healthy"
                    )
                ):
                    state = registered["health_status"]
                return AndroidDevice(
                    id=registered["id"],
                    model=registered["model"],
                    android_version=registered["android_version"],
                    state=state,
                    source=registered["source"],
                )
        return next(
            (device for device in self.adb_service.list_devices() if device.id == device_id),
            None,
        )

    def _device_is_local(self, device_id: str) -> bool:
        if self.node_registry is None:
            return True
        registered = self.node_registry.get_device(device_id)
        if registered is None or not registered.get("owner_node_id"):
            return True
        return registered["owner_node_id"] == self.node_registry.default_node_id()

    def _create_skipped_case_run(
        self,
        case: dict,
        payload: TestCaseRunCreate,
        skip_reason: str,
        assumption_failed: bool,
        *,
        connection: DatabaseConnection | None = None,
    ) -> dict:
        run_id = str(uuid.uuid4())
        now = self._now()
        self._insert_run(
            {
                "id": run_id,
                "case_id": case["id"],
                "case_name": case["name"],
                "device_id": payload.device_id,
                "target_platform": payload.target_platform,
                "package_name": payload.package_name,
                "status": "skipped",
                "started_at": now,
                "finished_at": now,
                "result_summary": f"Skipped: {skip_reason}",
                "log_excerpt": "",
                "performance_summary": json.dumps(
                    {
                        "tool": payload.performance_tool,
                        "skip_reason": skip_reason,
                        "assumption_failed": assumption_failed,
                        "assumptions": case.get("assumptions", []),
                        "performance_budget": case.get("performance_budget", default_performance_budget()),
                    },
                    ensure_ascii=False,
                ),
            },
            connection=connection,
        )
        if connection is not None:
            row = connection.execute(
                "SELECT * FROM test_case_runs WHERE id = ?", (run_id,)
            ).fetchone()
            run = (
                self._standardize_run_performance_summary(self._run_from_row(row))
                if row is not None
                else None
            )
        else:
            run = self.get_run(run_id)
        assert run is not None
        return run

    def summary(self) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                  COUNT(*) AS total,
                  SUM(CASE WHEN status = 'passed' THEN 1 ELSE 0 END) AS passed,
                  SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                  SUM(CASE WHEN status = 'queued' THEN 1 ELSE 0 END) AS queued,
                  SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running,
                  SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped,
                  SUM(CASE WHEN status = 'canceled' THEN 1 ELSE 0 END) AS canceled
                FROM test_case_runs
                """
            ).fetchone()
        total = int(row["total"] or 0)
        passed = int(row["passed"] or 0)
        failed = int(row["failed"] or 0)
        queued = int(row["queued"] or 0)
        running = int(row["running"] or 0)
        skipped = int(row["skipped"] or 0)
        canceled = int(row["canceled"] or 0)
        return {
            "total": total,
            "passed": passed,
            "failed": failed,
            "queued": queued,
            "running": running,
            "skipped": skipped,
            "canceled": canceled,
            "pass_rate": round((passed / total) * 100, 2) if total else 0,
        }

    def execute_case_job(self, job_payload: dict, context: ExecutionContext) -> dict:
        run_id = job_payload["run_id"]
        payload = TestCaseRunCreate.model_validate(job_payload["request"])
        case = job_payload["case"]
        execution_config = case.get("execution_config") or {}
        run_context = (
            "MinimalWorld Editor context"
            if execution_config.get("suite_id") == "automation_platform_minimal_cqtest"
            else case.get("map_name") or "default map"
        )
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE test_case_runs
                SET status = 'running', result_summary = ?
                WHERE id = ?
                """,
                (f"Automation test is running in {run_context}.", run_id),
            )
        run = self._execute_case_run(run_id, case, payload, context)
        if run["status"] != "passed":
            raise RuntimeError(f"Test case run did not pass: {run_id} status={run['status']}")
        return {"run_id": run_id, "status": run["status"]}

    def mark_run_canceled(self, run_id: str) -> None:
        with self._connect() as conn:
            updated = conn.execute(
                """
                UPDATE test_case_runs
                SET status = 'canceled', finished_at = ?, result_summary = 'Test case run was canceled.'
                WHERE id = ? AND status IN ('queued', 'running')
                """,
                (self._now(), run_id),
            )
            if updated.rowcount == 1 and self.terminal_result_sink is not None:
                self.terminal_result_sink.capture_catalog_result(
                    conn,
                    run_id=run_id,
                    status="canceled",
                    result_summary="Test case run was canceled.",
                    log_excerpt="",
                    performance_summary={},
                )

    def _execute_case_run(
        self,
        run_id: str,
        case: dict,
        payload: TestCaseRunCreate,
        context: ExecutionContext | None = None,
    ) -> dict:
        artifact_summary: dict = {"platform": payload.target_platform}
        if payload.scene_layer_experiment:
            artifact_summary["scene_layer_experiment"] = payload.scene_layer_experiment
        cancellation: ExecutionCancelled | None = None
        screen_mirror_detail = ""
        try:
            if context:
                context.raise_if_cancelled()
            if payload.target_platform == "android":
                screen_mirror_detail = self.adb_service.ensure_screen_mirror(payload.device_id)
            if case["framework"] == "recorded_input":
                summary, logs, performance_samples = self._run_recorded_case(run_id, case, payload)
                if context:
                    context.raise_if_cancelled()
                status: CaseRunStatus = "passed"
                excerpt = "\n".join(logs[-40:])
                artifact_summary.update(self._local_run_artifacts(payload))
            else:
                launch = AutomationTestLaunch(
                    map_name=case["map_name"],
                    automation_path=case["automation_path"],
                    run_filter=case["run_filter"],
                )
                status, launch_detail, wait_detail, logs, performance_samples, artifact_summary = self._run_gauntlet_case(
                    payload,
                    launch,
                    case.get("execution_config") or {},
                    context,
                )
                summary = f"{launch_detail}; {wait_detail}"
                excerpt = "\n".join(logs[-40:])
        except ExecutionCancelled as exc:
            cancellation = exc
            status = "canceled"
            summary = "Test case run was canceled."
            logs = []
            excerpt = ""
            performance_samples = []
            if payload.target_platform == "android":
                try:
                    self.adb_service.force_stop_app(payload.device_id, payload.package_name)
                except Exception as cleanup_error:
                    summary = f"{summary} Android cleanup warning: {cleanup_error}"
        except Exception as exc:
            if case["framework"] == "recorded_input":
                self.recording_service.fail_evidence(
                    run_id,
                    payload.target_platform,
                    payload.device_id,
                    payload.package_name,
                    exc,
                )
            if payload.target_platform == "android":
                logs = self.adb_service.collect_unreal_log(
                    payload.device_id,
                    payload.package_name,
                    project_name=self.config.name,
                    lines=80,
                )
                failure_artifacts = self._collect_android_failure_evidence(run_id, payload, exc)
                artifact_summary.update(failure_artifacts)
            else:
                logs = self._tail_file(
                    self.config.project_root / "Saved" / "Logs" / f"{self.config.name}.log",
                    80,
                )
            status = "failed"
            summary = str(exc)
            excerpt = "\n".join(logs[-40:])
            performance_samples = self._capture_performance(payload)
            artifact_summary.update(self._local_run_artifacts(payload))

        if payload.target_platform == "android" and screen_mirror_detail:
            artifact_summary["screen_mirror_close"] = self.adb_service.close_screen_mirror(payload.device_id)
        if screen_mirror_detail:
            artifact_summary["screen_mirror"] = screen_mirror_detail
        replay_evidence_dir = self.artifact_root / "replay_runs" / run_id
        if replay_evidence_dir.exists():
            action_trace = replay_evidence_dir / "trace" / "action_window.utrace"
            artifact_summary["replay_evidence"] = {
                "directory": str(replay_evidence_dir),
                "plan": str(replay_evidence_dir / "plan.json"),
                "timeline": str(replay_evidence_dir / "actual_timeline.json"),
                "result": str(replay_evidence_dir / "result.json"),
                "screenshot": str(replay_evidence_dir / "final.png") if (replay_evidence_dir / "final.png").exists() else "",
            }
            if action_trace.is_file() and action_trace.stat().st_size > 0:
                artifact_summary["trace_files"] = [str(action_trace)]
            visual_submissions = self._submit_visual_checkpoints(run_id, case, payload, replay_evidence_dir)
            if visual_submissions:
                artifact_summary["visual_inspections"] = visual_submissions

        self._finish_run(
            run_id,
            status,
            summary,
            excerpt,
            performance_samples,
            performance_tool=payload.performance_tool,
            artifact_summary=artifact_summary,
        )
        run = self.get_run(run_id)
        assert run is not None
        if cancellation:
            raise cancellation
        return run

    def _collect_android_failure_evidence(
        self, run_id: str, payload: TestCaseRunCreate, error: Exception
    ) -> dict:
        root = self.artifact_root / "failure_evidence" / run_id
        root.mkdir(parents=True, exist_ok=True)
        try:
            logcat = self.adb_service.collect_logcat(payload.device_id, 1000)
        except Exception as collection_error:
            logcat = [f"logcat collection failed: {collection_error}"]
        try:
            unreal = self.adb_service.collect_unreal_log(
                payload.device_id, payload.package_name, project_name=self.config.name, lines=500
            )
        except Exception as collection_error:
            unreal = [f"Unreal log collection failed: {collection_error}"]
        diagnostics = ""
        startup_diagnostics = getattr(self.adb_service, "startup_diagnostics", None)
        if callable(startup_diagnostics):
            try:
                diagnostics = startup_diagnostics(payload.device_id, payload.package_name, self.config.name)
            except Exception as diagnostic_error:
                diagnostics = str(diagnostic_error)
        logcat_path = root / "logcat.txt"
        unreal_path = root / "unreal.log"
        summary_path = root / "failure.json"
        logcat_path.write_text("\n".join(logcat), encoding="utf-8", errors="replace")
        unreal_path.write_text("\n".join(unreal), encoding="utf-8", errors="replace")
        summary_path.write_text(
            json.dumps(
                {
                    "error": str(error),
                    "device_id": payload.device_id,
                    "package_name": payload.package_name,
                    "startup_diagnostics": diagnostics,
                    "collected_at": self._now(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        screenshot = root / "final.png"
        try:
            self.adb_service.capture_screenshot(payload.device_id, screenshot)
        except Exception:
            pass
        return {
            "failure_evidence_dir": str(root),
            "raw_log_path": str(unreal_path),
            "raw_log_paths": [str(unreal_path), str(logcat_path)],
            "failure_summary_path": str(summary_path),
            "failure_screenshot": str(screenshot) if screenshot.exists() else "",
        }

    def list_runs(self, page: int = 1, page_size: int = 20, case_id: str | None = None) -> dict:
        page = max(1, page)
        page_size = max(1, min(page_size, 100))
        offset = (page - 1) * page_size
        where = "WHERE case_id = ?" if case_id else ""
        params: tuple = (case_id,) if case_id else ()
        with self._connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) AS total FROM test_case_runs {where}",
                params,
            ).fetchone()["total"]
            rows = conn.execute(
                f"""
                SELECT id, case_id, case_name, device_id, target_platform, package_name,
                       status, started_at, finished_at, result_summary, log_excerpt,
                       performance_summary
                FROM test_case_runs
                {where}
                ORDER BY started_at DESC
                LIMIT ? OFFSET ?
                """,
                (*params, page_size, offset),
            ).fetchall()
        items = [self._standardize_run_performance_summary(self._run_from_row(row)) for row in rows]
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        }

    def get_run(self, run_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, case_id, case_name, device_id, target_platform, package_name,
                       status, started_at, finished_at, result_summary, log_excerpt,
                       performance_summary
                FROM test_case_runs
                WHERE id = ?
                """,
                (run_id,),
            ).fetchone()
        return self._standardize_run_performance_summary(self._run_from_row(row)) if row else None

    def junit_report(self, case_id: str | None = None) -> str:
        runs = self.list_runs(page=1, page_size=100, case_id=case_id)["items"]
        return self._junit_document(runs)

    def junit_report_for_run(self, run_id: str) -> str | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        return self._junit_document([run])

    def run_report(self, run_id: str) -> dict | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        artifacts = self._run_report_artifacts(run)
        return {
            "run": run,
            "diagnosis": run.get("diagnosis") or self._diagnose_run(run),
            "junit": {
                "download_url": f"/api/test-case-runs/{run_id}/junit.xml",
                "xml": self._junit_document([run]),
            },
            "logcat": {
                "excerpt": run.get("log_excerpt", ""),
                "raw_log_paths": artifacts["raw_log_paths"],
                "tail": self._tail_artifact_logs(artifacts["raw_log_paths"], 120),
            },
            "performance_csv": {
                "paths": artifacts["csv_paths"],
                "perf_report_paths": artifacts["perf_report_paths"],
                "metrics": (run.get("performance_summary") or {}).get("metrics", {}),
            },
            "unreal_insights": {
                "trace_paths": artifacts["trace_paths"],
                "trace_export_dir": (run.get("performance_summary") or {}).get("trace_export_dir", ""),
                "trace_analysis_source": (run.get("performance_summary") or {}).get("trace_analysis_source", ""),
                "metrics": self._insights_metrics(run),
            },
            "gauntlet": {
                "report_path": artifacts["gauntlet_report_path"],
                "report_dir": artifacts["gauntlet_report_dir"],
                "upload_dir": artifacts["upload_dir"],
            },
            "replay_evidence": artifacts["replay_evidence"],
            "failure_evidence": artifacts["failure_evidence"],
            "visual": ({
                "summary": self.visual_inspection_service.run_summary(run_id),
                "results": self.visual_inspection_service.list(run_id=run_id, page_size=100)["items"],
            } if self.visual_inspection_service is not None else {
                "summary": {"run_id": run_id, "total": 0, "applicable": 0, "pending": 0},
                "results": [],
            }),
        }

    def _submit_visual_checkpoints(
        self,
        run_id: str,
        case: dict,
        payload: TestCaseRunCreate,
        replay_evidence_dir: Path,
    ) -> list[dict[str, Any]]:
        if self.visual_inspection_service is None or case.get("framework") != "recorded_input":
            return []
        try:
            recording = self.recording_service.get_recording(Path(case["automation_path"]).stem)
            if not recording:
                recording = self.recording_service._load_recording(case["automation_path"])
            timeline = json.loads((replay_evidence_dir / "actual_timeline.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return []
        contracts = {
            str(action.get("name")): action.get("visual_inspection")
            for action in recording.get("actions", [])
            if action.get("type") == "checkpoint" and action.get("visual_inspection")
        }
        if not contracts:
            return []
        submitted: list[dict[str, Any]] = []
        for event in timeline.get("events", []):
            contract = contracts.get(str(event.get("name") or ""))
            screenshot = str(event.get("screenshot") or "")
            if not isinstance(contract, dict) or not contract.get("enabled", True) or not screenshot:
                continue
            try:
                artifact_id = self.visual_inspection_service.artifacts.key_for(Path(screenshot))
                with Image.open(screenshot) as captured_image:
                    captured_width, captured_height = captured_image.size
                condition = str(event.get("condition") or "")
                scene_ready = bool(contract.get("scene_ready_verified")) or condition in {
                    "scene_ready", "map_loaded", "assert_map_loaded", "game_ready"
                }
                metadata = ScreenshotMetadata(
                    platform="android" if payload.target_platform == "android" else "windows_client",
                    device=payload.device_id,
                    map_name=str(case.get("map_name") or recording.get("map_name") or ""),
                    camera=str(contract.get("camera") or ""),
                    quality=str(contract.get("quality") or ""),
                    rhi=str(contract.get("rhi") or ""),
                    width=captured_width,
                    height=captured_height,
                    orientation="landscape" if captured_width > captured_height else (
                        "portrait" if captured_height > captured_width else "unknown"
                    ),
                    language=str(contract.get("language") or ""),
                    ui_scale=float(contract.get("ui_scale") or 1.0),
                    scene_version=str(contract.get("scene_version") or ""),
                    game_state={"condition": condition, "observed": event.get("last_observed")},
                    capture_source="game",
                    foreground_verified=event.get("screenshot_status") == "captured",
                    scene_ready_verified=scene_ready,
                    stability_verified=bool((event.get("visual_stability") or {}).get("verified")),
                    captured_at=str(event.get("recorded_at") or ""),
                )
                result = self.visual_inspection_service.submit(
                    InspectionCreate(
                        run_id=run_id,
                        attempt_id=run_id,
                        case_id=str(case["id"]),
                        checkpoint_id=str(event.get("name") or f"checkpoint-{event.get('checkpoint_index', 0)}"),
                        source_artifact_id=artifact_id,
                        required=bool(contract.get("required")),
                        detector=str(contract.get("detector") or "rules_and_baseline"),
                        roi=contract.get("roi"),
                        metadata=metadata,
                        policy=VisualPolicy.model_validate(contract.get("policy") or {}),
                        model_version=str(contract.get("model_version") or ""),
                    ),
                    background=True,
                )
                submitted.append({"id": result["id"], "checkpoint_id": result["checkpoint_id"], "status": result["status"]})
            except (OSError, ValueError):
                # The timeline already preserves screenshot errors. An invalid
                # visual contract must not rewrite the functional run result.
                continue
        return submitted

    def diagnose_performance_run(self, run_id: str, target_fps: float | None = None) -> dict | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        test_case = self.get_case(str(run.get("case_id") or ""))
        configured_target = ((test_case or {}).get("performance_budget") or {}).get("target_fps")
        diagnosis = self.performance_diagnosis.analyze(run, target_fps or configured_target or 60.0)
        diagnosis["run_status"] = run.get("status")
        diagnosis["started_at"] = run.get("started_at")
        diagnosis["finished_at"] = run.get("finished_at")
        return diagnosis

    def list_performance_diagnoses(self, limit: int = 30, target_fps: float | None = None) -> list[dict]:
        scan_size = max(1, min(max(limit * 4, limit), 100))
        runs = self.list_runs(page=1, page_size=scan_size)["items"]
        results = []
        for run in runs:
            summary = run.get("performance_summary") or {}
            metrics = summary.get("metrics") or {}
            if not metrics and not summary.get("sample_count"):
                continue
            test_case = self.get_case(str(run.get("case_id") or ""))
            configured_target = ((test_case or {}).get("performance_budget") or {}).get("target_fps")
            diagnosis = self.performance_diagnosis.analyze(run, target_fps or configured_target or 60.0)
            if diagnosis["status"] == "insufficient_data":
                continue
            diagnosis["run_status"] = run.get("status")
            diagnosis["started_at"] = run.get("started_at")
            diagnosis["finished_at"] = run.get("finished_at")
            results.append(diagnosis)
            if len(results) >= limit:
                break
        return results

    def _junit_document(self, runs: list[dict]) -> str:
        timestamp = self._now()
        failures = sum(1 for run in runs if run["status"] == "failed")
        skipped = sum(1 for run in runs if run["status"] == "skipped")
        errors = sum(1 for run in runs if run["status"] in {"queued", "running", "canceled"})
        total_time = sum(self._run_duration_seconds(run) for run in runs)
        cases_xml = "\n".join(self._junit_testcase(run) for run in runs)
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuite name="Android and Windows Unreal Game Test Platform" tests="{len(runs)}" '
            f'failures="{failures}" skipped="{skipped}" errors="{errors}" '
            f'time="{total_time:.3f}" timestamp="{xml_escape(timestamp)}">\n'
            f"{cases_xml}\n"
            "</testsuite>\n"
        )

    def delete_run(self, run_id: str, delete_artifacts: bool = True) -> bool:
        run = self.get_run(run_id)
        if run is None:
            return False
        if run["status"] in {"queued", "running"}:
            raise ValueError("An active test case run must be canceled before it can be deleted.")
        if delete_artifacts:
            self._delete_run_artifacts(run)
        with self._connect() as conn:
            conn.execute("DELETE FROM performance_samples WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM test_case_runs WHERE id = ?", (run_id,))
        return True

    def _runs_for_delete(self, case_id: str) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, case_id, case_name, device_id, target_platform, package_name,
                       status, started_at, finished_at, result_summary, log_excerpt,
                       performance_summary
                FROM test_case_runs
                WHERE case_id = ?
                """,
                (case_id,),
            ).fetchall()
        return [self._run_from_row(row) for row in rows]

    @staticmethod
    def _junit_testcase(run: dict) -> str:
        classname = f"{run['target_platform']}.{run['case_id']}"
        name = f"{run['case_name']} [{run['device_id']}]"
        duration = TestCatalogService._run_duration_seconds(run)
        body = ""
        if run["status"] == "failed":
            body = (
                f'\n    <failure type="failed" message="{xml_escape(run["result_summary"])}">'
                f'{xml_escape(run.get("log_excerpt") or run["result_summary"])}</failure>\n  '
            )
        elif run["status"] == "skipped":
            body = f'\n    <skipped message="{xml_escape(run["result_summary"])}" />\n  '
        elif run["status"] in {"queued", "running", "canceled"}:
            body = (
                f'\n    <error type="{xml_escape(run["status"])}" '
                f'message="{xml_escape(run["result_summary"])}" />\n  '
            )
        return (
            f'  <testcase classname="{xml_escape(classname)}" name="{xml_escape(name)}" '
            f'time="{duration:.3f}">{body}</testcase>'
        )

    @staticmethod
    def _run_duration_seconds(run: dict) -> float:
        try:
            started = datetime.fromisoformat(run["started_at"])
            finished_at = run.get("finished_at")
            finished = datetime.fromisoformat(finished_at) if finished_at else started
            return max((finished - started).total_seconds(), 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _connect(self):
        return self.database.connect()

    def _init_db(self) -> None:
        self.database.initialize_schema()

    def _seed_categories(self) -> None:
        now = self._now()
        category_ids = [category["id"] for category in DEFAULT_TEST_CASE_CATEGORIES]
        with self._connect() as conn:
            placeholders = ", ".join("?" for _ in category_ids)
            conn.execute(
                f"DELETE FROM test_case_categories WHERE id NOT IN ({placeholders})",
                tuple(category_ids),
            )
            for category in DEFAULT_TEST_CASE_CATEGORIES:
                conn.execute(
                    """
                    INSERT INTO test_case_categories (id, name, description, sort_order, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                      name = excluded.name,
                      description = excluded.description,
                      sort_order = excluded.sort_order,
                      updated_at = excluded.updated_at
                    """,
                    (
                        category["id"],
                        category["name"],
                        category["description"],
                        category["sort_order"],
                        now,
                        now,
                    ),
                )

    def _ensure_category_exists(self, category_id: str) -> None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM test_case_categories WHERE id = ?",
                (category_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"Unknown test case category: {category_id}")

    def _normalize_seed_cqtest_run_filters(self) -> None:
        now = self._now()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, automation_path, run_filter
                FROM test_cases
                WHERE framework = 'cqtest'
                  AND automation_path LIKE 'Project.CQTest.%'
                  AND run_filter = automation_path
                """
            ).fetchall()
            for row in rows:
                run_filter = row["automation_path"].rsplit(".", 1)[-1]
                conn.execute(
                    """
                    UPDATE test_cases
                    SET run_filter = ?, updated_at = ?
                    WHERE id = ?
                      AND run_filter != ?
                    """,
                    (run_filter, now, row["id"], run_filter),
                )
                conn.execute(
                    """
                    UPDATE test_case_execution_configs
                    SET run_filter = ?, updated_at = ?
                    WHERE case_id = ?
                      AND run_filter != ?
                    """,
                    (run_filter, now, row["id"], run_filter),
                )

    def _normalize_native_cqtest_registration_paths(self) -> None:
        """Align Lyra's native CQTest paths with their actual Automation registration namespaces."""
        now = self._now()
        prefix_mappings = (
            (
                "Project.CQTest.ShooterTests.Actor.Animation.",
                "Project.Functional Tests.ShooterTests.Actor.Animation.",
            ),
            (
                "Project.CQTest.ShooterTests.Actor.Replication.",
                "Project.Functional Tests.ShooterTests.Actor.Replication.",
            ),
            (
                "Project.CQTest.ShooterTests.GameplayAbility.",
                "Project.Functional Tests.ShooterTests.GameplayAbility.",
            ),
            (
                "Project.CQTest.ShooterTests.Combat.Health.",
                "Project.Functional Tests.ShooterTests.Combat.Health.CombatHealthAbilityTest.",
            ),
        )
        with self._connect() as conn:
            for old_prefix, new_prefix in prefix_mappings:
                for table in ("test_cases", "test_case_execution_configs"):
                    rows = conn.execute(
                        f"SELECT id, automation_path, run_filter FROM {table} WHERE automation_path LIKE ? OR automation_path LIKE ?",
                        (f"{old_prefix}%", f"{new_prefix}%"),
                    ).fetchall()
                    for row in rows:
                        automation_path = row["automation_path"]
                        if automation_path.startswith(old_prefix):
                            automation_path = new_prefix + automation_path[len(old_prefix):]
                        conn.execute(
                            f"UPDATE {table} SET automation_path = ?, run_filter = ?, updated_at = ? WHERE id = ?",
                            (automation_path, automation_path, now, row["id"]),
                        )

    def _ensure_execution_configs_for_existing_cases(self) -> None:
        now = self._now()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, target_platforms, automation_path, run_filter, map_name
                FROM test_cases
                """
            ).fetchall()
            for row in rows:
                case = dict(row)
                case["target_platforms"] = self._json_list(case.get("target_platforms"))
                self._sync_execution_configs(conn, case, now, insert_only=True)

    def _normalize_execution_config_names(self) -> None:
        now = self._now()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT config.id, config.target_platform, cases.name AS case_name
                FROM test_case_execution_configs config
                JOIN test_cases cases ON cases.id = config.case_id
                """
            ).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE test_case_execution_configs SET name = ?, updated_at = ? WHERE id = ?",
                    (f"{row['case_name']} / {row['target_platform']}", now, row["id"]),
                )

    def _normalize_windows_server_execution_configs(self) -> None:
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE test_case_execution_configs
                SET profile_server = 1,
                    updated_at = ?
                WHERE target_platform = 'windows_server'
                """,
                (now,),
            )

    def _normalize_minimal_world_execution_configs(self) -> None:
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE test_case_execution_configs
                SET suite_id = 'automation_platform_minimal_cqtest',
                    map_name = '',
                    client_count = NULL,
                    server_address = '',
                    profile_seconds = NULL,
                    profile_server = 0,
                    client_random_walk = 0,
                    random_walk_change_seconds = NULL,
                    extra_args = '[]',
                    updated_at = ?
                WHERE case_id IN (
                    SELECT id FROM test_cases
                    WHERE category_id = 'basic'
                      AND (LOWER(suite) LIKE '%minimalworld%' OR tags LIKE '%minimal-world%')
                )
                """,
                (now,),
            )

    def _sync_execution_configs(
        self,
        conn: DatabaseConnection,
        case: dict,
        now: str,
        insert_only: bool = False,
    ) -> None:
        self._clean_required_text(case.get("id"), "id")
        target_platforms = self._normalize_string_list(case.get("target_platforms"), "target_platforms")
        if not target_platforms:
            return
        sql = "INSERT OR IGNORE" if insert_only else "INSERT OR REPLACE"
        for target_platform in target_platforms:
            config = self._default_execution_config(case, target_platform)
            conn.execute(
                f"""
                {sql} INTO test_case_execution_configs (
                  id, case_id, name, target_platform, suite_id, map_name,
                  automation_path, run_filter, client_count, server_address,
                  profile_seconds, profile_server, client_random_walk,
                  random_walk_change_seconds, extra_args, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    config.id,
                    config.case_id,
                    config.name,
                    config.target_platform,
                    config.suite_id,
                    config.map_name,
                    config.automation_path,
                    config.run_filter,
                    config.client_count,
                    config.server_address,
                    config.profile_seconds,
                    int(config.profile_server),
                    int(config.client_random_walk),
                    config.random_walk_change_seconds,
                    json.dumps(config.extra_args, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    def _default_execution_config(self, case: dict, target_platform: str) -> TestCaseExecutionConfig:
        case_id = self._clean_required_text(case.get("id"), "id")
        run_filter = self._clean_text(case.get("run_filter"))
        is_random_walk_server_perf = "B_Test_AgentGeneratedMultiClientRandomWalk_ServerPerfWindow" in run_filter
        is_minimal_world = self._is_minimal_world_case(case)
        return TestCaseExecutionConfig(
            id=f"{case_id}:{target_platform}",
            case_id=case_id,
            name=f"{self._clean_text(case.get('name')) or case_id} / {target_platform}",
            target_platform=target_platform,
            suite_id=(
                "automation_platform_minimal_cqtest"
                if is_minimal_world
                else "automation_platform_cqtest"
            ),
            map_name="" if is_minimal_world else self._clean_text(case.get("map_name")),
            automation_path=self._clean_text(case.get("automation_path")),
            run_filter=run_filter,
            client_count=(None if is_minimal_world else (4 if is_random_walk_server_perf else (2 if target_platform == "windows_server" else None))),
            server_address="" if is_minimal_world else ("127.0.0.1" if target_platform == "windows_server" else ""),
            profile_seconds=45 if is_random_walk_server_perf else None,
            profile_server=False if is_minimal_world else (target_platform == "windows_server" or is_random_walk_server_perf),
            client_random_walk=is_random_walk_server_perf,
            random_walk_change_seconds=8.0 if is_random_walk_server_perf else None,
            extra_args=[],
        )

    def _execution_configs_for_case(self, case_id: str) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, case_id, name, target_platform, suite_id, map_name,
                       automation_path, run_filter, client_count, server_address,
                       profile_seconds, profile_server, client_random_walk,
                       random_walk_change_seconds, extra_args, created_at, updated_at
                FROM test_case_execution_configs
                WHERE case_id = ?
                ORDER BY target_platform ASC
                """,
                (case_id,),
            ).fetchall()
        return [self._execution_config_from_row(row) for row in rows]

    def _execution_config_for_target(self, case: dict, target_platform: str) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, case_id, name, target_platform, suite_id, map_name,
                       automation_path, run_filter, client_count, server_address,
                       profile_seconds, profile_server, client_random_walk,
                       random_walk_change_seconds, extra_args, created_at, updated_at
                FROM test_case_execution_configs
                WHERE case_id = ? AND target_platform = ?
                """,
                (case["id"], target_platform),
            ).fetchone()
        if row:
            return self._execution_config_from_row(row)
        return self._execution_config_to_dict(self._default_execution_config(case, target_platform))

    def _case_with_execution_configs(self, case: dict) -> dict:
        case["execution_configs"] = self._execution_configs_for_case(case["id"])
        minimal_world = self._is_minimal_world_case(case)
        case["execution_mode"] = "minimal_world" if minimal_world else "scenario"
        case["supports_performance_capture"] = not minimal_world
        case["requires_game_map"] = not minimal_world
        case["requires_device"] = not minimal_world
        return case

    @staticmethod
    def _is_minimal_world_case(case: dict) -> bool:
        tags = case.get("tags") or []
        if isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except json.JSONDecodeError:
                tags = [tags]
        return (
            str(case.get("category_id") or "") == "basic"
            and (
                "minimal-world" in tags
                or "minimalworld" in str(case.get("suite") or "").lower()
            )
        )

    def _case_create_values(self, payload: TestCaseCreate) -> dict:
        return {
            "id": self._clean_required_text(payload.id, "id"),
            "name": self._clean_required_text(payload.name, "name"),
            "framework": self._clean_required_text(payload.framework, "framework"),
            "suite": self._clean_required_text(payload.suite, "suite"),
            "description": self._clean_text(payload.description),
            "target_platforms": self._normalize_string_list(payload.target_platforms, "target_platforms"),
            "automation_path": self._clean_text(payload.automation_path),
            "run_filter": self._clean_text(payload.run_filter),
            "map_name": self._clean_text(payload.map_name),
            "tags": self._normalize_string_list(payload.tags, "tags"),
            "status": self._clean_required_text(payload.status, "status"),
            "priority": self._normalize_priority(payload.priority),
            "category_id": self._clean_required_text(payload.category_id, "category_id"),
            "skip_reason": self._clean_text(payload.skip_reason),
            "assumptions": self._normalize_string_list(payload.assumptions, "assumptions"),
            "performance_budget": self._normalize_performance_budget(payload.performance_budget),
        }

    @staticmethod
    def _clean_text(value: str | None) -> str:
        return str(value or "").strip()

    @classmethod
    def _clean_required_text(cls, value: str | None, field_name: str) -> str:
        cleaned = cls._clean_text(value)
        if not cleaned:
            raise ValueError(f"{field_name} cannot be empty")
        return cleaned

    @staticmethod
    def _normalize_string_list(values: list[str] | None, field_name: str) -> list[str]:
        if values is None:
            return []
        if not isinstance(values, list):
            raise ValueError(f"{field_name} must be a list")
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            item = str(value or "").strip()
            if not item or item in seen:
                continue
            normalized.append(item)
            seen.add(item)
        return normalized

    @staticmethod
    def _normalize_priority(value: int | None) -> int:
        if value is None:
            return 50
        return max(0, min(1000, int(value)))

    @staticmethod
    def _normalize_performance_budget(value: dict | None) -> dict:
        budget = default_performance_budget()
        if value:
            budget.update(value)
        return budget

    def _seed_cases(self) -> None:
        now = self._now()
        cases = [
            {
                "id": "lyra.cqtest.fire_weapon",
                "name": "Lyra CQTest - Fire Weapon",
                "framework": "cqtest",
                "suite": "ShooterTests",
                "description": "C++ CQTest version of the fire-weapon smoke flow; requires the generated test to be included in the packaged build.",
                "target_platforms": ["android", "windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Maps.L_ShooterTest_FireWeapon.B_Test_FireWeapon",
                "run_filter": "Project.Functional Tests.ShooterTests.Maps.L_ShooterTest_FireWeapon.B_Test_FireWeapon",
                "map_name": "../../../LyraStarterGame/Plugins/GameFeatures/ShooterTests/Content/Maps/L_ShooterTest_FireWeapon.umap",
                "tags": ["cqtest", "android", "weapon", "smoke"],
                "status": "ready",
                "priority": 100,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.autorun",
                "name": "Lyra CQTest - Auto Run",
                "framework": "cqtest",
                "suite": "ShooterTests",
                "description": "C++ CQTest version of the autorun flow; requires the test to be compiled and packaged before Android execution.",
                "target_platforms": ["android", "windows"],
                "automation_path": "Project.CQTest.ShooterTests.B_Test_AutoRun",
                "run_filter": "B_Test_AutoRun",
                "map_name": "../../../LyraStarterGame/Plugins/GameFeatures/ShooterTests/Content/Maps/L_ShooterTest_AutoRun.umap",
                "tags": ["cqtest", "movement", "smoke"],
                "status": "ready",
                "priority": 80,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.combat_health",
                "name": "Lyra CQTest - Enemy Health Damage",
                "framework": "cqtest",
                "suite": "ShooterTests",
                "description": "C++ CQTest 版本的敌方目标掉血验证；需要重新打包后才会进入 Android 构建。",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Combat.Health.CombatHealthAbilityTest.Enemy_WhenDamaged_LosesHealth",
                "run_filter": "Enemy_WhenDamaged_LosesHealth",
                "map_name": "",
                "tags": ["cqtest", "combat", "health"],
                "status": "draft",
                "priority": 20,
                "created_at": now,
                "updated_at": now,
            },
        ]

        cases.extend([
            {
                "id": "lyra.cqtest.agent_generated_smoke",
                "name": "Lyra CQTest - Agent Generated Smoke",
                "framework": "cqtest",
                "suite": "ShooterTests",
                "description": "Generated CQTest C++ smoke case verified through Gauntlet on Windows Client and Android device. It validates basic packaged-runtime project state without requiring a gameplay map.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.AgentGeneratedSmokeTest.B_Test_AgentGeneratedSmoke",
                "run_filter": "Project.CQTest.ShooterTests.Generated.AgentGeneratedSmokeTest.B_Test_AgentGeneratedSmoke",
                "map_name": "/Engine/Maps/Entry",
                "tags": ["cqtest", "windows", "android", "gauntlet-verified", "generated"],
                "status": "ready",
                "priority": 100,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_pickup_rifle",
                "name": "Lyra CQTest - Agent Pick Up Rifle",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated",
                "description": "Generated CQTest gameplay case that loads L_ShooterTest_FireWeapon, picks up a Rifle, and verifies the Rifle is equipped with magazine ammo.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.AgentGeneratedComplexScenarioTest.B_Test_AgentGeneratedPickUpRifle_EquipsRifle",
                "run_filter": "Project.CQTest.ShooterTests.Generated.AgentGeneratedComplexScenarioTest.B_Test_AgentGeneratedPickUpRifle_EquipsRifle",
                "map_name": "../../../LyraStarterGame/Plugins/GameFeatures/ShooterTests/Content/Maps/L_ShooterTest_FireWeapon.umap",
                "tags": ["cqtest", "generated", "weapon", "rifle", "pickup", "android"],
                "status": "ready",
                "priority": 96,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_packaged_network_movement",
                "name": "Lyra CQTest - Agent Packaged Network Movement",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated.Network",
                "description": "Generated packaged-network CQTest that runs on a client, verifies it is connected to a server, observes replicated Lyra characters, and moves the local player.",
                "target_platforms": ["windows_server"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedPackagedClientMovement_ReplicatesNetworkSession",
                "run_filter": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedPackagedClientMovement_ReplicatesNetworkSession",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "generated", "network", "packaged", "movement"],
                "status": "ready",
                "priority": 95,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_packaged_network_fire_damage",
                "name": "Lyra CQTest - Agent Network Fire Damages Client",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated.Network",
                "description": "Generated packaged-network CQTest that runs with a dedicated server and two clients. One client aims at the replicated remote client, fires, and verifies the remote client's replicated health decreases.",
                "target_platforms": ["windows_server"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedPackagedClientFire_DamagesRemoteClient",
                "run_filter": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedPackagedClientFire_DamagesRemoteClient",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "generated", "network", "packaged", "weapon", "damage"],
                "status": "ready",
                "priority": 94,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_thrown_grenade_enemy_only",
                "name": "Lyra CQTest - Thrown Grenade Damages Enemy Only",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated.Network",
                "description": "Generated packaged-network CQTest that runs with a dedicated server and two clients. The throwing client moves to about 13 meters from the remote client, lowers and slightly offsets its view through Enhanced Input, throws one grenade, and verifies only the remote client's replicated health decreases.",
                "target_platforms": ["windows_server"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedThrownGrenade_DamagesEnemyOnly",
                "run_filter": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedThrownGrenade_DamagesEnemyOnly",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "generated", "network", "packaged", "grenade", "damage", "enhanced_input"],
                "status": "ready",
                "priority": 94,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_packaged_death_respawn",
                "name": "Lyra CQTest - Network Death and Respawn Lifecycle",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated.Network",
                "description": "Generated packaged-network CQTest that runs with a dedicated server and two clients. One client repeatedly fires through real Enhanced Input until the remote client dies, then verifies replicated death, Pawn replacement, and a full-health respawn for the same PlayerState.",
                "target_platforms": ["windows_server"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedDeathRespawnTest.B_Test_RealFire_KillsAndRespawnsRemoteClient",
                "run_filter": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedDeathRespawnTest.B_Test_RealFire_KillsAndRespawnsRemoteClient",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "generated", "network", "packaged", "weapon", "death", "respawn", "replication"],
                "status": "ready",
                "priority": 96,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_respawn_protection_boundary",
                "name": "Lyra CQTest - Respawn Protection Boundary",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated.Network",
                "description": "Generated packaged-network CQTest with a dedicated server and two clients. It creates a fresh protection window by killing and respawning the remote client, verifies a real shot consumes ammo without reducing protected health, then verifies real fire damages the same Pawn after immunity expires.",
                "target_platforms": ["windows_server"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedDeathRespawnTest.B_Test_RespawnProtection_BlocksThenAllowsRealFireDamage",
                "run_filter": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedDeathRespawnTest.B_Test_RespawnProtection_BlocksThenAllowsRealFireDamage",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "generated", "network", "packaged", "weapon", "respawn", "damage_immunity", "replication"],
                "status": "ready",
                "priority": 96,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_packaged_friendly_fire",
                "name": "Lyra CQTest - Friendly Fire End-to-End",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated.Network",
                "description": "Generated packaged-network CQTest with a dedicated server and two clients. The server authoritatively moves the shooter onto the target client's team, then the shooter fires three real Enhanced Input rounds and verifies the friendly client's replicated health never decreases.",
                "target_platforms": ["windows_server"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedFriendlyFireTest.B_Test_RealFire_DoesNotDamageFriendlyClient",
                "run_filter": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedFriendlyFireTest.B_Test_RealFire_DoesNotDamageFriendlyClient",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "generated", "network", "packaged", "weapon", "friendly_fire", "team", "replication"],
                "status": "ready",
                "priority": 95,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.agent_generated_multi_client_random_walk_server_perf",
                "name": "Lyra CQTest - Multi Client Random Walk Server Perf",
                "framework": "cqtest",
                "suite": "ShooterTests.Generated.Network",
                "description": "Generated packaged-network CQTest that runs a dedicated server with four Windows clients. Each client performs random walk through the Gauntlet controller while the server captures CSV profiler data.",
                "target_platforms": ["windows_server"],
                "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedMultiClientRandomWalk_ServerPerfWindow",
                "run_filter": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedMultiClientRandomWalk_ServerPerfWindow",
                "map_name": "/ShooterMaps/Maps/L_Expanse",
                "tags": ["cqtest", "generated", "network", "packaged", "performance", "server", "random_walk"],
                "status": "ready",
                "priority": 93,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.crouch_forward",
                "name": "Lyra CQTest - Crouched Forward Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Verifies the crouched player forward movement animation.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.InputCrouchAnimationTest.PlayerCrouched_ForwardMovement",
                "run_filter": "PlayerCrouched_ForwardMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "movement"],
                "status": "ready",
                "priority": 74,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.crouch_backward",
                "name": "Lyra CQTest - Crouched Backward Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Verifies the crouched player backward movement animation.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.InputCrouchAnimationTest.PlayerCrouched_BackwardMovement",
                "run_filter": "PlayerCrouched_BackwardMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "movement"],
                "status": "ready",
                "priority": 73,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.crouch_strafe_left",
                "name": "Lyra CQTest - Crouched Strafe Left Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Verifies the crouched player strafe-left animation.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.InputCrouchAnimationTest.PlayerCrouched_StrafeLeftMovement",
                "run_filter": "PlayerCrouched_StrafeLeftMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "movement"],
                "status": "ready",
                "priority": 72,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.crouch_strafe_right",
                "name": "Lyra CQTest - Crouched Strafe Right Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Verifies the crouched player strafe-right animation.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.InputCrouchAnimationTest.PlayerCrouched_StrafeRightMovement",
                "run_filter": "PlayerCrouched_StrafeRightMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "movement"],
                "status": "ready",
                "priority": 71,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.crouch_rotate_left",
                "name": "Lyra CQTest - Crouched Rotate Left Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Verifies the crouched player rotate-left animation.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.InputCrouchAnimationTest.PlayerCrouched_RotateLeftMovement",
                "run_filter": "PlayerCrouched_RotateLeftMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "movement"],
                "status": "ready",
                "priority": 70,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.crouch_rotate_right",
                "name": "Lyra CQTest - Crouched Rotate Right Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Verifies the crouched player rotate-right animation.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.InputCrouchAnimationTest.PlayerCrouched_RotateRightMovement",
                "run_filter": "PlayerCrouched_RotateRightMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "movement"],
                "status": "ready",
                "priority": 69,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.weapon_melee_pistol",
                "name": "Lyra CQTest - Weapon Melee Pistol Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Editor-context CQTest that equips the pistol and verifies melee animation playback.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.WeaponMeleeAnimationTest.WeaponMelee_Pistol",
                "run_filter": "WeaponMelee_Pistol",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "weapon", "editor-context"],
                "status": "ready",
                "priority": 66,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.movement.jump",
                "name": "Lyra CQTest - Player Jump",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Movement",
                "description": "Verifies that jump input makes the player leave the ground and land again.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Movement.InputMovementStateTest.Player_JumpLeavesGroundAndLands",
                "run_filter": "Project.Functional Tests.ShooterTests.Actor.Movement.InputMovementStateTest.Player_JumpLeavesGroundAndLands",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "movement", "jump", "state-transition"],
                "status": "ready",
                "priority": 76,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.movement.crouch_stand",
                "name": "Lyra CQTest - Crouch and Stand",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Movement",
                "description": "Verifies standing-to-crouching and crouching-to-standing transitions.",
                "target_platforms": ["windows", "android"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Movement.InputMovementStateTest.Player_CrouchAndStandTransitions",
                "run_filter": "Project.Functional Tests.ShooterTests.Actor.Movement.InputMovementStateTest.Player_CrouchAndStandTransitions",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "movement", "crouch", "stand", "state-transition"],
                "status": "ready",
                "priority": 75,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.weapon_melee_rifle",
                "name": "Lyra CQTest - Weapon Melee Rifle Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Editor-context CQTest that equips the rifle and verifies melee animation playback.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.WeaponMeleeAnimationTest.WeaponMelee_Rifle",
                "run_filter": "WeaponMelee_Rifle",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "weapon", "editor-context"],
                "status": "ready",
                "priority": 65,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.animation.weapon_melee_shotgun",
                "name": "Lyra CQTest - Weapon Melee Shotgun Animation",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Animation",
                "description": "Editor-context CQTest that equips the shotgun and verifies melee animation playback.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Animation.WeaponMeleeAnimationTest.WeaponMelee_Shotgun",
                "run_filter": "WeaponMelee_Shotgun",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "animation", "weapon", "editor-context"],
                "status": "ready",
                "priority": 64,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.network.players_jump",
                "name": "Lyra CQTest - Network Players Jump",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Replication",
                "description": "Network CQTest that verifies jump animation replication for server and client players.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Replication.InputAnimationTest.NetworkPlayers_Jump",
                "run_filter": "NetworkPlayers_Jump",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "network", "animation"],
                "status": "ready",
                "priority": 62,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.network.server_manny_movement",
                "name": "Lyra CQTest - Server Manny Movement",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Replication",
                "description": "Network CQTest that verifies Manny movement animation replication from the server player.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Replication.InputAnimationTest.ServerPlayer_MannyMovement",
                "run_filter": "ServerPlayer_MannyMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "network", "movement"],
                "status": "ready",
                "priority": 61,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.network.client_quinn_movement",
                "name": "Lyra CQTest - Client Quinn Movement",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Replication",
                "description": "Network CQTest that verifies Quinn movement animation replication from the client player.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Replication.InputAnimationTest.ClientPlayer_QuinnMovement",
                "run_filter": "ClientPlayer_QuinnMovement",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "network", "movement"],
                "status": "ready",
                "priority": 60,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.network.players_crouch",
                "name": "Lyra CQTest - Network Players Crouch",
                "framework": "cqtest",
                "suite": "ShooterTests.Actor.Replication",
                "description": "Network CQTest that verifies crouch animation replication for server and client players.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.Actor.Replication.InputAnimationTest.NetworkPlayers_Crouch",
                "run_filter": "NetworkPlayers_Crouch",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "network", "animation"],
                "status": "ready",
                "priority": 59,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.gameplay.player_damage_spawner",
                "name": "Lyra CQTest - Player Damage Spawner",
                "framework": "cqtest",
                "suite": "ShooterTests.GameplayAbility",
                "description": "Editor-context CQTest that verifies the player loses health after a damage gameplay pad is spawned.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.GameplayAbility.AbilitySpawnerMapTest.PlayerOnDamageSpawner_Eventually_LosesHealth",
                "run_filter": "PlayerOnDamageSpawner_Eventually_LosesHealth",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "gameplay", "health", "editor-context"],
                "status": "ready",
                "priority": 58,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": "lyra.cqtest.gameplay.player_heal_spawner",
                "name": "Lyra CQTest - Player Heal Spawner",
                "framework": "cqtest",
                "suite": "ShooterTests.GameplayAbility",
                "description": "Editor-context CQTest that verifies a damaged player is healed by a heal gameplay pad.",
                "target_platforms": ["windows"],
                "automation_path": "Project.Functional Tests.ShooterTests.GameplayAbility.AbilitySpawnerMapTest.PlayerMissingHealth_OnHealSpawner_RestoresHealth",
                "run_filter": "PlayerMissingHealth_OnHealSpawner_RestoresHealth",
                "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                "tags": ["cqtest", "gameplay", "health", "editor-context"],
                "status": "ready",
                "priority": 57,
                "created_at": now,
                "updated_at": now,
            },
        ])

        packaged_gameplay_specs = [
            (
                "lyra.cqtest.gameplay.map_ready",
                "Lyra CQTest - 地图与 Experience 就绪",
                "MapAndExperience_AreReadyForGameplay",
                "由 Gauntlet 启动已打包 Client 并加载 L_ShooterTest_Basic，验证真实 GameWorld、Experience、玩家 ASC 与初始生命状态均已就绪。",
                "/ShooterTests/Maps/L_ShooterTest_Basic",
                ["cqtest", "gauntlet", "packaged", "gameplay", "map", "experience"],
                76,
            ),
            (
                "lyra.cqtest.gameplay.empty_magazine",
                "Lyra CQTest - 空弹匣触发自动换弹并恢复开火",
                "EmptyMagazine_FireTriggersAutoReloadAndRestoresFire",
                "由 Gauntlet 加载 L_ShooterTest_FireWeapon，通过真实 IA_Weapon_Fire 输入逐发打空弹匣；再次按下开火触发自动换弹，验证弹匣增加、备弹等量减少，并验证换弹完成后可以再次开火。",
                "/ShooterTests/Maps/L_ShooterTest_FireWeapon",
                ["cqtest", "gauntlet", "packaged", "gameplay", "map", "weapon", "ammo", "reload", "boundary"],
                78,
            ),
            (
                "lyra.cqtest.gameplay.manual_reload",
                "Lyra CQTest - 手动换弹完整流程",
                "PartialMagazine_ManualReloadTransfersSpareAmmoAndRestoresFire",
                "由 Gauntlet 加载 L_ShooterTest_FireWeapon，真实开火消耗部分弹匣后按下 IA_Weapon_Reload；验证弹匣增加、备弹等量减少，并验证换弹完成后可以继续开火。",
                "/ShooterTests/Maps/L_ShooterTest_FireWeapon",
                ["cqtest", "gauntlet", "packaged", "gameplay", "map", "weapon", "ammo", "manual-reload"],
                80,
            ),
            (
                "lyra.cqtest.gameplay.weapon_spawner_refresh",
                "Lyra CQTest - 武器拾取点刷新周期",
                "WeaponSpawner_RefreshesAndAllowsSecondPickup",
				"由 Gauntlet 加载 L_ShooterTest_FireWeapon，在角色前方生成真实武器拾取点；角色通过 IA_Move 前进碰撞拾取，离开后等待刷新，再次移动进入拾取点完成第二次拾取。",
                "/ShooterTests/Maps/L_ShooterTest_FireWeapon",
                ["cqtest", "gauntlet", "packaged", "gameplay", "map", "weapon", "pickup", "cooldown"],
                77,
            ),
        ]
        for case_id, name, method, description, map_name, tags, priority in packaged_gameplay_specs:
            cases.append(
                {
                    "id": case_id,
                    "name": name,
                    "framework": "cqtest",
                    "suite": "ShooterTests.Generated.GameplayBasics",
                    "description": description,
                    "target_platforms": ["windows", "android"],
                    "automation_path": (
                        "Project.CQTest.ShooterTests.Generated.GameplayBasics."
                        f"FLyraPackagedGameplayBasics.{method}"
                    ),
                    "run_filter": method,
                    "map_name": map_name,
                    "tags": tags,
                    "status": "ready",
                    "priority": priority,
                    "category_id": "functional",
                    "assumptions": [
                        "Gauntlet 使用包含 ShooterTestsRuntime 的最新 staged Client 构建。",
                        "配置的 ShooterTests 地图可加载 ShooterCore Experience 并生成本地玩家。",
                    ],
                    "created_at": now,
                    "updated_at": now,
                }
            )

        basic_specs = [
            ("lyra.cqtest.basic.teams.compare", "Lyra 基础测试 - 队伍关系比较", "Lyra.Basic.MinimalWorld.Teams", "CompareTeams_DistinguishesSameDifferentAndInvalidActors", "使用 MinimalWorld 验证同队、敌队、无队伍和空 Actor 的队伍比较结果。", ["teams", "rules"], 88),
            ("lyra.cqtest.basic.teams.damage_rules", "Lyra 基础测试 - 友伤与自伤规则", "Lyra.Basic.MinimalWorld.Teams", "CanCauseDamage_EnforcesSelfAndFriendlyFireRules", "使用 MinimalWorld 验证自伤开关、友军伤害限制和敌对队伍伤害规则。", ["teams", "damage", "friendly-fire"], 87),
            ("lyra.cqtest.basic.health.death_transition", "Lyra 基础测试 - 死亡状态单向转换", "Lyra.Basic.MinimalWorld.Health.DeathState", "StartAndFinishDeath_FollowMonotonicStateTransitions", "验证生命组件从未死亡、开始死亡到死亡完成的单向状态转换。", ["health", "death-state"], 86),
            ("lyra.cqtest.basic.health.repeated_death", "Lyra 基础测试 - 重复死亡调用幂等", "Lyra.Basic.MinimalWorld.Health.DeathState", "RepeatedDeathCalls_AreIdempotent", "验证重复调用开始死亡和结束死亡不会回退或破坏最终状态。", ["health", "death-state", "idempotency"], 85),
            ("lyra.cqtest.basic.health.finish_before_start", "Lyra 基础测试 - 未开始死亡时禁止直接完成", "Lyra.Basic.MinimalWorld.Health.DeathState", "FinishBeforeStart_DoesNotSkipTheStartState", "验证尚未开始死亡时调用 FinishDeath 不会跳过死亡开始状态。", ["health", "death-state", "negative"], 84),
            ("lyra.cqtest.basic.inventory.add_remove", "Lyra 基础测试 - 背包添加与移除实例", "Lyra.Basic.MinimalWorld.Inventory", "AddAndRemoveInstances_PreservesOnlyExpectedItems", "验证添加两个物品并移除其中一个后，只保留预期实例。", ["inventory", "add", "remove"], 83),
            ("lyra.cqtest.basic.inventory.consume_exact", "Lyra 基础测试 - 精确消耗物品数量", "Lyra.Basic.MinimalWorld.Inventory", "ExactConsume_RemovesRequestedNumberOnly", "验证按定义消耗指定数量后，背包剩余数量准确。", ["inventory", "consume", "count"], 82),
            ("lyra.cqtest.basic.inventory.null_definition", "Lyra 基础测试 - 空物品定义不得入包", "Lyra.Basic.MinimalWorld.Inventory", "NullDefinition_DoesNotCreateAnItem", "否定测试：空物品定义不能生成实例，也不能改变背包内容。", ["inventory", "negative", "null"], 81),
        ]
        for case_id, name, suite, method, description, domain_tags, priority in basic_specs:
            cases.append(
                {
                    "id": case_id,
                    "name": name,
                    "framework": "cqtest",
                    "suite": suite,
                    "description": description,
                    "target_platforms": ["windows"],
                    "automation_path": f"{suite}.{method}",
                    "run_filter": method,
                    "map_name": "",
                    "tags": ["cqtest", "basic", "minimal-world", "editor-context", *domain_tags],
                    "status": "ready",
                    "priority": priority,
                    "category_id": "basic",
                    "assumptions": [
                        "ShooterTestsRuntime 已使用 WITH_AUTOMATION_TESTS 编译。",
                        "该用例在 Unreal Editor/CQTest 上下文执行，不需要业务地图资源。",
                    ],
                    "created_at": now,
                    "updated_at": now,
                }
            )

        seed_metadata = {
            "lyra.cqtest.fire_weapon": {
                "name": "Lyra CQTest - 武器基础开火",
                "description": "加载武器开火测试地图，验证角色能够执行基础开火流程。该用例需要 CQTest 代码已随游戏重新打包。",
                "category_id": "functional",
            },
            "lyra.cqtest.autorun": {
                "name": "Lyra CQTest - 自动奔跑",
                "description": "验证角色自动奔跑输入流程是否能够在打包后的 CQTest 环境中执行。",
                "category_id": "functional",
            },
            "lyra.cqtest.combat_health": {
                "name": "Lyra CQTest - 敌方受击掉血",
                "description": "验证敌方目标受到伤害后生命值会下降。当前仍是草稿状态，需要确认地图和打包内容后再执行。",
                "category_id": "functional",
            },
            "lyra.cqtest.agent_generated_smoke": {
                "name": "Lyra CQTest - Agent 生成基础冒烟",
                "description": "Agent 生成的基础 CQTest，用于验证打包运行时的项目状态，不依赖具体玩法地图。",
                "category_id": "smoke",
            },
            "lyra.cqtest.agent_generated_pickup_rifle": {
                "name": "Lyra CQTest - 拾取并装备步枪",
                "description": "加载开火测试地图，拾取 Rifle，并验证步枪已装备且弹匣弹药可读取。",
                "category_id": "functional",
            },
            "lyra.cqtest.agent_generated_packaged_network_movement": {
                "name": "Lyra CQTest - 联机客户端移动",
                "description": "在打包后的 dedicated server + client 场景中执行，验证客户端已连接服务器、能看到复制角色，并推动本地角色移动。",
                "category_id": "network",
            },
            "lyra.cqtest.agent_generated_packaged_network_fire_damage": {
                "name": "Lyra CQTest - 联机开火造成伤害",
                "description": "启动 dedicated server 和两个客户端，一个客户端瞄准并射击另一个复制客户端，验证远端生命值下降。",
                "category_id": "network",
            },
            "lyra.cqtest.agent_generated_thrown_grenade_enemy_only": {
                "name": "Lyra CQTest - 投掷物伤害端到端验证",
                "description": "启动 dedicated server 和两个客户端；投掷者移动到距敌方约 13 米，停止后通过真实输入压低并轻微左移视角，单次投掷，验证只有敌方复制生命值下降。",
                "category_id": "network",
            },
            "lyra.cqtest.agent_generated_packaged_death_respawn": {
                "name": "Lyra CQTest - 死亡与重生完整流程",
                "description": "启动 dedicated server 和两个客户端，一个客户端通过真实输入连续射击另一客户端；验证远端死亡同步、Pawn 替换、同一 PlayerState 以及满血重生。",
                "category_id": "network",
            },
            "lyra.cqtest.agent_generated_respawn_protection_boundary": {
                "name": "Lyra CQTest - 出生保护完整边界验证",
                "description": "启动 dedicated server 和两个客户端，先真实击杀远端客户端以制造新的重生保护窗口；验证保护期内真实开火扣弹但不掉血，并在保护结束后验证同一 Pawn 能被真实开火造成伤害。",
                "category_id": "network",
            },
            "lyra.cqtest.agent_generated_packaged_friendly_fire": {
                "name": "Lyra CQTest - 友军伤害端到端验证",
                "description": "启动 dedicated server 和两个客户端，由服务器权威地将双方调整为同队；一个客户端真实点射三发，验证弹药消耗且友军复制生命值始终不变。",
                "category_id": "network",
            },
            "lyra.cqtest.agent_generated_multi_client_random_walk_server_perf": {
                "name": "Lyra CQTest - 多客户端随机游走采集服务器性能",
                "description": "启动 dedicated server 和四个 Windows client，客户端随机游走，同时在服务器端采集 CSV Profiler 性能数据。",
                "category_id": "server_load",
            },
            "lyra.cqtest.animation.crouch_forward": {
                "name": "Lyra CQTest - 蹲伏前移动画",
                "description": "验证玩家蹲伏后向前移动时的动画状态。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.crouch_backward": {
                "name": "Lyra CQTest - 蹲伏后移动画",
                "description": "验证玩家蹲伏后向后移动时的动画状态。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.crouch_strafe_left": {
                "name": "Lyra CQTest - 蹲伏左移动画",
                "description": "验证玩家蹲伏后向左平移时的动画状态。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.crouch_strafe_right": {
                "name": "Lyra CQTest - 蹲伏右移动画",
                "description": "验证玩家蹲伏后向右平移时的动画状态。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.crouch_rotate_left": {
                "name": "Lyra CQTest - 蹲伏左转动画",
                "description": "验证玩家蹲伏后向左转向时的动画状态。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.crouch_rotate_right": {
                "name": "Lyra CQTest - 蹲伏右转动画",
                "description": "验证玩家蹲伏后向右转向时的动画状态。",
                "category_id": "functional",
            },
            "lyra.cqtest.movement.jump": {
                "name": "Lyra CQTest - 玩家跳跃",
                "description": "验证玩家输入跳跃后离开地面，并在跳跃结束后重新落地。",
                "category_id": "functional",
            },
            "lyra.cqtest.movement.crouch_stand": {
                "name": "Lyra CQTest - 蹲下与站立",
                "description": "验证玩家从站立切换为蹲下，再次输入后恢复站立。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.weapon_melee_pistol": {
                "name": "Lyra CQTest - 手枪近战动画",
                "description": "编辑器上下文 CQTest，装备手枪并验证近战动画播放。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.weapon_melee_rifle": {
                "name": "Lyra CQTest - 步枪近战动画",
                "description": "编辑器上下文 CQTest，装备步枪并验证近战动画播放。",
                "category_id": "functional",
            },
            "lyra.cqtest.animation.weapon_melee_shotgun": {
                "name": "Lyra CQTest - 霰弹枪近战动画",
                "description": "编辑器上下文 CQTest，装备霰弹枪并验证近战动画播放。",
                "category_id": "functional",
            },
            "lyra.cqtest.network.players_jump": {
                "name": "Lyra CQTest - 联机跳跃动画同步",
                "description": "联机场景 CQTest，验证服务器玩家和客户端玩家的跳跃动画复制。",
                "category_id": "network",
            },
            "lyra.cqtest.network.server_manny_movement": {
                "name": "Lyra CQTest - 服务端 Manny 移动同步",
                "description": "联机场景 CQTest，验证服务端 Manny 玩家移动动画能同步到其他端。",
                "category_id": "network",
            },
            "lyra.cqtest.network.client_quinn_movement": {
                "name": "Lyra CQTest - 客户端 Quinn 移动同步",
                "description": "联机场景 CQTest，验证客户端 Quinn 玩家移动动画能同步到其他端。",
                "category_id": "network",
            },
            "lyra.cqtest.network.players_crouch": {
                "name": "Lyra CQTest - 联机蹲伏动画同步",
                "description": "联机场景 CQTest，验证服务器玩家和客户端玩家的蹲伏动画复制。",
                "category_id": "network",
            },
            "lyra.cqtest.gameplay.player_damage_spawner": {
                "name": "Lyra CQTest - 伤害生成器扣血",
                "description": "编辑器上下文 CQTest，生成伤害玩法触发器后验证玩家生命值下降。",
                "category_id": "functional",
            },
            "lyra.cqtest.gameplay.player_heal_spawner": {
                "name": "Lyra CQTest - 治疗生成器回血",
                "description": "编辑器上下文 CQTest，验证受伤玩家经过治疗玩法触发器后生命值恢复。",
                "category_id": "functional",
            },
        }
        for case in cases:
            metadata = seed_metadata.get(case["id"])
            if metadata:
                case.update(metadata)

        with self._connect() as conn:
            deleted_seed_ids = {
                row["id"]
                for row in conn.execute("SELECT id FROM deleted_seed_test_cases").fetchall()
            }
            for case in cases:
                if case["id"] in deleted_seed_ids:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO test_cases (
                      id, name, framework, suite, description, target_platforms,
                      automation_path, run_filter, map_name, tags, status, priority,
                      category_id, skip_reason, assumptions, performance_budget,
                      created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case["id"],
                        case["name"],
                        case["framework"],
                        case["suite"],
                        case["description"],
                        json.dumps(case["target_platforms"], ensure_ascii=False),
                        case["automation_path"],
                        case["run_filter"],
                        case["map_name"],
                        json.dumps(case["tags"], ensure_ascii=False),
                        case["status"],
                        case["priority"],
                        case.get("category_id", self._infer_category_id(case)),
                        case.get("skip_reason", ""),
                        json.dumps(case.get("assumptions", []), ensure_ascii=False),
                        json.dumps(case.get("performance_budget", default_performance_budget()), ensure_ascii=False),
                        case["created_at"],
                        case["updated_at"],
                    ),
                )
                if case["id"] in seed_metadata:
                    conn.execute(
                        """
                        UPDATE test_cases
                        SET name = ?, framework = ?, suite = ?, description = ?,
                            target_platforms = ?, automation_path = ?, run_filter = ?,
                            map_name = ?, tags = ?, status = ?, priority = ?, category_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            case["name"],
                            case["framework"],
                            case["suite"],
                            case["description"],
                            json.dumps(case["target_platforms"], ensure_ascii=False),
                            case["automation_path"],
                            case["run_filter"],
                            case["map_name"],
                            json.dumps(case["tags"], ensure_ascii=False),
                            case["status"],
                            case["priority"],
                            case.get("category_id", self._infer_category_id(case)),
                            case["updated_at"],
                            case["id"],
                        ),
                    )

    def _migrate_functional_cases_to_cqtest(self) -> None:
        now = self._now()
        automation_path_expression = (
            "CONCAT('Project.CQTest.', suite, '.', run_filter)"
            if self.database.dialect == "mysql"
            else "'Project.CQTest.' || suite || '.' || run_filter"
        )
        with self._connect() as conn:
            conn.execute(
                f"""
                UPDATE test_cases
                SET framework = 'cqtest',
                    name = REPLACE(name, 'Functional Test', 'CQTest'),
                    automation_path = CASE
                      WHEN automation_path LIKE 'Project.Functional Tests.%'
                      THEN {automation_path_expression}
                      ELSE automation_path
                    END,
                    tags = REPLACE(tags, 'functional', 'cqtest'),
                    status = CASE
                      WHEN status = 'ready' THEN 'needs_repackaging'
                      ELSE status
                    END,
                    updated_at = ?
                WHERE framework = 'functional_test'
                """,
                (now,),
            )

    def _classify_existing_cases(self) -> None:
        now = self._now()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, framework, suite, tags, name, description
                FROM test_cases
                WHERE category_id = '' OR category_id IS NULL OR category_id IN (
                    'uncategorized', 'movement', 'combat_weapon', 'animation', 'performance', 'generated'
                )
                """
            ).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE test_cases SET category_id = ?, updated_at = ? WHERE id = ?",
                    (self._infer_category_id(dict(row)), now, row["id"]),
                )

    @staticmethod
    def _infer_category_id(case: dict) -> str:
        raw_tags = case.get("tags") or []
        if isinstance(raw_tags, str):
            try:
                tags = json.loads(raw_tags)
            except json.JSONDecodeError:
                tags = [raw_tags]
        else:
            tags = raw_tags
        haystack = " ".join(
            str(value).lower()
            for value in [
                case.get("id", ""),
                case.get("framework", ""),
                case.get("suite", ""),
                case.get("name", ""),
                case.get("description", ""),
                *tags,
            ]
        )
        if "recorded" in haystack or "record" in haystack:
            return "recorded"
        if "server perf" in haystack or "server_load" in haystack or "random_walk" in haystack:
            return "server_load"
        if "performance" in haystack or "csv" in haystack:
            return "server_load"
        if "network" in haystack or "replication" in haystack or "server" in haystack or "client" in haystack:
            return "network"
        if "smoke" in haystack:
            return "smoke"
        if "minimalworld" in haystack or "minimal-world" in haystack or "basic" in haystack:
            return "basic"
        if (
            "animation" in haystack
            or "crouch" in haystack
            or "melee" in haystack
            or "weapon" in haystack
            or "rifle" in haystack
            or "fire" in haystack
            or "damage" in haystack
            or "health" in haystack
            or "movement" in haystack
            or "autorun" in haystack
            or "move" in haystack
            or "gameplay" in haystack
        ):
            return "functional"
        return "uncategorized"

    def _insert_run(
        self,
        run: dict,
        *,
        connection: DatabaseConnection | None = None,
    ) -> None:
        def insert(conn: DatabaseConnection) -> None:
            conn.execute(
                """
                INSERT INTO test_case_runs (
                  id, case_id, case_name, device_id, target_platform, package_name,
                  status, started_at, finished_at, result_summary, log_excerpt,
                  performance_summary
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run["id"],
                    run["case_id"],
                    run["case_name"],
                    run["device_id"],
                    run["target_platform"],
                    run["package_name"],
                    run["status"],
                    run["started_at"],
                    run["finished_at"],
                    run["result_summary"],
                    run["log_excerpt"],
                    run.get("performance_summary", "{}"),
                ),
            )

        if connection is not None:
            insert(connection)
            return
        with self._connect() as conn:
            insert(conn)

    def _capture_performance(self, payload: TestCaseRunCreate) -> list[PerformanceSample]:
        if payload.target_platform == "android":
            return self.performance.capture_android_snapshot(
                self.adb_service,
                payload.device_id,
                payload.package_name,
            )
        if payload.target_platform == "windows_server":
            return self.performance.capture_windows_process_snapshot(
                "LyraServer",
                "windows_server",
            )
        return self.performance.capture_windows_process_snapshot(
            "LyraGame",
            "windows_client",
        )

    @staticmethod
    def _device_id_for_platform(target_platform: str, device_id: str) -> str:
        if target_platform == "android":
            return device_id
        if target_platform == "windows_server":
            return "local-windows-server"
        return "local-windows-client"

    def _assert_device_lease(self, payload: TestCaseRunCreate) -> None:
        if payload.target_platform != "android":
            return
        with self._connect() as conn:
            lease = conn.execute(
                "SELECT pipeline_id FROM ci_device_leases WHERE device_id = ?",
                (payload.device_id,),
            ).fetchone()
        if lease and lease["pipeline_id"] != payload.lease_owner:
            raise ValueError(
                f"Device {payload.device_id} is reserved by CI pipeline {lease['pipeline_id']}."
            )

    def _run_android_case(
        self,
        payload: TestCaseRunCreate,
        launch: AutomationTestLaunch,
    ) -> tuple[str, str, list[str], list[PerformanceSample]]:
        launch_args = self._automation_test_launch_args(launch)
        self.performance.reset_android_frame_stats(
            self.adb_service,
            payload.device_id,
            payload.package_name,
        )
        launch_detail = self.adb_service.launch_app(
            payload.device_id,
            payload.package_name,
            launch_args=launch_args,
            project_name=self.config.name,
        )
        success_pattern = f"Test Completed. Result={{Success}} Name={{{launch.run_filter}}}"
        wait_detail, performance_samples = self._wait_for_android_log_with_performance(
            payload.device_id,
            payload.package_name,
            success_pattern,
            timeout_seconds=120,
        )
        logs = self.adb_service.collect_unreal_log(
            payload.device_id,
            payload.package_name,
            project_name=self.config.name,
            lines=80,
        )
        return launch_detail, wait_detail, logs, performance_samples

    def _run_windows_case(
        self,
        payload: TestCaseRunCreate,
        launch: AutomationTestLaunch,
    ) -> tuple[str, str, list[str], list[PerformanceSample]]:
        if payload.target_platform == "windows_server":
            exe = self.config.windows_server_exe
            process_name = "LyraServer"
            platform = "windows_server"
        else:
            exe = self.config.windows_client_exe
            process_name = "LyraGame"
            platform = "windows_client"

        if not exe.exists():
            raise FileNotFoundError(f"Build not found: {exe}")

        command = [
            str(exe),
            launch.map_name or self.config.default_map,
            "-log",
            f"-ExecCmds=Automation RunTests {launch.run_filter}; Quit",
        ]
        log_path = self.config.project_root / "Saved" / "Logs" / f"{self.config.name}.log"
        process = subprocess.Popen(
            command,
            cwd=self.config.project_root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            performance_samples = self.performance.capture_windows_process_snapshot(
                process_name,
                platform,
            )
            success_pattern = f"Test Completed. Result={{Success}} Name={{{launch.run_filter}}}"
            wait_detail = self._wait_for_windows_log(log_path, success_pattern, timeout_seconds=120)
            logs = self._tail_file(log_path, 80)
            return f"started {exe.name}", wait_detail, logs, performance_samples
        finally:
            if process.poll() is None:
                process.terminate()

    def _run_gauntlet_case(
        self,
        payload: TestCaseRunCreate,
        launch: AutomationTestLaunch,
        execution_config: dict | None = None,
        context: ExecutionContext | None = None,
    ) -> tuple[CaseRunStatus, str, str, list[str], list[PerformanceSample], dict]:
        if not self.automation_service:
            raise RuntimeError("Gauntlet automation service is not configured.")
        execution_config = execution_config or {}
        suite_id = execution_config.get("suite_id") or "automation_platform_cqtest"
        minimal_world = suite_id == "automation_platform_minimal_cqtest"
        run = self.automation_service.run_target_automation(
            target_platform=payload.target_platform,
            device_id=payload.device_id,
            run_test=launch.run_filter,
            map_name=None if minimal_world else (launch.map_name or self.config.default_map),
            performance_tool=payload.performance_tool,
            client_count=execution_config.get("client_count"),
            server_address=execution_config.get("server_address") or None,
            profile_seconds=execution_config.get("profile_seconds"),
            profile_server=execution_config.get("profile_server"),
            client_random_walk=execution_config.get("client_random_walk"),
            random_walk_change_seconds=execution_config.get("random_walk_change_seconds"),
            extra_args=execution_config.get("extra_args") or None,
            build_path=payload.build_path,
            context=context,
            suite_id=suite_id,
        )
        output_tail = run.get("output_tail") or []
        trace_files = run.get("trace_files") or []
        performance_samples: list[PerformanceSample] = []
        if payload.performance_tool == "csv_profiler":
            performance_samples = self.performance.samples_from_csv_profiler(
                payload.target_platform,
                Path(run["upload_dir"]),
                prefer_stat_unit=payload.target_platform == "android",
                engine_root=self.config.engine_root,
            )
        elif payload.performance_tool == "unreal_insights":
            performance_samples = self.performance.samples_from_unreal_traces(
                payload.target_platform,
                trace_files,
                engine_root=self.config.engine_root,
                export_root=self.config.project_root / "Saved" / "TraceExports",
            )
        if payload.target_platform == "android":
            logs = self.adb_service.collect_unreal_log(
                payload.device_id,
                payload.package_name,
                project_name=self.config.name,
                lines=80,
            )
        else:
            logs = []
        logs.extend(output_tail[-40:])
        status: CaseRunStatus = "passed" if run.get("status") == "passed" else "failed"
        launch_detail = (
            f"MinimalWorld UnrealEditor-Cmd run {run['id']}"
            if execution_config.get("suite_id") == "automation_platform_minimal_cqtest"
            else f"Gauntlet UE.TargetAutomation run {run['id']}"
        )
        wait_detail = (
            f"status={run.get('status')}; RunTest={launch.run_filter}; "
            f"performance_tool={payload.performance_tool}; Insights traces={len(trace_files)}; "
            f"upload_dir={run.get('upload_dir', '')}; report={run['report_path']}"
        )
        return status, launch_detail, wait_detail, logs, performance_samples, self._gauntlet_run_artifacts(run, payload)

    def _run_recorded_case(
        self,
        run_id: str,
        case: dict,
        payload: TestCaseRunCreate,
    ) -> tuple[str, list[str], list[PerformanceSample]]:
        recording_path = case["automation_path"]
        if payload.target_platform == "android":
            summary = self.recording_service.replay_android(
                recording_path,
                payload.device_id,
                payload.package_name,
                install_policy=payload.install_policy,
                execution_mode=payload.execution_mode,
                run_id=run_id,
                require_trace_artifact=payload.performance_tool == "unreal_insights",
            )
            performance_samples = self.performance.capture_android_snapshot(
                self.adb_service,
                payload.device_id,
                payload.package_name,
            )
            logs = self.adb_service.collect_unreal_log(
                payload.device_id,
                payload.package_name,
                project_name=self.config.name,
                lines=80,
            )
            return summary, logs, performance_samples

        summary, performance_samples = self.recording_service.replay_windows(
            recording_path,
            performance_callback=lambda: self.performance.capture_windows_process_snapshot(
                "LyraGame",
                "windows_client",
            ),
            execution_mode=payload.execution_mode,
            run_id=run_id,
            require_trace_artifact=payload.performance_tool == "unreal_insights",
            scene_layer_experiment=payload.scene_layer_experiment,
        )
        log_path = self.config.project_root / "Saved" / "Logs" / f"{self.config.name}.log"
        if self.config.windows_client_exe:
            packaged_log = (
                self.config.windows_client_exe.parent
                / self.config.name
                / "Saved"
                / "Logs"
                / f"{self.config.name}.log"
            )
            if packaged_log.exists():
                log_path = packaged_log
        logs = self._tail_file(log_path, 80)
        return summary, logs, performance_samples

    def _wait_for_android_log_with_performance(
        self,
        device_id: str,
        package_name: str,
        pattern: str,
        timeout_seconds: int,
    ) -> tuple[str, list[PerformanceSample]]:
        if self.adb_service.is_demo_device(device_id):
            return f"matched log pattern: {pattern}", self.performance.capture_demo_samples(5)

        deadline = time.time() + timeout_seconds
        samples: list[PerformanceSample] = []
        checks = 0
        while time.time() < deadline:
            checks += 1
            logs = self.adb_service.find_unreal_log_lines(
                    device_id,
                    package_name,
                    pattern,
                    self.config.name,
                    250,
                )
            if checks % 5 == 0:
                logs.extend(self.adb_service.collect_logcat(device_id, 300))
            if any(pattern in line for line in logs):
                samples.extend(
                    self.performance.capture_android_snapshot(
                        self.adb_service,
                        device_id,
                        package_name,
                    )
                )
                return f"matched log pattern: {pattern}", samples
            time.sleep(1)
        raise TimeoutError(f"Timed out waiting for log pattern: {pattern}")

    @staticmethod
    def _wait_for_windows_log(log_path: Path, pattern: str, timeout_seconds: int) -> str:
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            if log_path.exists() and any(pattern in line for line in TestCatalogService._tail_file(log_path, 120)):
                return f"matched log pattern: {pattern}"
            time.sleep(2)
        raise TimeoutError(f"Timed out waiting for log pattern: {pattern}")

    @staticmethod
    def _tail_file(path: Path, lines: int) -> list[str]:
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]

    def _local_run_artifacts(self, payload: TestCaseRunCreate) -> dict:
        if payload.target_platform == "android":
            return {
                "platform": payload.target_platform,
                "raw_log_path": "",
                "raw_log_paths": [],
            }
        log_path = self.config.project_root / "Saved" / "Logs" / f"{self.config.name}.log"
        return {
            "platform": payload.target_platform,
            "raw_log_path": str(log_path) if log_path.exists() else "",
            "raw_log_paths": [str(log_path)] if log_path.exists() else [],
        }

    @staticmethod
    def _gauntlet_run_artifacts(run: dict, payload: TestCaseRunCreate) -> dict:
        report_root = Path(run.get("report_path", ""))
        report_dir = report_root / "TestReport"
        log_dir = report_root / "Logs"
        upload_dir = Path(run.get("upload_dir", ""))
        report_candidates = [
            report_dir / "index.html",
            report_dir / "index.json",
        ]
        log_files = [
            str(path)
            for path in log_dir.rglob("*.log")
            if path.is_file()
        ] if log_dir.exists() else []
        return {
            "platform": payload.target_platform,
            "upload_dir": str(upload_dir) if upload_dir else "",
            "gauntlet_report_dir": str(report_dir),
            "gauntlet_report_path": str(next((path for path in report_candidates if path.exists()), report_dir)),
            "raw_log_path": log_files[0] if log_files else "",
            "raw_log_paths": log_files,
            "trace_files": run.get("trace_files") or [],
        }

    def _finish_run(
        self,
        run_id: str,
        status: CaseRunStatus,
        result_summary: str,
        log_excerpt: str,
        performance_samples: list[PerformanceSample] | None = None,
        performance_tool: str = "csv_profiler",
        artifact_summary: dict | None = None,
    ) -> None:
        performance_samples = performance_samples or []
        with self._connect() as conn:
            run_identity = conn.execute(
                """SELECT r.case_id, r.device_id, r.target_platform, r.package_name, c.map_name
                   FROM test_case_runs r LEFT JOIN test_cases c ON c.id = r.case_id WHERE r.id = ?""", (run_id,)
            ).fetchone()
        # Only Replay Bridge publishes the high-frequency /api/perf/batch stream.
        # Ordinary CQTests already produced their authoritative Trace/CSV samples
        # synchronously, so waiting three seconds here only delays the next case.
        expects_stream = bool(artifact_summary and artifact_summary.get("replay_evidence"))
        ingested_samples = self.performance_ingest.samples_for_session(
            run_id,
            wait_for_final_seconds=3.0 if expects_stream else 0.0,
            include_worker_samples=False,  # Local samples below are the same worker observations.
        )
        if ingested_samples:
            # The action-window stream is the authoritative high-frequency source.
            # Keep ADB/process samples only for metrics the UE stream does not provide.
            performance_samples = ingested_samples + performance_samples
        elif not performance_samples and artifact_summary and artifact_summary.get("trace_files"):
            performance_samples = self.performance.samples_from_unreal_traces(
                str(artifact_summary.get("platform") or ""),
                artifact_summary["trace_files"],
                engine_root=self.config.engine_root,
                export_root=self.config.project_root / "Saved" / "TraceExports",
            ) + performance_samples
        if performance_samples and run_identity and not getattr(performance_samples[0], "environment", None):
            platform = str(run_identity["target_platform"])
            if platform == "android":
                performance_samples[0].environment = self.performance.android_environment(
                    self.adb_service, str(run_identity["device_id"])
                )
            elif platform.startswith("windows"):
                performance_samples[0].environment = self.performance.windows_environment()
        performance_summary = self.performance.summarize(performance_samples, artifacts=artifact_summary)
        performance_summary["tool"] = performance_tool
        with self._connect() as conn:
            if run_identity:
                comparison = self.performance_baselines.compare(
                    self._performance_scenario_key(dict(run_identity)), str(run_identity["device_id"]), performance_summary
                )
                if comparison:
                    performance_summary["baseline_comparison"] = comparison
            conn.execute(
                """
                UPDATE test_case_runs
                SET status = ?, finished_at = ?, result_summary = ?, log_excerpt = ?,
                    performance_summary = ?
                WHERE id = ?
                """,
                (
                    status,
                    self._now(),
                    result_summary,
                    log_excerpt,
                    json.dumps(performance_summary, ensure_ascii=False),
                    run_id,
                ),
            )
            for sample in performance_samples:
                conn.execute(
                    """
                    INSERT INTO performance_samples (
                      run_id, sampled_at, platform, source, fps, frame_time_ms,
                      cpu_percent, memory_mb, temperature_c
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        sample.timestamp,
                        sample.platform,
                        sample.source[:255],
                        sample.fps,
                        sample.frame_time_ms,
                        sample.cpu_percent,
                        sample.memory_mb,
                        sample.temperature_c,
                    ),
                )
            if self.terminal_result_sink is not None:
                self.terminal_result_sink.capture_catalog_result(
                    conn,
                    run_id=run_id,
                    status=status,
                    result_summary=result_summary,
                    log_excerpt=log_excerpt,
                    performance_summary=performance_summary,
                )

    def promote_performance_baseline(self, run_id: str) -> dict:
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.get("device_id", "").startswith("demo-"):
            raise ValueError("Simulated runs cannot become performance baselines")
        return self.performance_baselines.promote(
            self._performance_scenario_key({
                "case_id": run["case_id"], "target_platform": run.get("target_platform", ""),
                "map_name": (self.get_case(run["case_id"]) or {}).get("map_name", ""),
            }),
            run["device_id"], run_id, run.get("performance_summary") or {}
        )

    @staticmethod
    def _performance_scenario_key(value: dict) -> str:
        return "|".join(str(value.get(key) or "default") for key in ("case_id", "target_platform", "map_name"))

    def _delete_run_artifacts(self, run: dict) -> None:
        summary = run.get("performance_summary") or {}
        allowed_roots = [
            (self.config.project_root / "UnrealTrace" / "Store").resolve(),
            (self.config.project_root / "Saved" / "AutomationPlatformReports").resolve(),
        ]
        artifact_paths = []
        artifact_paths.extend(summary.get("trace_files", []))
        artifact_paths.extend(summary.get("csv_files", []))
        artifact_paths.extend(summary.get("perf_report_files", []))
        artifacts = summary.get("artifacts") or {}
        artifact_paths.extend(artifacts.get("trace_paths", []))
        artifact_paths.extend(artifacts.get("csv_paths", []))
        artifact_paths.extend(artifacts.get("perf_report_paths", []))
        allowed_suffixes = {".utrace", ".csv", ".html", ".htm"}

        for artifact_file in artifact_paths:
            try:
                path = Path(artifact_file).resolve()
            except OSError:
                continue
            if (
                path.suffix.lower() in allowed_suffixes
                and path.exists()
                and any(path.is_relative_to(root) for root in allowed_roots)
            ):
                path.unlink(missing_ok=True)

    def _standardize_run_performance_summary(self, run: dict) -> dict:
        summary = run.get("performance_summary") or {}
        if summary.get("standard_summary"):
            run["diagnosis"] = self._diagnose_run(run)
            return run
        existing_artifacts = summary.get("artifacts") or {}
        csv_files = (
            summary.get("csv_files")
            or existing_artifacts.get("csv_paths")
            or existing_artifacts.get("csv_files")
            or []
        )
        if csv_files:
            metrics = self.performance.metrics_from_csv_profiler(
                Path(csv_files[0]),
                prefer_stat_unit=run.get("target_platform") == "android",
            )
            if metrics:
                summary.update(
                    {
                        "avg_fps": metrics.get("avg_fps", summary.get("avg_fps", 0)),
                        "avg_frame_time_ms": metrics.get("avg_frame_time_ms", summary.get("avg_frame_time_ms", 0)),
                        "p95_frame_time_ms": metrics.get("p95_frame_time_ms", summary.get("p95_frame_time_ms", 0)),
                        "avg_game_thread_time_ms": metrics.get(
                            "avg_game_thread_time_ms",
                            summary.get("avg_game_thread_time_ms", 0),
                        ),
                        "avg_render_thread_time_ms": metrics.get(
                            "avg_render_thread_time_ms",
                            summary.get("avg_render_thread_time_ms", 0),
                        ),
                        "avg_gpu_time_ms": metrics.get("avg_gpu_time_ms", summary.get("avg_gpu_time_ms", 0)),
                        "avg_server_tick_ms": metrics.get(
                            "avg_server_tick_ms",
                            summary.get("avg_server_tick_ms", 0),
                        ),
                        "hitch_count": metrics.get("hitch_count", summary.get("hitch_count", 0)),
                        "avg_memory_mb": metrics.get("avg_memory_mb", summary.get("avg_memory_mb", 0)),
                        "sample_count": metrics.get("sample_count", summary.get("sample_count", 0)),
                    }
                )
        run["performance_summary"] = self.performance.standardize_existing_summary(
            summary,
            run.get("target_platform", ""),
            {
                "platform": run.get("target_platform", ""),
                "csv_files": csv_files,
                "perf_report_files": (
                    summary.get("perf_report_files")
                    or existing_artifacts.get("perf_report_paths")
                    or existing_artifacts.get("perf_report_files")
                    or []
                ),
                "trace_files": (
                    summary.get("trace_files")
                    or existing_artifacts.get("trace_paths")
                    or existing_artifacts.get("trace_files")
                    or []
                ),
                "raw_log_path": existing_artifacts.get("raw_log_path", summary.get("raw_log_path", "")),
                "raw_log_paths": existing_artifacts.get("raw_log_paths", summary.get("raw_log_paths", [])),
                "gauntlet_report_path": existing_artifacts.get(
                    "gauntlet_report_path",
                    summary.get("gauntlet_report_path", ""),
                ),
                "gauntlet_report_dir": existing_artifacts.get(
                    "gauntlet_report_dir",
                    summary.get("gauntlet_report_dir", ""),
                ),
                "upload_dir": existing_artifacts.get("upload_dir", summary.get("upload_dir", "")),
            },
        )
        run["diagnosis"] = self._diagnose_run(run)
        return run

    def _run_report_artifacts(self, run: dict) -> dict:
        summary = run.get("performance_summary") or {}
        standard = summary.get("standard_summary") or {}
        artifacts = standard.get("artifacts") or summary.get("artifacts") or {}
        raw_log_paths = self._string_list(artifacts.get("raw_log_paths") or summary.get("raw_log_paths"))
        raw_log_path = artifacts.get("raw_log_path") or summary.get("raw_log_path") or ""
        if raw_log_path and raw_log_path not in raw_log_paths:
            raw_log_paths.insert(0, raw_log_path)
        return {
            "csv_paths": self._string_list(artifacts.get("csv_paths") or summary.get("csv_files")),
            "perf_report_paths": self._string_list(
                artifacts.get("perf_report_paths") or summary.get("perf_report_files")
            ),
            "trace_paths": self._string_list(artifacts.get("trace_paths") or summary.get("trace_files")),
            "raw_log_paths": raw_log_paths,
            "gauntlet_report_path": str(artifacts.get("gauntlet_report_path") or ""),
            "gauntlet_report_dir": str(artifacts.get("gauntlet_report_dir") or ""),
            "upload_dir": str(artifacts.get("upload_dir") or ""),
            "replay_evidence": summary.get("replay_evidence") or artifacts.get("replay_evidence") or {},
            "failure_evidence": {
                "directory": str(artifacts.get("failure_evidence_dir") or ""),
                "summary": str(artifacts.get("failure_summary_path") or ""),
                "screenshot": str(artifacts.get("failure_screenshot") or ""),
            },
        }

    def _tail_artifact_logs(self, paths: list[str], lines: int = 80) -> list[dict]:
        tails: list[dict] = []
        for raw_path in paths[:5]:
            path = Path(raw_path)
            tails.append(
                {
                    "path": raw_path,
                    "exists": path.exists(),
                    "lines": self._tail_file(path, lines),
                }
            )
        return tails

    @staticmethod
    def _insights_metrics(run: dict) -> dict:
        summary = run.get("performance_summary") or {}
        metrics = summary.get("metrics") or {}
        return {
            "avg_frame_time_ms": metrics.get("avg_frame_time_ms", summary.get("avg_frame_time_ms", 0)),
            "p95_frame_time_ms": metrics.get("p95_frame_time_ms", summary.get("p95_frame_time_ms", 0)),
            "game_thread_ms": metrics.get("game_thread_ms", summary.get("avg_game_thread_time_ms", 0)),
            "render_thread_ms": metrics.get("render_thread_ms", summary.get("avg_render_thread_time_ms", 0)),
            "gpu_ms": metrics.get("gpu_ms", summary.get("avg_gpu_time_ms", 0)),
            "memory_mb": metrics.get("memory_mb", summary.get("avg_memory_mb", 0)),
            "trace_frame_count": summary.get("trace_frame_count", 0),
            "trace_duration_seconds": summary.get("trace_duration_seconds", 0),
        }

    def _diagnose_run(self, run: dict) -> dict:
        artifacts = self._run_report_artifacts(run)
        evidence_lines = [
            str(run.get("result_summary") or ""),
            str(run.get("log_excerpt") or ""),
        ]
        for log_tail in self._tail_artifact_logs(artifacts["raw_log_paths"], 80):
            evidence_lines.extend(log_tail.get("lines") or [])
        haystack = "\n".join(evidence_lines)
        normalized = haystack.lower()

        checks = [
            (
                "device_offline",
                "设备离线",
                "high",
                ["device offline", "no devices/emulators found", "device unauthorized", "adb server is out of date"],
                "检查 USB/Wi-Fi ADB、设备授权、线缆和设备租约心跳。",
            ),
            (
                "gpu_driver_crash",
                "GPU / 驱动崩溃",
                "high",
                [
                    "vk_error_device_lost",
                    "gpu crash",
                    "device lost",
                    "vulkan pipeline cache",
                    "vulkan.adreno.so",
                    "vkcmdbindpipeline",
                ],
                "保留 GPU/驱动版本、Vulkan 日志和 Insights GPU Trace；若仅在性能采集时复现，优先对照关闭采集器的运行。",
            ),
            (
                "state_timeout",
                "游戏状态同步超时",
                "high",
                ["state checkpoint", "state barrier", "player_spawned", "game_ready"],
                "查看最后状态快照和最后成功动作，确认是游戏未进入目标状态还是同步条件定义错误。",
            ),
            (
                "replay_bridge_disconnected",
                "Replay Bridge 断开",
                "high",
                ["replaybridge disconnected", "bridge_disconnected", "websocket disconnected"],
                "同时检查客户端进程是否存活；进程退出归为游戏崩溃，进程存活则检查自动化桥接。",
            ),
            (
                "crash",
                "崩溃",
                "high",
                ["fatal signal", "fatal exception", "assertion failed", "crash", "low memory killer"],
                "优先查看 logcat/Unreal 日志中的 Fatal、Callstack 和最后一次地图/用例步骤。",
            ),
            (
                "anr",
                "ANR / 无响应",
                "high",
                [" anr ", "application not responding", "input dispatching timed out", "not responding"],
                "拉取 bugreport 或 logcat main/events，确认主线程阻塞、加载卡死或输入分发超时。",
            ),
            (
                "automation_test_not_found",
                "Automation Test 未发现",
                "medium",
                ["test not found", "could not find test", "no automation tests matched", "not discovered"],
                "重新执行 Automation List 并确认 RunTest 过滤器、模块加载和打包后的测试注册状态。",
            ),
            (
                "install_failure",
                "安装失败",
                "high",
                ["install_failed", "failed to install", "adb install", "package install", "install apk failed"],
                "检查 APK 路径、签名兼容性、设备存储空间、USB 安装确认和 install_policy 设置。",
            ),
            (
                "launch_failure",
                "启动失败",
                "high",
                ["launch failed", "failed to launch", "activity not started", "unable to start", "did not enter foreground", "app health failed"],
                "确认包名、启动 Activity、前台健康检查、地图参数和设备当前锁屏/权限状态。",
            ),
            (
                "editor_initialization_timeout",
                "Editor 初始化超时",
                "high",
                ["engine initialization failed", "editor did not reach the engine-ready marker"],
                "这是执行基础设施失败，测试尚未开始。检查 Editor 冷启动缓存和 TcpMessaging 会话，不要归因于测试断言。",
            ),
            (
                "timeout",
                "执行超时",
                "medium",
                ["timed out", "timeout", "deadline exceeded"],
                "确认等待条件是否过窄，并检查设备性能、地图加载时间和 Gauntlet 超时配置。",
            ),
            (
                "automation_assertion",
                "自动化断言失败",
                "high",
                ["test failed", "expected", "assert that"],
                "定位 Arrange/Act/Assert 中失败的断言，并对照当时的游戏状态快照。",
            ),
            (
                "performance_regression",
                "性能回归",
                "high",
                ["performance quality gate failed", "fps regression", "frame time regression"],
                "对比相同设备和场景基线，确认预热、画质和温度条件一致。",
            ),
        ]

        signals = []
        if run.get("status") == "failed":
            for category, title, severity, patterns, suggestion in checks:
                matched = next((pattern for pattern in patterns if pattern in normalized), "")
                if not matched:
                    continue
                signals.append(
                    {
                        "category": category,
                        "title": title,
                        "severity": severity,
                        "evidence": self._evidence_for_pattern(evidence_lines, matched),
                        "suggestion": suggestion,
                    }
                )

        summary = run.get("performance_summary") or {}
        metrics = summary.get("metrics") or {}
        has_samples = self._float_value(metrics.get("sample_count") or summary.get("sample_count")) > 0
        if (
            run.get("status") != "skipped"
            and summary.get("tool")
            and summary.get("tool") != "none"
            and not has_samples
        ):
            signals.append(
                {
                    "category": "performance_data_missing",
                    "title": "性能数据缺失",
                    "severity": "low",
                    "evidence": f"performance_tool={summary.get('tool')}; sample_count=0",
                    "suggestion": "检查 CSV/Trace 输出目录、Profiler 启停命令和平台是否允许拉取产物。",
                }
            )

        if not signals and run.get("status") == "failed":
            signals.append(
                {
                    "category": "unknown_failure",
                    "title": "未分类失败",
                    "severity": "medium",
                    "evidence": str(run.get("result_summary") or "失败记录没有明显可分类日志。"),
                    "suggestion": "查看完整日志和 Gauntlet 报告，必要时补充新的诊断规则。",
                }
            )

        primary = signals[0] if signals else None
        owner_map = {
            "device_offline": "test-infrastructure",
            "install_failure": "test-infrastructure",
            "replay_bridge_disconnected": "automation-infrastructure",
            "gpu_driver_crash": "rendering-compatibility",
            "performance_regression": "performance",
            "state_timeout": "gameplay-or-test",
            "editor_initialization_timeout": "test-infrastructure",
            "automation_assertion": "gameplay-or-test",
            "crash": "game-client",
            "anr": "game-client",
        }
        fingerprint_source = primary["category"] + "\n" + self._normalize_failure_text(
            primary.get("evidence", "") if primary else haystack
        ) if primary else "none"
        return {
            "primary_category": primary["category"] if primary else "none",
            "summary": primary["title"] if primary else "未发现明确失败模式",
            "confidence": 0.95 if primary and primary.get("severity") == "high" else (0.75 if primary else 0.0),
            "suggested_owner": owner_map.get(primary["category"], "unassigned") if primary else "none",
            "fingerprint": hashlib.sha256(fingerprint_source.encode("utf-8")).hexdigest()[:20],
            "last_successful_step": self._last_successful_step(evidence_lines),
            "signals": signals,
            "analyzed_log_paths": artifacts["raw_log_paths"],
        }

    @staticmethod
    def _normalize_failure_text(value: str) -> str:
        value = re.sub(r"0x[0-9a-fA-F]+", "<addr>", value)
        value = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ][0-9:.+Z-]+", "<time>", value)
        value = re.sub(r"\b\d{5,}\b", "<number>", value)
        return " ".join(value.lower().split())[:2000]

    @staticmethod
    def _last_successful_step(lines: list[str]) -> str:
        for line in reversed(lines):
            lowered = line.lower()
            if any(marker in lowered for marker in ("passed", "completed", "matched log", "state_barrier")):
                return line.strip()[:500]
        return ""

    @staticmethod
    def _evidence_for_pattern(lines: list[str], pattern: str) -> str:
        pattern_lower = pattern.lower().strip()
        for line in lines:
            if pattern_lower and pattern_lower in line.lower():
                return line.strip()[:500]
        for line in lines:
            if line.strip():
                return line.strip()[:500]
        return ""

    @staticmethod
    def _string_list(value) -> list[str]:
        if not value:
            return []
        if isinstance(value, list):
            return [str(item) for item in value if item]
        return [str(value)]

    @staticmethod
    def _float_value(value) -> float:
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0

    def _mark_stale_runs_failed(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE test_case_runs
                SET status = 'failed',
                    finished_at = COALESCE(finished_at, ?),
                    result_summary = 'Run was interrupted before completion.',
                    performance_summary = CASE
                      WHEN performance_summary = '' THEN '{}'
                      ELSE performance_summary
                    END
                WHERE status = 'running'
                """,
                (self._now(),),
            )

    @staticmethod
    def _automation_test_launch_args(launch: AutomationTestLaunch) -> list[str]:
        return [
            launch.map_name,
            "-log",
            f'-ExecCmds="Automation RunTests {launch.run_filter}"',
        ]

    @staticmethod
    def _case_from_row(row: DatabaseRow) -> dict:
        data = dict(row)
        data["target_platforms"] = TestCatalogService._json_list(data.get("target_platforms"))
        data["tags"] = TestCatalogService._json_list(data.get("tags"))
        data["category_id"] = data.get("category_id") or "uncategorized"
        data["category"] = {
            "id": data["category_id"],
            "name": data.pop("category_name", None) or "未分类",
            "description": data.pop("category_description", None) or "",
        }
        data["skip_reason"] = data.get("skip_reason") or ""
        try:
            assumptions = json.loads(data.get("assumptions") or "[]")
            data["assumptions"] = assumptions if isinstance(assumptions, list) else []
        except json.JSONDecodeError:
            data["assumptions"] = []
        try:
            budget = json.loads(data.get("performance_budget") or "{}")
        except json.JSONDecodeError:
            budget = {}
        merged_budget = default_performance_budget()
        merged_budget.update(budget)
        data["performance_budget"] = merged_budget
        return data

    @staticmethod
    def _execution_config_from_row(row: DatabaseRow) -> dict:
        data = dict(row)
        data["profile_server"] = bool(data.get("profile_server"))
        data["client_random_walk"] = bool(data.get("client_random_walk"))
        data["extra_args"] = TestCatalogService._json_list(data.get("extra_args"))
        return data

    @staticmethod
    def _execution_config_to_dict(config: TestCaseExecutionConfig) -> dict:
        return {
            "id": config.id,
            "case_id": config.case_id,
            "name": config.name,
            "target_platform": config.target_platform,
            "suite_id": config.suite_id,
            "map_name": config.map_name,
            "automation_path": config.automation_path,
            "run_filter": config.run_filter,
            "client_count": config.client_count,
            "server_address": config.server_address,
            "profile_seconds": config.profile_seconds,
            "profile_server": config.profile_server,
            "client_random_walk": config.client_random_walk,
            "random_walk_change_seconds": config.random_walk_change_seconds,
            "extra_args": config.extra_args,
        }

    @staticmethod
    def _json_list(value: str | None) -> list[str]:
        try:
            parsed = json.loads(value or "[]")
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list):
            return []
        return [str(item) for item in parsed if str(item or "").strip()]

    @staticmethod
    def _run_from_row(row: DatabaseRow) -> dict:
        data = dict(row)
        try:
            data["performance_summary"] = json.loads(data.get("performance_summary") or "{}")
        except json.JSONDecodeError:
            data["performance_summary"] = {}
        return data

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
