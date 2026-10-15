from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any


_PLATFORM_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def platform_id() -> str:
    value = os.getenv("AGENT_PLATFORM_ID", "platform-local").strip() or "platform-local"
    if not _PLATFORM_ID.fullmatch(value):
        raise ValueError("AGENT_PLATFORM_ID must contain only letters, numbers, dot, underscore, or dash")
    return value


def anomaly_event(
    *,
    finding: dict[str, Any],
    run: dict[str, Any],
    result: dict[str, Any],
    event_id: str | None = None,
) -> dict[str, Any]:
    source = platform_id()
    event_id = event_id or f"evt-{uuid.uuid4()}"
    context = result.get("environment") or {}
    build = result.get("build") or {}
    return {
        "schema_version": "1.0",
        "event_id": event_id,
        "event_type": "game_test.anomaly.detected",
        "source": source,
        "tenant_id": os.getenv("AGENT_TENANT_ID", "default").strip() or "default",
        "project_id": run["project_id"],
        "occurred_at": result.get("finished_at") or utc_now(),
        "published_at": utc_now(),
        "correlation_id": run.get("action_id"),
        "causation_id": f"result-{run['external_run_id']}-r{result['revision']}",
        "root_event_id": event_id,
        "origin": run.get("origin", "platform"),
        "investigation_id": run.get("investigation_id"),
        "investigation_depth": int(run.get("investigation_depth") or 0),
        "data": {
            "finding_id": finding["finding_id"],
            "incident_key": finding["incident_key"],
            "kind": finding["kind"],
            "severity": finding["severity"],
            "run_ref": result["run_ref"],
            "result_revision": result["revision"],
            "execution_source": result.get("execution_source", "real"),
            "build": build,
            "environment_fingerprint": context.get("environment_fingerprint"),
            "observation": finding["facts"],
            "evidence_refs": finding.get("evidence_refs", []),
            "evidence_pending": finding.get("evidence_pending", False),
            "rule": {"id": finding["rule_id"], "version": finding["rule_version"]},
            "requested_policy_profile": "bounded-diagnosis",
            "test_ref": result.get("test_ref"),
            "target_selector": {
                "target_kind": context.get("target_kind"),
                "environment_fingerprint": context.get("environment_fingerprint"),
            },
        },
    }
