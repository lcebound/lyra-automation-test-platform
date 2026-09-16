from __future__ import annotations

import os
from typing import Any

from app.services.automation import AutomationService
from app.services.catalog import TestCatalogService
from app.services.execution_nodes import ExecutionNodeRegistry


class IntegrationCapabilities:
    def __init__(
        self,
        catalog: TestCatalogService,
        automation: AutomationService,
        nodes: ExecutionNodeRegistry,
        *,
        provider_id: str,
        ci: Any | None = None,
    ) -> None:
        self.catalog = catalog
        self.automation = automation
        self.nodes = nodes
        self.provider_id = provider_id
        self.ci = ci

    def bind_ci(self, ci: Any) -> None:
        self.ci = ci

    def list_capabilities(self, project_id: str) -> dict[str, Any]:
        target_kinds = sorted(
            {
                "windows_client" if platform == "windows" else platform
                for case in self.catalog.list_cases()
                for platform in case.get("target_platforms", [])
                if platform in {"android", "windows", "windows_client", "windows_server"}
            }
        )
        return {
            "schema_version": "1.0",
            "provider_id": self.provider_id,
            "provider_revision": "platform-integration-v1",
            "project_id": project_id,
            "capabilities": [
                {
                    "capability_id": "test.run",
                    "capability_version": "1.0.0",
                    "tool_name": "gt_runs_submit",
                    "project_ids": [project_id],
                    "supported_engines": ["unreal"],
                    "target_kinds": target_kinds,
                    "input_schema_ref": "contract://v1/RunSubmit",
                    "output_schema_ref": "contract://v1/RunAccepted",
                    "availability": "ready",
                    "preconditions": ["registered_test", "compatible_target"],
                    "effects": ["create_test_run", "occupy_test_target"],
                    "risk_level": "bounded_execution",
                    "required_scopes": ["runs:submit"],
                    "execution_owner": self.provider_id,
                    "resource_domain": self.provider_id,
                    "idempotency": "required",
                    "async": True,
                    "cancellation": "cooperative",
                    "supports_action_lookup": True,
                    "evidence_types": ["test_report", "log", "metrics", "trace", "screenshot"],
                    "estimated_cost": {"device_minutes": 10},
                    "extensions": {
                        "capture_profile_ids": ["standard", "frame_csv", "none"],
                        "limits": {
                            "max_timeout_seconds": self._env_int("AGENT_MAX_ACTION_TIMEOUT_SECONDS", 3600),
                            "max_device_minutes": self._env_int("AGENT_MAX_DEVICE_MINUTES_PER_ACTION", 60),
                            "max_investigation_depth": self._env_int("AGENT_MAX_INVESTIGATION_DEPTH", 4),
                            "max_concurrent_runs": self._env_int("AGENT_MAX_CONCURRENT_RUNS", 4),
                        },
                        "allowed_resource_pools": [
                            value.strip()
                            for value in os.getenv("AGENT_ALLOWED_RESOURCE_POOLS", "").split(",")
                            if value.strip()
                        ],
                    },
                }
            ],
        }

    def search_tests(
        self,
        *,
        query: str = "",
        target_kind: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        needle = query.strip().lower()
        entries: list[dict[str, Any]] = []
        for case in self.catalog.list_cases():
            normalized_targets = [
                "windows_client" if item == "windows" else item
                for item in case.get("target_platforms", [])
            ]
            if target_kind and target_kind not in normalized_targets:
                continue
            if needle and needle not in " ".join(
                [case.get("id", ""), case.get("name", ""), case.get("description", ""), *case.get("tags", [])]
            ).lower():
                continue
            entries.append(
                {
                    "test_ref": {"test_id": f"case:{case['id']}", "version": case.get("updated_at")},
                    "name": case["name"],
                    "description": case.get("description", ""),
                    "kind": "case",
                    "status": case.get("status"),
                    "target_kinds": normalized_targets,
                    "tags": case.get("tags", []),
                    "input_schema_ref": "contract://v1/RunSubmit.parameters",
                }
            )
        for suite in self.automation.list_suites():
            searchable = " ".join([suite.get("id", ""), suite.get("name", ""), suite.get("description", "")])
            if target_kind and target_kind not in {"android", "windows_client", "windows_server"}:
                continue
            if needle and needle not in searchable.lower():
                continue
            entries.append({
                "test_ref": {"test_id": f"suite:{suite['id']}", "version": None},
                "name": suite["name"], "description": suite.get("description", ""),
                "kind": "suite", "status": "ready",
                "target_kinds": ["android", "windows_client", "windows_server"],
                "tags": ["unreal", str(suite.get("kind", "automation"))],
                "input_schema_ref": "contract://v1/RunSubmit.parameters",
            })
        if self.ci is not None:
            for plan in self.ci.list_test_plans():
                searchable = " ".join([plan.get("id", ""), plan.get("name", ""), plan.get("description", "")])
                if needle and needle not in searchable.lower():
                    continue
                entries.append({
                    "test_ref": {"test_id": f"pipeline:{plan['id']}", "version": plan.get("updated_at")},
                    "name": plan["name"], "description": plan.get("description", ""),
                    "kind": "pipeline", "status": "ready",
                    "target_kinds": ["android", "windows_client", "windows_server"],
                    "tags": ["ci", "test-plan"],
                    "input_schema_ref": "contract://v1/RunSubmit.parameters",
                })
        start = (page - 1) * page_size
        return {
            "items": entries[start : start + page_size],
            "total": len(entries),
            "page": page,
            "page_size": page_size,
        }

    def list_targets(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for device in self.nodes.list_devices():
            items.append(
                {
                    "target_id": device["id"],
                    "target_kind": "android",
                    "health": device.get("health_status", "unknown"),
                    "schedulable": bool(device.get("schedulable")),
                    "state": device.get("state"),
                    "owner_node_id": device.get("owner_node_id"),
                    "labels": device.get("labels", {}),
                    "capabilities": device.get("capabilities", {}),
                }
            )
        for target in self.automation.list_targets():
            items.append(
                {
                    "target_id": target["id"],
                    "target_kind": target.get("platform", target.get("kind", "unknown")),
                    "health": "healthy" if target.get("build_exists") else "unavailable",
                    "schedulable": bool(target.get("build_exists")),
                    "capabilities": {"engine": "unreal", "build_exists": target.get("build_exists")},
                }
            )
        return {"items": items, "total": len(items)}

    @staticmethod
    def _env_int(name: str, default: int) -> int:
        try:
            return int(os.getenv(name, str(default)))
        except ValueError:
            return default
