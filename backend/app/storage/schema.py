from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.mysql import LONGTEXT


# Keep JSON and timestamps as text during the SQLite -> MySQL cutover.  This
# preserves every byte of the existing records and lets the application decode
# values exactly as it did before the migration.
metadata = MetaData()


def _large_json_text():
    """Store large JSON payloads as MySQL LONGTEXT while retaining SQLite TEXT."""
    return Text().with_variant(LONGTEXT(), "mysql")


def _id(name: str = "id", **kwargs) -> Column:
    return Column(name, String(255), primary_key=True, **kwargs)


def _timestamp(name: str, *, nullable: bool = False) -> Column:
    return Column(name, String(64), nullable=nullable)


test_cases = Table(
    "test_cases",
    metadata,
    _id(),
    Column("name", String(512), nullable=False),
    Column("framework", String(128), nullable=False),
    Column("suite", String(255), nullable=False),
    Column("description", Text, nullable=False),
    Column("target_platforms", Text, nullable=False),
    Column("automation_path", String(768), nullable=False),
    Column("run_filter", String(768), nullable=False),
    Column("map_name", String(768), nullable=False),
    Column("tags", Text, nullable=False),
    Column("status", String(64), nullable=False),
    Column("priority", Integer, nullable=False, server_default=text("0")),
    Column("category_id", String(255), nullable=False, server_default=text("'uncategorized'")),
    Column("skip_reason", Text, nullable=False, server_default=text("('')")),
    Column("assumptions", Text, nullable=False, server_default=text("('[]')")),
    Column("performance_budget", Text, nullable=False, server_default=text("('{}')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)
Index("idx_test_cases_framework", test_cases.c.framework, test_cases.c.suite)
Index("idx_test_cases_category", test_cases.c.category_id, test_cases.c.priority)

test_case_categories = Table(
    "test_case_categories",
    metadata,
    _id(),
    Column("name", String(512), nullable=False),
    Column("description", Text, nullable=False, server_default=text("('')")),
    Column("sort_order", Integer, nullable=False, server_default=text("100")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)

test_case_execution_configs = Table(
    "test_case_execution_configs",
    metadata,
    _id(),
    Column("case_id", String(255), ForeignKey("test_cases.id"), nullable=False),
    Column("name", String(512), nullable=False),
    Column("target_platform", String(64), nullable=False),
    Column("suite_id", String(255), nullable=False, server_default=text("'automation_platform_cqtest'")),
    Column("map_name", String(768), nullable=False),
    Column("automation_path", String(768), nullable=False),
    Column("run_filter", String(768), nullable=False),
    Column("client_count", Integer),
    Column("server_address", String(512), nullable=False, server_default=text("''")),
    Column("profile_seconds", Integer),
    Column("profile_server", Integer, nullable=False, server_default=text("0")),
    Column("client_random_walk", Integer, nullable=False, server_default=text("0")),
    Column("random_walk_change_seconds", Float),
    Column("extra_args", Text, nullable=False, server_default=text("('[]')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    UniqueConstraint("case_id", "target_platform", name="uq_case_execution_platform"),
)
Index("idx_test_case_execution_configs_case", test_case_execution_configs.c.case_id, test_case_execution_configs.c.target_platform)

test_case_runs = Table(
    "test_case_runs",
    metadata,
    _id(),
    # Historical runs must survive deletion of their test case.  The existing
    # SQLite database already contains such records, so this is deliberately
    # not a foreign key.
    Column("case_id", String(255), nullable=False),
    Column("case_name", String(512), nullable=False),
    Column("device_id", String(255), nullable=False),
    Column("target_platform", String(64), nullable=False),
    Column("package_name", String(512), nullable=False),
    Column("status", String(64), nullable=False),
    _timestamp("started_at"),
    _timestamp("finished_at", nullable=True),
    Column("result_summary", Text, nullable=False),
    Column("log_excerpt", Text, nullable=False),
    Column("performance_summary", _large_json_text(), nullable=False, server_default=text("('{}')")),
)
Index("idx_test_case_runs_started", test_case_runs.c.started_at)


# Public game-test integration records.  These tables deliberately keep the
# external contract separate from the platform's native run tables so callers
# never need to infer a backend from an identifier shape.
integration_runs = Table(
    "integration_runs",
    metadata,
    _id("external_run_id"),
    Column("provider_id", String(128), nullable=False),
    Column("service_principal", String(128), nullable=False),
    Column("project_id", String(128), nullable=False),
    Column("action_id", String(255), nullable=False),
    Column("native_kind", String(64), nullable=False),
    Column("native_id", String(255), nullable=False),
    Column("execution_job_ids", Text, nullable=False, server_default=text("('[]')")),
    Column("origin", String(64), nullable=False),
    Column("investigation_id", String(255), nullable=True),
    Column("root_event_id", String(255), nullable=True),
    Column("causation_id", String(255), nullable=True),
    Column("investigation_depth", Integer, nullable=False, server_default=text("0")),
    Column("context_snapshot", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("normalization_version", String(32), nullable=False, server_default=text("'1.0'")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    UniqueConstraint(
        "service_principal", "project_id", "action_id", name="uq_integration_run_action"
    ),
    UniqueConstraint(
        "provider_id", "project_id", "native_kind", "native_id",
        name="uq_integration_run_native",
    ),
)
Index("idx_integration_runs_project", integration_runs.c.project_id, integration_runs.c.created_at)

integration_commands = Table(
    "integration_commands",
    metadata,
    _id(),
    Column("service_principal", String(128), nullable=False),
    Column("project_id", String(128), nullable=False),
    Column("idempotency_key", String(512), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("action_id", String(255), nullable=False),
    Column("status", String(64), nullable=False),
    Column("response", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("error", _large_json_text(), nullable=False, server_default=text("('{}')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    UniqueConstraint(
        "service_principal", "project_id", "idempotency_key",
        name="uq_integration_command_idempotency",
    ),
)
Index("idx_integration_commands_status", integration_commands.c.status, integration_commands.c.updated_at)

integration_result_snapshots = Table(
    "integration_result_snapshots",
    metadata,
    _id(),
    Column("external_run_id", String(255), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("result_hash", String(64), nullable=False),
    Column("result", _large_json_text(), nullable=False),
    _timestamp("snapshotted_at"),
    UniqueConstraint("external_run_id", "revision", name="uq_integration_result_revision"),
)
Index(
    "idx_integration_result_run",
    integration_result_snapshots.c.external_run_id,
    integration_result_snapshots.c.revision,
)

integration_artifacts = Table(
    "integration_artifacts",
    metadata,
    _id("artifact_id"),
    Column("external_run_id", String(255), nullable=False),
    Column("project_id", String(128), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("mime_type", String(255), nullable=False),
    Column("size_bytes", BigInteger, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("storage_key", String(512), nullable=False),
    Column("availability", String(32), nullable=False),
    Column("producer", String(255), nullable=False),
    Column("producer_version", String(64), nullable=False),
    Column("redacted", Integer, nullable=False, server_default=text("0")),
    Column("source", _large_json_text(), nullable=False, server_default=text("('{}')")),
    _timestamp("captured_at"),
    _timestamp("expires_at", nullable=True),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    UniqueConstraint("external_run_id", "storage_key", name="uq_integration_artifact_storage"),
)
Index("idx_integration_artifacts_run", integration_artifacts.c.external_run_id, integration_artifacts.c.kind)
Index("idx_integration_artifacts_expiry", integration_artifacts.c.expires_at)

integration_artifact_holds = Table(
    "integration_artifact_holds",
    metadata,
    _id(),
    Column("artifact_id", String(255), nullable=False),
    Column("investigation_id", String(255), nullable=False),
    _timestamp("expires_at"),
    _timestamp("created_at"),
    UniqueConstraint("artifact_id", "investigation_id", name="uq_integration_artifact_hold"),
)
Index("idx_integration_artifact_holds_expiry", integration_artifact_holds.c.expires_at)

agent_trigger_jobs = Table(
    "agent_trigger_jobs",
    metadata,
    _id(),
    Column("external_run_id", String(255), nullable=False),
    Column("result_revision", Integer, nullable=False),
    Column("status", String(32), nullable=False),
    Column("attempt", Integer, nullable=False, server_default=text("0")),
    Column("lease_owner", String(255), nullable=False, server_default=text("''")),
    _timestamp("lease_expires_at", nullable=True),
    _timestamp("next_attempt_at"),
    Column("decision", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("last_error", Text, nullable=False, server_default=text("('')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    UniqueConstraint("external_run_id", "result_revision", name="uq_agent_trigger_result"),
)
Index(
    "idx_agent_trigger_jobs_claim",
    agent_trigger_jobs.c.status,
    agent_trigger_jobs.c.next_attempt_at,
    agent_trigger_jobs.c.lease_expires_at,
)

agent_trigger_rules = Table(
    "agent_trigger_rules",
    metadata,
    _id(),
    Column("rule_id", String(255), nullable=False),
    Column("version", String(64), nullable=False),
    Column("project_id", String(128), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("severity", String(32), nullable=False),
    Column("policy", _large_json_text(), nullable=False),
    Column("enabled", Integer, nullable=False, server_default=text("1")),
    _timestamp("created_at"),
    UniqueConstraint("rule_id", "version", "project_id", name="uq_agent_trigger_rule_version"),
)
Index("idx_agent_trigger_rules_enabled", agent_trigger_rules.c.project_id, agent_trigger_rules.c.enabled)

agent_findings = Table(
    "agent_findings",
    metadata,
    _id("finding_id"),
    Column("external_run_id", String(255), nullable=False),
    Column("result_revision", Integer, nullable=False),
    Column("project_id", String(128), nullable=False),
    Column("incident_key", String(512), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("severity", String(32), nullable=False),
    Column("rule_id", String(255), nullable=False),
    Column("rule_version", String(64), nullable=False),
    Column("facts", _large_json_text(), nullable=False),
    Column("trigger_decision", String(32), nullable=False),
    _timestamp("created_at"),
    UniqueConstraint(
        "external_run_id", "result_revision", "rule_id", "rule_version",
        name="uq_agent_finding_result_rule",
    ),
)
Index("idx_agent_findings_incident", agent_findings.c.incident_key, agent_findings.c.created_at)

agent_event_outbox = Table(
    "agent_event_outbox",
    metadata,
    _id("event_id"),
    Column("event_type", String(128), nullable=False),
    Column("routing_key", String(255), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("payload", _large_json_text(), nullable=False),
    Column("status", String(32), nullable=False),
    Column("attempt", Integer, nullable=False, server_default=text("0")),
    Column("lease_owner", String(255), nullable=False, server_default=text("''")),
    _timestamp("lease_expires_at", nullable=True),
    _timestamp("next_attempt_at"),
    Column("last_error", Text, nullable=False, server_default=text("('')")),
    _timestamp("created_at"),
    _timestamp("published_at", nullable=True),
)
Index(
    "idx_agent_event_outbox_claim",
    agent_event_outbox.c.status,
    agent_event_outbox.c.next_attempt_at,
    agent_event_outbox.c.lease_expires_at,
)

agent_event_inbox = Table(
    "agent_event_inbox",
    metadata,
    _id(),
    Column("source", String(128), nullable=False),
    Column("event_id", String(255), nullable=False),
    Column("event_type", String(128), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    Column("error", Text, nullable=False, server_default=text("('')")),
    _timestamp("received_at"),
    _timestamp("processed_at", nullable=True),
    UniqueConstraint("source", "event_id", name="uq_agent_event_inbox_source_event"),
)
Index("idx_agent_event_inbox_status", agent_event_inbox.c.status, agent_event_inbox.c.received_at)

agent_investigation_links = Table(
    "agent_investigation_links",
    metadata,
    _id("investigation_id"),
    Column("project_id", String(128), nullable=False),
    Column("root_event_id", String(255), nullable=False),
    Column("external_run_id", String(255), nullable=True),
    Column("revision", Integer, nullable=False),
    Column("status", String(64), nullable=False),
    Column("resolution", String(64), nullable=False),
    Column("summary", Text, nullable=False),
    Column("report_ref", String(1024), nullable=False),
    Column("report_hash", String(64), nullable=False),
    Column("run_refs", _large_json_text(), nullable=False, server_default=text("('[]')")),
    Column("report", _large_json_text(), nullable=False, server_default=text("('{}')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)
Index("idx_agent_investigation_run", agent_investigation_links.c.external_run_id, agent_investigation_links.c.updated_at)

test_run_batches = Table(
    "test_run_batches",
    metadata,
    _id(),
    Column("name", String(512), nullable=False),
    Column("target_platform", String(64), nullable=False),
    Column("device_id", String(255), nullable=False),
    Column("status", String(64), nullable=False),
    Column("config", _large_json_text(), nullable=False),
    Column("resolved_config", _large_json_text(), nullable=False),
    Column("config_hash", String(64), nullable=False),
    Column("cancel_requested", Integer, nullable=False, server_default=text("0")),
    Column("summary", Text, nullable=False, server_default=text("('')")),
    _timestamp("created_at"),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
)
Index("idx_test_run_batches_created", test_run_batches.c.created_at)
Index("idx_test_run_batches_status", test_run_batches.c.status)

test_run_batch_items = Table(
    "test_run_batch_items",
    metadata,
    _id(),
    Column("batch_id", String(255), ForeignKey("test_run_batches.id"), nullable=False),
    Column("case_id", String(255), nullable=False),
    Column("case_name", String(512), nullable=False),
    Column("sequence_number", Integer, nullable=False),
    Column("repeat_index", Integer, nullable=False, server_default=text("1")),
    Column("status", String(64), nullable=False),
    Column("run_ids", Text, nullable=False, server_default=text("('[]')")),
    Column("resolved_config", _large_json_text(), nullable=False),
    Column("error", Text, nullable=False, server_default=text("('')")),
    _timestamp("created_at"),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
    UniqueConstraint(
        "batch_id", "sequence_number", "repeat_index", name="uq_test_run_batch_item_order"
    ),
)
Index("idx_test_run_batch_items_batch", test_run_batch_items.c.batch_id, test_run_batch_items.c.sequence_number)

performance_samples = Table(
    "performance_samples",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), ForeignKey("test_case_runs.id"), nullable=False),
    _timestamp("sampled_at"),
    Column("platform", String(64), nullable=False),
    Column("source", String(255), nullable=False),
    Column("fps", Float, nullable=False),
    Column("frame_time_ms", Float, nullable=False),
    Column("cpu_percent", Float, nullable=False),
    Column("memory_mb", Float, nullable=False),
    Column("temperature_c", Float, nullable=False),
)
Index("idx_perf_samples_run", performance_samples.c.run_id)

performance_ingest_batches = Table(
    "performance_ingest_batches",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(255), nullable=False),
    Column("device_id", String(255), nullable=False),
    Column("platform", String(64), nullable=False),
    Column("batch_time_us", String(32), nullable=False),
    _timestamp("received_at"),
    Column("payload", _large_json_text(), nullable=False),
    UniqueConstraint("session_id", "device_id", "batch_time_us", name="uq_perf_ingest_batch"),
)
Index("idx_perf_ingest_session", performance_ingest_batches.c.session_id)

performance_worker_batches = Table(
    "performance_worker_batches", metadata,
    Column("stream_id", String(255), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("session_id", String(255), nullable=False),
    Column("job_id", String(255), nullable=False),
    Column("node_id", String(255), nullable=False),
    Column("device_id", String(255), nullable=False),
    Column("is_final", Integer, nullable=False, server_default="0"),
    Column("sample_count", Integer, nullable=False, server_default="0"),
    Column("expected_batches", Integer, nullable=True),
    _timestamp("received_at"),
    Column("payload", _large_json_text(), nullable=False),
)
Index("idx_perf_worker_session", performance_worker_batches.c.session_id)
Index("idx_perf_worker_delivery", performance_worker_batches.c.session_id,
      performance_worker_batches.c.stream_id, performance_worker_batches.c.is_final,
      performance_worker_batches.c.sequence, performance_worker_batches.c.sample_count,
      performance_worker_batches.c.expected_batches)
Index("idx_perf_worker_recent", performance_worker_batches.c.session_id, performance_worker_batches.c.received_at)
Index("idx_perf_worker_page", performance_worker_batches.c.session_id, performance_worker_batches.c.received_at,
      performance_worker_batches.c.stream_id, performance_worker_batches.c.sequence)

performance_worker_streams = Table(
    "performance_worker_streams", metadata,
    Column("stream_id", String(255), primary_key=True),
    Column("session_id", String(255), nullable=False),
    Column("persisted_batches", BigInteger, nullable=False, server_default="0"),
    Column("persisted_samples", BigInteger, nullable=False, server_default="0"),
    Column("expected_batches", Integer, nullable=True),
    Column("has_final", Integer, nullable=False, server_default="0"),
    Column("first_sequence", Integer, nullable=True),
    Column("last_sequence", Integer, nullable=True),
    Column("archived", Integer, nullable=False, server_default="0"),
)
Index("idx_perf_stream_session", performance_worker_streams.c.session_id)

performance_worker_archives = Table(
    "performance_worker_archives", metadata,
    Column("stream_id", String(255), primary_key=True),
    Column("session_id", String(255), nullable=False),
    Column("manifest_path", String(2048), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("expected_batches", BigInteger, nullable=False),
    Column("deleted_batches", BigInteger, nullable=False, server_default="0"),
    Column("cleanup_complete", Integer, nullable=False, server_default="0"),
    _timestamp("archived_at"),
)
Index("idx_perf_archive_session", performance_worker_archives.c.session_id)

performance_fault_plans = Table(
    "performance_fault_plans",
    metadata,
    _id(),
    Column("seed", String(32), nullable=False),
    Column("is_control", Integer, nullable=False, server_default=text("0")),
    Column("digest", String(64), nullable=False),
    Column("config", Text, nullable=False),
    Column("plan", Text, nullable=False),
    _timestamp("created_at"),
    UniqueConstraint("digest", name="uq_performance_fault_plan_digest"),
)

performance_fault_runs = Table(
    "performance_fault_runs",
    metadata,
    _id(),
    Column("plan_id", String(255), ForeignKey("performance_fault_plans.id"), nullable=False),
    Column("job_id", String(255), nullable=False, server_default=text("''")),
    Column("session_id", String(255), nullable=False, unique=True),
    Column("target_platform", String(64), nullable=False),
    Column("device_id", String(255), nullable=False),
    Column("status", String(64), nullable=False),
    Column("artifact_dir", Text, nullable=False),
    Column("capabilities", Text, nullable=False, server_default=text("('{}')")),
    Column("detection", Text, nullable=False, server_default=text("('[]')")),
    Column("evaluation", Text, nullable=False, server_default=text("('{}')")),
    Column("error", Text, nullable=False, server_default=text("('')")),
    _timestamp("created_at"),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
)
Index("idx_performance_fault_runs_created", performance_fault_runs.c.created_at)
Index("idx_performance_fault_runs_device", performance_fault_runs.c.device_id, performance_fault_runs.c.status)

chaos_plans = Table(
    "chaos_plans",
    metadata,
    _id(),
    Column("case_id", String(255), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("config", _large_json_text(), nullable=False),
    Column("plan", _large_json_text(), nullable=False),
    _timestamp("created_at"),
    UniqueConstraint("digest", name="uq_chaos_plan_digest"),
)
Index("idx_chaos_plans_case", chaos_plans.c.case_id, chaos_plans.c.created_at)

chaos_experiments = Table(
    "chaos_experiments",
    metadata,
    _id(),
    Column("experiment_id", String(255), nullable=False),
    Column("version", Integer, nullable=False),
    Column("name", String(512), nullable=False),
    Column("description", Text, nullable=False, server_default=text("('')")),
    Column("owner", String(255), nullable=False, server_default=text("('')")),
    Column("tags", Text, nullable=False, server_default=text("('[]')")),
    Column("config", _large_json_text(), nullable=False),
    Column("plan_digest", String(64), nullable=False),
    _timestamp("created_at"),
    UniqueConstraint("experiment_id", "version", name="uq_chaos_experiment_version"),
)
Index("idx_chaos_experiments_latest", chaos_experiments.c.experiment_id, chaos_experiments.c.version)
Index("idx_chaos_experiments_created", chaos_experiments.c.created_at)

chaos_runs = Table(
    "chaos_runs",
    metadata,
    _id(),
    Column("plan_id", String(255), ForeignKey("chaos_plans.id"), nullable=False),
    Column("experiment_revision_id", String(255), ForeignKey("chaos_experiments.id"), nullable=True),
    Column("campaign_id", String(255), nullable=True),
    Column("variant_name", String(255), nullable=False, server_default=text("('default')")),
    Column("repeat_index", Integer, nullable=False, server_default=text("1")),
    Column("is_control", Integer, nullable=False, server_default=text("0")),
    Column("environment_snapshot", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("job_id", String(255), nullable=False, server_default=text("''")),
    Column("status", String(64), nullable=False),
    Column("artifact_dir", Text, nullable=False),
    Column("topology_manifest", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("result", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("error", Text, nullable=False, server_default=text("('')")),
    Column("cancel_requested", Integer, nullable=False, server_default=text("0")),
    _timestamp("created_at"),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
)
Index("idx_chaos_runs_created", chaos_runs.c.created_at)
Index("idx_chaos_runs_status", chaos_runs.c.status, chaos_runs.c.created_at)
Index("idx_chaos_runs_campaign", chaos_runs.c.campaign_id, chaos_runs.c.created_at)

chaos_recovery_records = Table(
    "chaos_recovery_records",
    metadata,
    Column("run_id", String(255), ForeignKey("chaos_runs.id"), primary_key=True),
    Column("state", String(64), nullable=False),
    Column("resources", _large_json_text(), nullable=False, server_default=text("('[]')")),
    Column("active_faults", _large_json_text(), nullable=False, server_default=text("('[]')")),
    Column("detail", Text, nullable=False, server_default=text("('')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)
Index("idx_chaos_recovery_state", chaos_recovery_records.c.state, chaos_recovery_records.c.updated_at)

deleted_seed_test_cases = Table(
    "deleted_seed_test_cases", metadata, _id(), _timestamp("deleted_at")
)

devices = Table(
    "devices",
    metadata,
    _id(),
    Column("model", String(255), nullable=False),
    Column("android_version", String(64), nullable=False),
    Column("state", String(64), nullable=False),
    Column("source", String(128), nullable=False),
    Column("owner_node_id", String(255), nullable=False, server_default=text("''")),
    Column("labels", Text, nullable=False, server_default=text("('{}')")),
    Column("capabilities", Text, nullable=False, server_default=text("('{}')")),
    Column("health_status", String(64), nullable=False, server_default=text("'healthy'")),
    Column("schedulable", Integer, nullable=False, server_default=text("1")),
    _timestamp("last_seen_at", nullable=True),
    _timestamp("updated_at"),
)
Index("idx_devices_owner_state", devices.c.owner_node_id, devices.c.state, devices.c.schedulable)

# Observations are separate from operator maintenance/quarantine decisions.
device_monitor_nodes = Table(
    "device_monitor_nodes", metadata,
    Column("node_id", String(255), primary_key=True),
    Column("instance_id", String(64), nullable=False),
    Column("sequence", Integer, nullable=False, server_default=text("0")),
    _timestamp("heartbeat_at"), _timestamp("expires_at"),
)
device_health_samples = Table(
    "device_health_samples", metadata,
    Column("device_id", String(255), primary_key=True),
    Column("node_id", String(255), nullable=False),
    Column("instance_id", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    Column("payload", Text, nullable=False),
    _timestamp("received_at"), _timestamp("expires_at"),
)
Index("idx_device_health_node", device_health_samples.c.node_id)

worker_nodes = Table(
    "worker_nodes",
    metadata,
    _id(),
    Column("hostname", String(255), nullable=False),
    Column("region", String(128), nullable=False, server_default=text("''")),
    Column("labels", Text, nullable=False, server_default=text("('{}')")),
    Column("capabilities", Text, nullable=False, server_default=text("('{}')")),
    Column("status", String(64), nullable=False),
    Column("max_concurrency", Integer, nullable=False, server_default=text("1")),
    Column("active_jobs", Integer, nullable=False, server_default=text("0")),
    Column("device_monitor_required", Integer, nullable=False, server_default=text("0")),
    _timestamp("started_at"),
    _timestamp("heartbeat_at"),
    _timestamp("expires_at"),
)
Index("idx_worker_nodes_status_heartbeat", worker_nodes.c.status, worker_nodes.c.heartbeat_at)

runtime_tasks = Table(
    "runtime_tasks",
    metadata,
    Column("namespace", String(255), primary_key=True),
    Column("id", String(255), primary_key=True),
    _timestamp("updated_at"),
    Column("payload", Text, nullable=False),
)

performance_baselines = Table(
    "performance_baselines",
    metadata,
    Column("scenario_key", String(512), primary_key=True),
    Column("device_id", String(255), primary_key=True),
    Column("source_run_id", String(255), nullable=False),
    Column("metrics", Text, nullable=False),
    _timestamp("created_at"),
)

performance_baseline_candidates = Table(
    "performance_baseline_candidates",
    metadata,
    Column("run_id", String(255), primary_key=True),
    Column("scenario_key", String(512), nullable=False),
    Column("device_id", String(255), nullable=False),
    Column("metrics", Text, nullable=False),
    _timestamp("created_at"),
)

schema_migrations = Table(
    "schema_migrations", metadata, Column("version", String(128), primary_key=True), _timestamp("applied_at")
)

platform_migrations = Table(
    "platform_migrations",
    metadata,
    Column("version", String(128), primary_key=True),
    _timestamp("applied_at"),
    Column("details", Text, nullable=False, server_default=text("('{}')")),
)

audit_events = Table(
    "audit_events",
    metadata,
    _id(),
    _timestamp("event_time"),
    Column("method", String(16), nullable=False),
    Column("path", String(1024), nullable=False),
    Column("status_code", Integer, nullable=False),
    Column("client", String(255), nullable=False),
    Column("role", String(64), nullable=False),
)
Index("idx_audit_events_time", audit_events.c.event_time)

ci_pipelines = Table(
    "ci_pipelines",
    metadata,
    _id(),
    Column("provider", String(64), nullable=False),
    Column("external_id", String(255), nullable=False),
    Column("repository", String(768), nullable=False, server_default=text("''")),
    Column("branch", String(512), nullable=False, server_default=text("''")),
    Column("commit_sha", String(128), nullable=False, server_default=text("''")),
    Column("commit_message", Text, nullable=False, server_default=text("('')")),
    Column("author", String(512), nullable=False, server_default=text("''")),
    Column("artifact_path", Text, nullable=False, server_default=text("('')")),
    Column("artifact_version", String(255), nullable=False, server_default=text("''")),
    Column("artifact_build_number", String(255), nullable=False, server_default=text("''")),
    Column("artifact_sha256", String(128), nullable=False, server_default=text("''")),
    Column("test_plan", String(255), nullable=False, server_default=text("'manual-selection'")),
    Column("case_ids", Text, nullable=False, server_default=text("('[]')")),
    Column("run_ids", Text, nullable=False, server_default=text("('[]')")),
    Column("device_id", String(255), nullable=False),
    Column("target_platform", String(64), nullable=False),
    Column("package_name", String(512), nullable=False),
    Column("performance_tool", String(255), nullable=False),
    Column("install_policy", String(64), nullable=False),
    Column("execute_requested", Integer, nullable=False, server_default=text("0")),
    Column("deploy_requested", Integer, nullable=False, server_default=text("0")),
    Column("fail_on_skipped", Integer, nullable=False, server_default=text("0")),
    Column("timeout_seconds", Integer, nullable=False, server_default=text("1800")),
    Column("status", String(64), nullable=False),
    Column("summary", Text, nullable=False, server_default=text("('')")),
    Column("deployment_status", String(64), nullable=False, server_default=text("'not_requested'")),
    Column("deployment_summary", Text, nullable=False, server_default=text("('')")),
    _timestamp("deployed_at", nullable=True),
    Column("quality_gate", Text, nullable=False, server_default=text("('{}')")),
    Column("gate_result", Text, nullable=False, server_default=text("('{}')")),
    Column("cancel_requested", Integer, nullable=False, server_default=text("0")),
    _timestamp("created_at"),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
    Column("manifest_path", Text, nullable=False, server_default=text("('')")),
    UniqueConstraint("provider", "external_id", name="uq_ci_provider_external"),
)
Index("idx_ci_pipelines_created", ci_pipelines.c.created_at)

ci_test_plans = Table(
    "ci_test_plans",
    metadata,
    _id(),
    Column("name", String(512), nullable=False),
    Column("description", Text, nullable=False, server_default=text("('')")),
    Column("case_ids", Text, nullable=False, server_default=text("('[]')")),
    Column("quality_gate", Text, nullable=False, server_default=text("('{}')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)

ci_pipeline_stages = Table(
    "ci_pipeline_stages",
    metadata,
    _id(),
    Column("pipeline_id", String(255), nullable=False),
    Column("name", String(255), nullable=False),
    Column("display_name", String(512), nullable=False),
    Column("sort_order", Integer, nullable=False),
    Column("status", String(64), nullable=False),
    Column("summary", Text, nullable=False, server_default=text("('')")),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
    UniqueConstraint("pipeline_id", "name", name="uq_ci_stage_pipeline_name"),
)
Index("idx_ci_stages_pipeline", ci_pipeline_stages.c.pipeline_id, ci_pipeline_stages.c.sort_order)

ci_device_leases = Table(
    "ci_device_leases",
    metadata,
    Column("device_id", String(255), primary_key=True),
    Column("pipeline_id", String(255), nullable=False, unique=True),
    _timestamp("acquired_at"),
)

execution_jobs = Table(
    "execution_jobs",
    metadata,
    _id(),
    Column("job_key", String(512), nullable=False, unique=True),
    Column("kind", String(128), nullable=False),
    Column("target_platform", String(64), nullable=False),
    Column("target_id", String(512), nullable=False),
    Column("requested_target_id", String(512), nullable=False, server_default=text("''")),
    Column("assignment_policy", String(64), nullable=False, server_default=text("'legacy'")),
    Column("request_id", String(128), nullable=False, server_default=text("''")),
    Column("trace_id", String(64), nullable=False, server_default=text("''")),
    Column("payload", Text, nullable=False),
    Column("status", String(64), nullable=False),
    Column("priority", Integer, nullable=False, server_default=text("50")),
    Column("attempt", Integer, nullable=False, server_default=text("0")),
    Column("max_attempts", Integer, nullable=False, server_default=text("1")),
    Column("lease_owner", String(255), nullable=False, server_default=text("''")),
    Column("assigned_node_id", String(255), nullable=False, server_default=text("''")),
    Column("fencing_token", Integer, nullable=False, server_default=text("0")),
    Column("assignment_version", Integer, nullable=False, server_default=text("0")),
    Column("dispatch_mode", String(32), nullable=False, server_default=text("'poll'")),
    _timestamp("dispatch_deadline", nullable=True),
    Column("execution_receipt", Text, nullable=False, server_default=text("('{}')")),
    _timestamp("available_at", nullable=True),
    _timestamp("lease_expires_at", nullable=True),
    _timestamp("heartbeat_at", nullable=True),
    Column("cancel_requested", Integer, nullable=False, server_default=text("0")),
    Column("result", Text, nullable=False, server_default=text("('{}')")),
    Column("error", Text, nullable=False, server_default=text("('')")),
    Column("failure_class", String(64), nullable=False, server_default=text("''")),
    Column("scheduler_reason", Text, nullable=False, server_default=text("('')")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
)
Index(
    "idx_execution_jobs_dispatch",
    execution_jobs.c.status,
    execution_jobs.c.priority,
    execution_jobs.c.created_at,
)
Index(
    "idx_execution_jobs_node_dispatch",
    execution_jobs.c.status,
    execution_jobs.c.assigned_node_id,
    execution_jobs.c.priority,
    execution_jobs.c.created_at,
)
Index("idx_execution_jobs_expiry", execution_jobs.c.status, execution_jobs.c.lease_expires_at)
Index("idx_execution_jobs_target", execution_jobs.c.target_id, execution_jobs.c.status)

execution_resource_leases = Table(
    "execution_resource_leases",
    metadata,
    Column("target_id", String(512), primary_key=True),
    Column("job_id", String(255), ForeignKey("execution_jobs.id"), nullable=False, unique=True),
    Column("worker_id", String(255), nullable=False),
    _timestamp("acquired_at"),
    _timestamp("expires_at"),
    _timestamp("heartbeat_at"),
)

# New jobs use these two tables for atomic topology-wide resource claims. The
# legacy execution_resource_leases table remains readable during rolling
# upgrades, but cannot represent more than one resource per job.
execution_job_resources = Table(
    "execution_job_resources",
    metadata,
    Column("job_id", String(255), ForeignKey("execution_jobs.id"), primary_key=True),
    Column("target_id", String(512), primary_key=True),
)
Index("idx_execution_job_resources_target", execution_job_resources.c.target_id)

execution_resource_claims = Table(
    "execution_resource_claims",
    metadata,
    Column("target_id", String(512), primary_key=True),
    Column("job_id", String(255), ForeignKey("execution_jobs.id"), nullable=False),
    Column("worker_id", String(255), nullable=False),
    _timestamp("acquired_at"),
    _timestamp("expires_at"),
    _timestamp("heartbeat_at"),
)
Index("idx_execution_resource_claims_job", execution_resource_claims.c.job_id)

execution_resource_epochs = Table(
    "execution_resource_epochs", metadata,
    Column("target_id", String(512), primary_key=True),
    Column("token", Integer, nullable=False, server_default=text("0")),
)

execution_dispatch_outbox = Table(
    "execution_dispatch_outbox", metadata, _id(),
    Column("job_id", String(255), ForeignKey("execution_jobs.id"), nullable=False),
    Column("assignment_version", Integer, nullable=False),
    Column("node_id", String(255), nullable=False),
    Column("payload", Text, nullable=False),
    Column("status", String(32), nullable=False, server_default=text("'pending'")),
    Column("attempt", Integer, nullable=False, server_default=text("0")),
    Column("lease_owner", String(255), nullable=False, server_default=text("''")),
    _timestamp("lease_expires_at", nullable=True),
    _timestamp("next_attempt_at"), _timestamp("created_at"), _timestamp("published_at", nullable=True),
    Column("error", Text, nullable=False, server_default=text("('')")),
    UniqueConstraint("job_id", "assignment_version", name="uq_execution_dispatch_assignment"),
)
Index("idx_execution_dispatch_pending", execution_dispatch_outbox.c.status, execution_dispatch_outbox.c.next_attempt_at)

execution_device_sessions = Table(
    "execution_device_sessions", metadata,
    Column("job_id", String(255), ForeignKey("execution_jobs.id"), primary_key=True),
    Column("device_id", String(255), primary_key=True),
    Column("node_id", String(255), nullable=False),
    Column("assignment_version", Integer, nullable=False),
    Column("resource_token", Integer, nullable=False),
    Column("packages", Text, nullable=False, server_default=text("('[]')")),
    Column("cleaned", Integer, nullable=False, server_default=text("0")),
)

device_ownership_transfers = Table(
    "device_ownership_transfers", metadata,
    Column("device_id", String(255), primary_key=True),
    Column("source_node_id", String(255), nullable=False),
    Column("destination_node_id", String(255), nullable=False),
    Column("status", String(32), nullable=False),
    _timestamp("created_at"), _timestamp("updated_at"),
)

load_test_scenarios = Table(
    "load_test_scenarios",
    metadata,
    _id(),
    Column("name", String(512), nullable=False),
    Column("description", Text, nullable=False, server_default=text("('')")),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("executor", String(64), nullable=False),
    Column("definition", _large_json_text(), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("enabled", Integer, nullable=False, server_default=text("1")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    UniqueConstraint("name", "version", name="uq_load_scenario_name_version"),
)
Index("idx_load_scenarios_updated", load_test_scenarios.c.updated_at)
Index("idx_load_scenarios_digest", load_test_scenarios.c.digest)

load_test_runs = Table(
    "load_test_runs",
    metadata,
    _id(),
    Column("scenario_id", String(255), ForeignKey("load_test_scenarios.id"), nullable=False),
    Column("job_id", String(255), nullable=False, server_default=text("''")),
    Column("status", String(64), nullable=False),
    Column("execution_source", String(64), nullable=False),
    Column("target_address", String(512), nullable=False),
    Column("config_snapshot", _large_json_text(), nullable=False),
    Column("artifact_dir", String(1024), nullable=False),
    Column("summary", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("error", Text, nullable=False, server_default=text("('')")),
    Column("cancel_requested", Integer, nullable=False, server_default=text("0")),
    _timestamp("created_at"),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
)
Index("idx_load_runs_created", load_test_runs.c.created_at)
Index("idx_load_runs_status", load_test_runs.c.status)

load_test_phases = Table(
    "load_test_phases",
    metadata,
    _id(),
    Column("run_id", String(255), ForeignKey("load_test_runs.id"), nullable=False),
    Column("sequence_number", Integer, nullable=False),
    Column("name", String(255), nullable=False),
    Column("start_users", Integer, nullable=False),
    Column("target_users", Integer, nullable=False),
    Column("duration_seconds", Integer, nullable=False),
    Column("status", String(64), nullable=False),
    Column("metrics", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("evaluation", _large_json_text(), nullable=False, server_default=text("('{}')")),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
    UniqueConstraint("run_id", "sequence_number", name="uq_load_phase_run_sequence"),
)
Index("idx_load_phases_run", load_test_phases.c.run_id, load_test_phases.c.sequence_number)

load_nodes = Table(
    "load_nodes",
    metadata,
    _id(),
    Column("name", String(255), nullable=False),
    Column("host", String(512), nullable=False),
    Column("status", String(64), nullable=False),
    Column("agent_version", String(128), nullable=False),
    Column("max_bots", Integer, nullable=False),
    Column("capabilities", Text, nullable=False),
    Column("metadata", _large_json_text(), nullable=False, server_default=text("('{}')")),
    _timestamp("registered_at"),
    _timestamp("heartbeat_at"),
    _timestamp("updated_at"),
)
Index("idx_load_nodes_heartbeat", load_nodes.c.heartbeat_at)

load_test_shards = Table(
    "load_test_shards",
    metadata,
    _id(),
    Column("run_id", String(255), ForeignKey("load_test_runs.id"), nullable=False),
    Column("node_id", String(255), ForeignKey("load_nodes.id"), nullable=False),
    Column("assignment_token", String(64), nullable=False),
    Column("target_users", Integer, nullable=False),
    Column("status", String(64), nullable=False),
    Column("last_sequence", Integer, nullable=False, server_default=text("-1")),
    Column("result", _large_json_text(), nullable=False, server_default=text("('{}')")),
    Column("error", Text, nullable=False, server_default=text("('')")),
    _timestamp("assigned_at"),
    _timestamp("heartbeat_at", nullable=True),
    _timestamp("started_at", nullable=True),
    _timestamp("finished_at", nullable=True),
    UniqueConstraint("run_id", "node_id", name="uq_load_shard_run_node"),
)
Index("idx_load_shards_run", load_test_shards.c.run_id)

load_metric_windows = Table(
    "load_metric_windows",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), ForeignKey("load_test_runs.id"), nullable=False),
    Column("shard_id", String(255), nullable=False),
    Column("sequence_number", Integer, nullable=False),
    Column("phase_name", String(255), nullable=False),
    _timestamp("window_started_at"),
    Column("window_seconds", Float, nullable=False),
    Column("target_users", Integer, nullable=False),
    Column("active_users", Integer, nullable=False),
    Column("started_users", Integer, nullable=False),
    Column("stopped_users", Integer, nullable=False),
    Column("success_count", Integer, nullable=False),
    Column("failure_count", Integer, nullable=False),
    Column("latency_histogram", _large_json_text(), nullable=False),
    Column("node_metrics", _large_json_text(), nullable=False),
    Column("server_metrics", _large_json_text(), nullable=False),
    _timestamp("created_at"),
    UniqueConstraint("shard_id", "sequence_number", name="uq_load_metric_shard_sequence"),
)
Index("idx_load_metrics_run_phase", load_metric_windows.c.run_id, load_metric_windows.c.phase_name)

# These tables are historical platform-agent records.  They are intentionally
# kept distinct from the orchestrator's restart-state table below.
agent_tasks = Table(
    "agent_tasks",
    metadata,
    _id(),
    Column("task_type", String(128), nullable=False),
    Column("message", Text, nullable=False),
    Column("status", String(64), nullable=False),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    Column("summary", Text, nullable=False, server_default=text("('')")),
    Column("result", Text, nullable=False, server_default=text("('{}')")),
)

agent_tool_calls = Table(
    "agent_tool_calls",
    metadata,
    _id(),
    Column("task_id", String(255), ForeignKey("agent_tasks.id"), nullable=False),
    Column("tool_name", String(255), nullable=False),
    Column("permission", String(64), nullable=False),
    Column("input", Text, nullable=False),
    Column("output", Text, nullable=False),
    Column("status", String(64), nullable=False),
    _timestamp("created_at"),
)

agent_case_drafts = Table(
    "agent_case_drafts",
    metadata,
    _id(),
    Column("name", String(512), nullable=False),
    Column("framework", String(128), nullable=False),
    Column("suite", String(255), nullable=False),
    Column("description", Text, nullable=False),
    Column("target_platforms", Text, nullable=False),
    Column("automation_path", String(768), nullable=False),
    Column("run_filter", String(768), nullable=False),
    Column("map_name", String(768), nullable=False),
    Column("tags", Text, nullable=False),
    Column("status", String(64), nullable=False),
    Column("priority", Integer, nullable=False, server_default=text("50")),
    Column("risks", Text, nullable=False, server_default=text("('[]')")),
    Column("validation", Text, nullable=False, server_default=text("('{}')")),
    Column("source_task_id", String(255), nullable=False, server_default=text("''")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)

agent_orchestrator_tasks = Table(
    "agent_orchestrator_tasks",
    metadata,
    _id(),
    _timestamp("updated_at"),
    Column("payload", _large_json_text(), nullable=False),
    Column("version", Integer, nullable=False, server_default=text("0")),
)

agent_orchestrator_checkpoints = Table(
    "agent_orchestrator_checkpoints",
    metadata,
    _id(),
    Column("task_id", String(255), nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("step_name", String(255), nullable=False),
    Column("status", String(64), nullable=False),
    Column("idempotency_key", String(512), nullable=False),
    Column("payload", _large_json_text(), nullable=False),
    _timestamp("created_at"),
    UniqueConstraint("task_id", "sequence", name="uq_agent_checkpoint_sequence"),
    UniqueConstraint("task_id", "idempotency_key", name="uq_agent_checkpoint_idempotency"),
)
Index(
    "idx_agent_checkpoints_task",
    agent_orchestrator_checkpoints.c.task_id,
    agent_orchestrator_checkpoints.c.sequence,
)


# Requirement-to-test-design domain. These records intentionally remain
# separate from executable test_cases and LyraTestAgent implementation tasks.
test_design_jobs = Table(
    "test_design_jobs",
    metadata,
    _id(),
    Column("title", String(512), nullable=False),
    Column("status", String(64), nullable=False),
    Column("source_type", String(64), nullable=False),
    Column("target_platforms", Text, nullable=False),
    Column("generation_policy", Text, nullable=False),
    Column("summary", Text, nullable=False, server_default=text("('')")),
    Column("error", Text, nullable=False, server_default=text("('')")),
    Column("progress", Text, nullable=False, server_default=text("('{}')")),
    Column("result", Text, nullable=False, server_default=text("('{}')")),
    Column("cancel_requested", Integer, nullable=False, server_default=text("0")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)
Index("idx_test_design_jobs_updated", test_design_jobs.c.updated_at)

requirement_documents = Table(
    "requirement_documents",
    metadata,
    _id(),
    Column("job_id", String(255), ForeignKey("test_design_jobs.id"), nullable=False, unique=True),
    Column("title", String(512), nullable=False),
    Column("source_type", String(64), nullable=False),
    Column("original_content", Text, nullable=False),
    Column("normalized_content", Text, nullable=False),
    Column("content_digest", String(80), nullable=False),
    Column("attachments", Text, nullable=False, server_default=text("('[]')")),
    Column("created_by", String(255), nullable=False, server_default=text("'user'")),
    _timestamp("created_at"),
)

requirement_versions = Table(
    "requirement_versions",
    metadata,
    _id(),
    Column("document_id", String(255), ForeignKey("requirement_documents.id"), nullable=False),
    Column("version", Integer, nullable=False),
    Column("content", Text, nullable=False),
    Column("content_digest", String(80), nullable=False),
    Column("confirmation_answers", Text, nullable=False, server_default=text("('[]')")),
    _timestamp("created_at"),
    UniqueConstraint("document_id", "version", name="uq_requirement_document_version"),
)

requirement_facts = Table(
    "requirement_facts",
    metadata,
    _id(),
    Column("document_id", String(255), ForeignKey("requirement_documents.id"), nullable=False),
    Column("version_id", String(255), nullable=False, server_default=text("''")),
    Column("text", Text, nullable=False),
    Column("source_span", Text, nullable=False, server_default=text("('{}')")),
    Column("source_type", String(64), nullable=False),
    Column("status", String(64), nullable=False),
    Column("tags", Text, nullable=False, server_default=text("('[]')")),
)
Index("idx_requirement_facts_document", requirement_facts.c.document_id)

requirement_blocks = Table(
    "requirement_blocks",
    metadata,
    _id(),
    Column("job_id", String(255), ForeignKey("test_design_jobs.id"), nullable=False),
    Column("document_version_id", String(255), ForeignKey("requirement_versions.id"), nullable=False),
    Column("block_type", String(64), nullable=False),
    Column("title", String(512), nullable=False),
    Column("start_line", Integer, nullable=False),
    Column("end_line", Integer, nullable=False),
    Column("text", Text, nullable=False),
    Column("text_digest", String(80), nullable=False),
    Column("fact_ids", Text, nullable=False, server_default=text("('[]')")),
    Column("validation_status", String(64), nullable=False, server_default=text("'valid'")),
)
Index("idx_requirement_blocks_job", requirement_blocks.c.job_id, requirement_blocks.c.start_line)

test_design_units = Table(
    "test_design_units",
    metadata,
    _id(),
    Column("job_id", String(255), ForeignKey("test_design_jobs.id"), nullable=False),
    Column("unit_type", String(16), nullable=False),
    Column("title", String(512), nullable=False),
    Column("payload", Text, nullable=False),
    Column("validation", Text, nullable=False, server_default=text("('{}')")),
)
Index("idx_test_design_units_job", test_design_units.c.job_id, test_design_units.c.unit_type)

test_design_cases = Table(
    "test_design_cases",
    metadata,
    _id(),
    Column("job_id", String(255), ForeignKey("test_design_jobs.id"), nullable=False),
    Column("source_unit_id", String(255), nullable=False),
    Column("title", String(512), nullable=False),
    Column("priority", String(16), nullable=False),
    Column("case_type", String(64), nullable=False),
    Column("review_status", String(64), nullable=False),
    Column("version", Integer, nullable=False),
    Column("payload", Text, nullable=False),
    Column("validation", Text, nullable=False, server_default=text("('{}')")),
    Column("automation_decision", Text, nullable=False, server_default=text("('{}')")),
    Column("automation_task_id", String(255), nullable=False, server_default=text("''")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
)
Index("idx_test_design_cases_job", test_design_cases.c.job_id, test_design_cases.c.review_status)

test_design_case_revisions = Table(
    "test_design_case_revisions",
    metadata,
    _id(),
    Column("case_id", String(255), ForeignKey("test_design_cases.id"), nullable=False),
    Column("version", Integer, nullable=False),
    Column("actor", String(255), nullable=False),
    Column("reason", Text, nullable=False),
    Column("before_payload", Text, nullable=False),
    Column("after_payload", Text, nullable=False),
    _timestamp("created_at"),
    UniqueConstraint("case_id", "version", name="uq_test_design_case_revision"),
)

test_design_checkpoints = Table(
    "test_design_checkpoints",
    metadata,
    _id(),
    Column("job_id", String(255), ForeignKey("test_design_jobs.id"), nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("step_name", String(255), nullable=False),
    Column("status", String(64), nullable=False),
    Column("idempotency_key", String(512), nullable=False),
    Column("payload", Text, nullable=False),
    _timestamp("created_at"),
    UniqueConstraint("job_id", "sequence", name="uq_test_design_checkpoint_sequence"),
    UniqueConstraint("job_id", "idempotency_key", name="uq_test_design_checkpoint_idempotency"),
)
Index("idx_test_design_checkpoints_job", test_design_checkpoints.c.job_id, test_design_checkpoints.c.sequence)


# Visual inspection is deliberately independent from device execution. A record
# identifies one immutable source image and one detector/baseline/policy tuple;
# the unique idempotency key makes at-least-once analysis safe.
visual_inspection_results = Table(
    "visual_inspection_results",
    metadata,
    _id(),
    Column("idempotency_key", String(512), nullable=False, unique=True),
    Column("run_id", String(255), nullable=False),
    Column("attempt_id", String(255), nullable=False),
    Column("case_id", String(255), nullable=False),
    Column("checkpoint_id", String(255), nullable=False),
    Column("image_sha256", String(64), nullable=False),
    Column("status", String(64), nullable=False),
    Column("visual_status", String(64), nullable=False),
    Column("required", Integer, nullable=False, server_default=text("0")),
    Column("detector", String(128), nullable=False),
    Column("model_version", String(255), nullable=False, server_default=text("''")),
    Column("baseline_version", String(255), nullable=False, server_default=text("''")),
    Column("policy_version", String(255), nullable=False),
    Column("score", Float, nullable=True),
    Column("reason_code", String(128), nullable=False, server_default=text("''")),
    Column("metadata_json", _large_json_text(), nullable=False),
    Column("regions_json", _large_json_text(), nullable=False),
    Column("artifacts_json", _large_json_text(), nullable=False),
    Column("report_json", _large_json_text(), nullable=False),
    Column("review_json", _large_json_text(), nullable=False, server_default=text("('{}')")),
    # MySQL only accepts defaults on TEXT/BLOB families as expression defaults.
    Column("error", Text, nullable=False, server_default=text("('')")),
    Column("job_id", String(255), nullable=False, server_default=text("''")),
    _timestamp("created_at"),
    _timestamp("updated_at"),
    _timestamp("finished_at", nullable=True),
)
Index("idx_visual_results_run", visual_inspection_results.c.run_id, visual_inspection_results.c.attempt_id)
Index("idx_visual_results_status", visual_inspection_results.c.status, visual_inspection_results.c.visual_status)

visual_baselines = Table(
    "visual_baselines",
    metadata,
    _id(),
    Column("case_id", String(255), nullable=False),
    Column("checkpoint_id", String(255), nullable=False),
    # match_key is always a SHA-256 hex digest; keeping it at 512 made the
    # composite indexes exceed InnoDB's 3072-byte utf8mb4 key limit.
    Column("match_key", String(64), nullable=False),
    Column("version", String(255), nullable=False),
    Column("identity_sha256", String(64), nullable=False),
    Column("status", String(64), nullable=False),
    Column("image_sha256", String(64), nullable=False),
    Column("artifact_id", String(1024), nullable=False),
    Column("metadata_json", _large_json_text(), nullable=False),
    Column("mask_json", _large_json_text(), nullable=False),
    Column("actor", String(255), nullable=False),
    Column("reason", Text, nullable=False),
    _timestamp("created_at"),
    _timestamp("approved_at", nullable=True),
)
Index("uq_visual_baseline_identity", visual_baselines.c.identity_sha256, unique=True)
Index("idx_visual_baseline_match", visual_baselines.c.case_id, visual_baselines.c.checkpoint_id, visual_baselines.c.match_key, visual_baselines.c.status)

visual_baseline_audit = Table(
    "visual_baseline_audit",
    metadata,
    _id(),
    Column("baseline_id", String(255), nullable=False),
    Column("action", String(64), nullable=False),
    Column("actor", String(255), nullable=False),
    Column("reason", Text, nullable=False),
    Column("old_status", String(64), nullable=False),
    Column("new_status", String(64), nullable=False),
    _timestamp("created_at"),
)
Index("idx_visual_baseline_audit", visual_baseline_audit.c.baseline_id, visual_baseline_audit.c.created_at)


TABLES_BY_NAME = dict(metadata.tables)
