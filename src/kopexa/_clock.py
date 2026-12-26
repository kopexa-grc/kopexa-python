"""Time, waiting and chance, in one place so that tests can replace them."""

from __future__ import annotations

import random
import time


class Clock:
    def time(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def random(self) -> float:
        return random.random()  # noqa: S311 - spreads waiting times, protects nothing


class Budget:
    """How long one call may still wait, all its waits together."""

    def __init__(self, clock: Clock, seconds: float) -> None:
        self._clock = clock
        self._left = seconds

    def wait(self, seconds: float, *, spread: float = 0.0) -> bool:
        """Waits, or returns False at once if that is longer than what is left."""
        if seconds > self._left:
            return False
        seconds = min(seconds + spread * self._clock.random(), self._left)
        self._left -= seconds
        self._clock.sleep(seconds)
        return True

    def back_off(self, attempt: int) -> bool:
        """Waits up to 1, 2, 4, ... seconds after attempt 1, 2, 3, ..."""
        return self.wait(self._clock.random() * 2.0 ** (attempt - 1))
