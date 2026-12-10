"""Injectable monotonic clocks."""

from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    """Monotonic time source with a sleep the runtime can advance."""

    def now(self) -> float:
        """Current monotonic time in seconds."""
        ...

    def sleep(self, seconds: float) -> None:
        """Wait for *seconds* (real or virtual)."""
        ...


class MonotonicClock:
    """Real ``time.monotonic`` clock (shared with the SDK camera timestamps)."""

    def now(self) -> float:
        """Return ``time.monotonic()``."""
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        """Sleep in real time."""
        if seconds > 0:
            time.sleep(seconds)


class VirtualClock:
    """Deterministic clock for simulation and tests; ``sleep`` advances time instantly."""

    def __init__(self, start: float = 0.0) -> None:
        self._t = start

    def now(self) -> float:
        """Return the virtual time."""
        return self._t

    def sleep(self, seconds: float) -> None:
        """Advance virtual time."""
        if seconds > 0:
            self._t += seconds

    def advance(self, seconds: float) -> None:
        """Alias of :meth:`sleep` for readability in tests."""
        self.sleep(seconds)
