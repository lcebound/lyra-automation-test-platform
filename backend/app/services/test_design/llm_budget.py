from __future__ import annotations

import math
import threading
import uuid
from dataclasses import dataclass
from typing import Any


class TokenBudgetExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class TokenReservation:
    reservation_id: str
    estimated_tokens: int
    max_output_tokens: int


class TokenBudget:
    """Conservative per-job token budget shared by concurrent writer calls."""

    def __init__(self, limit: int, consumed: int = 0) -> None:
        self.limit = limit
        self._consumed = max(0, consumed)
        self._reserved: dict[str, int] = {}
        self._lock = threading.Lock()

    def reserve(self, prompt: str, requested_output_tokens: int) -> TokenReservation:
        prompt_tokens = max(1, math.ceil(len(prompt.encode("utf-8")) / 2))
        with self._lock:
            available = self.limit - self._consumed - sum(self._reserved.values())
            output_tokens = min(requested_output_tokens, available - prompt_tokens)
            if output_tokens < 256:
                raise TokenBudgetExceeded(
                    f"模型 token 预算不足：剩余 {max(0, available)}，"
                    f"本次输入预留 {prompt_tokens}，至少需要 256 输出 token。"
                )
            reservation_id = str(uuid.uuid4())
            estimate = prompt_tokens + output_tokens
            self._reserved[reservation_id] = estimate
            return TokenReservation(reservation_id, estimate, output_tokens)

    def settle(self, reservation: TokenReservation, usage: dict[str, Any] | None) -> int:
        actual = self._actual_tokens(usage)
        with self._lock:
            estimate = self._reserved.pop(reservation.reservation_id)
            charge = actual if actual is not None else estimate
            self._consumed += charge
            return charge

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            reserved = sum(self._reserved.values())
            return {
                "limit": self.limit,
                "consumed": self._consumed,
                "reserved": reserved,
                "remaining": max(0, self.limit - self._consumed - reserved),
            }

    @staticmethod
    def _actual_tokens(usage: dict[str, Any] | None) -> int | None:
        if not isinstance(usage, dict):
            return None
        value = usage.get("total_tokens")
        if value is None:
            prompt = usage.get("prompt_tokens")
            completion = usage.get("completion_tokens")
            if prompt is None or completion is None:
                return None
            try:
                value = int(prompt) + int(completion)
            except (TypeError, ValueError):
                return None
        try:
            total = int(value)
        except (TypeError, ValueError):
            return None
        return total if total > 0 else None
