"""Shared test helpers. Tests never touch devices or the network."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from daruma_bot.clock import VirtualClock
from daruma_bot.config import GameConfig
from daruma_bot.game import Game, Intent, RequestStop, RobotState, RobotStatus, StartMove
from daruma_bot.observation import EyeState, Observation

FRAME = 1 / 30


@dataclass
class Harness:
    """Drives a Game with a virtual clock, 30 fps observations and a scripted robot state."""

    game: Game
    clock: VirtualClock
    robot_state: RobotState = RobotState.IDLE
    intents: list[Intent] = field(default_factory=list)

    def tick(self) -> list[Intent]:
        now = self.clock.now()
        out = self.game.on_robot_status(RobotStatus(self.robot_state), now)
        out += self.game.on_tick(now)
        self._apply(out)
        return out

    def _apply(self, out: list[Intent]) -> None:
        self.intents += out
        for intent in out:
            if isinstance(intent, StartMove):
                self.robot_state = RobotState.MOVING
            elif isinstance(intent, RequestStop) and self.robot_state is RobotState.MOVING:
                self.robot_state = RobotState.STOPPING

    def observe(
        self, state: EyeState, *, age: float = 0.0, faces: int = 1, captured_at: float | None = None, advance=True
    ):
        if advance:
            self.clock.advance(FRAME)
        now = self.clock.now()
        obs = Observation(state, now - age if captured_at is None else captured_at, faces)
        out = self.game.on_observation(obs, now)
        self._apply(out)
        return out

    def hold(self, state: EyeState, seconds: float) -> list[Intent]:
        """Feed frames of *state* for *seconds*, ticking each frame."""
        out: list[Intent] = []
        steps = round(seconds / FRAME)
        for _ in range(steps):
            out += self.observe(state)
            out += self.tick()
        return out

    def ack_stop(self) -> list[Intent]:
        self.robot_state = RobotState.IDLE
        return self.tick()

    def count(self, kind: type) -> int:
        return sum(isinstance(i, kind) for i in self.intents)


def make_harness(**overrides: object) -> Harness:
    clock = VirtualClock(start=10.0)
    game = Game(GameConfig.for_difficulty(2, **overrides))
    game.begin_calibration(clock.now())
    game.finish_calibration(True, clock.now())
    assert game.arm(clock.now())
    game.start_round(clock.now())
    return Harness(game, clock)


@pytest.fixture
def h() -> Harness:
    return make_harness()
