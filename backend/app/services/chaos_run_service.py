from __future__ import annotations

import json
import time
import uuid
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.database import Database
from app.services.chaos import (
    ChaosCaseConfig,
    ChaosCaseGenerateRequest,
    ChaosPlan,
    compile_chaos_plan,
    generate_chaos_case,
)
from app.services.chaos_execution import ChaosActionExecutor, ChaosAssertionEvaluator
from app.services.chaos_recording_adapter import ChaosRecordingAdapter
from app.services.chaos_topology_runtime import ChaosTopologyHandle, ChaosTopologyRuntime
from app.services.execution_queue import (
    ExecutionCancelled,
    ExecutionContext,
    PersistentExecutionQueue,
    target_resource_id,
)
from app.services.network_chaos_injector import NetworkChaosInjector
from app.storage.schema import chaos_experiments, chaos_plans, chaos_recovery_records, chaos_runs


class ChaosPreconditionFailed(RuntimeError):
    pass


class ChaosRunCreate(BaseModel):
    case: ChaosCaseConfig
    priority: int = Field(default=50, ge=0, le=100)


class ChaosPreflightRequest(BaseModel):
    case: ChaosCaseConfig


class ChaosExperimentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=512, pattern=r"\S")
    description: str = Field(default="", max_length=4000)
    owner: str = Field(default="", max_length=255)
    tags: list[str] = Field(default_factory=list, max_length=30)
    case: ChaosCaseConfig


class ChaosExperimentVersionCreate(BaseModel):
    case: ChaosCaseConfig
    name: str | None = Field(default=None, min_length=1, max_length=512, pattern=r"\S")
    description: str | None = Field(default=None, max_length=4000)
    owner: str | None = Field(default=None, max_length=255)
    tags: list[str] | None = Field(default=None, max_length=30)


class ChaosExperimentCopy(BaseModel):
    name: str = Field(min_length=1, max_length=512, pattern=r"\S")
    owner: str | None = Field(default=None, max_length=255)
    version: int | None = Field(default=None, ge=1)


class ChaosExperimentRunCreate(BaseModel):
    priority: int = Field(default=50, ge=0, le=100)
    version: int | None = Field(default=None, ge=1)


class ChaosCampaignVariant(BaseModel):
    name: str = Field(min_length=1, max_length=255, pattern=r"\S")
    case: ChaosCaseConfig


class ChaosCampaignCreate(BaseModel):
    variants: list[ChaosCampaignVariant] = Field(min_length=1, max_length=50)
    repetitions: int = Field(default=1, ge=1, le=20)
    include_control: bool = True
    priority: int = Field(default=50, ge=0, le=100)


class ChaosRunService:
    """Persist and execute topology, faults, actions, and assertions through the worker queue."""

    TERMINAL_STATUSES = {
        "precondition_failed",
        "cleanup_failed",
        "inconclusive",
        "interrupted",
        "cleanup_acknowledged",
        "topology_validated",
        "faults_executed",
        "passed",
        "assertions_failed",
        "failed",
        "canceled",
    }

    def __init__(
        self,
        database: Database,
        queue: PersistentExecutionQueue,
        runtime: ChaosTopologyRuntime,
        artifact_root: Path,
        network_injector: NetworkChaosInjector | None = None,
        action_executor: ChaosActionExecutor | None = None,
        assertion_evaluator: ChaosAssertionEvaluator | None = None,
        recording_adapter: ChaosRecordingAdapter | None = None,
        clock: Callable[[], float] = time.monotonic,
        wait_until: Callable[[float, ExecutionContext], None] | None = None,
        recover_on_start: bool = True,
    ) -> None:
        self.database = database
        self.queue = queue
        self.runtime = runtime
        self.artifact_root = artifact_root
        self.network_injector = network_injector
        self.action_executor = action_executor
        self.assertion_evaluator = assertion_evaluator
        self.recording_adapter = recording_adapter
        self.clock = clock
        self.wait_until = wait_until or self._default_wait_until
        self.database.initialize_schema()
        if recover_on_start:
            self.queue.recover_expired()
            self._reconcile_recovery_records()

    def generate_case(
        self, request: ChaosCaseGenerateRequest
    ) -> tuple[ChaosCaseConfig, ChaosPlan, dict[str, Any] | None]:
        recording_info = None
        recording_payload = None
        if request.recording_id:
            if self.recording_adapter is None:
                raise RuntimeError("chaos recording adapter is not configured")
            recording_info = self.recording_adapter.describe(request.recording_id)
            recording_payload = {"chaos_description": recording_info}
        case = generate_chaos_case(request, recording_payload)
        plan = compile_chaos_plan(case)
        self._validate_recording_actions(plan)
        return case, plan, recording_info

    def recording_timeline(self, recording_id: str) -> dict[str, Any]:
        if self.recording_adapter is None:
            raise RuntimeError("chaos recording adapter is not configured")
        return self.recording_adapter.semantic_timeline(recording_id)

    def preflight(self, request: ChaosPreflightRequest) -> dict[str, Any]:
        plan = compile_chaos_plan(request.case)
        self._validate_recording_actions(plan)
        runtime_preflight = getattr(self.runtime, "preflight", None)
        if callable(runtime_preflight):
            runtime_report = runtime_preflight(plan)
        else:
            runtime_report = {
                "ready": False,
                "checks": [{
                    "id": "runtime_preflight",
                    "kind": "runtime",
                    "status": "unavailable",
                    "detail": "Topology runtime does not expose non-mutating preflight checks",
                }],
            }

        active_leases = {
            str(item.get("target_id")): item for item in self.queue.list_resource_leases()
        }
        resource_checks = []
        for platform, target_id in self._required_resources(plan):
            resource_id = target_resource_id(platform, target_id)
            lease = active_leases.get(resource_id)
            resource_checks.append({
                "id": f"resource_{resource_id.replace(':', '_')}",
                "kind": "resource",
                "status": "waiting" if lease else "available",
                "detail": (
                    f"Resource {resource_id} is occupied by job {lease.get('job_id')}"
                    if lease
                    else f"Resource {resource_id} is available"
                ),
                "resource_id": resource_id,
                "blocking_job_id": lease.get("job_id") if lease else None,
            })
        checks = [*runtime_report.get("checks", []), *resource_checks]
        runnable = all(item.get("status") != "failed" for item in checks)
        ready_now = (
            runnable
            and bool(runtime_report.get("ready"))
            and all(item.get("status") != "waiting" for item in checks)
        )
        return {
            "valid": True,
            "runnable": runnable,
            "ready_now": ready_now,
            "plan_digest": plan.digest,
            "required_resources": [item["resource_id"] for item in resource_checks],
            "checks": checks,
        }

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _normalize_tags(tags: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in tags:
            value = str(raw).strip()
            key = value.casefold()
            if not value or key in seen:
                continue
            if len(value) > 64:
                raise ValueError("实验标签不能超过 64 个字符")
            seen.add(key)
            normalized.append(value)
        return normalized

    def create_experiment(self, request: ChaosExperimentCreate) -> dict[str, Any]:
        plan = compile_chaos_plan(request.case)
        self._validate_recording_actions(plan)
        experiment_id = str(uuid.uuid4())
        revision_id = str(uuid.uuid4())
        created_at = self._now()
        with self.database.engine.begin() as connection:
            connection.execute(chaos_experiments.insert().values(
                id=revision_id,
                experiment_id=experiment_id,
                version=1,
                name=request.name.strip(),
                description=request.description.strip(),
                owner=request.owner.strip(),
                tags=json.dumps(self._normalize_tags(request.tags), ensure_ascii=False),
                config=request.case.model_dump_json(),
                plan_digest=plan.digest,
                created_at=created_at,
            ))
        result = self.get_experiment(experiment_id)
        assert result is not None
        return result

    def create_experiment_version(
        self, experiment_id: str, request: ChaosExperimentVersionCreate
    ) -> dict[str, Any]:
        plan = compile_chaos_plan(request.case)
        self._validate_recording_actions(plan)
        with self.database.engine.begin() as connection:
            latest = connection.execute(
                select(chaos_experiments)
                .where(chaos_experiments.c.experiment_id == experiment_id)
                .order_by(chaos_experiments.c.version.desc())
                .limit(1)
                .with_for_update()
            ).mappings().first()
            if latest is None:
                raise KeyError(experiment_id)
            version = int(latest["version"]) + 1
            revision_id = str(uuid.uuid4())
            connection.execute(chaos_experiments.insert().values(
                id=revision_id,
                experiment_id=experiment_id,
                version=version,
                name=(request.name.strip() if request.name is not None else latest["name"]),
                description=(request.description.strip() if request.description is not None else latest["description"]),
                owner=(request.owner.strip() if request.owner is not None else latest["owner"]),
                tags=json.dumps(
                    self._normalize_tags(request.tags) if request.tags is not None else json.loads(latest["tags"] or "[]"),
                    ensure_ascii=False,
                ),
                config=request.case.model_dump_json(),
                plan_digest=plan.digest,
                created_at=self._now(),
            ))
        result = self.get_experiment(experiment_id, version)
        assert result is not None
        return result

    def list_experiments(
        self, limit: int = 50, query: str = "", tag: str = "", owner: str = ""
    ) -> list[dict[str, Any]]:
        latest_versions = (
            select(
                chaos_experiments.c.experiment_id,
                func.max(chaos_experiments.c.version).label("version"),
            )
            .group_by(chaos_experiments.c.experiment_id)
            .subquery()
        )
        statement = select(chaos_experiments).join(
            latest_versions,
            (chaos_experiments.c.experiment_id == latest_versions.c.experiment_id)
            & (chaos_experiments.c.version == latest_versions.c.version),
        )
        if query.strip():
            pattern = f"%{query.strip()}%"
            statement = statement.where(
                chaos_experiments.c.name.ilike(pattern)
                | chaos_experiments.c.description.ilike(pattern)
            )
        if owner.strip():
            statement = statement.where(chaos_experiments.c.owner == owner.strip())
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                statement.order_by(chaos_experiments.c.created_at.desc()).limit(max(1, min(limit, 100)))
            ).mappings().all()
        results = [self._decode_experiment(row) for row in rows]
        wanted_tag = tag.strip().casefold()
        if wanted_tag:
            results = [item for item in results if wanted_tag in {value.casefold() for value in item["tags"]}]
        return results

    def get_experiment(self, experiment_id: str, version: int | None = None) -> dict[str, Any] | None:
        statement = select(chaos_experiments).where(chaos_experiments.c.experiment_id == experiment_id)
        if version is not None:
            statement = statement.where(chaos_experiments.c.version == version)
        else:
            statement = statement.order_by(chaos_experiments.c.version.desc()).limit(1)
        with self.database.engine.connect() as connection:
            row = connection.execute(statement).mappings().first()
        return self._decode_experiment(row) if row else None

    def list_experiment_versions(self, experiment_id: str) -> list[dict[str, Any]]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                select(chaos_experiments)
                .where(chaos_experiments.c.experiment_id == experiment_id)
                .order_by(chaos_experiments.c.version.desc())
            ).mappings().all()
        if not rows:
            raise KeyError(experiment_id)
        return [self._decode_experiment(row) for row in rows]

    def copy_experiment(self, experiment_id: str, request: ChaosExperimentCopy) -> dict[str, Any]:
        source = self.get_experiment(experiment_id, request.version)
        if source is None:
            raise KeyError(experiment_id)
        return self.create_experiment(ChaosExperimentCreate(
            name=request.name,
            description=source["description"],
            owner=source["owner"] if request.owner is None else request.owner,
            tags=source["tags"],
            case=ChaosCaseConfig.model_validate(source["case"]),
        ))

    def create_experiment_run(
        self, experiment_id: str, request: ChaosExperimentRunCreate
    ) -> dict[str, Any]:
        experiment = self.get_experiment(experiment_id, request.version)
        if experiment is None:
            raise KeyError(experiment_id)
        return self.create_run(
            ChaosRunCreate(case=ChaosCaseConfig.model_validate(experiment["case"]), priority=request.priority),
            experiment_revision_id=experiment["revision_id"],
        )

    def create_run(
        self, request: ChaosRunCreate, experiment_revision_id: str | None = None,
        *, campaign_id: str | None = None, variant_name: str = "default",
        repeat_index: int = 1, is_control: bool = False,
    ) -> dict[str, Any]:
        plan = compile_chaos_plan(request.case)
        self._validate_recording_actions(plan)
        plan_id = str(uuid.uuid4())
        run_id = str(uuid.uuid4())
        artifact_dir = self.artifact_root / run_id
        created_at = self._now()
        resources = self._required_resources(plan)
        environment_snapshot = self._environment_snapshot(plan)
        with self.database.engine.begin() as connection:
            existing = connection.execute(
                select(chaos_plans.c.id).where(chaos_plans.c.digest == plan.digest)
            ).first()
            if existing:
                plan_id = existing.id
            else:
                connection.execute(
                    chaos_plans.insert().values(
                        id=plan_id,
                        case_id=plan.case_id,
                        digest=plan.digest,
                        config=request.case.model_dump_json(),
                        plan=plan.model_dump_json(),
                        created_at=created_at,
                    )
                )
            connection.execute(
                chaos_runs.insert().values(
                    id=run_id,
                    plan_id=plan_id,
                    experiment_revision_id=experiment_revision_id,
                    campaign_id=campaign_id,
                    variant_name=variant_name,
                    repeat_index=repeat_index,
                    is_control=int(is_control),
                    environment_snapshot=json.dumps(environment_snapshot, ensure_ascii=False),
                    job_id="",
                    status="queued",
                    artifact_dir=str(artifact_dir),
                    topology_manifest="{}",
                    result="{}",
                    error="",
                    cancel_requested=0,
                    created_at=created_at,
                    started_at=None,
                    finished_at=None,
                )
            )
            connection.execute(chaos_recovery_records.insert().values(
                run_id=run_id,
                state="reserved",
                resources=json.dumps([
                    target_resource_id(platform, target_id) for platform, target_id in resources
                ], ensure_ascii=False),
                active_faults="[]",
                detail="等待 Worker 获取资源",
                created_at=created_at,
                updated_at=created_at,
            ))

        try:
            job = self.queue.enqueue(
                "chaos_run",
                {"run_id": run_id},
                job_key=f"chaos-run:{run_id}",
                target_platform="windows_server",
                target_id="local-windows-server",
                priority=request.priority,
                required_resources=resources,
            )
        except Exception as exc:
            self._update_run(
                run_id,
                status="failed",
                error=f"Failed to enqueue chaos run: {type(exc).__name__}: {exc}",
                finished_at=self._now(),
            )
            self._update_recovery(run_id, "recovered", detail="任务入队失败，未启动运行时资源")
            raise
        self._update_run(run_id, job_id=job["id"])
        result = self.get_run(run_id)
        assert result is not None
        return result

    def create_campaign(self, request: ChaosCampaignCreate) -> dict[str, Any]:
        """Expand explicit parameter variants into durable control/experiment runs."""
        campaign_id = str(uuid.uuid4())
        seen_names: set[str] = set()
        expanded: list[tuple[str, ChaosCaseConfig, int, bool]] = []
        for variant in request.variants:
            name = variant.name.strip()
            if name.casefold() in seen_names:
                raise ValueError(f"矩阵变体名称重复：{name}")
            seen_names.add(name.casefold())
            cases: list[tuple[str, ChaosCaseConfig, bool]] = [(name, variant.case, False)]
            if request.include_control:
                cases.insert(0, (f"{name}-control", self._control_case(variant.case), True))
            for repeat_index in range(1, request.repetitions + 1):
                for variant_name, case, is_control in cases:
                    self._validate_recording_actions(compile_chaos_plan(case))
                    expanded.append((variant_name, case, repeat_index, is_control))
        if len(expanded) > 100:
            raise ValueError("单个回归批次最多创建 100 条运行")
        runs = [self.create_run(
            ChaosRunCreate(case=case, priority=request.priority),
            campaign_id=campaign_id,
            variant_name=variant_name,
            repeat_index=repeat_index,
            is_control=is_control,
        ) for variant_name, case, repeat_index, is_control in expanded]
        return {"campaign_id": campaign_id, "run_count": len(runs), "runs": runs}

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.database.engine.connect() as connection:
            row = connection.execute(
                select(
                    chaos_runs,
                    chaos_plans.c.plan,
                    chaos_experiments.c.experiment_id,
                    chaos_experiments.c.version.label("experiment_version"),
                    chaos_experiments.c.name.label("experiment_name"),
                )
                .join(chaos_plans, chaos_runs.c.plan_id == chaos_plans.c.id)
                .outerjoin(
                    chaos_experiments,
                    chaos_runs.c.experiment_revision_id == chaos_experiments.c.id,
                )
                .where(chaos_runs.c.id == run_id)
            ).mappings().first()
        return self._decode_run(row) if row else None

    def list_runs(
        self, limit: int = 50, status: str = "", experiment_id: str = "",
        campaign_id: str = "", variant_name: str = "",
    ) -> list[dict[str, Any]]:
        statement = (
            select(
                chaos_runs,
                chaos_plans.c.plan,
                chaos_experiments.c.experiment_id,
                chaos_experiments.c.version.label("experiment_version"),
                chaos_experiments.c.name.label("experiment_name"),
            )
            .join(chaos_plans, chaos_runs.c.plan_id == chaos_plans.c.id)
            .outerjoin(chaos_experiments, chaos_runs.c.experiment_revision_id == chaos_experiments.c.id)
        )
        if status.strip():
            statement = statement.where(chaos_runs.c.status == status.strip())
        if experiment_id.strip():
            statement = statement.where(chaos_experiments.c.experiment_id == experiment_id.strip())
        if campaign_id.strip():
            statement = statement.where(chaos_runs.c.campaign_id == campaign_id.strip())
        if variant_name.strip():
            statement = statement.where(chaos_runs.c.variant_name == variant_name.strip())
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                statement.order_by(chaos_runs.c.created_at.desc())
                .limit(max(1, min(limit, 100)))
            ).mappings().all()
        return [self._decode_run(row) for row in rows]

    def campaign_report(self, campaign_id: str) -> dict[str, Any]:
        runs = self.list_runs(limit=100, campaign_id=campaign_id)
        if not runs:
            raise KeyError(campaign_id)
        terminal = [run for run in runs if run["status"] in self.TERMINAL_STATUSES]
        valid = [run for run in terminal if run["result"].get("experiment_validity") == "valid"]
        business_failed = [run for run in valid if run["result"].get("business_outcome") == "failed"]
        infrastructure_failed = [run for run in terminal if run["status"] in {"failed", "cleanup_failed", "interrupted"}]
        recovery_times = [
            float(item["elapsed_seconds"])
            for run in valid for item in run["result"].get("assertion_results", [])
            if item.get("phase") == "recovery" and item.get("passed") and item.get("elapsed_seconds") is not None
        ]
        by_variant: dict[str, dict[str, int]] = {}
        for run in runs:
            bucket = by_variant.setdefault(run.get("variant_name") or "default", {"total": 0, "valid": 0, "passed": 0, "failed": 0})
            bucket["total"] += 1
            if run["result"].get("experiment_validity") == "valid":
                bucket["valid"] += 1
            outcome = run["result"].get("business_outcome")
            if outcome in {"passed", "failed"}:
                bucket[outcome] += 1
        return {
            "campaign_id": campaign_id, "total_runs": len(runs), "terminal_runs": len(terminal),
            "valid_runs": len(valid), "business_failures": len(business_failed),
            "infrastructure_failures": len(infrastructure_failed),
            "business_failure_rate": round(len(business_failed) / len(valid), 4) if valid else None,
            "recovery_seconds": {
                "count": len(recovery_times),
                "average": round(sum(recovery_times) / len(recovery_times), 3) if recovery_times else None,
                "maximum": round(max(recovery_times), 3) if recovery_times else None,
            },
            "by_variant": by_variant, "runs": runs,
        }

    def compare_runs(self, run_ids: list[str]) -> dict[str, Any]:
        unique = list(dict.fromkeys(run_ids))
        if len(unique) < 2 or len(unique) > 20:
            raise ValueError("请选择 2 到 20 条运行进行对比")
        runs = []
        for run_id in unique:
            run = self.get_run(run_id)
            if run is None:
                raise KeyError(run_id)
            runs.append(run)
        return {"runs": [{
            "id": run["id"], "status": run["status"], "created_at": run["created_at"],
            "experiment_name": run.get("experiment_name"), "experiment_version": run.get("experiment_version"),
            "variant_name": run.get("variant_name"), "repeat_index": run.get("repeat_index"),
            "is_control": run.get("is_control"), "plan_digest": run["plan"].get("digest"),
            "experiment_validity": run["result"].get("experiment_validity"),
            "business_outcome": run["result"].get("business_outcome"),
            "cleanup_status": run["result"].get("cleanup_status"),
            "assertion_pass_count": run["result"].get("assertion_pass_count", 0),
            "assertion_count": run["result"].get("assertion_count", 0),
        } for run in runs]}

    def junit_xml(self, run_id: str) -> str:
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        results = run["result"].get("assertion_results") or []
        suite = ET.Element("testsuite", name=f"chaos:{run_id}")
        failures = errors = skipped = 0
        for result in results:
            case = ET.SubElement(suite, "testcase", name=str(result.get("assertion_id") or "assertion"), classname=f"chaos.{result.get('phase') or 'unknown'}")
            if not result.get("evidence_complete", True) or result.get("valid_sample_count", 1) == 0:
                ET.SubElement(case, "error", message=str(result.get("error") or "Assertion evidence incomplete"))
                errors += 1
            elif not result.get("passed"):
                failure = ET.SubElement(case, "failure", message=str(result.get("error") or "Assertion failed"))
                failure.text = json.dumps(result, ensure_ascii=False)
                failures += 1
        status = run["status"]
        if status == "assertions_failed" and failures == 0:
            case = ET.SubElement(suite, "testcase", name="run-status", classname="chaos.run")
            ET.SubElement(case, "failure", message="Chaos assertions failed without a failure result")
            failures += 1
        elif status != "passed" or not results:
            case = ET.SubElement(suite, "testcase", name="run-status", classname="chaos.run")
            message = str(run.get("error") or run["result"].get("message") or f"Chaos run status: {status}")
            ET.SubElement(case, "error", message=message)
            errors += 1
        suite.set("tests", str(len(suite)))
        suite.set("failures", str(failures)); suite.set("errors", str(errors)); suite.set("skipped", str(skipped))
        return ET.tostring(suite, encoding="unicode", xml_declaration=True)

    def list_recovery_records(self, state: str = "") -> list[dict[str, Any]]:
        statement = select(chaos_recovery_records).order_by(chaos_recovery_records.c.updated_at.desc())
        if state.strip():
            statement = statement.where(chaos_recovery_records.c.state == state.strip())
        with self.database.engine.connect() as connection:
            rows = connection.execute(statement.limit(100)).mappings().all()
        return [self._decode_recovery(row) for row in rows]

    def acknowledge_cleanup(self, run_id: str, note: str) -> dict[str, Any]:
        with self.database.engine.begin() as connection:
            row = connection.execute(select(chaos_runs).where(chaos_runs.c.id == run_id).with_for_update()).mappings().first()
            if row is None:
                raise KeyError(run_id)
            if row["status"] not in {"interrupted", "cleanup_failed"}:
                raise ValueError("只有资源被隔离的运行可以确认清理")
            job = self.queue.get(row["job_id"])
            if job and job["status"] in {"running", "queued", "dispatch_pending", "recovering"}:
                raise ValueError("Worker 尚未结束，不能解除资源隔离")
            result = json.loads(row["result"] or "{}")
            result["cleanup_acknowledgement"] = {"note": note, "at": self._now(), "previous_status": row["status"]}
            result["cleanup_status"] = "manually_confirmed"
            connection.execute(chaos_runs.update().where(chaos_runs.c.id == run_id).values(
                status="cleanup_acknowledged", result=json.dumps(result, ensure_ascii=False)))
        self._update_recovery(run_id, "manually_confirmed", active_faults=[], detail=note)
        return self.get_run(run_id)

    def observations(self, run_id: str, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        path = Path(run["artifact_dir"]) / "assertion_timeline.jsonl"
        items = []
        if path.is_file():
            with path.open(encoding="utf-8") as stream:
                for index, line in enumerate(stream):
                    if index < offset:
                        continue
                    try:
                        items.append(json.loads(line))
                    except json.JSONDecodeError:
                        break  # A running observer may still be writing the last line.
                    if len(items) > limit:
                        break
        return {"items": items[:limit], "next_offset": offset + limit if len(items) > limit else None}

    def request_cancel(self, run_id: str) -> dict[str, Any] | None:
        run = self.get_run(run_id)
        if run is None or run["status"] in self.TERMINAL_STATUSES:
            return run
        job = self.queue.get(run["job_id"]) if run.get("job_id") else None
        if job:
            self.queue.request_cancel(job["id"])
        fields: dict[str, Any] = {"cancel_requested": 1}
        if run["status"] == "queued":
            fields.update(status="canceled", finished_at=self._now())
        else:
            fields.update(status="canceling")
        self._update_run(run_id, **fields)
        if fields.get("status") == "canceled":
            self._update_recovery(run_id, "recovered", detail="排队期间取消，未启动运行时资源")
        return self.get_run(run_id)

    def execute_job(
        self, payload: dict[str, Any], context: ExecutionContext
    ) -> dict[str, Any]:
        run_id = str(payload["run_id"])
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(f"Chaos run not found: {run_id}")
        is_control = bool(run.get("is_control"))
        plan = ChaosPlan.model_validate(run["plan"])
        artifact_dir = Path(run["artifact_dir"])
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / "plan.json").write_text(
            plan.model_dump_json(indent=2), encoding="utf-8"
        )
        self._update_run(run_id, status="running", started_at=self._now(), error="")
        self._set_progress(run_id, "starting_topology", "正在启动专服和客户端", 5)
        handle: ChaosTopologyHandle | None = None
        topology_manifest: dict[str, Any] = {}
        completed_faults: list[dict[str, Any]] = []
        control_windows: list[dict[str, Any]] = []
        fault_started_clock: dict[str, float] = {}
        action_results: list[dict[str, Any]] = []
        assertion_results: list[dict[str, Any]] = []
        observer_stop = threading.Event()
        def check_observer():
            context.raise_if_cancelled()
            if observer_stop.is_set():
                raise ExecutionCancelled("Observation stopped for cleanup")
        observer_context = SimpleNamespace(raise_if_cancelled=check_observer)
        observations = []
        fault_observation_stops = {}
        started_by_fault: dict[str, dict[str, Any]] = {}
        pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="chaos-observer")
        error = ""
        status = "failed"
        result = {}
        interrupted = None
        try:
            context.raise_if_cancelled()
            handle = self.runtime.prepare(plan, run_id, artifact_dir, context)
            self._update_recovery(run_id, "active", detail="拓扑已启动")
            self._set_progress(run_id, "topology_ready", "服务端与客户端已连接", 20)
            context.raise_if_cancelled()
            topology_manifest = self._read_json(
                artifact_dir / "topology_runtime.json", fallback={}
            )
            if self.network_injector is None:
                status = "topology_validated"
                result = {
                    "execution_scope": "topology_only",
                    "topology_ready": True,
                    "faults_executed": False,
                    "assertions_evaluated": False,
                    "message": (
                        "All chaos roles reached the readiness barrier. "
                        "Fault injection is not enabled in this service instance."
                    ),
                }
            else:
                timeline_origin = self.clock()
                full_execution = (
                    self.action_executor is not None and self.assertion_evaluator is not None
                )
                if full_execution:
                    self._set_progress(run_id, "preparing_environment", "正在准备录制场景环境", 28)
                    self.action_executor.prepare_environment(
                        handle, plan, artifact_dir, context
                    )
                    timeline_origin = self.clock()
                    # ReplayBridge can connect before map travel, possession, and Lyra
                    # experience loading finish. Sample the steady state at the end of
                    # the declared warmup window, immediately before the first fault.
                    self.wait_until(timeline_origin + plan.warmup_seconds, context)
                    self._set_progress(run_id, "steady_state", "稳态检查完成，准备执行回放", 38)
                    assertion_results.extend(
                        self.assertion_evaluator.evaluate_phase(
                            handle, plan, "steady_state", artifact_dir, context
                        )
                    )
                    if not assertion_results or not all(item["passed"] for item in assertion_results):
                        raise ChaosPreconditionFailed("初始稳态不满足，实验未执行")
                events: list[tuple[float, int, str, Any]] = []
                for action in plan.actions:
                    action_priority = {
                        "start_performance_fault": 1,
                        "resume_replay": 2,
                        "query_state": 3,
                        "query_authority_pair": 3,
                        "stop_performance_fault": -1,
                    }.get(action.action, 1)
                    events.append((action.at_seconds, action_priority, "action", action))
                for fault in plan.faults:
                    events.append((fault.planned_start_seconds, 0, "fault_start", fault))
                    events.append(
                        (
                            fault.planned_start_seconds + fault.duration_seconds,
                            -1,
                            "fault_stop",
                            fault,
                        )
                    )
                performance_observation_faults: dict[str, Any] = {}
                schedule_delay = 0.0
                for planned_at, _priority, event_type, item in sorted(
                    events, key=lambda event: (event[0], event[1], event[3].model_dump_json())
                ):
                    deadline = timeline_origin + planned_at + schedule_delay
                    if self.clock() > deadline:
                        schedule_delay += self.clock() - deadline
                        deadline = timeline_origin + planned_at + schedule_delay
                    self.wait_until(deadline, context)
                    if event_type == "action":
                        if self.action_executor is not None:
                            performance_fault_id = str(
                                item.parameters.get("fault_id")
                                or (item.parameters.get("fault") or {}).get("id")
                                or ""
                            )
                            if is_control and item.action in {
                                "start_performance_fault", "stop_performance_fault"
                            }:
                                if full_execution and item.action == "start_performance_fault":
                                    payload = item.parameters.get("fault") or {}
                                    observed_fault = SimpleNamespace(
                                        fault_id=performance_fault_id,
                                        duration_seconds=float(payload.get("duration_seconds") or 0),
                                    )
                                    performance_observation_faults[performance_fault_id] = observed_fault
                                    fault_started_clock[performance_fault_id] = self.clock()
                                    fault_observation_stops[performance_fault_id] = threading.Event()
                                    observations.append(pool.submit(
                                        self.assertion_evaluator.evaluate_phase,
                                        handle, plan, "during_fault", artifact_dir, observer_context,
                                        fault=observed_fault, phase_origin=self.clock(),
                                        observation_seconds=observed_fault.duration_seconds,
                                        stop_event=fault_observation_stops[performance_fault_id],
                                    ))
                                elif full_execution and performance_fault_id in performance_observation_faults:
                                    fault_observation_stops[performance_fault_id].set()
                                    control_windows.append({
                                        "fault_id": performance_fault_id,
                                        "duration_seconds": round(
                                            self.clock() - fault_started_clock.pop(performance_fault_id), 3
                                        ),
                                    })
                                    observations.append(pool.submit(
                                        self.assertion_evaluator.evaluate_phase,
                                        handle, plan, "recovery", artifact_dir, observer_context,
                                        fault=performance_observation_faults[performance_fault_id],
                                        phase_origin=self.clock(),
                                    ))
                                continue
                            message = (
                                "正在执行录制动作"
                                if item.action == "start_replay"
                                else "正在注入 UE 内部故障"
                                if item.action == "start_performance_fault"
                                else "正在恢复 UE 内部故障"
                                if item.action == "stop_performance_fault"
                                else "正在采集客户端状态"
                            )
                            self._set_progress(run_id, "replaying", message, 45)
                            action_result = self.action_executor.execute(
                                handle, item, artifact_dir, context
                            )
                            action_results.append(action_result)
                            if item.action == "start_performance_fault":
                                fault_started_clock[performance_fault_id] = self.clock()
                            elif item.action == "stop_performance_fault":
                                duration = max(0.0, self.clock() - fault_started_clock.pop(performance_fault_id, self.clock()))
                                if action_result.get("fault_result"):
                                    action_result["fault_result"]["observed_duration_seconds"] = round(duration, 3)
                                if performance_fault_id in fault_observation_stops:
                                    fault_observation_stops[performance_fault_id].set()
                            if action_result.get("fault_result"):
                                completed_faults.append(action_result["fault_result"])
                            if action_result.get("assertion_result"):
                                assertion_results.append(action_result["assertion_result"])
                            if full_execution and item.action == "start_performance_fault":
                                payload = item.parameters.get("fault") or {}
                                observed_fault = SimpleNamespace(
                                    fault_id=str(payload.get("id") or ""),
                                    duration_seconds=float(payload.get("duration_seconds") or 0),
                                )
                                performance_observation_faults[observed_fault.fault_id] = observed_fault
                                started_by_fault[observed_fault.fault_id] = {"provider": "LyraTestAgent"}
                                self._update_recovery(run_id, "active", active_faults=sorted(started_by_fault), detail=f"UE 故障已施加：{observed_fault.fault_id}")
                                fault_observation_stops[observed_fault.fault_id] = threading.Event()
                                observations.append(pool.submit(
                                    self.assertion_evaluator.evaluate_phase,
                                    handle, plan, "during_fault", artifact_dir, observer_context,
                                    fault=observed_fault, phase_origin=self.clock(),
                                    observation_seconds=observed_fault.duration_seconds,
                                    stop_event=fault_observation_stops[observed_fault.fault_id],
                                ))
                            elif full_execution and item.action == "stop_performance_fault":
                                started_by_fault.pop(performance_fault_id, None)
                                self._update_recovery(run_id, "active", active_faults=sorted(started_by_fault), detail=f"UE 故障已恢复：{performance_fault_id}")
                                observed_fault = performance_observation_faults.get(performance_fault_id)
                                if observed_fault is not None:
                                    observations.append(pool.submit(
                                        self.assertion_evaluator.evaluate_phase,
                                        handle, plan, "recovery", artifact_dir, observer_context,
                                        fault=observed_fault, phase_origin=self.clock(),
                                    ))
                    elif event_type == "fault_start":
                        self._set_progress(
                            run_id,
                            "control_window" if is_control else "injecting_fault",
                            f"正在观察无故障对照窗口：{item.fault_id}" if is_control
                            else f"正在注入 {item.type}：{item.fault_id}",
                            58,
                        )
                        if not is_control:
                            started_by_fault[item.fault_id] = self.network_injector.start_fault(
                                handle, plan, item, artifact_dir, context
                            )
                            self._update_recovery(run_id, "active", active_faults=sorted(started_by_fault), detail=f"故障已施加：{item.fault_id}")
                        fault_started_at = self.clock()
                        fault_started_clock[item.fault_id] = fault_started_at
                        fault_observation_stops[item.fault_id] = threading.Event()
                        if full_execution:
                            observations.append(pool.submit(
                                self.assertion_evaluator.evaluate_phase,
                                handle, plan, "during_fault", artifact_dir, observer_context,
                                fault=item, phase_origin=fault_started_at,
                                observation_seconds=item.duration_seconds,
                                stop_event=fault_observation_stops[item.fault_id],
                            ))
                        if not is_control:
                            link = next(
                                link for link in plan.topology.links if link.link_id == item.link_id
                            )
                            started_by_fault[item.fault_id]["overlay"] = self._show_fault_overlay(
                                handle,
                                phase="active",
                                fault_type=item.type,
                                target_role_id=link.source_role_id,
                                duration_seconds=item.duration_seconds,
                                detail=" | ".join(
                                    f"{key}={value}"
                                    for key, value in item.parameters.model_dump(
                                        exclude_none=True
                                    ).items()
                                ) or f"direction={item.direction}",
                                artifact_dir=artifact_dir,
                            )
                    else:
                        self._set_progress(run_id, "recovering", "正在验证恢复状态", 76)
                        if is_control:
                            control_windows.append({
                                "fault_id": item.fault_id,
                                "duration_seconds": round(
                                    self.clock() - fault_started_clock.pop(item.fault_id), 3
                                ),
                            })
                        else:
                            stop_requested_at = self.clock()
                            stopped = self.network_injector.stop_fault(item, artifact_dir, context)
                            started = started_by_fault.pop(item.fault_id, {})
                            self._update_recovery(run_id, "active", active_faults=sorted(started_by_fault), detail=f"故障已恢复：{item.fault_id}")
                            observed_duration = max(0.0, stop_requested_at - fault_started_clock.pop(item.fault_id))
                        fault_observation_stops[item.fault_id].set()
                        if full_execution:
                            observations.append(pool.submit(
                                self.assertion_evaluator.evaluate_phase,
                                handle, plan, "recovery", artifact_dir, observer_context,
                                fault=item, phase_origin=self.clock(),
                            ))
                        if not is_control:
                            link = next(
                                link for link in plan.topology.links if link.link_id == item.link_id
                            )
                            stopped["overlay"] = self._show_fault_overlay(
                                handle,
                                phase="recovery",
                                fault_type=item.type,
                                target_role_id=link.source_role_id,
                                duration_seconds=3.0,
                                detail="network restored; validating convergence",
                                artifact_dir=artifact_dir,
                            )
                            completed_faults.append(
                                {
                                    "fault_id": item.fault_id,
                                    "fault_type": item.type,
                                    "observed_duration_seconds": round(observed_duration, 3),
                                    "start_event": started.get("runtime_event", {}),
                                    "stop_event": stopped["runtime_event"],
                                    "start_overlay": started.get("overlay", []),
                                    "stop_overlay": stopped.get("overlay", []),
                                }
                            )
                if full_execution:
                    self._set_progress(run_id, "finishing_replay", "正在等待录制动作完成", 88)
                    self.action_executor.finish_pending_replays(
                        handle, action_results, artifact_dir, context
                    )
                if full_execution:
                    observed_results = [observation.result() for observation in observations]
                    for observed in observed_results:
                        assertion_results.extend(observed)
                    self._set_progress(run_id, "cooldown", "正在持续观察恢复后的业务状态", 92)
                    cooldown_origin = self.clock()
                    assertion_results.extend(self.assertion_evaluator.evaluate_phase(
                        handle, self._cooldown_plan(plan), "cooldown", artifact_dir,
                        context, phase_origin=cooldown_origin,
                        observation_seconds=plan.cooldown_seconds,
                    ))
                    self.wait_until(cooldown_origin + plan.cooldown_seconds, context)
                    network_evidence = self._network_business_evidence(
                        plan, action_results, completed_faults, is_control=is_control
                    )
                    missing_network_evidence = [
                        item["fault_id"] for item in network_evidence if not item["complete"]
                    ]
                    expected_windows = [
                        (fault.fault_id, fault.duration_seconds) for fault in plan.faults
                    ] + [
                        (str((action.parameters.get("fault") or {}).get("id") or ""),
                         float((action.parameters.get("fault") or {}).get("duration_seconds") or 0))
                        for action in plan.actions if action.action == "start_performance_fault"
                    ]
                    short_faults = [
                        fault_id for fault_id, expected_seconds in expected_windows
                        if not is_control and not any(
                            completed.get("fault_id") == fault_id
                            and self._duration_satisfied(
                                expected_seconds, completed.get("observed_duration_seconds", 0)
                            )
                            for completed in completed_faults
                        )
                    ]
                    short_control_windows = [
                        fault_id for fault_id, expected_seconds in expected_windows
                        if is_control and not any(
                            window.get("fault_id") == fault_id
                            and self._duration_satisfied(
                                expected_seconds, window.get("duration_seconds", 0)
                            )
                            for window in control_windows
                        )
                    ]
                    assertions_passed = bool(assertion_results) and all(item["passed"] for item in assertion_results)
                    status = "passed" if assertions_passed else "assertions_failed"
                    evaluated_ids = {item["assertion_id"] for item in assertion_results}
                    missing_assertions = sorted({item.assertion_id for item in plan.assertions} - evaluated_ids)
                    evidence_missing = missing_assertions or missing_network_evidence or short_faults or short_control_windows or any(
                        item.get("valid_sample_count", 1) == 0 or not item.get("evidence_complete", True)
                        for item in assertion_results
                    )
                    if evidence_missing:
                        status = "inconclusive"
                    result = {
                        "execution_scope": "full_chaos_case",
                        "outcome": "passed" if assertions_passed else "failed",
                        "topology_ready": True,
                        "faults_executed": not is_control,
                        "is_control": is_control,
                        "fault_count": len(completed_faults),
                        "fault_results": completed_faults,
                        "control_windows": control_windows,
                        "network_business_evidence": network_evidence,
                        "missing_network_business_evidence": missing_network_evidence,
                        "short_faults": short_faults,
                        "short_control_windows": short_control_windows,
                        "actions_executed": True,
                        "action_count": len(action_results),
                        "action_results": action_results,
                        "assertions_evaluated": True,
                        "assertion_count": len(assertion_results),
                        "assertion_pass_count": sum(
                            1 for item in assertion_results if item["passed"]
                        ),
                        "assertion_results": assertion_results,
                        "missing_assertions": missing_assertions,
                        "progress": {
                            "phase": "completed",
                            "message": "混沌测试执行完成",
                            "percent": 100,
                        },
                        "message": (
                            "Chaos case passed all assertions."
                            if assertions_passed
                            else "One or more chaos assertions failed."
                        ),
                    }
                    if evidence_missing:
                        result.update(outcome="inconclusive", message="缺少有效采样、完整故障时长或业务链路证据，无法判定业务结果")
                else:
                    status = "topology_validated" if is_control else "faults_executed"
                    result = {
                        "execution_scope": "fault_injection_only",
                        "topology_ready": True,
                        "faults_executed": not is_control,
                        "is_control": is_control,
                        "fault_count": len(completed_faults),
                        "fault_results": completed_faults,
                        "control_windows": control_windows,
                        "actions_executed": False,
                        "assertions_evaluated": False,
                        "message": (
                            "All planned network faults were applied and restored. "
                            "Action or assertion execution is not enabled in this service instance."
                        ),
                    }
        except Exception as exc:
            interrupted = exc
            error = f"{type(exc).__name__}: {exc}"
            status = ("canceled" if isinstance(exc, ExecutionCancelled) else
                      "precondition_failed" if isinstance(exc, ChaosPreconditionFailed) else "failed")
            result = {
                "execution_scope": "full_chaos_case",
                "outcome": "inconclusive" if status in {"canceled", "precondition_failed"} else "failed",
                "topology_ready": bool(topology_manifest),
                "faults_executed": bool(completed_faults),
                "fault_count": len(completed_faults), "fault_results": completed_faults,
                "actions_executed": bool(action_results), "action_count": len(action_results),
                "action_results": action_results, "assertions_evaluated": bool(assertion_results),
                "message": str(exc),
            }
        finally:
            observer_stop.set()
            pool.shutdown(wait=True, cancel_futures=True)
            self._update_recovery(run_id, "recovering", active_faults=sorted(started_by_fault), detail="正在执行兜底清理")
            # Keep evidence gathered before cancellation or infrastructure failure.
            if interrupted is not None:
                for observation in observations:
                    if not observation.cancelled() and observation.exception() is None:
                        assertion_results.extend(observation.result())
                result.update(assertion_results=assertion_results,
                    assertion_count=len(assertion_results),
                    assertion_pass_count=sum(bool(a.get("passed")) for a in assertion_results))
            try:
                if isinstance(interrupted, ExecutionCancelled):
                    self._update_run(run_id, status="recovering")
                self._set_progress(run_id, "cleaning_up", "正在恢复故障并关闭客户端和专服", 95)
            except Exception as progress_error:
                result["progress_error"] = str(progress_error)
            cleanup_errors = self._cleanup(handle, artifact_dir, getattr(interrupted, "cleanup_errors", []))
            result["cleanup_errors"] = cleanup_errors
            result["cleanup_status"] = "failed" if cleanup_errors else "completed"
            result["fault_reports"] = [
                item["receipt"]["fault_report"] for item in action_results
                if item.get("receipt", {}).get("fault_report")
            ]
            for fault_report in self._read_jsonl(artifact_dir / "fault_execution_reports.jsonl"):
                if not any(item.get("fault_id") == fault_report.get("fault_id") for item in result["fault_reports"]):
                    result["fault_reports"].append(fault_report)
            result["experiment_validity"] = "valid" if status in {"passed", "assertions_failed"} else "inconclusive"
            result["business_outcome"] = ("passed" if status == "passed" else
                                           "failed" if status == "assertions_failed" else "inconclusive")
            if cleanup_errors:
                status = "cleanup_failed"
                error = " | ".join(filter(None, [error, *cleanup_errors]))
                result["outcome"] = "failed"
                self._update_recovery(run_id, "failed", active_faults=sorted(started_by_fault), detail=" | ".join(cleanup_errors))
            else:
                self._update_recovery(run_id, "recovered", active_faults=[], detail="故障与拓扑清理已完成")
            current = self.get_run(run_id)
            if current and current["status"] in {"interrupted", "cleanup_acknowledged"}:
                status = current["status"]
                result.update(experiment_validity="inconclusive", business_outcome="inconclusive", outcome="inconclusive")
                error = error or current["error"]
                if status == "cleanup_acknowledged":
                    result["cleanup_acknowledgement"] = current["result"].get("cleanup_acknowledgement")
                    result["cleanup_status"] = "manually_confirmed"
            result["network_fault_timeline"] = self._read_jsonl(artifact_dir / "network_fault_timeline.jsonl")
            result["action_timeline"] = self._read_jsonl(artifact_dir / "action_timeline.jsonl")
            result["unified_timeline"] = self._build_unified_timeline(artifact_dir)
            result["progress"] = {"phase": status, "percent": 100,
                "message": "环境清理失败，需要处理" if cleanup_errors else "运行结束，环境清理完成"}
            try:
                (artifact_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as artifact_error:
                result["artifact_error"] = str(artifact_error)
                error = " | ".join(filter(None, [error, f"Report persistence failed: {artifact_error}"]))
                if status not in {"cleanup_failed", "interrupted", "cleanup_acknowledged"}:
                    status = "failed"
                result["outcome"] = "failed"
                result["progress"].update(phase=status, message="运行报告落盘失败")
                if interrupted is None:
                    interrupted = RuntimeError(error)
            self._update_run(run_id, status=status, error=error,
                cancel_requested=int(isinstance(interrupted, ExecutionCancelled)),
                topology_manifest=json.dumps(self._read_json(artifact_dir / "topology_runtime.json", topology_manifest), ensure_ascii=False),
                result=json.dumps(result, ensure_ascii=False), finished_at=self._now())
        if interrupted is not None and not isinstance(interrupted, ChaosPreconditionFailed):
            raise interrupted
        if cleanup_errors:
            raise RuntimeError("Chaos cleanup failed: " + "; ".join(cleanup_errors))
        return {"run_id": run_id, "status": status, **result}

    def _cleanup(self, handle, artifact_dir, initial_errors=()):
        errors = list(initial_errors)
        operations = []
        if self.network_injector is not None:
            operations.append(("network", lambda: self.network_injector.restore_all(artifact_dir)))
        if self.action_executor is not None:
            operations.append(("performance", lambda: self.action_executor.restore_all_performance_faults(artifact_dir)))
        if handle is not None:
            operations.append(("topology", lambda: self.runtime.stop(handle)))
        for name, operation in operations:
            try:
                errors.extend(operation() or [])
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
        try:
            (artifact_dir / "cleanup.json").write_text(json.dumps({
                "status": "failed" if errors else "completed", "errors": errors,
                "finished_at": self._now(),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            errors.append(f"Cleanup evidence persistence failed: {exc}")
        return errors

    def _show_fault_overlay(
        self,
        handle: ChaosTopologyHandle | None,
        **payload: Any,
    ) -> list[dict[str, Any]]:
        if handle is None or self.action_executor is None:
            return []
        show = getattr(self.action_executor, "show_fault_overlay", None)
        if not callable(show):
            return []
        return show(handle, **payload)

    def _default_wait_until(self, deadline: float, context: ExecutionContext) -> None:
        while self.clock() < deadline:
            context.raise_if_cancelled()
            time.sleep(min(0.1, max(0.0, deadline - self.clock())))

    def _set_progress(self, run_id: str, phase: str, message: str, percent: int) -> None:
        self._update_run(
            run_id,
            result=json.dumps(
                {
                    "execution_scope": "full_chaos_case",
                    "progress": {
                        "phase": phase,
                        "message": message,
                        "percent": max(0, min(100, percent)),
                    },
                    "message": message,
                },
                ensure_ascii=False,
            ),
        )

    def _validate_recording_actions(self, plan: ChaosPlan) -> None:
        recording_actions = [
            action
            for action in plan.actions
            if action.action == "start_replay" and action.parameters.get("recording_id")
        ]
        if not recording_actions:
            return
        if self.recording_adapter is None:
            raise RuntimeError("recording-backed chaos replay is not configured")
        recording_info_by_id: dict[str, dict[str, Any]] = {}
        for action in recording_actions:
            recording_id = str(action.parameters["recording_id"])
            info = recording_info_by_id.setdefault(
                recording_id, self.recording_adapter.describe(recording_id)
            )
            if info["map_name"] != plan.map_name:
                raise ValueError(
                    f"recording {info['recording_id']} uses map {info['map_name']}, "
                    f"but the chaos case uses {plan.map_name}"
                )
        link_by_id = {link.link_id: link for link in plan.topology.links}
        for fault in plan.faults:
            client_role_id = link_by_id[fault.link_id].source_role_id
            fault_end = fault.planned_start_seconds + fault.duration_seconds
            covering_actions = []
            for action in recording_actions:
                if action.role_id != client_role_id:
                    continue
                info = recording_info_by_id[str(action.parameters["recording_id"])]
                replay_end = action.at_seconds + float(info["duration_seconds"])
                if action.at_seconds <= fault.planned_start_seconds and replay_end >= fault_end:
                    covering_actions.append(action)
            if not covering_actions:
                raise ValueError(
                    f"fault {fault.fault_id} is not covered by a recording replay window "
                    f"for {client_role_id}; shorten or move the fault, or choose a longer recording"
                )

    @staticmethod
    def _duration_satisfied(expected_seconds: float, observed_seconds: float) -> bool:
        expected = float(expected_seconds)
        observed = float(observed_seconds)
        return (
            expected > 0
            and observed >= 0
            and observed + min(0.05, expected * 0.01) >= expected
        )

    @staticmethod
    def _control_case(case: ChaosCaseConfig) -> ChaosCaseConfig:
        """Keep matching observation windows; the run flag suppresses injection."""
        payload = case.model_dump(mode="json")
        payload["case_id"] = f"{case.case_id[:55]}_control"
        payload["name"] = f"{case.name[:245]}（无故障基线）"
        return ChaosCaseConfig.model_validate(payload)

    @staticmethod
    def _cooldown_plan(plan: ChaosPlan) -> ChaosPlan:
        assertions = []
        seen: set[tuple[str, str | None, str, str]] = set()
        used_ids = {assertion.assertion_id for assertion in plan.assertions}
        for assertion in plan.assertions:
            if assertion.phase == "cooldown":
                assertions.append(assertion)
                seen.add((
                    assertion.observer_role_id, assertion.subject_role_id,
                    assertion.metric, assertion.operator,
                ))
        for assertion in sorted(
            (item for item in plan.assertions if item.phase in {"recovery", "steady_state"}),
            key=lambda item: item.phase != "recovery",
        ):
            key = (
                assertion.observer_role_id, assertion.subject_role_id,
                assertion.metric, assertion.operator,
            )
            if key in seen:
                continue
            seen.add(key)
            candidate_index = len(assertions) + 1
            candidate_id = f"cooldown_auto_{candidate_index:03d}"
            while candidate_id in used_ids:
                candidate_index += 1
                candidate_id = f"cooldown_auto_{candidate_index:03d}"
            used_ids.add(candidate_id)
            assertions.append(assertion.model_copy(update={
                "assertion_id": candidate_id,
                "phase": "cooldown", "fault_id": None,
                "within_seconds": None, "stable_for_seconds": 0,
            }))
        return plan.model_copy(update={"assertions": assertions})

    @staticmethod
    def _network_business_evidence(
        plan: ChaosPlan,
        action_results: list[dict[str, Any]],
        completed_faults: list[dict[str, Any]],
        *, is_control: bool,
    ) -> list[dict[str, Any]]:
        links = {link.link_id: link for link in plan.topology.links}
        planned_actions = {action.action_id: action for action in plan.actions}
        evidence = []
        for fault in plan.faults:
            source_role_id = links[fault.link_id].source_role_id
            fault_end = fault.planned_start_seconds + fault.duration_seconds
            replay_confirmed = any(
                (action := planned_actions.get(str(result.get("action_id")))) is not None
                and action.action == "start_replay"
                and action.role_id == source_role_id
                and action.at_seconds <= fault.planned_start_seconds
                and action.parameters.get("recording_id")
                and (receipt := result.get("receipt") or {}).get("recording_id")
                and receipt.get("completed_event", {}).get("event") == "replay_complete"
                and action.at_seconds + float(receipt.get("duration_seconds") or 0) >= fault_end
                for result in action_results
            )
            authority_confirmed = any(
                result.get("action") == "query_authority_pair"
                and (receipt := result.get("receipt") or {}).get("client_role_id") == source_role_id
                and receipt.get("fault_id") == fault.fault_id
                and receipt.get("phase") == "recovery"
                and receipt.get("evidence_complete") is True
                and receipt.get("passed") is True
                for result in action_results
            )
            traffic_confirmed = True
            if fault.type == "bandwidth_limit" and not is_control:
                traffic_confirmed = any(
                    result.get("fault_id") == fault.fault_id
                    and sum(
                        int((result.get("stop_event") or {}).get("traffic", {}).get(key) or 0)
                        for key in ("upstream_observed_packets", "downstream_observed_packets")
                    ) > 0
                    for result in completed_faults
                )
            evidence.append({
                "fault_id": fault.fault_id,
                "replay_confirmed": bool(replay_confirmed),
                "authority_confirmed": authority_confirmed,
                "traffic_confirmed": traffic_confirmed,
                "complete": bool(replay_confirmed and authority_confirmed and traffic_confirmed),
            })
        return evidence

    def _environment_snapshot(self, plan: ChaosPlan) -> dict[str, Any]:
        return {
            "captured_at": self._now(),
            "plan_digest": plan.digest,
            "seed": plan.seed,
            "map_name": plan.map_name,
            "runtime": type(self.runtime).__name__,
            "network_injector": type(self.network_injector).__name__ if self.network_injector else None,
            "action_executor": type(self.action_executor).__name__ if self.action_executor else None,
            "assertion_evaluator": type(self.assertion_evaluator).__name__ if self.assertion_evaluator else None,
            "roles": [{
                "role_id": role.role_id, "kind": role.kind,
                "device_id": role.device_id, "build_path": role.build_path,
            } for role in plan.topology.roles],
        }

    def _update_recovery(
        self, run_id: str, state: str, *, active_faults: list[str] | None = None,
        detail: str = "",
    ) -> None:
        values: dict[str, Any] = {"state": state, "detail": detail, "updated_at": self._now()}
        if active_faults is not None:
            values["active_faults"] = json.dumps(active_faults, ensure_ascii=False)
        with self.database.engine.begin() as connection:
            connection.execute(
                chaos_recovery_records.update()
                .where(chaos_recovery_records.c.run_id == run_id)
                .values(**values)
            )

    def _reconcile_recovery_records(self) -> None:
        """Mark runtime state left by a lost worker as unconfirmed on service startup."""
        with self.database.engine.begin() as connection:
            rows = connection.execute(
                select(chaos_recovery_records.c.run_id, chaos_recovery_records.c.state, chaos_runs.c.status)
                .join(chaos_runs, chaos_recovery_records.c.run_id == chaos_runs.c.id)
                .where(chaos_recovery_records.c.state.in_(["active", "recovering"]))
            ).mappings().all()
            now = self._now()
            for row in rows:
                state = "failed" if row["status"] == "cleanup_failed" else "unconfirmed"
                connection.execute(
                    chaos_recovery_records.update()
                    .where(chaos_recovery_records.c.run_id == row["run_id"])
                    .values(state=state, detail="服务启动对账：上次运行未留下已验证恢复记录", updated_at=now)
                )

    @staticmethod
    def _decode_recovery(row) -> dict[str, Any]:
        result = dict(row)
        for field in ("resources", "active_faults"):
            try:
                result[field] = json.loads(result.get(field) or "[]")
            except json.JSONDecodeError:
                result[field] = []
        return result

    @staticmethod
    def _required_resources(plan: ChaosPlan) -> list[tuple[str, str]]:
        resources: set[tuple[str, str]] = {
            ("windows_server", "local-windows-server")
        }
        for role in plan.topology.roles:
            if role.kind == "android_client":
                assert role.device_id is not None
                resources.add(("android", role.device_id))
            elif role.kind == "windows_client":
                resources.add(("windows_client", "local-windows-client"))
        return sorted(resources)

    @staticmethod
    def _decode_run(row) -> dict[str, Any]:
        result = dict(row)
        for field in ("plan", "topology_manifest", "result", "environment_snapshot"):
            try:
                result[field] = json.loads(result.get(field) or "{}")
            except json.JSONDecodeError:
                result[field] = {}
        result["cancel_requested"] = bool(result.get("cancel_requested"))
        result["is_control"] = bool(result.get("is_control"))
        return result

    @staticmethod
    def _decode_experiment(row) -> dict[str, Any]:
        result = dict(row)
        result["revision_id"] = result.pop("id")
        result["case"] = json.loads(result.pop("config") or "{}")
        result["tags"] = json.loads(result.get("tags") or "[]")
        return result

    @staticmethod
    def _read_json(path: Path, fallback: Any) -> Any:
        if not path.is_file():
            return fallback
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return fallback

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        records: list[dict[str, Any]] = []
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    value = json.loads(line)
                    if isinstance(value, dict):
                        records.append(value)
        except (OSError, json.JSONDecodeError):
            return records
        return records

    def _build_unified_timeline(self, artifact_dir: Path) -> dict[str, Any]:
        items: list[dict[str, Any]] = []

        def timestamp(value: Any) -> int:
            try:
                return max(0, int(value or 0))
            except (TypeError, ValueError):
                return 0

        for record in self._read_jsonl(artifact_dir / "action_timeline.jsonl"):
            items.append({
                "timestamp_ns": timestamp(record.get("actual_start_ns")),
                "kind": "action",
                "phase": record.get("action"),
                "id": record.get("action_id"),
                "role_id": record.get("role_id"),
                "fault_id": (record.get("receipt") or {}).get("fault_id"),
            })
        for record in self._read_jsonl(artifact_dir / "network_fault_timeline.jsonl"):
            runtime = record.get("runtime_event") or {}
            phase = str(record.get("phase") or "")
            event_timestamp = runtime.get("actual_start_ns") if phase == "started" else runtime.get("actual_end_ns")
            items.append({
                "timestamp_ns": timestamp(event_timestamp),
                "kind": "network_fault",
                "phase": phase,
                "id": record.get("fault_id"),
                "fault_id": record.get("fault_id"),
                "fault_type": record.get("fault_type"),
            })
        for record in self._read_jsonl(artifact_dir / "assertion_timeline.jsonl"):
            items.append({
                "timestamp_ns": timestamp(record.get("evaluated_at_ns")),
                "kind": "assertion",
                "phase": record.get("phase"),
                "id": record.get("assertion_id"),
                "fault_id": record.get("fault_id"),
                "metric": record.get("metric"),
                "passed": bool(record.get("passed")),
                "error": record.get("error") or "",
            })
        items.sort(key=lambda item: (item["timestamp_ns"] == 0, item["timestamp_ns"], str(item.get("id") or "")))
        payload = {"total": len(items), "items": items[-500:], "truncated": len(items) > 500}
        try:
            (artifact_dir / "unified_timeline.json").write_text(
                json.dumps({"total": len(items), "items": items}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            payload["artifact_error"] = str(exc)
        return payload

    def _update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        with self.database.engine.begin() as connection:
            connection.execute(
                chaos_runs.update().where(chaos_runs.c.id == run_id).values(**fields)
            )
        if fields.get("status") in self.TERMINAL_STATUSES or fields.get("finished_at"):
            self._capture_agent_trigger(run_id)

    def _capture_agent_trigger(self, run_id: str) -> None:
        from app.services.integrations.store import IntegrationEventStore

        store = IntegrationEventStore(self.database)
        if not store.enabled:
            return
        run = self.get_run(run_id)
        if run is None:
            return
        # Native completion precedes outbox capture; reconcile_terminal_results repairs a crash here.
        with self.database.connect() as conn:
            store.capture_chaos_result(conn, run)
