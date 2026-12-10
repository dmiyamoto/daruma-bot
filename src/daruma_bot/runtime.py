"""Control loop connecting vision, game, robot port and effects.

Single-threaded and clock-injected, so the same loop runs the deterministic
simulation and the real-time modes. Each cycle: observations -> robot status
-> timers -> dispatch. Stops are dispatched before anything else, effects last.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

from .clock import Clock
from .effects import EffectSink
from .game import Game, Intent, PlayEffect, RequestStop, RoundEnded, StartMove
from .observation import Observation
from .robot_adapter import RobotPort

log = logging.getLogger(__name__)


class ObservationSource(Protocol):
    """Anything that yields new observations for the current time."""

    def poll(self, now: float) -> list[Observation]:
        """Return observations captured since the last poll (newest last)."""
        ...


class RoundRunner:
    """Runs a round until it ends, a stop is requested, or a time cap is reached.

    Args:
        game: Game state machine (already armed and started).
        vision: Observation source.
        robot: Robot port.
        effects: Effect sink (non-blocking).
        clock: Monotonic clock.
        tick_s: Control period.
        stop_requested: Polled each cycle; when true the round is aborted safely.
    """

    def __init__(
        self,
        game: Game,
        vision: ObservationSource,
        robot: RobotPort,
        effects: EffectSink,
        clock: Clock,
        tick_s: float = 1 / 60,
        stop_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self.game = game
        self.vision = vision
        self.robot = robot
        self.effects = effects
        self.clock = clock
        self.tick_s = tick_s
        self.stop_requested = stop_requested
        self.dispatched: list[tuple[float, Intent]] = []

    def dispatch(self, intents: list[Intent]) -> None:
        """Execute intents. ``RequestStop`` first; effects never before a stop."""
        now = self.clock.now()
        ordered = sorted(intents, key=lambda i: 0 if isinstance(i, RequestStop) else 1)
        for intent in ordered:
            self.dispatched.append((now, intent))
            if isinstance(intent, RequestStop):
                self.robot.request_stop(intent.reason)
            elif isinstance(intent, StartMove):
                self.robot.start_move(intent.duration_s)
            elif isinstance(intent, PlayEffect):
                self.effects.play(intent.name)
            elif isinstance(intent, RoundEnded):
                log.info("event=round_outcome outcome=%s reason=%s", intent.outcome, intent.reason)

    def step(self) -> None:
        """One control cycle."""
        now = self.clock.now()
        if self.stop_requested():
            self.dispatch(self.game.on_fault("stop_signal", now))
            return
        for obs in self.vision.poll(now):
            # Dispatch per observation: a stop goes out immediately, and a started
            # move is visible to the robot before its status is polled below.
            self.dispatch(self.game.on_observation(obs, now))
        self.dispatch(self.game.on_robot_status(self.robot.poll(), now))
        self.dispatch(self.game.on_tick(now))

    def run(self, max_s: float | None = None) -> None:
        """Loop until the round leaves the running phases."""
        start = self.clock.now()
        try:
            while self.game.is_running:
                self.step()
                if not self.game.is_running:
                    break
                if max_s is not None and self.clock.now() - start > max_s:
                    self.dispatch(self.game.on_fault("runner_time_cap", self.clock.now()))
                    break
                self.clock.sleep(self.tick_s)
        except BaseException:
            # Stop first, whatever happened (exception, KeyboardInterrupt).
            try:
                self.robot.request_stop("runner_exception")
            finally:
                self.game.on_fault("runner_exception", self.clock.now())
            raise
