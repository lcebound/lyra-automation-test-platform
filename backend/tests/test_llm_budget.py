from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.database import Database
from app.services.test_design.llm_budget import TokenBudget, TokenBudgetExceeded
from app.services.test_design.llm_gateway import TestDesignLlmGateway as Gateway
from app.services.test_design.orchestrator import TestDesignOrchestrator as DesignOrchestrator
from app.services.test_design.schemas import GenerationPolicy
from app.services.test_design.store import TestDesignStore as DesignStore
from LyraTestAgent.tools.llm_client import LlmResponseTruncated


class TokenBudgetTests(unittest.TestCase):
    def test_reservations_limit_concurrent_calls_and_actual_usage_releases_capacity(self) -> None:
        budget = TokenBudget(1000)
        first = budget.reserve("request", 800)
        with self.assertRaises(TokenBudgetExceeded):
            budget.reserve("second", 800)
        self.assertEqual(budget.settle(first, {"prompt_tokens": 30, "completion_tokens": 70}), 100)
        second = budget.reserve("second", 800)
        self.assertEqual(second.max_output_tokens, 800)
        self.assertEqual(budget.settle(second, None), second.estimated_tokens)
        self.assertEqual(budget.snapshot()["consumed"], 100 + second.estimated_tokens)

    def test_gateway_records_provider_usage_and_caps_output_to_remaining_budget(self) -> None:
        events = []
        budget = TokenBudget(1000, consumed=650)

        def fake_chat_json(**kwargs):
            kwargs["on_response"]({
                "request_id": "req-123", "finish_reason": "stop",
                "usage": {"prompt_tokens": 40, "completion_tokens": 60, "total_tokens": 100},
            })
            self.assertLess(kwargs["config"]["max_tokens"], 800)
            return {"ok": True}

        with patch("app.services.test_design.llm_gateway.chat_json", side_effect=fake_chat_json):
            response = Gateway()._call(
                role="case_reviewer", config={
                    "provider": "fixture", "model": "model", "max_tokens": 800,
                    "_token_budget": budget, "_record_llm_call": events.append,
                    "stages": {"case_reviewer": {"_token_budget": None}},
                },
                system_prompt="s", payload={"case": "x"}, temperature=0,
            )
        self.assertEqual(response, {"ok": True})
        self.assertEqual(budget.snapshot()["consumed"], 750)
        self.assertEqual(events[0]["charged_tokens"], 100)
        self.assertEqual(events[0]["request_id"], "req-123")
        self.assertEqual(events[0]["status"], "succeeded")

    def test_exhausted_budget_prevents_provider_request(self) -> None:
        events = []
        with patch("app.services.test_design.llm_gateway.chat_json") as client:
            with self.assertRaises(TokenBudgetExceeded):
                Gateway()._call(
                    role="case_writer", config={
                        "provider": "fixture", "_token_budget": TokenBudget(1000, consumed=990),
                        "_record_llm_call": events.append,
                    },
                    system_prompt="s", payload={"case": "x"}, temperature=0,
                )
        client.assert_not_called()
        self.assertEqual(events[0]["error_category"], "TokenBudgetExceeded")

    def test_truncated_response_still_charges_reported_usage(self) -> None:
        events = []
        budget = TokenBudget(2000)

        def truncated(**kwargs):
            kwargs["on_response"]({"finish_reason": "length", "usage": {"total_tokens": 275}})
            raise LlmResponseTruncated("length")

        with patch("app.services.test_design.llm_gateway.chat_json", side_effect=truncated):
            with self.assertRaises(LlmResponseTruncated):
                Gateway()._call(
                    role="case_writer", config={
                        "provider": "fixture", "_token_budget": budget,
                        "_record_llm_call": events.append,
                    },
                    system_prompt="s", payload={"case": "x"}, temperature=0,
                )
        self.assertEqual(budget.snapshot()["consumed"], 275)
        self.assertEqual(events[0]["status"], "failed")
        self.assertEqual(events[0]["charged_tokens"], 275)

    def test_budget_restores_charged_calls_from_persisted_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database.for_sqlite(Path(directory) / "budget.sqlite3")
            store = DesignStore(database)
            job = store.create_job(
                job_id="budget-job", document_id="budget-doc", title="budget",
                source_type="text", original_content="rule", normalized_content="rule",
                target_platforms=["windows"], policy=GenerationPolicy(token_budget=5000),
            )
            store.append_checkpoint(
                job.id, step_name="llm_call:case_writer", status="succeeded",
                idempotency_key="call-1", payload={"charged_tokens": 321},
            )
            service = DesignOrchestrator(database=database, llm_gateway=object())
            service._llm_configs[job.id] = {"provider": "fixture"}
            try:
                self.assertEqual(service._llm_config(job.id)["_token_budget"].snapshot()["consumed"], 321)
            finally:
                service.close()
                database.engine.dispose()


if __name__ == "__main__":
    unittest.main()
