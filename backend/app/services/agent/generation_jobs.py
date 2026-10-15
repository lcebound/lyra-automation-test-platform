from __future__ import annotations

import threading
import os
import time
import uuid
from typing import Any

from app.services.execution_queue import ExecutionCancelled
from app.services.llm_credentials import LlmCredentialStore
from app.services.test_design.llm_budget import TokenBudget


class AgentGenerationJobs:
    """Durable asynchronous operations around the shared Lyra generation engine.

    Queue payloads contain IDs and reviewed inputs; temporary credentials are
    encrypted separately for workers and expire after 24 hours.
    """

    def __init__(self, agent: Any, queue: Any = None) -> None:
        self.agent = agent
        self.queue = queue
        self.credentials: dict[str, dict[str, Any]] = {}
        self.runtime: dict[str, dict[str, Any]] = {}
        self.credential_store = LlmCredentialStore(agent._store.database)

    def submit(self, task_id: str, action: str, arguments: dict[str, Any]) -> Any:
        if action not in {"approve_testspec", "regenerate_patch", "approve_patch", "regenerate_testspec"}:
            raise ValueError("未知的生成操作。")
        with self.agent._task_lock(task_id):
            record = self.agent._refresh_record(task_id)
            if record is None:
                return None
            if record.pending_operation and self.queue is not None:
                pending = record.pending_operation
                previous = self.queue.get_by_key(f"agent:{task_id}:{pending.get('operation_id')}")
                if previous and previous.get("status") in {"failed", "canceled", "passed"}:
                    record.pending_operation = {}
                    if record.status in {"OPERATION_QUEUED", "CODE_GENERATING", "EXPLORING", "PATCH_APPROVED", "BUILDING", "RUNNING_TEST"}:
                        record.status = pending["base_status"]
                    self.agent._trace_step(record, "recover_terminal_operation", "completed",
                        "上次后台操作已终止，已解除过期操作标记。", {"job_id": previous["id"], "status": previous["status"]})
            if record.pending_operation:
                if record.pending_operation.get("action") == action:
                    return self.agent._response(record, record.summary, [], persist=False)
                raise RuntimeError("该任务已有后台操作，请等待完成或取消。")
            if record.status in {"CANCELLED", "COMPLETED"}:
                raise RuntimeError(f"当前状态 {record.status} 不能继续生成。")
            if action == "regenerate_testspec" and record.testspec.get("source_case_id"):
                raise RuntimeError("请修改源用例并重新评审，不能重新解释已批准的设计用例。")
            if action == "approve_testspec" and record.status != "TESTSPEC_REVIEW_REQUIRED":
                raise RuntimeError("当前任务不在规格审查阶段。")
            if action == "approve_patch" and (record.status != "PATCH_REVIEW_REQUIRED" or record.patch_guard.get("status") != "pass"):
                raise RuntimeError("只有通过 PatchGuard 的待审补丁才能批准执行。")
            self._validate_source(record)
            supplied = dict(arguments)
            llm = supplied.pop("llm_config", {})
            self.agent._refresh_llm_context(record, llm)
            config = dict(record.context.get("llm") or {})
            operation_id = uuid.uuid4().hex
            external = os.getenv("LYRA_WORKER_MODE", "").strip().lower() == "external"
            persisted = False
            if self.queue is not None:
                persisted = self.credential_store.save(
                    f"agent:{task_id}:{operation_id}", config, required=external,
                )
            if persisted and external:
                self.credentials.pop(task_id, None)
                record.context["llm"] = self.agent._redact_secrets(config)
            else:
                self.credentials[task_id] = config
            record.pending_operation = {
                "action": action, "arguments": supplied, "base_status": record.status,
                "operation_id": operation_id,
            }
            record.operation_id = operation_id
            record.operation_step = 0
            record.status = "OPERATION_QUEUED"
            record.summary = "操作已进入后台队列，可离开页面后从任务历史继续查看。"
            record.updated_at = self.agent._now()
            response = self.agent._response(record, record.summary, [])
            payload = {"task_id": task_id, "operation_id": operation_id}
            try:
                if self.queue is not None:
                    execution = action == "approve_patch"
                    self.queue.enqueue(
                        "agent_execution" if execution else "agent_generation", payload,
                        job_key=f"agent:{task_id}:{operation_id}",
                        target_platform="windows" if execution else "logical",
                        target_id="lyra-agent-build" if execution else task_id,
                        max_attempts=3,
                    )
                else:
                    thread = threading.Thread(target=self.execute, args=(payload, None), daemon=True, name=f"agent-operation-{task_id[:8]}")
                    self.agent._background_threads[task_id] = thread
                    thread.start()
            except Exception:
                record.status = record.pending_operation["base_status"]
                record.pending_operation = {}
                self.agent._response(record, "后台任务提交失败，请重试。", [])
                self.credentials.pop(task_id, None)
                self.credential_store.delete(f"agent:{task_id}:{operation_id}")
                raise
            return response

    def execute(self, payload: dict[str, Any], context: Any) -> dict[str, Any]:
        task_id = str(payload.get("task_id") or "")
        with self.agent._task_lock(task_id):
            record = self.agent._refresh_record(task_id)
            if record is None:
                raise ValueError("生成任务不存在。")
            pending = dict(record.pending_operation)
            if not pending or pending.get("operation_id") != payload.get("operation_id"):
                return {"status": record.status, "reused": True}
            policy = record.context.get("generation_policy") or {}
            consumed = max(
                int(record.artifacts.get("llm_tokens_consumed") or 0),
                sum(int(step.get("data", {}).get("charged_tokens") or 0) for step in record.workflow_trace if step.get("name") == "llm_call"),
            )
            self.runtime[task_id] = {
                "context": context, "budget": TokenBudget(int(policy.get("token_budget") or 200_000), consumed),
                "deadline": time.monotonic() + int(policy.get("max_duration_seconds") or 3600),
                "cancel": threading.Event(), "finishing": False,
            }
            if task_id in self.credentials:
                record.context["llm"] = self.credentials[task_id]
            try:
                self.check(record)
                if task_id not in self.credentials:
                    record.context["llm"] = self.credential_store.restore(
                        f"agent:{task_id}:{payload['operation_id']}", record.context.get("llm") or {},
                    )
                self._validate_source(record)
                record.status = str(pending["base_status"])
                action = str(pending["action"])
                result = getattr(self.agent, action)(task_id, **dict(pending["arguments"]))
                self.check(record)
                if result.task.status == "FAILED":
                    raise RuntimeError(result.task.summary or "生成操作失败。")
                return {"task_id": task_id, "status": result.task.status}
            except ExecutionCancelled:
                if context is not None and not context.cancel_requested():
                    raise  # A worker that lost its lease must not publish results.
                record.status = "CANCELLED"
                record.summary = "后台操作已取消；已完成的审查与产物保留。"
                return {"task_id": task_id, "status": record.status}
            except Exception as exc:
                record.status = "FAILED"
                record.summary = f"后台操作失败：{exc}"
                if context is not None:
                    raise RuntimeError(record.summary) from exc
                return {"task_id": task_id, "status": record.status}
            finally:
                runtime = self.runtime[task_id]
                runtime["finishing"] = True
                try:
                    record.pending_operation = {}
                    record.context["llm"] = {key: value for key, value in dict(record.context.get("llm") or {}).items() if key != "api_key"}
                    record.updated_at = self.agent._now()
                    self.agent._response(record, record.summary, [])
                    self.credential_store.delete(f"agent:{task_id}:{payload['operation_id']}")
                finally:
                    self.runtime.pop(task_id, None)
                    self.credentials.pop(task_id, None)
                    self.agent._background_threads.pop(task_id, None)

    def _validate_source(self, record: Any) -> None:
        spec = record.testspec
        if not spec.get("source_case_id"):
            return
        with self.agent._store.database.connect() as connection:
            row = connection.execute("SELECT version, review_status FROM test_design_cases WHERE id = ?", (spec["source_case_id"],)).fetchone()
        if row is None or int(row["version"]) != spec.get("design_version") or row["review_status"] != "human_approved":
            raise ValueError("源用例已变化或尚未批准；请重新评审当前版本并创建新版自动化任务。")

    def check(self, record: Any) -> None:
        runtime = self.runtime.get(record.id)
        if not runtime or runtime["finishing"] or runtime.get("recording_usage"):
            return
        if runtime["cancel"].is_set():
            raise ExecutionCancelled("生成操作已取消。")
        if runtime["context"] is not None:
            runtime["context"].raise_if_cancelled()
        if time.monotonic() >= runtime["deadline"]:
            raise TimeoutError("生成任务已达到最长运行时间。")

    def lease(self, record: Any) -> tuple[str, str, int] | None:
        context = (self.runtime.get(record.id) or {}).get("context")
        return (context.job_id, context.worker_id, context.fencing_token) if context is not None else None

    def remaining_timeout(self, record: Any, default: int) -> int:
        self.check(record)
        runtime = self.runtime.get(record.id)
        return min(default, max(1, int(runtime["deadline"] - time.monotonic()))) if runtime else default

    def llm_config(self, record: Any) -> dict[str, Any]:
        config = dict(record.context.get("llm") or {})
        if record.id in self.runtime:
            config["_call_controller"] = lambda call, **kwargs: self._model_call(record, call, **kwargs)
        return config

    def _model_call(self, record: Any, call: Any, **kwargs: Any) -> dict[str, Any]:
        self.check(record)
        runtime = self.runtime[record.id]
        config = dict(kwargs["config"])
        remaining = max(1, int(runtime["deadline"] - time.monotonic()))
        kwargs["timeout_seconds"] = min(int(kwargs.get("timeout_seconds") or 90), remaining)
        reservation = runtime["budget"].reserve(kwargs["system_prompt"] + "\n" + kwargs["user_prompt"], int(config.get("max_tokens") or 16384))
        config["max_tokens"] = reservation.max_output_tokens
        kwargs["config"] = config
        metadata: dict[str, Any] = {}
        callback = kwargs.get("on_response")
        def received(event: dict[str, Any]) -> None:
            metadata.update(event)
            if callback: callback(event)
        kwargs["on_response"] = received
        status = "completed"
        try:
            result = call(**kwargs)
            self.check(record)
            return result
        except Exception:
            status = "failed"
            raise
        finally:
            charged = runtime["budget"].settle(reservation, metadata.get("usage"))
            record.artifacts["llm_tokens_consumed"] = runtime["budget"].snapshot()["consumed"]
            runtime["recording_usage"] = True
            try:
                self.agent._trace_step(record, "llm_call", status, "模型调用完成。", {"charged_tokens": charged, "usage": metadata.get("usage", {}), "budget": runtime["budget"].snapshot()})
            finally:
                runtime["recording_usage"] = False

    def cancel(self, record: Any) -> Any:
        pending = record.pending_operation
        if self.queue is not None and pending:
            job = self.queue.get_by_key(f"agent:{record.id}:{pending['operation_id']}")
            if job is not None:
                self.queue.request_cancel(job["id"])
                if job["status"] == "running":
                    return self.agent._response(record, "已请求取消；当前步骤结束后停止。", [], persist=False)
        runtime = self.runtime.get(record.id)
        if runtime:
            runtime["cancel"].set()
            return self.agent._response(record, "已请求取消；当前步骤结束后停止。", [], persist=False)
        record.pending_operation = {}
        self.credentials.pop(record.id, None)
        record.status = "CANCELLED"
        record.summary = "任务已取消。"
        return self.agent._response(record, record.summary, [])
