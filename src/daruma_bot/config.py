"""Game and safety configuration.

All values are engineering starting points from docs/GAME_DESIGN.md, not
validated device capabilities. Hardware safety limits are identical across
difficulties; only the scoring targets change.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import IntEnum


class Difficulty(IntEnum):
    """Player-facing difficulty (1 = easy for the human, 3 = hard)."""

    EASY = 1
    NORMAL = 2
    HARD = 3


# (catch_limit, goal_episodes) per difficulty, from GAME_DESIGN.md "Tuning".
_SCORING: dict[Difficulty, tuple[int, int]] = {
    Difficulty.EASY: (2, 8),
    Difficulty.NORMAL: (3, 6),
    Difficulty.HARD: (4, 5),
}


@dataclass(frozen=True)
class SafetyLimits:
    """Limits enforced by the movement gate. Never relaxed by difficulty.

    Attributes:
        closure_hold_s: Sustained, fresh, valid CLOSED evidence required before a move.
        max_frame_age_s: Observations older than this (at processing time) are stale.
        max_burst_s: Longest single commanded movement burst.
        stop_ack_timeout_s: A stop not acknowledged within this window aborts the round.
        unknown_pause_s: Continuous invalid evidence for this long pauses the round.
        max_episodes_per_round: Hard cap on movement bursts in one round.
        max_motion_s_per_round: Hard cap on total commanded movement time in one round.
        future_tolerance_s: Allowed clock skew for observations stamped slightly in the future.
    """

    closure_hold_s: float = 0.5
    max_frame_age_s: float = 0.15
    max_burst_s: float = 0.25
    stop_ack_timeout_s: float = 1.5
    unknown_pause_s: float = 2.0
    max_episodes_per_round: int = 12
    max_motion_s_per_round: float = 3.0
    future_tolerance_s: float = 0.005


@dataclass(frozen=True)
class GameConfig:
    """Scoring and timing for one round.

    Attributes:
        difficulty: Selected difficulty.
        catch_limit: Catches the human needs to win.
        goal_episodes: Completed movement episodes the robot needs to win.
        round_timeout_s: Round length; reaching it is a human win.
        burst_s: Commanded duration of one movement burst (<= safety.max_burst_s).
        safety: Safety limits.
    """

    difficulty: Difficulty = Difficulty.NORMAL
    catch_limit: int = 3
    goal_episodes: int = 6
    round_timeout_s: float = 45.0
    burst_s: float = 0.25
    safety: SafetyLimits = SafetyLimits()

    def __post_init__(self) -> None:
        if self.burst_s <= 0 or self.burst_s > self.safety.max_burst_s:
            raise ValueError(f"burst_s must be in (0, {self.safety.max_burst_s}]")
        if self.catch_limit < 1 or self.goal_episodes < 1:
            raise ValueError("catch_limit and goal_episodes must be >= 1")
        if self.round_timeout_s <= 0:
            raise ValueError("round_timeout_s must be positive")

    @classmethod
    def for_difficulty(cls, difficulty: int | Difficulty, **overrides: object) -> GameConfig:
        """Build a config for a difficulty level, applying keyword overrides."""
        level = Difficulty(int(difficulty))
        catch_limit, goal = _SCORING[level]
        base = cls(difficulty=level, catch_limit=catch_limit, goal_episodes=goal)
        return replace(base, **overrides) if overrides else base  # type: ignore[arg-type]
