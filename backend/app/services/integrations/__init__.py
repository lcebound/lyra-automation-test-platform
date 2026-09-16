"""Versioned game-test integration boundary for external agents."""

from app.services.integrations.auth import IntegrationAuth, IntegrationPrincipal
from app.services.integrations.capabilities import IntegrationCapabilities
from app.services.integrations.evidence import IntegrationEvidenceService
from app.services.integrations.run_facade import IntegrationError, IntegrationRunFacade

__all__ = [
    "IntegrationAuth",
    "IntegrationCapabilities",
    "IntegrationError",
    "IntegrationEvidenceService",
    "IntegrationPrincipal",
    "IntegrationRunFacade",
]
