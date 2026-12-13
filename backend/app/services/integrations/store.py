from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from app.database import Database, DatabaseConnection
from app.services.integrations.events import anomaly_event, canonical_json, payload_hash, platform_id, utc_now
from app.services.integrations.trigger_policy import DEFAULT_RULES, TriggerPolicy


class IntegrationEventStore:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.policy = TriggerPolicy()

    @property
    def enabled(self) -> bool:
        return os.getenv("AGENT_INTEGRATION_ENABLED", "false").strip().lower() in {"1", "true", "yes"}

    @property
    def auto_trigger_enabled(self) -> bool:
        return os.getenv("AGENT_AUTO_TRIGGER_ENABLED", "false").strip().lower() in {"1", "true", "yes"}

    def capture_catalog_result(
        self,
        conn: DatabaseConnection,
        *,
        run_id: str,
        status: str,
        result_summary: str,
        log_excerpt: str,
        performance_summary: dict[str, Any],
    ) -> str | None:
        """Persist terminal snapshot and trigger candidate in the caller's transaction."""
        if not self.enabled:
            return None
        native = conn.execute(
            "SELECT * FROM test_case_runs WHERE id = ?", (run_id,)
        ).fetchone()
        if native is None:
            return None
        if not self._after_activation(dict(native)):
            return None
        mapping = conn.execute(
            "SELECT * FROM integration_runs WHERE native_kind = 'test_case' AND native_id = ?",
            (run_id,),
        ).fetchone()
        if mapping is None:
            external_run_id = "run-" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"lyra:test-case:{run_id}"))
            now = utc_now()
            project_id = os.getenv("AGENT_DEFAULT_PROJECT_ID", "default").strip() or "default"
            conn.execute(
                """
                INSERT INTO integration_runs (
                  external_run_id, provider_id, service_principal, project_id, action_id,
                  native_kind, native_id, execution_job_ids, origin, investigation_id,
                  root_event_id, causation_id, investigation_depth, context_snapshot,
                  normalization_version, created_at, updated_at
                ) VALUES (?, ?, 'platform-system', ?, ?, 'test_case', ?, '[]', 'platform',
                          NULL, NULL, NULL, 0, ?, '1.0', ?, ?)
                """,
                (
                    external_run_id,
                    platform_id(),
                    project_id,
                    f"platform-run:{run_id}",
                    run_id,
                    canonical_json(self._catalog_context(dict(native))),
                    now,
                    now,
                ),
            )
            mapping = conn.execute(
                "SELECT * FROM integration_runs WHERE external_run_id = ?", (external_run_id,)
            ).fetchone()
        run = dict(mapping)
        latest = conn.execute(
            "SELECT revision, result_hash, result FROM integration_result_snapshots "
            "WHERE external_run_id = ? ORDER BY revision DESC LIMIT 1",
            (run["external_run_id"],),
        ).fetchone()
        revision = int(latest["revision"]) + 1 if latest else 1
        result = self._catalog_result(
            run,
            dict(native),
            revision=revision,
            status=status,
            result_summary=result_summary,
            log_excerpt=log_excerpt,
            performance_summary=performance_summary,
        )
        digest = payload_hash({key: value for key, value in result.items() if key != "revision"})
        if latest and latest["result_hash"] == digest:
            return str(run["external_run_id"])
        now = utc_now()
        conn.execute(
            """
            INSERT INTO integration_result_snapshots
              (id, external_run_id, revision, result_hash, result, snapshotted_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), run["external_run_id"], revision, digest, canonical_json(result), now),
        )
        conn.execute(
            """
            INSERT INTO agent_trigger_jobs
              (id, external_run_id, result_revision, status, attempt, lease_owner,
               lease_expires_at, next_attempt_at, decision, last_error, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', 0, '', NULL, ?, '{}', '', ?, ?)
            """,
            (str(uuid.uuid4()), run["external_run_id"], revision, now, now, now),
        )
        return str(run["external_run_id"])

    def capture_runtime_result(
        self, conn: DatabaseConnection, *, namespace: str, task_id: str, payload: dict[str, Any]
    ) -> str | None:
        """Normalize legacy RuntimeStore terminal writes in the same transaction."""
        if not self.enabled or namespace not in {
            "basic_run", "automation_run", "buildgraph_run", "ci_pipeline", "execution_job", "chaos_run"
        }:
            return None
        status = str(payload.get("status") or "unknown")
        if status not in {"passed", "failed", "canceled", "skipped"}:
            return None
        if not self._after_activation(payload):
            return None
        project_id = os.getenv("AGENT_DEFAULT_PROJECT_ID", "default").strip() or "default"
        mapping = conn.execute(
            "SELECT * FROM integration_runs WHERE provider_id = ? AND project_id = ? "
            "AND native_kind = ? AND native_id = ?",
            (platform_id(), project_id, namespace, task_id),
        ).fetchone()
        now = utc_now()
        if mapping is None:
            external_run_id = "run-" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"lyra:{namespace}:{task_id}"))
            target = payload.get("target") or payload.get("target_platform")
            context = {
                "project_id": project_id,
                "build": {
                    "id": payload.get("artifact_version") or None,
                    "sha256": payload.get("artifact_sha256") or None,
                    "revision": payload.get("commit_sha") or None,
                },
                "test_ref": {"test_id": f"{namespace}:{payload.get('suite_id') or payload.get('name') or task_id}"},
                "environment": {
                    "target_kind": target, "target_id": payload.get("device_id"),
                    "environment_fingerprint": None,
                },
                "captured_at": now,
            }
            conn.execute(
                """
                INSERT INTO integration_runs (
                  external_run_id, provider_id, service_principal, project_id, action_id,
                  native_kind, native_id, execution_job_ids, origin, investigation_id,
                  root_event_id, causation_id, investigation_depth, context_snapshot,
                  normalization_version, created_at, updated_at
                ) VALUES (?, ?, 'platform-system', ?, ?, ?, ?, '[]', 'platform',
                          NULL, NULL, NULL, 0, ?, '1.0', ?, ?)
                """,
                (
                    external_run_id, platform_id(), project_id, f"platform-{namespace}:{task_id}",
                    namespace, task_id, canonical_json(context), now, now,
                ),
            )
            mapping = conn.execute(
                "SELECT * FROM integration_runs WHERE external_run_id = ?", (external_run_id,)
            ).fetchone()
        run = dict(mapping)
        latest = conn.execute(
            "SELECT revision, result_hash FROM integration_result_snapshots "
            "WHERE external_run_id = ? ORDER BY revision DESC LIMIT 1",
            (run["external_run_id"],),
        ).fetchone()
        revision = int(latest["revision"]) + 1 if latest else 1
        context = json.loads(str(run.get("context_snapshot") or "{}"))
        output = payload.get("output_tail") or payload.get("logs") or []
        summary = str(payload.get("summary") or payload.get("error") or (output[-1] if output else status))
        result = {
            "schema_version": "1.0", "normalization_version": "1.0",
            "run_ref": {"provider_id": run["provider_id"], "project_id": project_id,
                        "run_id": run["external_run_id"]},
            "revision": revision,
            "execution_status": {"passed": "succeeded", "failed": "failed", "canceled": "canceled",
                                 "skipped": "succeeded"}.get(status, "unknown"),
            "test_verdict": {"passed": "passed", "failed": "failed", "skipped": "inconclusive"}.get(
                status, "not_evaluated"
            ),
            "execution_source": payload.get("execution_source", "real"), "raw_status": payload.get("native_status", status),
            "started_at": payload.get("started_at") or payload.get("created_at"),
            "finished_at": payload.get("finished_at") or now, "build": context.get("build"),
            "test_ref": context.get("test_ref"), "environment": context.get("environment") or {},
            "summary": summary, "log_excerpt": "\n".join(str(item) for item in output[-30:]),
            "findings": [], "evidence_manifest_ref": None,
            "metrics": payload.get("performance_summary") or {},
            "failure_class": payload.get("failure_class"), "attempt": payload.get("attempt"),
            "missing_fields": ["environment.environment_fingerprint"],
            "native_reference": {"kind": namespace, "id": task_id, "execution_job_ids": []},
        }
        digest = payload_hash({key: value for key, value in result.items() if key != "revision"})
        if latest and latest["result_hash"] == digest:
            return str(run["external_run_id"])
        conn.execute(
            "INSERT INTO integration_result_snapshots "
            "(id, external_run_id, revision, result_hash, result, snapshotted_at) VALUES (?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), run["external_run_id"], revision, digest, canonical_json(result), now),
        )
        conn.execute(
            """
            INSERT INTO agent_trigger_jobs
              (id, external_run_id, result_revision, status, attempt, lease_owner,
               lease_expires_at, next_attempt_at, decision, last_error, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', 0, '', NULL, ?, '{}', '', ?, ?)
            """,
            (str(uuid.uuid4()), run["external_run_id"], revision, now, now, now),
        )
        return str(run["external_run_id"])

    def capture_chaos_result(self, conn: DatabaseConnection, payload: dict[str, Any]) -> str | None:
        native_status = str(payload.get("status"))
        if native_status not in {"passed", "assertions_failed", "failed", "precondition_failed", "cleanup_failed", "inconclusive", "interrupted", "canceled"} or not payload.get("finished_at"):
            return None
        result = payload.get("result") or {}
        if isinstance(result, str):
            result = json.loads(result)
        run_id = str(payload["id"])
        return self.capture_runtime_result(conn, namespace="chaos_run", task_id=run_id, payload={
            **payload, "status": "passed" if native_status == "passed" else "canceled" if native_status == "canceled" else "failed",
            "native_status": native_status, "target_platform": "windows_client", "name": run_id,
            "summary": f"Chaos run {run_id}: {native_status}; inspect native assertions and injection receipts",
            "output_tail": [str(payload.get("error") or ""), canonical_json(result)],
        })

    def reconcile_terminal_results(self) -> int:
        """Repair legacy/restart windows that missed the in-transaction terminal hook."""
        if not self.enabled:
            return 0
        repaired = 0
        with self.database.connect() as conn:
            for row in conn.execute("SELECT * FROM chaos_runs WHERE finished_at IS NOT NULL").fetchall():
                before = conn.execute("SELECT COUNT(*) FROM integration_runs WHERE native_kind='chaos_run' AND native_id=?", (row["id"],)).fetchone()[0]
                captured = self.capture_chaos_result(conn, dict(row))
                repaired += int(before == 0 and captured is not None)
            for row in conn.execute(
                "SELECT * FROM test_case_runs WHERE status IN ('passed', 'failed', 'canceled', 'skipped')"
            ).fetchall():
                native = dict(row)
                before = conn.execute(
                    "SELECT COUNT(*) FROM integration_runs WHERE native_kind = 'test_case' AND native_id = ?",
                    (row["id"],),
                ).fetchone()[0]
                latest = conn.execute(
                    "SELECT s.result FROM integration_result_snapshots s JOIN integration_runs r "
                    "ON r.external_run_id = s.external_run_id WHERE r.native_kind = 'test_case' "
                    "AND r.native_id = ? ORDER BY s.revision DESC LIMIT 1",
                    (row["id"],),
                ).fetchone()
                if latest is not None:
                    recorded = json.loads(str(latest["result"]))
                    if recorded.get("raw_status") == row["status"] and recorded.get("finished_at") == row["finished_at"]:
                        # Read-time enrichment must not repeatedly trigger an unchanged terminal result.
                        continue
                captured = self.capture_catalog_result(
                    conn, run_id=str(row["id"]), status=str(row["status"]),
                    result_summary=str(row["result_summary"] or ""),
                    log_excerpt=str(row["log_excerpt"] or ""),
                    performance_summary=json.loads(str(native.get("performance_summary") or "{}")),
                )
                repaired += int(before == 0 and captured is not None)
            rows = conn.execute(
                "SELECT namespace, id, payload FROM runtime_tasks "
                "WHERE namespace IN ('basic_run', 'automation_run', 'buildgraph_run')"
            ).fetchall()
            for row in rows:
                payload = json.loads(str(row["payload"]))
                before = conn.execute(
                    "SELECT COUNT(*) FROM integration_runs WHERE native_kind = ? AND native_id = ?",
                    (row["namespace"], row["id"]),
                ).fetchone()[0]
                captured = self.capture_runtime_result(
                    conn, namespace=str(row["namespace"]), task_id=str(row["id"]), payload=payload
                )
                repaired += int(before == 0 and captured is not None)
            for row in conn.execute(
                "SELECT * FROM ci_pipelines WHERE status IN ('passed', 'failed', 'canceled', 'skipped')"
            ).fetchall():
                before = conn.execute(
                    "SELECT COUNT(*) FROM integration_runs WHERE native_kind = 'ci_pipeline' AND native_id = ?",
                    (row["id"],),
                ).fetchone()[0]
                captured = self.capture_runtime_result(
                    conn, namespace="ci_pipeline", task_id=str(row["id"]), payload=dict(row)
                )
                repaired += int(before == 0 and captured is not None)
            for row in conn.execute(
                "SELECT * FROM execution_jobs WHERE status = 'failed' AND attempt >= max_attempts"
            ).fetchall():
                before = conn.execute(
                    "SELECT COUNT(*) FROM integration_runs WHERE native_kind = 'execution_job' AND native_id = ?",
                    (row["id"],),
                ).fetchone()[0]
                payload = dict(row)
                payload["summary"] = payload.get("error") or "Execution job exhausted retries"
                captured = self.capture_runtime_result(
                    conn, namespace="execution_job", task_id=str(row["id"]), payload=payload
                )
                repaired += int(before == 0 and captured is not None)
        return repaired

    @staticmethod
    def _after_activation(payload: dict[str, Any]) -> bool:
        """A configured activation boundary prevents retroactively triggering old runs."""
        boundary = os.getenv("AGENT_INTEGRATION_FROM", "").strip()
        if not boundary:
            return True
        finished = payload.get("finished_at")
        if not finished:
            return False
        def parse(value: str) -> datetime:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
        return parse(str(finished)) >= parse(boundary)

    def process_next_trigger(self, worker_id: str = "integration-worker") -> dict[str, Any] | None:
        now = utc_now()
        with self.database.connect() as conn:
            self._ensure_default_rules(conn)
            row = conn.execute(
                """
                SELECT * FROM agent_trigger_jobs
                WHERE (status IN ('pending', 'retry') AND next_attempt_at <= ?)
                   OR (status = 'processing' AND lease_expires_at < ?)
                ORDER BY created_at LIMIT 1
                """,
                (now, now),
            ).fetchone()
            if row is None:
                return None
            updated = conn.execute(
                "UPDATE agent_trigger_jobs SET status = 'processing', lease_owner = ?, "
                "lease_expires_at = ?, attempt = attempt + 1, updated_at = ? "
                "WHERE id = ? AND status = ? AND attempt = ?",
                (
                    worker_id, self._after_seconds(60), now, row["id"],
                    row["status"], row["attempt"],
                ),
            )
            if updated.rowcount != 1:
                return None
            snapshot = conn.execute(
                "SELECT result FROM integration_result_snapshots WHERE external_run_id = ? AND revision = ?",
                (row["external_run_id"], row["result_revision"]),
            ).fetchone()
            run_row = conn.execute(
                "SELECT * FROM integration_runs WHERE external_run_id = ?", (row["external_run_id"],)
            ).fetchone()
            if snapshot is None or run_row is None:
                raise RuntimeError("Trigger job references a missing run snapshot")
            run = dict(run_row)
            result = json.loads(str(snapshot["result"]))
            rules = self._rules(conn, run["project_id"])
            parent_pipeline_id = self._ci_parent_for_child(conn, run)
            subscribed_kinds = {value.strip() for value in os.getenv("AGENT_AUTO_TRIGGER_NATIVE_KINDS", "").split(",") if value.strip()}
            if subscribed_kinds and run.get("native_kind") not in subscribed_kinds:
                from app.services.integrations.trigger_policy import TriggerDecision
                decision = TriggerDecision((), "native_kind_not_subscribed")
            elif parent_pipeline_id:
                from app.services.integrations.trigger_policy import TriggerDecision
                decision = TriggerDecision((), f"ci_parent_aggregates_failure:{parent_pipeline_id}")
            else:
                decision = self.policy.evaluate(result, run, rules)
            emitted: list[str] = []
            trigger_state = "suppressed" if decision.suppressed_reason else "shadow"
            for finding in decision.findings:
                trigger_state = "emitted" if self.auto_trigger_enabled else "shadow"
                conn.execute(
                    """
                    INSERT INTO agent_findings
                      (finding_id, external_run_id, result_revision, project_id, incident_key,
                       kind, severity, rule_id, rule_version, facts, trigger_decision, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        finding["finding_id"], run["external_run_id"], result["revision"],
                        run["project_id"], finding["incident_key"], finding["kind"],
                        finding["severity"], finding["rule_id"], finding["rule_version"],
                        canonical_json(finding["facts"]), trigger_state, now,
                    ),
                )
                if self.auto_trigger_enabled:
                    event = anomaly_event(finding=finding, run=run, result=result)
                    encoded = canonical_json(event)
                    if len(encoded.encode("utf-8")) > 256 * 1024:
                        raise ValueError("Anomaly event exceeds the 256 KiB contract limit")
                    conn.execute(
                        """
                        INSERT INTO agent_event_outbox
                          (event_id, event_type, routing_key, payload_hash, payload, status,
                           attempt, lease_owner, lease_expires_at, next_attempt_at, last_error,
                           created_at, published_at)
                        VALUES (?, ?, ?, ?, ?, 'pending', 0, '', NULL, ?, '', ?, NULL)
                        """,
                        (
                            event["event_id"], event["event_type"],
                            f"anomaly.detected.{platform_id()}", payload_hash(event), encoded, now, now,
                        ),
                    )
                    emitted.append(event["event_id"])
            decision_payload = {
                "status": trigger_state,
                "suppressed_reason": decision.suppressed_reason,
                "finding_ids": [item["finding_id"] for item in decision.findings],
                "event_ids": emitted,
            }
            conn.execute(
                "UPDATE agent_trigger_jobs SET status = 'completed', decision = ?, "
                "lease_owner = '', lease_expires_at = NULL, updated_at = ? WHERE id = ?",
                (canonical_json(decision_payload), now, row["id"]),
            )
            return decision_payload

    @staticmethod
    def _ci_parent_for_child(conn: DatabaseConnection, run: dict[str, Any]) -> str | None:
        """Suppress duplicate child incidents when a CI parent owns aggregation."""
        if run.get("native_kind") != "test_case":
            return None
        native_id = str(run.get("native_id") or "")
        rows = conn.execute(
            "SELECT id, run_ids FROM ci_pipelines WHERE status IN ('queued', 'running', 'failed', 'canceled')"
        ).fetchall()
        for row in rows:
            try:
                run_ids = json.loads(str(row["run_ids"] or "[]"))
            except (TypeError, json.JSONDecodeError):
                continue
            if native_id in {str(value) for value in run_ids}:
                return str(row["id"])
        return None

    def _ensure_default_rules(self, conn: DatabaseConnection) -> None:
        now = utc_now()
        for project_id in {
            "*",
            os.getenv("AGENT_DEFAULT_PROJECT_ID", "default").strip() or "default",
        }:
            for rule in DEFAULT_RULES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO agent_trigger_rules
                      (id, rule_id, version, project_id, kind, severity, policy, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        str(uuid.uuid4()), rule["rule_id"], rule["version"], project_id,
                        rule["kind"], rule["severity"], canonical_json(rule["policy"]), now,
                    ),
                )

    @staticmethod
    def _rules(conn: DatabaseConnection, project_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM agent_trigger_rules WHERE enabled = 1 AND project_id IN (?, '*') "
            "ORDER BY project_id DESC, rule_id",
            (project_id,),
        ).fetchall()
        seen: set[str] = set()
        result = []
        for row in rows:
            if row["rule_id"] in seen:
                continue
            seen.add(str(row["rule_id"]))
            value = dict(row)
            value["policy"] = json.loads(str(value["policy"]))
            result.append(value)
        return result

    @staticmethod
    def _catalog_context(native: dict[str, Any]) -> dict[str, Any]:
        return {
            "project_id": os.getenv("AGENT_DEFAULT_PROJECT_ID", "default").strip() or "default",
            "build": {"id": None, "sha256": None, "revision": None, "configuration": None},
            "test_ref": {"test_id": f"case:{native['case_id']}", "version": None},
            "environment": {
                "target_kind": native.get("target_platform"),
                "target_id": native.get("device_id"),
                "environment_fingerprint": None,
                "device_model": None,
            },
            "captured_at": utc_now(),
        }

    @staticmethod
    def _catalog_result(
        run: dict[str, Any], native: dict[str, Any], *, revision: int, status: str,
        result_summary: str, log_excerpt: str, performance_summary: dict[str, Any]
    ) -> dict[str, Any]:
        context = json.loads(str(run.get("context_snapshot") or "{}"))
        execution_status = {
            "queued": "queued", "running": "running", "passed": "succeeded",
            "failed": "failed", "canceled": "canceled", "skipped": "succeeded",
        }.get(status, "unknown")
        verdict = {
            "passed": "passed", "failed": "failed", "skipped": "not_evaluated",
            "canceled": "not_evaluated",
        }.get(status, "not_evaluated")
        source = "simulated" if str(native.get("device_id") or "").startswith("demo-") else "real"
        return {
            "schema_version": "1.0",
            "normalization_version": run.get("normalization_version", "1.0"),
            "run_ref": {
                "provider_id": run["provider_id"], "project_id": run["project_id"],
                "run_id": run["external_run_id"],
            },
            "revision": revision,
            "execution_status": execution_status,
            "test_verdict": verdict,
            "execution_source": source,
            "raw_status": status,
            "started_at": native.get("started_at"),
            "finished_at": native.get("finished_at") or utc_now(),
            "build": context.get("build"),
            "test_ref": context.get("test_ref") or {"test_id": f"case:{native['case_id']}"},
            "environment": context.get("environment") or {},
            "summary": result_summary,
            "log_excerpt": log_excerpt,
            "findings": [],
            "evidence_manifest_ref": f"/api/integrations/v1/runs/{run['external_run_id']}/evidence",
            "metrics": performance_summary,
            "missing_fields": ["build.id", "build.revision", "environment.environment_fingerprint"],
            "native_reference": {"kind": "test_case", "id": native["id"], "execution_job_ids": []},
        }

    @staticmethod
    def _after_seconds(seconds: int) -> str:
        return datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() + seconds, timezone.utc
        ).isoformat().replace("+00:00", "Z")
