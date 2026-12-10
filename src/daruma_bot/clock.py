"""Injectable monotonic clocks."""

from __future__ import annotations

import time
from collections.abc import Callable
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


class PacedVirtualClock(VirtualClock):
    """Virtual clock that also waits in real time, so a simulation can be watched.

    Time stays virtual (deterministic results); each ``sleep`` additionally
    waits ``seconds / speed`` of wall time, compensating for compute time so
    the run does not drift.

    Args:
        start: Virtual start time.
        speed: Wall-clock speed-up factor (1.0 = real time).
        wall_sleep: Injectable real sleep (tests).
        wall_now: Injectable real monotonic time (tests).
    """

    def __init__(
        self,
        start: float = 0.0,
        speed: float = 1.0,
        wall_sleep: Callable[[float], None] = time.sleep,
        wall_now: Callable[[], float] = time.monotonic,
    ) -> None:
        if speed <= 0:
            raise ValueError("speed must be positive")
        super().__init__(start)
        self._start = start
        self._speed = speed
        self._wall_sleep = wall_sleep
        self._wall_now = wall_now
        self._wall_origin = wall_now()

    def sleep(self, seconds: float) -> None:
        """Advance virtual time and wait until wall time catches up."""
        super().sleep(seconds)
        target = self._wall_origin + (self.now() - self._start) / self._speed
        remaining = target - self._wall_now()
        if remaining > 0:
            self._wall_sleep(remaining)
