"""Pure game state machine for DarumaBot.

No SDK, vision or wall-clock access: every call receives the current monotonic
time and returns intents for the runtime to execute. Intents are returned in
priority order; a ``RequestStop`` always comes before anything else.

Core rule: freeze on open or unknown; never move on stale or ambiguous evidence.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum

from .config import GameConfig
from .observation import EyeState, Observation
from .safety import MoveRequest, SafetyGate

log = logging.getLogger(__name__)


class Phase(StrEnum):
    """Game phases. WAIT_OPEN..STOPPING together form the RUNNING super-state."""

    DISARMED = "disarmed"
    CALIBRATING = "calibrating"
    READY = "ready"
    WAIT_OPEN = "wait_open"
    WAIT_CLOSE = "wait_close"
    MOVING = "moving"
    STOPPING = "stopping"
    PAUSED = "paused"
    ABORTED = "aborted"
    WIN_HUMAN = "win_human"
    WIN_ROBOT = "win_robot"


RUNNING_PHASES = frozenset({Phase.WAIT_OPEN, Phase.WAIT_CLOSE, Phase.MOVING, Phase.STOPPING})
TERMINAL_PHASES = frozenset({Phase.ABORTED, Phase.WIN_HUMAN, Phase.WIN_ROBOT})


class Outcome(StrEnum):
    """How a round ended."""

    HUMAN_WIN = "human_win"
    ROBOT_WIN = "robot_win"
    ABORTED = "aborted"
    PAUSED = "paused"


class RobotState(StrEnum):
    """Motion state reported by a robot port."""

    IDLE = "idle"
    MOVING = "moving"
    STOPPING = "stopping"
    FAULT = "fault"


@dataclass(frozen=True)
class RobotStatus:
    """Snapshot of the robot port."""

    state: RobotState
    fault: str | None = None


@dataclass(frozen=True)
class RequestStop:
    """Revoke motion permission and stop immediately. Highest priority."""

    reason: str


@dataclass(frozen=True)
class StartMove:
    """Start exactly one bounded movement burst."""

    episode: int
    duration_s: float


@dataclass(frozen=True)
class PlayEffect:
    """Non-blocking expression/voice reaction. Never delays a stop."""

    name: str


@dataclass(frozen=True)
class RoundEnded:
    """The round reached an outcome (terminal or paused)."""

    outcome: Outcome
    reason: str


Intent = RequestStop | StartMove | PlayEffect | RoundEnded


def _priority(intent: Intent) -> int:
    if isinstance(intent, RequestStop):
        return 0
    if isinstance(intent, RoundEnded):
        return 1
    if isinstance(intent, StartMove):
        return 2
    return 3


@dataclass
class GameEvent:
    """Structured log record (no personal data)."""

    t: float
    kind: str
    detail: dict[str, object] = field(default_factory=dict)


class Game:
    """Reverse Red Light, Green Light round controller."""

    def __init__(self, config: GameConfig) -> None:
        self.config = config
        self.gate = SafetyGate(config.safety)
        self.phase = Phase.DISARMED
        self.armed = False
        self.calibrated = False
        self.events: list[GameEvent] = []
        self.outcome: Outcome | None = None
        self.outcome_reason = ""
        self.stop_latencies: list[float] = []
        self._resumable = False
        self._reset_round_state()

    # ------------------------------------------------------------------ setup
    def _reset_round_state(self) -> None:
        self.catches = 0
        self.progress = 0
        self.episodes_started = 0
        self.motion_s_total = 0.0
        self._round_start: float | None = None
        self._paused_total = 0.0
        self._paused_at: float | None = None
        self._last_captured_at: float | None = None
        self._last_obs: Observation | None = None
        self._closed_since: float | None = None
        self._invalid_since: float | None = None
        self._move_started_at: float | None = None
        self._robot_seen_busy = False
        self._stop_requested_at: float | None = None
        self._stop_reason = ""
        self._episode_caught = False
        self._pending_timeout = False

    def _event(self, now: float, kind: str, **detail: object) -> None:
        record = GameEvent(now, kind, {"phase": str(self.phase), **detail})
        self.events.append(record)
        log.info(
            "t=%.3f event=%s %s",
            now,
            kind,
            " ".join(f"{k}={v}" for k, v in record.detail.items()),
        )

    @property
    def is_terminal(self) -> bool:
        """Whether the round reached a latched terminal phase."""
        return self.phase in TERMINAL_PHASES

    @property
    def is_running(self) -> bool:
        """Whether a round is in progress."""
        return self.phase in RUNNING_PHASES

    def round_elapsed(self, now: float) -> float:
        """Round time excluding paused intervals."""
        if self._round_start is None:
            return 0.0
        paused = self._paused_total + (now - self._paused_at if self._paused_at is not None else 0.0)
        return now - self._round_start - paused

    def begin_calibration(self, now: float) -> list[Intent]:
        """Enter CALIBRATING (motors disabled). Allowed from DISARMED, READY or PAUSED."""
        if self.phase not in (Phase.DISARMED, Phase.READY, Phase.PAUSED):
            return []
        self.armed = False
        self.calibrated = False
        self.phase = Phase.CALIBRATING
        self._event(now, "calibration_started")
        return [PlayEffect("calibrate_open")]

    def finish_calibration(self, ok: bool, now: float, reason: str = "") -> list[Intent]:
        """Record calibration result. Failure returns to DISARMED."""
        if self.phase is not Phase.CALIBRATING:
            return []
        self.calibrated = ok
        if ok:
            self.phase = Phase.READY
            self._event(now, "calibration_ok")
            return []
        self.phase = Phase.DISARMED
        self._resumable = False
        self._event(now, "calibration_failed", reason=reason)
        return [PlayEffect("calibration_failed")]

    def arm(self, now: float) -> bool:
        """Explicit operator arming. Only valid in READY after calibration."""
        if self.phase is not Phase.READY or not self.calibrated:
            self._event(now, "arm_rejected")
            return False
        self.armed = True
        self._event(now, "armed")
        return True

    def disarm(self, now: float, reason: str = "operator") -> list[Intent]:
        """Revoke arming; stops any motion."""
        self.armed = False
        self._event(now, "disarmed", reason=reason)
        if self.phase in (Phase.MOVING, Phase.STOPPING):
            return self._abort(now, f"disarmed:{reason}")
        return []

    def start_round(self, now: float) -> list[Intent]:
        """Start a fresh round. Requires READY and armed."""
        if self.phase is not Phase.READY or not self.armed:
            self._event(now, "start_rejected")
            return []
        if self._resumable:
            return self._resume(now)
        self._reset_round_state()
        self.outcome = None
        self.outcome_reason = ""
        self._round_start = now
        self.phase = Phase.WAIT_OPEN
        self._event(now, "round_started", catch_limit=self.config.catch_limit, goal=self.config.goal_episodes)
        return [PlayEffect("start")]

    def _resume(self, now: float) -> list[Intent]:
        if self._paused_at is not None:
            self._paused_total += now - self._paused_at
            self._paused_at = None
        self._resumable = False
        self.outcome = None
        self._last_captured_at = None
        self._last_obs = None
        self._closed_since = None
        self._invalid_since = None
        self.phase = Phase.WAIT_OPEN
        self._event(now, "round_resumed", catches=self.catches, progress=self.progress)
        return [PlayEffect("start")]

    def reset(self, now: float) -> bool:
        """Clear a finished round. Requires a terminal/paused phase; never auto-restarts."""
        if self.phase not in TERMINAL_PHASES | {Phase.PAUSED}:
            return False
        self._reset_round_state()
        self._resumable = False
        self.armed = False
        self.phase = Phase.READY if self.calibrated else Phase.DISARMED
        self._event(now, "reset")
        return True

    # --------------------------------------------------------------- inputs
    def on_observation(self, obs: Observation, now: float) -> list[Intent]:
        """Feed one classified camera observation."""
        if not self.is_running:
            return []
        problem = self.gate.observation_problem(obs, self._last_captured_at, now)
        if problem not in ("duplicate", "out_of_order"):
            self._last_captured_at = obs.captured_at
            self._last_obs = obs
        trusted = problem is None and obs.is_valid
        state = obs.state if trusted else EyeState.UNKNOWN
        intents: list[Intent] = []
        if state is EyeState.UNKNOWN:
            reason = problem or obs.reason or "unknown"
            self._closed_since = None
            if self._invalid_since is None:
                self._invalid_since = now
            if self.phase is Phase.MOVING:
                intents += self._request_stop(now, f"unknown:{reason}")
            return self._sorted(intents)

        self._invalid_since = None
        if state is EyeState.OPEN:
            self._closed_since = None
            if self.phase in (Phase.MOVING, Phase.STOPPING) and not self._episode_caught:
                self._episode_caught = True
                self.catches += 1
                self._event(now, "caught", episode=self.episodes_started, catches=self.catches)
                if self.phase is Phase.MOVING:
                    intents += self._request_stop(now, "caught")
            elif self.phase is Phase.WAIT_OPEN:
                self.phase = Phase.WAIT_CLOSE
                self._event(now, "eyes_open_ready")
            return self._sorted(intents)

        # CLOSED
        if self.phase is Phase.WAIT_CLOSE:
            if self._closed_since is None:
                self._closed_since = obs.captured_at
            if obs.captured_at - self._closed_since >= self.config.safety.closure_hold_s:
                intents += self._try_start_move(now)
        return self._sorted(intents)

    def on_tick(self, now: float) -> list[Intent]:
        """Advance timers: watchdog, burst end, timeout, stop-ack timeout, pause."""
        if not self.is_running:
            return []
        lim = self.config.safety
        intents: list[Intent] = []

        # Watchdog: no fresh observation -> evidence is invalid, independent of vision.
        if self._last_captured_at is None or now - self._last_captured_at > lim.max_frame_age_s:
            self._closed_since = None
            if self._invalid_since is None:
                base = self._last_captured_at if self._last_captured_at is not None else now
                self._invalid_since = min(now, base + lim.max_frame_age_s)
            if self.phase is Phase.MOVING:
                intents += self._request_stop(now, "watchdog_stale")

        moving_since = self._move_started_at if self.phase is Phase.MOVING else None
        if moving_since is not None and now - moving_since >= self.config.burst_s:
            intents += self._request_stop(now, "burst_done")

        if self.round_elapsed(now) >= self.config.round_timeout_s:
            if self.phase is Phase.MOVING:
                self._pending_timeout = True
                intents += self._request_stop(now, "timeout")
            elif self.phase is Phase.STOPPING:
                self._pending_timeout = True
            else:
                return self._sorted(intents + self._end(now, Outcome.HUMAN_WIN, "timeout"))

        stopping_since = self._stop_requested_at if self.phase is Phase.STOPPING else None
        if stopping_since is not None and now - stopping_since > lim.stop_ack_timeout_s:
            return self._sorted(intents + self._abort(now, "stop_ack_timeout"))

        if (
            self.phase in (Phase.WAIT_OPEN, Phase.WAIT_CLOSE)
            and self._invalid_since is not None
            and now - self._invalid_since >= lim.unknown_pause_s
        ):
            intents += self._pause(now)
        return self._sorted(intents)

    def on_robot_status(self, status: RobotStatus, now: float) -> list[Intent]:
        """Feed the robot port status: stop acknowledgement or fault."""
        if status.state is RobotState.FAULT:
            if self.phase in TERMINAL_PHASES:
                return []
            return self._abort(now, f"robot_fault:{status.fault or 'unknown'}")
        if self.phase in (Phase.MOVING, Phase.STOPPING) and status.state in (RobotState.MOVING, RobotState.STOPPING):
            self._robot_seen_busy = True
            return []
        if status.state is RobotState.IDLE and self.phase in (Phase.MOVING, Phase.STOPPING):
            if not self._robot_seen_busy and self.phase is Phase.MOVING:
                # Status predates the move command; ignore. A robot that never
                # reports busy nor idle is caught by the stop-ack timeout.
                return []
            if self.phase is Phase.MOVING:
                # The adapter's own bound ended the burst before the game asked.
                self._stop_reason = self._stop_reason or "burst_done"
                self._stop_requested_at = now
            return self._sorted(self._complete_episode(now))
        return []

    def on_fault(self, reason: str, now: float) -> list[Intent]:
        """External safety fault (camera exception, signal, process error)."""
        if self.phase in TERMINAL_PHASES:
            return [RequestStop(f"fault:{reason}")]
        return self._abort(now, reason)

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _sorted(intents: list[Intent]) -> list[Intent]:
        return sorted(intents, key=_priority)

    def _try_start_move(self, now: float) -> list[Intent]:
        remaining = self.config.round_timeout_s - self.round_elapsed(now)
        decision = self.gate.check_move(
            MoveRequest(
                now=now,
                armed=self.armed,
                calibrated=self.calibrated,
                robot_idle=self.phase is Phase.WAIT_CLOSE,
                closed_since=self._closed_since,
                last_observation=self._last_obs,
                burst_s=self.config.burst_s,
                round_remaining_s=remaining,
                episodes_started=self.episodes_started,
                motion_s_total=self.motion_s_total,
            )
        )
        if not decision.allowed:
            if decision.reason in ("episode_budget", "motion_budget"):
                return self._abort(now, decision.reason)
            self._event(now, "move_denied", reason=decision.reason)
            return []
        self.episodes_started += 1
        self.motion_s_total += self.config.burst_s
        self._move_started_at = now
        self._robot_seen_busy = False
        self._stop_requested_at = None
        self._stop_reason = ""
        self._episode_caught = False
        self._closed_since = None
        self.phase = Phase.MOVING
        self._event(now, "move_started", episode=self.episodes_started, burst_s=self.config.burst_s)
        return [StartMove(self.episodes_started, self.config.burst_s), PlayEffect("sneak")]

    def _request_stop(self, now: float, reason: str) -> list[Intent]:
        if self.phase is not Phase.MOVING:
            return []
        self.phase = Phase.STOPPING
        self._stop_requested_at = now
        self._stop_reason = reason
        self._event(now, "stop_requested", reason=reason, episode=self.episodes_started)
        return [RequestStop(reason)]

    def _complete_episode(self, now: float) -> list[Intent]:
        latency = now - (self._stop_requested_at if self._stop_requested_at is not None else now)
        self.stop_latencies.append(latency)
        self._event(now, "stopped", reason=self._stop_reason, stop_latency_s=f"{latency:.3f}")
        self._move_started_at = None
        intents: list[Intent] = []
        if self._episode_caught:
            intents.append(PlayEffect("caught"))
            if self.catches >= self.config.catch_limit:
                return intents + self._end(now, Outcome.HUMAN_WIN, "catches")
        if self._pending_timeout:
            return intents + self._end(now, Outcome.HUMAN_WIN, "timeout")
        if not self._episode_caught and self._stop_reason == "burst_done":
            self.progress += 1
            self._event(now, "progress", progress=self.progress, goal=self.config.goal_episodes)
            if self.progress >= self.config.goal_episodes:
                return intents + self._end(now, Outcome.ROBOT_WIN, "goal")
            intents.append(PlayEffect("progress"))
        self.phase = Phase.WAIT_OPEN
        self._closed_since = None
        if self._invalid_since is not None and now - self._invalid_since >= self.config.safety.unknown_pause_s:
            intents += self._pause(now)
        return intents

    def _end(self, now: float, outcome: Outcome, reason: str) -> list[Intent]:
        self.phase = Phase.WIN_HUMAN if outcome is Outcome.HUMAN_WIN else Phase.WIN_ROBOT
        self.armed = False
        self.outcome = outcome
        self.outcome_reason = reason
        self._event(now, "round_ended", outcome=outcome, reason=reason, catches=self.catches, progress=self.progress)
        effect = "robot_win" if outcome is Outcome.ROBOT_WIN else ("timeout" if reason == "timeout" else "human_win")
        return [RoundEnded(outcome, reason), PlayEffect(effect)]

    def _pause(self, now: float) -> list[Intent]:
        self.phase = Phase.PAUSED
        self.armed = False
        self.calibrated = False
        self._resumable = True
        self._paused_at = now
        self.outcome = Outcome.PAUSED
        self.outcome_reason = "invalid_evidence"
        self._event(now, "paused", reason="invalid_evidence")
        return [RoundEnded(Outcome.PAUSED, "invalid_evidence"), PlayEffect("paused")]

    def _abort(self, now: float, reason: str) -> list[Intent]:
        was_moving = self.phase in (Phase.MOVING, Phase.STOPPING)
        self.phase = Phase.ABORTED
        self.armed = False
        self._resumable = False
        self.outcome = Outcome.ABORTED
        self.outcome_reason = reason
        self._event(now, "aborted", reason=reason, was_moving=was_moving)
        return [RequestStop(f"abort:{reason}"), RoundEnded(Outcome.ABORTED, reason), PlayEffect("aborted")]
