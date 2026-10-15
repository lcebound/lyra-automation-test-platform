from __future__ import annotations

import json
import threading
import uuid
from typing import Any

from app.database import Database
from app.services.execution_queue import ExecutionCancelled
from app.services.test_design.block_service import content_digest
from app.services.test_design.schemas import (
    GameTestCase,
    GenerationPolicy,
    IntegrationLogicalUnit,
    LogicalUnit,
    RequirementBlock,
    RequirementFact,
    TestDesignJob,
    utc_now,
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _load(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return default


class TestDesignStore:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._lock = threading.RLock()
        self.database.initialize_schema()

    def create_job(
        self,
        *,
        job_id: str,
        document_id: str,
        title: str,
        source_type: str,
        original_content: str,
        normalized_content: str,
        target_platforms: list[str],
        policy: GenerationPolicy,
    ) -> TestDesignJob:
        now = utc_now()
        progress = {"step": "created", "completed": 0, "total": 9}
        with self._lock, self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO test_design_jobs(
                    id, title, status, source_type, target_platforms, generation_policy,
                    summary, error, progress, result, cancel_requested, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    title,
                    "CREATED",
                    source_type,
                    _json(target_platforms),
                    _json(policy.model_dump()),
                    "测试设计任务已创建。",
                    "",
                    _json(progress),
                    "{}",
                    0,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO requirement_documents(
                    id, job_id, title, source_type, original_content, normalized_content,
                    content_digest, attachments, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    job_id,
                    title,
                    source_type,
                    original_content,
                    normalized_content,
                    content_digest(normalized_content),
                    "[]",
                    "user",
                    now,
                ),
            )
        return self.get_job(job_id)  # type: ignore[return-value]

    def update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        summary: str | None = None,
        error: str | None = None,
        progress: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        queue_lease: tuple[str, str, int] | None = None,
    ) -> TestDesignJob | None:
        values = {"status": status, "summary": summary, "error": error,
                  "progress": _json(progress) if progress is not None else None,
                  "result": _json(result) if result is not None else None,
                  "updated_at": utc_now()}
        values = {key: value for key, value in values.items() if value is not None}
        with self._lock, self.database.connect() as connection:
            if queue_lease is not None and not self._queue_lease_valid(connection, queue_lease):
                raise ExecutionCancelled("Worker 租约已失效，不能发布任务状态。")
            connection.execute(
                "UPDATE test_design_jobs SET " + ", ".join(f"{key} = ?" for key in values)
                + " WHERE id = ? AND cancel_requested = 0",
                (*values.values(), job_id),
            )
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> TestDesignJob | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM test_design_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_from_row(row) if row is not None else None

    def list_jobs(self, limit: int = 50) -> list[TestDesignJob]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM test_design_jobs ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._job_from_row(row) for row in rows]

    def jobs_in_states(self, states: set[str]) -> list[TestDesignJob]:
        if not states:
            return []
        placeholders = ", ".join("?" for _ in states)
        with self.database.connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM test_design_jobs WHERE status IN ({placeholders}) ORDER BY updated_at DESC",
                sorted(states),
            ).fetchall()
        return [self._job_from_row(row) for row in rows]

    def document(self, job_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM requirement_documents WHERE job_id = ?", (job_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def create_requirement_version(
        self,
        *,
        version_id: str,
        document_id: str,
        content: str,
        answers: list[dict[str, Any]],
    ) -> dict[str, Any]:
        with self._lock, self.database.connect() as connection:
            row = connection.execute(
                "SELECT MAX(version) FROM requirement_versions WHERE document_id = ?", (document_id,)
            ).fetchone()
            version = int(row[0] or 0) + 1 if row is not None else 1
            connection.execute(
                """
                INSERT INTO requirement_versions(
                    id, document_id, version, content, content_digest, confirmation_answers, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (version_id, document_id, version, content, content_digest(content), _json(answers), utc_now()),
            )
        return {
            "id": version_id,
            "document_id": document_id,
            "version": version,
            "content": content,
            "content_digest": content_digest(content),
            "confirmation_answers": answers,
        }

    def latest_requirement_version(self, job_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT rv.* FROM requirement_versions rv
                JOIN requirement_documents rd ON rd.id = rv.document_id
                WHERE rd.job_id = ? ORDER BY rv.version DESC LIMIT 1
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["confirmation_answers"] = _load(result.get("confirmation_answers"), [])
        return result

    def save_facts(self, document_id: str, version_id: str, facts: list[RequirementFact]) -> None:
        with self._lock, self.database.connect() as connection:
            for fact in facts:
                fact_pk = f"{document_id}:{fact.fact_id}"
                connection.execute(
                    """
                    INSERT OR REPLACE INTO requirement_facts(
                        id, document_id, version_id, text, source_span, source_type, status, tags
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fact_pk,
                        document_id,
                        version_id,
                        fact.text,
                        _json(fact.source_span.model_dump() if fact.source_span else {}),
                        fact.source_type,
                        fact.status,
                        _json(fact.tags),
                    ),
                )

    def replace_blocks(self, job_id: str, blocks: list[RequirementBlock]) -> None:
        with self._lock, self.database.connect() as connection:
            connection.execute("DELETE FROM requirement_blocks WHERE job_id = ?", (job_id,))
            for block in blocks:
                connection.execute(
                    """
                    INSERT INTO requirement_blocks(
                        id, job_id, document_version_id, block_type, title, start_line, end_line,
                        text, text_digest, fact_ids, validation_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{job_id}:{block.block_id}",
                        job_id,
                        block.document_version_id,
                        block.type,
                        block.title,
                        block.start_line,
                        block.end_line,
                        block.text,
                        block.text_digest,
                        _json(block.fact_ids),
                        "valid",
                    ),
                )

    def blocks(self, job_id: str) -> list[RequirementBlock]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM requirement_blocks WHERE job_id = ? ORDER BY start_line", (job_id,)
            ).fetchall()
        return [
            RequirementBlock(
                block_id=str(row["id"]).split(":")[-1],
                document_version_id=str(row["document_version_id"]),
                type=str(row["block_type"]),
                title=str(row["title"]),
                start_line=int(row["start_line"]),
                end_line=int(row["end_line"]),
                text=str(row["text"]),
                text_digest=str(row["text_digest"]),
                fact_ids=_load(row["fact_ids"], []),
            )
            for row in rows
        ]

    def replace_units(
        self,
        job_id: str,
        units: list[LogicalUnit | IntegrationLogicalUnit],
        validation: dict[str, Any],
    ) -> None:
        with self._lock, self.database.connect() as connection:
            connection.execute("DELETE FROM test_design_units WHERE job_id = ?", (job_id,))
            for unit in units:
                connection.execute(
                    """
                    INSERT INTO test_design_units(id, job_id, unit_type, title, payload, validation)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{job_id}:{unit.unit_id}",
                        job_id,
                        unit.unit_type,
                        unit.title,
                        _json(unit.model_dump()),
                        _json(validation),
                    ),
                )

    def units(self, job_id: str) -> list[LogicalUnit | IntegrationLogicalUnit]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT unit_type, payload FROM test_design_units WHERE job_id = ? ORDER BY unit_type, id", (job_id,)
            ).fetchall()
        values: list[LogicalUnit | IntegrationLogicalUnit] = []
        for row in rows:
            payload = _load(row["payload"], {})
            values.append(IntegrationLogicalUnit.model_validate(payload) if row["unit_type"] == "ILU" else LogicalUnit.model_validate(payload))
        return values

    def replace_cases(
        self,
        job_id: str,
        cases: list[GameTestCase],
        validations: dict[str, dict[str, Any]],
        decisions: dict[str, dict[str, Any]],
    ) -> None:
        now = utc_now()
        with self._lock, self.database.connect() as connection:
            connection.execute("DELETE FROM test_design_case_revisions WHERE case_id IN (SELECT id FROM test_design_cases WHERE job_id = ?)", (job_id,))
            connection.execute("DELETE FROM test_design_cases WHERE job_id = ?", (job_id,))
            for case in cases:
                connection.execute(
                    """
                    INSERT INTO test_design_cases(
                        id, job_id, source_unit_id, title, priority, case_type, review_status,
                        version, payload, validation, automation_decision, automation_task_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case.case_id,
                        job_id,
                        case.source_unit_id,
                        case.title,
                        case.priority,
                        case.case_type,
                        case.review_status,
                        case.version,
                        _json(case.model_dump()),
                        _json(validations.get(case.source_unit_id, {})),
                        _json(decisions.get(case.case_id, {})),
                        "",
                        now,
                        now,
                    ),
                )

    def replace_unit_cases(
        self, job_id: str, unit_id: str, cases: list[GameTestCase],
        validation: dict[str, Any], decisions: dict[str, dict[str, Any]],
        queue_lease: tuple[str, str, int] | None = None,
    ) -> bool:
        """Commit one validated Unit without disturbing completed sibling Units."""
        now = utc_now()
        with self._lock, self.database.connect() as connection:
            if queue_lease is not None and not self._queue_lease_valid(connection, queue_lease):
                return False
            row = connection.execute(
                "SELECT cancel_requested FROM test_design_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if row is None or int(row[0] or 0):
                return False
            connection.execute(
                "DELETE FROM test_design_case_revisions WHERE case_id IN "
                "(SELECT id FROM test_design_cases WHERE job_id = ? AND source_unit_id = ?)",
                (job_id, unit_id),
            )
            connection.execute(
                "DELETE FROM test_design_cases WHERE job_id = ? AND source_unit_id = ?",
                (job_id, unit_id),
            )
            for case in cases:
                connection.execute(
                    """INSERT INTO test_design_cases(
                        id, job_id, source_unit_id, title, priority, case_type, review_status,
                        version, payload, validation, automation_decision, automation_task_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        case.case_id, job_id, unit_id, case.title, case.priority, case.case_type,
                        case.review_status, case.version, _json(case.model_dump()), _json(validation),
                        _json(decisions.get(case.case_id, {})), "", now, now,
                    ),
                )
        return True

    def cases(self, job_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM test_design_cases WHERE job_id = ? ORDER BY source_unit_id, id", (job_id,)
            ).fetchall()
        return [self._case_from_row(row) for row in rows]

    def case(self, case_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM test_design_cases WHERE id = ?", (case_id,)).fetchone()
        return self._case_from_row(row) if row is not None else None

    def update_case(
        self, case_id: str, case: GameTestCase, *, actor: str, reason: str,
        require_active_job: bool = False,
        queue_lease: tuple[str, str, int] | None = None,
        validation: dict[str, Any] | None = None,
        automation_decision: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        current = self.case(case_id)
        if current is None:
            raise KeyError(case_id)
        before = current["case"]
        next_version = int(before.get("version") or 1) + 1
        payload = case.model_copy(update={"case_id": case_id, "version": next_version}).model_dump()
        now = utc_now()
        with self._lock, self.database.connect() as connection:
            if queue_lease is not None and not self._queue_lease_valid(connection, queue_lease):
                raise ValueError("Worker 租约已失效，不能保存 AI 修复。")
            if require_active_job:
                job = connection.execute(
                    """SELECT j.cancel_requested FROM test_design_jobs j
                    JOIN test_design_cases c ON c.job_id = j.id WHERE c.id = ?""",
                    (case_id,),
                ).fetchone()
                if job is None or int(job[0] or 0):
                    raise ValueError("任务已取消，不能保存 AI 修复。")
            connection.execute(
                """
                INSERT INTO test_design_case_revisions(
                    id, case_id, version, actor, reason, before_payload, after_payload, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), case_id, next_version, actor, reason, _json(before), _json(payload), now),
            )
            updated = connection.execute(
                """
                UPDATE test_design_cases
                SET title = ?, priority = ?, case_type = ?, review_status = ?, version = ?, payload = ?,
                    validation = ?, automation_decision = ?, automation_task_id = '', updated_at = ?
                WHERE id = ? AND version = ?
                """,
                (
                    payload["title"], payload["priority"], payload["case_type"], payload["review_status"],
                    next_version, _json(payload),
                    _json(validation if validation is not None else current["validation"]),
                    _json(automation_decision if automation_decision is not None else current["automation_decision"]),
                    now, case_id, int(before.get("version") or 1),
                ),
            )
            if updated.rowcount != 1:
                raise ValueError("用例版本已变化，请重新读取后再修复。")
        return self.case(case_id)  # type: ignore[return-value]

    @staticmethod
    def _queue_lease_valid(connection: Any, lease: tuple[str, str, int]) -> bool:
        lock = " FOR UPDATE" if connection.dialect == "mysql" else ""
        row = connection.execute(
            """SELECT id FROM execution_jobs
            WHERE id = ? AND status = 'running' AND lease_owner = ?
              AND fencing_token = ? AND cancel_requested = 0
              AND lease_expires_at >= ?""" + lock,
            (*lease, utc_now()),
        ).fetchone()
        return row is not None

    def set_case_review_status(self, case_ids: list[str], status: str, *, comment: str = "") -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for case_id in case_ids:
            current = self.case(case_id)
            if current is None:
                raise KeyError(case_id)
            case = GameTestCase.model_validate(current["case"])
            updated = case.model_copy(update={"review_status": status})
            values.append(self.update_case(case_id, updated, actor="human", reason=f"batch review: {status}; {comment}"))
        return values

    def set_generated_review_status(
        self, case_id: str, status: str, *, queue_lease: tuple[str, str, int] | None = None,
    ) -> None:
        current = self.case(case_id)
        if current is None:
            raise KeyError(case_id)
        payload = dict(current["case"])
        payload["review_status"] = status
        with self._lock, self.database.connect() as connection:
            if queue_lease is not None and not self._queue_lease_valid(connection, queue_lease):
                raise ExecutionCancelled("Worker 租约已失效，不能发布评审结果。")
            connection.execute(
                "UPDATE test_design_cases SET review_status = ?, payload = ?, updated_at = ? "
                "WHERE id = ? AND version = ? AND review_status = ? "
                "AND EXISTS (SELECT 1 FROM test_design_jobs j WHERE j.id = test_design_cases.job_id AND j.cancel_requested = 0)",
                (status, _json(payload), utc_now(), case_id, current["case"]["version"], current["case"]["review_status"]),
            )

    def set_automation_task(self, case_id: str, task_id: str) -> None:
        with self._lock, self.database.connect() as connection:
            connection.execute(
                "UPDATE test_design_cases SET automation_task_id = ?, updated_at = ? WHERE id = ?",
                (task_id, utc_now(), case_id),
            )

    def set_automation_decision(
        self, case_id: str, decision: dict[str, Any], *, queue_lease: tuple[str, str, int] | None = None,
    ) -> None:
        with self._lock, self.database.connect() as connection:
            if queue_lease is not None and not self._queue_lease_valid(connection, queue_lease):
                raise ExecutionCancelled("Worker 租约已失效，不能发布路由结果。")
            connection.execute(
                "UPDATE test_design_cases SET automation_decision = ?, updated_at = ? WHERE id = ? "
                "AND EXISTS (SELECT 1 FROM test_design_jobs j WHERE j.id = test_design_cases.job_id AND j.cancel_requested = 0)",
                (_json(decision), utc_now(), case_id),
            )

    def request_cancel(self, job_id: str) -> TestDesignJob | None:
        with self._lock, self.database.connect() as connection:
            connection.execute(
                "UPDATE test_design_jobs SET cancel_requested = 1, status = 'CANCELLED', updated_at = ? WHERE id = ?",
                (utc_now(), job_id),
            )
        return self.get_job(job_id)

    def cancel_requested(self, job_id: str) -> bool:
        with self.database.connect() as connection:
            row = connection.execute("SELECT cancel_requested FROM test_design_jobs WHERE id = ?", (job_id,)).fetchone()
        return bool(row and int(row[0] or 0))

    def append_checkpoint(
        self, job_id: str, *, step_name: str, status: str, idempotency_key: str, payload: dict[str, Any],
        queue_lease: tuple[str, str, int] | None = None,
    ) -> dict[str, Any]:
        with self._lock, self.database.connect() as connection:
            if queue_lease is not None and not self._queue_lease_valid(connection, queue_lease):
                raise ExecutionCancelled("Worker 租约已失效，不能发布检查点。")
            existing = connection.execute(
                "SELECT sequence, payload FROM test_design_checkpoints WHERE job_id = ? AND idempotency_key = ?",
                (job_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return {"sequence": int(existing[0]), "payload": _load(existing[1], {}), "reused": True}
            latest = connection.execute(
                "SELECT MAX(sequence) FROM test_design_checkpoints WHERE job_id = ?", (job_id,)
            ).fetchone()
            sequence = int(latest[0] or 0) + 1 if latest is not None else 1
            connection.execute(
                """
                INSERT INTO test_design_checkpoints(
                    id, job_id, sequence, step_name, status, idempotency_key, payload, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), job_id, sequence, step_name, status, idempotency_key, _json(payload), utc_now()),
            )
        return {"sequence": sequence, "payload": payload, "reused": False}

    def checkpoints(self, job_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM test_design_checkpoints WHERE job_id = ? ORDER BY sequence", (job_id,)
            ).fetchall()
        return [
            {
                "sequence": int(row["sequence"]),
                "step_name": str(row["step_name"]),
                "status": str(row["status"]),
                "payload": _load(row["payload"], {}),
                "created_at": str(row["created_at"]),
            }
            for row in rows
        ]

    @staticmethod
    def _job_from_row(row: Any) -> TestDesignJob:
        return TestDesignJob(
            id=str(row["id"]),
            title=str(row["title"]),
            status=str(row["status"]),
            source_type=str(row["source_type"]),
            target_platforms=_load(row["target_platforms"], []),
            generation_policy=GenerationPolicy.model_validate(_load(row["generation_policy"], {})),
            summary=str(row["summary"] or ""),
            error=str(row["error"] or ""),
            progress=_load(row["progress"], {}),
            result=_load(row["result"], {}),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _case_from_row(row: Any) -> dict[str, Any]:
        return {
            "case": _load(row["payload"], {}),
            "validation": _load(row["validation"], {}),
            "automation_decision": _load(row["automation_decision"], {}),
            "automation_task_id": str(row["automation_task_id"] or ""),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }
