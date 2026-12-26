"""Holds calls back while the limit is used up."""

from __future__ import annotations

import threading

from . import _parse
from ._clock import Budget, Clock
from .errors import RateLimitError


class Limiter:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0.0

    def reset_after_fork(self) -> None:
        self._lock = threading.Lock()

    def block(self, seconds: float) -> None:
        with self._lock:
            self._until = max(self._until, self._clock.monotonic() + seconds)

    def update(self, limit: _parse.RateLimit) -> None:
        """Takes note of an answer. Without headers nothing changes."""
        if limit.remaining == 0 and limit.reset:
            self.block(limit.reset)

    def wait(self, budget: Budget) -> None:
        while True:
            with self._lock:
                seconds = self._until - self._clock.monotonic()
            if seconds <= 0:
                return
            if not budget.wait(seconds, spread=0.5):
                raise RateLimitError(
                    f"the rate limit is used up for another {seconds:.0f} seconds",
                    status=429,
                    code="RESOURCE_EXHAUSTED",
                    retry_after=seconds,
                )
