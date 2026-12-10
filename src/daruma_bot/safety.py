"""Movement gate: the single place that decides whether a bounded move may start.

Fail-closed: every check must pass, and any missing or doubtful input denies.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import SafetyLimits
from .observation import Observation


@dataclass(frozen=True)
class GateDecision:
    """Result of a movement-gate check."""

    allowed: bool
    reason: str


@dataclass(frozen=True)
class MoveRequest:
    """Everything the gate needs to judge one proposed movement burst."""

    now: float
    armed: bool
    calibrated: bool
    robot_idle: bool
    closed_since: float | None
    last_observation: Observation | None
    burst_s: float
    round_remaining_s: float
    episodes_started: int
    motion_s_total: float


class SafetyGate:
    """Checks arming, freshness, closure duration, deadline and budgets."""

    def __init__(self, limits: SafetyLimits) -> None:
        self.limits = limits

    def observation_problem(self, obs: Observation, last_captured_at: float | None, now: float) -> str | None:
        """Return why *obs* cannot be trusted at *now*, or ``None`` if it is fresh and ordered.

        Args:
            obs: The observation to check.
            last_captured_at: Capture time of the previous accepted observation.
            now: Current monotonic time.

        Returns:
            ``"duplicate"``, ``"out_of_order"``, ``"future"``, ``"stale"`` or ``None``.
        """
        if last_captured_at is not None:
            if obs.captured_at == last_captured_at:
                return "duplicate"
            if obs.captured_at < last_captured_at:
                return "out_of_order"
        age = now - obs.captured_at
        if age < -self.limits.future_tolerance_s:
            return "future"
        if age > self.limits.max_frame_age_s:
            return "stale"
        return None

    def check_move(self, req: MoveRequest) -> GateDecision:
        """Decide whether a movement burst may start now."""
        lim = self.limits
        if not req.armed:
            return GateDecision(False, "not_armed")
        if not req.calibrated:
            return GateDecision(False, "not_calibrated")
        if not req.robot_idle:
            return GateDecision(False, "robot_not_idle")
        obs = req.last_observation
        if obs is None or not obs.is_valid:
            return GateDecision(False, "no_valid_observation")
        if req.now - obs.captured_at > lim.max_frame_age_s:
            return GateDecision(False, "stale_observation")
        if req.closed_since is None or obs.captured_at - req.closed_since < lim.closure_hold_s:
            return GateDecision(False, "closure_too_short")
        if req.burst_s <= 0 or req.burst_s > lim.max_burst_s:
            return GateDecision(False, "burst_out_of_range")
        if req.round_remaining_s < req.burst_s:
            return GateDecision(False, "round_deadline")
        if req.episodes_started >= lim.max_episodes_per_round:
            return GateDecision(False, "episode_budget")
        if req.motion_s_total + req.burst_s > lim.max_motion_s_per_round + 1e-9:
            return GateDecision(False, "motion_budget")
        return GateDecision(True, "ok")
