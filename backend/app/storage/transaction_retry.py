"""Bounded retries for operations that own their entire database transaction."""
from __future__ import annotations

import random
import threading
import time
from functools import wraps

from sqlalchemy.exc import OperationalError

from app.services.telemetry import runtime_metrics


def retry_mysql_deadlock(operation):
    """Retry only fully rolled-back InnoDB deadlocks, never uncertain commits."""
    @wraps(operation)
    def execute(self, *args, **kwargs):
        for attempt in range(5):
            try:
                return operation(self, *args, **kwargs)
            except OperationalError as exc:
                error_args = getattr(exc.orig, "args", ())
                code = error_args[0] if error_args else None
                if self.database.dialect != "mysql" or code != 1213 or attempt == 4:
                    raise
                self._record_transaction_retry(operation.__name__)
                # The operation's context has rolled back and returned its
                # connection before backoff and the next complete transaction.
                time.sleep(random.uniform(0.005, 0.015) * (2 ** attempt))
    return execute


class TransactionRetryTracker:
    def _initialize_transaction_retries(self) -> None:
        self._transaction_retry_guard = threading.Lock()
        self._transaction_retries: dict[str, int] = {}

    def _record_transaction_retry(self, operation: str) -> None:
        with self._transaction_retry_guard:
            self._transaction_retries[operation] = self._transaction_retries.get(operation, 0) + 1
        runtime_metrics.increment("lyra_execution_transaction_retries_total", component=type(self).__name__,
                                  operation=operation, reason="mysql_deadlock")

    @property
    def transaction_retry_counts(self) -> dict[str, int]:
        with self._transaction_retry_guard:
            return dict(self._transaction_retries)
