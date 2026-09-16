from __future__ import annotations

import hashlib
import json
from typing import Any

from app.services.load_testing.schemas import LoadScenarioDefinition


def compile_scenario(definition: LoadScenarioDefinition) -> dict[str, Any]:
    payload = definition.model_dump(mode="json")
    previous_users = 0
    resolved_phases = []
    for index, phase in enumerate(definition.phases):
        start_users = previous_users if phase.start_users is None else phase.start_users
        resolved_phases.append(
            {
                **phase.model_dump(mode="json"),
                "sequence_number": index,
                "start_users": start_users,
            }
        )
        previous_users = phase.target_users
    payload["phases"] = resolved_phases
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {
        "schema_version": 2,
        "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "definition": payload,
        "peak_users": max(max(item["start_users"], item["target_users"]) for item in resolved_phases),
        "total_duration_seconds": sum(item["duration_seconds"] for item in resolved_phases),
    }
