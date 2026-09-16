"""Requirement-to-test-design pipeline.

The package owns product-fact traceability through BLOCK/LU/ILU and stops at
approved GameTestCase objects.  LyraTestAgent remains responsible for C++
implementation and runtime verification.
"""

from app.services.test_design.orchestrator import TestDesignOrchestrator

__all__ = ["TestDesignOrchestrator"]
