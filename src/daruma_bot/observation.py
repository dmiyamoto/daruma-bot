"""Eye-state observations shared by vision, game and simulation.

An observation never carries raw image data or identity information.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class EyeState(StrEnum):
    """Classified eye state for the single tracked player."""

    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Observation:
    """One classified camera frame.

    Attributes:
        state: OPEN if either eye is reliably open, CLOSED only if both are
            reliably closed, UNKNOWN otherwise.
        captured_at: Monotonic capture time in seconds (same clock as the game).
        face_count: Number of faces detected (anything but 1 must be UNKNOWN).
        quality: 0..1 confidence of the classification.
        reason: Short machine-readable reason for UNKNOWN (e.g. "no_face").
    """

    state: EyeState
    captured_at: float
    face_count: int = 1
    quality: float = 1.0
    reason: str = ""

    @property
    def is_valid(self) -> bool:
        """Whether this observation may be trusted as OPEN/CLOSED evidence."""
        return self.state is not EyeState.UNKNOWN and self.face_count == 1
