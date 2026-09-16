from __future__ import annotations

import hmac
import os
from dataclasses import dataclass


ALL_INTEGRATION_SCOPES = frozenset(
    {"tests:read", "runs:read", "runs:submit", "runs:cancel:own", "evidence:read"}
)


@dataclass(frozen=True)
class IntegrationPrincipal:
    principal_id: str
    scopes: frozenset[str]
    project_ids: frozenset[str]

    def permits_project(self, project_id: str) -> bool:
        return "*" in self.project_ids or project_id in self.project_ids


class IntegrationAuth:
    """Authenticates the dedicated platform adapter identity.

    Production fails closed when no integration token is configured.  Demo mode
    gets a local-only principal so contract tests and developer previews remain
    usable without weakening production API tokens.
    """

    def __init__(self) -> None:
        self.token = os.getenv("AGENT_SERVICE_TOKEN", "").strip()
        self.production = os.getenv("LYRA_MODE", "production").strip().lower() == "production"
        self.principal_id = os.getenv(
            "AGENT_SERVICE_PRINCIPAL", "game-test-agent-adapter"
        ).strip() or "game-test-agent-adapter"
        self.scopes = frozenset(
            item.strip()
            for item in os.getenv(
                "AGENT_SERVICE_SCOPES", ",".join(sorted(ALL_INTEGRATION_SCOPES))
            ).split(",")
            if item.strip()
        )
        self.project_ids = frozenset(
            item.strip()
            for item in os.getenv("AGENT_PROJECT_IDS", "default").split(",")
            if item.strip()
        )

    def authenticate(self, supplied_token: str) -> IntegrationPrincipal:
        if not self.token:
            if self.production:
                raise IntegrationAuthError(
                    "INTEGRATION_NOT_CONFIGURED",
                    "The integration service identity is not configured",
                    503,
                )
            return IntegrationPrincipal("demo-integration", ALL_INTEGRATION_SCOPES, self.project_ids)
        if not supplied_token or not hmac.compare_digest(supplied_token, self.token):
            raise IntegrationAuthError("PERMISSION_DENIED", "Invalid integration token", 401)
        return IntegrationPrincipal(self.principal_id, self.scopes, self.project_ids)


class IntegrationAuthError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code

