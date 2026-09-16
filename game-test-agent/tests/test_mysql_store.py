from __future__ import annotations

import os

import pytest

from game_test_agent.contracts import InvestigationCreate
from game_test_agent.storage import AgentStore


@pytest.mark.skipif(not os.getenv("MYSQL_AGENT_TEST_DATABASE_URL"), reason="requires MySQL")
def test_mysql_intake_and_action_budget_contract() -> None:
    store = AgentStore(os.environ["MYSQL_AGENT_TEST_DATABASE_URL"])
    store.create_schema()
    investigation = store.create(InvestigationCreate(
        tenant_id="mysql-test", project_id="default", goal="mysql contract",
        budget={"max_device_minutes": 3},
    ), "mysql-agent-contract-v1")
    action = store.reserve_action(
        investigation["id"], "mysql-action-v1", "platform-local", "test.run", {"case": "smoke"}, 2
    )
    assert action["status"] == "reserved"
    store.settle_action(action["id"], "succeeded", {"run_id": "mysql-run"}, 1)

