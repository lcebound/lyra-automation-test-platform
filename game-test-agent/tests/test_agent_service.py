from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from game_test_agent.api.main import create_app
from game_test_agent.contracts import InvestigationCreate
from game_test_agent.runtime import Dispatcher, LocalWorkflowBackend
from game_test_agent.storage import AgentStore
from game_test_agent.events import publish_once
from game_test_agent.knowledge import KnowledgePackError, load_pack
from game_test_agent.reports import ReportValidationError, validate_report


@pytest.fixture
def store(tmp_path: Path) -> AgentStore:
    value = AgentStore(f"sqlite:///{tmp_path / 'agent.db'}")
    value.create_schema()
    return value


def anomaly(event_id: str = "evt-1", incident_key: str = "crash:sig-1") -> dict:
    return {
        "schema_version": "1.0", "event_id": event_id,
        "event_type": "game_test.anomaly.detected", "source": "platform-local",
        "tenant_id": "default", "project_id": "default", "root_event_id": event_id,
        "data": {
            "finding_id": f"finding-{event_id}", "incident_key": incident_key, "kind": "crash",
            "run_ref": {"provider_id": "current-platform", "project_id": "default", "run_id": "run-1"},
            "evidence_refs": [{"artifact_id": "artifact-1", "kind": "log"}],
            "rule": {"id": "crash-v1", "version": "1"},
        },
    }


def test_event_intake_is_idempotent_and_aggregates_incident(store: AgentStore) -> None:
    first = store.accept_anomaly(anomaly())
    duplicate = store.accept_anomaly(anomaly())
    second = store.accept_anomaly(anomaly("evt-2"))
    assert duplicate == {"duplicate": True, "investigation_id": first["investigation_id"]}
    assert second["investigation_id"] == first["investigation_id"]
    assert len(store.observations(first["investigation_id"])) == 2
    assert store.pending_start()["workflow_id"] == f"investigation/{first['investigation_id']}"


def test_same_event_identity_with_changed_payload_is_rejected(store: AgentStore) -> None:
    store.accept_anomaly(anomaly())
    changed = anomaly()
    changed["data"]["kind"] = "performance"
    with pytest.raises(ValueError, match="different content"):
        store.accept_anomaly(changed)


def test_evidence_update_is_linked_and_signaled(store: AgentStore) -> None:
    accepted = store.accept_anomaly(anomaly())
    message = {
        "schema_version": "1.0", "event_id": "evidence-1", "event_type": "game_test.evidence.updated",
        "source": "platform-local", "project_id": "default", "investigation_id": accepted["investigation_id"],
        "data": {"run_ref": {"provider_id": "platform-local", "project_id": "default", "run_id": "run-1"},
                 "artifacts": [{"artifact_id": "artifact-2", "kind": "trace"}]},
    }
    result = store.accept_event(message)
    assert result["investigation_id"] == accepted["investigation_id"]
    assert len(store.observations(accepted["investigation_id"])) == 2
    command = store.pending_command()
    assert command["kind"] == "evidence"


def test_local_workflow_creates_truthful_report_and_result_outbox(store: AgentStore) -> None:
    accepted = store.accept_anomaly(anomaly())
    dispatcher = Dispatcher(store, LocalWorkflowBackend(store))
    assert asyncio.run(dispatcher.dispatch_once()) is True
    investigation = store.get(accepted["investigation_id"])
    assert investigation["status"] == "completed"
    report = store.report(investigation["id"], 2)
    assert report["body"]["resolution"] == "inconclusive"
    assert report["body"]["fix_applied"] is False
    assert report["body"]["fix_verified"] is False
    event = store.pending_event()
    assert event["event_type"] == "game_test.investigation.completed"
    assert event["payload"]["data"]["report_hash"] == report["report_hash"]
    assert event["payload"]["data"]["revision"] == investigation["revision"]


def test_api_idempotency_revision_commands_and_reopen(store: AgentStore) -> None:
    client = TestClient(create_app(store))
    payload = {"tenant_id": "default", "project_id": "default", "goal": "Investigate a failure"}
    headers = {"Idempotency-Key": "request-1"}
    first = client.post("/v1/investigations", json=payload, headers=headers)
    second = client.post("/v1/investigations", json=payload, headers=headers)
    assert first.status_code == 202
    assert second.json()["id"] == first.json()["id"]
    investigation_id = first.json()["id"]

    scoped = {"X-Tenant-ID": "default", "X-Project-ID": "default"}
    conflict = client.post(
        f"/v1/investigations/{investigation_id}/inputs",
        json={"expected_revision": 9, "kind": "context", "content": "new clue"}, headers=scoped,
    )
    assert conflict.status_code == 409
    accepted = client.post(
        f"/v1/investigations/{investigation_id}/inputs",
        json={"expected_revision": 1, "kind": "context", "content": "new clue"}, headers=scoped,
    )
    assert accepted.status_code == 202
    events = client.get(f"/v1/investigations/{investigation_id}/events", headers=scoped).json()
    assert events["next_cursor"] >= 2

    reopened = client.post(
        f"/v1/investigations/{investigation_id}/reopen",
        json={"goal": "Investigate with new evidence", "budget": {"max_rounds": 2}},
        headers={**scoped, "Idempotency-Key": "reopen-1"},
    )
    assert reopened.status_code == 202
    assert reopened.json()["supersedes_id"] == investigation_id


def test_project_scope_hides_investigation(store: AgentStore) -> None:
    created = store.create(InvestigationCreate(
        tenant_id="tenant-a", project_id="project-a", goal="scope check"
    ), "scope-1")
    client = TestClient(create_app(store))
    response = client.get(
        f"/v1/investigations/{created['id']}",
        headers={"X-Tenant-ID": "tenant-a", "X-Project-ID": "project-b"},
    )
    assert response.status_code == 404


def test_api_token_is_enforced_when_configured(store: AgentStore) -> None:
    with patch.dict("os.environ", {"AGENT_API_TOKEN": "agent-secret"}):
        client = TestClient(create_app(store))
        payload = {"tenant_id": "default", "project_id": "default", "goal": "authenticated"}
        assert client.post("/v1/investigations", json=payload, headers={"Idempotency-Key": "auth-1"}).status_code == 401
        response = client.post(
            "/v1/investigations", json=payload,
            headers={"Idempotency-Key": "auth-1", "Authorization": "Bearer agent-secret"},
        )
        assert response.status_code == 202


def test_action_budget_is_atomic_and_unknown_side_effect_keeps_reservation(store: AgentStore) -> None:
    investigation = store.create(InvestigationCreate(
        tenant_id="default", project_id="default", goal="budget", budget={"max_device_minutes": 5}
    ), "budget-1")
    action = store.reserve_action(
        investigation["id"], "repro-1", "platform-local", "test.run", {"test": "case:a"}, 4
    )
    replay = store.reserve_action(
        investigation["id"], "repro-1", "platform-local", "test.run", {"test": "case:a"}, 4
    )
    assert replay["id"] == action["id"]
    store.settle_action(action["id"], "unknown", {"run_id": "possibly-created"}, 0)
    with pytest.raises(RuntimeError, match="budget exhausted"):
        store.reserve_action(
            investigation["id"], "repro-2", "platform-local", "test.run", {"test": "case:b"}, 2
        )


def test_start_confirmation_loss_retries_stable_workflow_id(store: AgentStore) -> None:
    investigation = store.create(InvestigationCreate(
        tenant_id="default", project_id="default", goal="recover start"
    ), "recover-start")

    class ConfirmationLossBackend:
        def __init__(self):
            self.ids: list[str] = []

        async def start(self, workflow_id: str, investigation_id: str) -> None:
            self.ids.append(workflow_id)
            if len(self.ids) == 1:
                raise RuntimeError("confirmation lost after start")

        async def signal(self, workflow_id: str, signal_name: str, payload: dict) -> None:
            return None

    backend = ConfirmationLossBackend()
    dispatcher = Dispatcher(store, backend)
    with pytest.raises(RuntimeError, match="confirmation lost"):
        asyncio.run(dispatcher.dispatch_once())
    assert asyncio.run(dispatcher.dispatch_once()) is True
    assert backend.ids == [investigation["workflow_id"], investigation["workflow_id"]]


def test_report_publish_confirmation_loss_reuses_event_id(store: AgentStore) -> None:
    accepted = store.accept_anomaly(anomaly())
    store.publish_report(accepted["investigation_id"], {
        "summary": "No root cause", "resolution": "inconclusive", "facts": [], "hypotheses": [],
        "evidence": [], "recommendations": [], "limitations": [], "claims": [],
        "recommended_actions": [], "unresolved_questions": [], "conclusion_level": "observation_only",
        "verification": {"reproduced": False, "fix_applied": False, "fix_verified": False},
        "reproduced": False, "fix_applied": False, "fix_verified": False,
    }, completed=True)

    class Publisher:
        def __init__(self):
            self.ids: list[str] = []

        def publish(self, routing_key: str, event_id: str, payload: dict) -> None:
            self.ids.append(event_id)
            if len(self.ids) == 1:
                raise RuntimeError("confirm lost")

    publisher = Publisher()
    with pytest.raises(RuntimeError, match="confirm lost"):
        publish_once(store, publisher)
    assert publish_once(store, publisher) is True
    assert publisher.ids[0] == publisher.ids[1]


def test_report_validator_rejects_unsubstantiated_verification() -> None:
    with pytest.raises(ReportValidationError, match="fix_verified"):
        validate_report({
            "resolution": "inconclusive", "evidence": [], "claims": [],
            "verification": {"fix_verified": True},
        })


def test_outbox_claim_is_exclusive_and_expired_lease_can_be_recovered(store: AgentStore) -> None:
    store.create(InvestigationCreate(
        tenant_id="default", project_id="default", goal="claim"
    ), "claim-1")
    claimed = store.claim_start("worker-a", lease_seconds=30)
    assert claimed is not None
    assert store.claim_start("worker-b", lease_seconds=30) is None
    with store.transaction() as connection:
        connection.exec_driver_sql(
            "UPDATE workflow_start_outbox SET lease_expires_at = '1970-01-01T00:00:00Z' WHERE id = ?",
            (claimed["id"],),
        )
    recovered = store.claim_start("worker-b", lease_seconds=30)
    assert recovered is not None
    assert recovered["lease_owner"] == "worker-b"


def test_whole_investigation_budgets_and_reasoning_cache(store: AgentStore) -> None:
    investigation = store.create(InvestigationCreate(
        tenant_id="default", project_id="default", goal="budget", budget={"max_rounds": 2}
    ), "whole-budget")
    assert store.consume_budget(investigation["id"], "rounds")["remaining"] == 1
    assert store.consume_budget(investigation["id"], "rounds")["remaining"] == 0
    with pytest.raises(RuntimeError, match="rounds budget exhausted"):
        store.consume_budget(investigation["id"], "rounds")
    body = {"step_id": "step-1", "output": {"kind": "report"}}
    store.append_ledger("reasoning_steps", investigation["id"], body, record_id="step-1")
    assert store.reasoning_cached(investigation["id"], "step-1") == body


def test_reviewed_case_acl_and_versioned_knowledge_pack(store: AgentStore) -> None:
    stored = store.add_reviewed_case(
        tenant_id="tenant-a", project_id="game-a", engine="unreal", engine_version="5.5",
        body={"symptom": "stack-a", "verified_cause": "null dereference"}, reviewed_by="reviewer-1",
    )
    assert store.search_reviewed_cases(
        tenant_id="tenant-a", project_id="game-a", engine="unreal", engine_version="5.5"
    )[0]["id"] == stored["id"]
    assert store.search_reviewed_cases(
        tenant_id="tenant-a", project_id="game-b", engine="unreal", engine_version="5.5"
    ) == []
    pack = load_pack("unreal")
    assert pack["status"] == "reviewed" and len(pack["sha256"]) == 64
    with pytest.raises(KnowledgePackError):
        load_pack("../secrets")
