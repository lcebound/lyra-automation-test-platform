"""Versioned game-test integration boundary for external agents."""

from app.services.integrations.auth import IntegrationAuth, IntegrationPrincipal
from app.services.integrations.capabilities import IntegrationCapabilities
from app.services.integrations.evidence import IntegrationEvidenceService
from app.services.integrations.agent_client import AgentServiceClient, AgentServiceUnavailable
from app.services.integrations.run_facade import IntegrationError, IntegrationRunFacade
from app.services.integrations.store import IntegrationEventStore
from app.services.integrations.report_consumer import InvestigationReportStore, ReportMessageError

__all__ = [
    "IntegrationAuth",
    "IntegrationCapabilities",
    "IntegrationError",
    "IntegrationEvidenceService",
    "AgentServiceClient",
    "AgentServiceUnavailable",
    "IntegrationEventStore",
    "IntegrationPrincipal",
    "IntegrationRunFacade",
    "InvestigationReportStore",
    "ReportMessageError",
]
