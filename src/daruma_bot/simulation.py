"""Deterministic simulation: scripted eyes, fake robot, virtual clock, no devices."""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field

from .clock import VirtualClock
from .config import GameConfig
from .effects import EffectSink, LogEffectSink, TeeEffectSink
from .game import Game, Outcome
from .observation import EyeState, Observation
from .robot_adapter import FakeRobot
from .runtime import RoundRunner

log = logging.getLogger(__name__)

# Segment kinds beyond the three eye states.
NO_FACE = "no_face"
MULTI_FACE = "multiple_faces"
FROZEN = "frozen"  # camera delivers nothing
STALE = "stale"  # frames arrive but are old

Segment = tuple[float, str]


class ScriptedVision:
    """Emits observations from a timeline of ``(duration_s, kind)`` segments.

    Args:
        clock: Shared virtual clock.
        segments: Timeline starting at ``start``; after it ends, eyes stay open.
        fps: Camera frame rate.
        latency_s: Delay between capture and availability.
        start: Timeline origin (virtual time).
    """

    def __init__(
        self,
        clock: VirtualClock,
        segments: list[Segment],
        *,
        fps: float = 30.0,
        latency_s: float = 0.02,
        start: float = 0.0,
    ) -> None:
        self.clock = clock
        self.segments = segments
        self.dt = 1.0 / fps
        self.latency_s = latency_s
        self.start = start
        self._next_capture = start
        self.emitted = 0

    def kind_at(self, t: float) -> str:
        """Segment kind active at virtual time *t*."""
        offset = t - self.start
        for duration, kind in self.segments:
            if offset < duration:
                return kind
            offset -= duration
        return str(EyeState.OPEN)

    def poll(self, now: float) -> list[Observation]:
        """Return frames captured up to ``now - latency``."""
        out: list[Observation] = []
        while self._next_capture <= now - self.latency_s:
            t = self._next_capture
            self._next_capture = round(t + self.dt, 9)
            kind = self.kind_at(t)
            if kind == FROZEN:
                continue
            if kind == STALE:
                out.append(Observation(EyeState.CLOSED, t - 0.5, 1, 1.0))
            elif kind == NO_FACE:
                out.append(Observation(EyeState.UNKNOWN, t, 0, 0.0, "no_face"))
            elif kind == MULTI_FACE:
                out.append(Observation(EyeState.UNKNOWN, t, 2, 0.0, "multiple_faces"))
            else:
                out.append(Observation(EyeState(kind), t, 1, 1.0))
        self.emitted += len(out)
        return out


OPEN = str(EyeState.OPEN)
CLOSED = str(EyeState.CLOSED)


def _catch() -> list[Segment]:
    # Close long enough to trigger a burst (0.5 s hold), then open mid-burst.
    return [(0.6, OPEN), (0.65, CLOSED)]


def _sneak() -> list[Segment]:
    # Close long enough for the full burst and stop to finish, then open.
    return [(0.6, OPEN), (2.2, CLOSED)]  # 0.5 s hold + 1.4 s burst + stop + margin


@dataclass(frozen=True)
class Scenario:
    """A named scripted run."""

    description: str
    segments: list[Segment]
    robot: dict[str, object] = field(default_factory=dict)
    calibration_ok: bool = True


SCENARIOS: dict[str, Scenario] = {
    "demo": Scenario(
        "Mixed play: the robot sneaks twice, gets caught, sneaks again, then is caught twice more.",
        _sneak() + _sneak() + _catch() + _sneak() + _catch() + _catch() + [(1.0, OPEN)],
    ),
    "human-win": Scenario("Player catches the robot on every burst.", _catch() * 6 + [(1.0, OPEN)]),
    "robot-win": Scenario("Player never opens during a burst; robot reaches the goal.", _sneak() * 10),
    "timeout": Scenario("Player keeps eyes open; round times out (human win).", [(60.0, OPEN)]),
    "blink-only": Scenario("Only short natural blinks; robot never moves.", [(0.8, OPEN), (0.2, CLOSED)] * 60),
    "unknown-pause": Scenario("Face disappears for 3 s; round pauses.", [(0.6, OPEN), (3.0, NO_FACE)]),
    "unknown-during-move": Scenario(
        "Face lost during a burst: stop, no catch; then the player catches the robot.",
        [(0.6, OPEN), (0.6, CLOSED), (0.3, NO_FACE)] + _catch() * 4,
    ),
    "multiple-faces": Scenario(
        "A second face appears during closure: no movement; then pause.",
        [(0.6, OPEN), (0.3, CLOSED), (3.0, MULTI_FACE)],
    ),
    "frozen-camera": Scenario(
        "Camera freezes during a burst: watchdog stop, no catch, then pause.",
        [(0.6, OPEN), (0.6, CLOSED), (3.0, FROZEN)],
    ),
    "stale-frames": Scenario(
        "Frames arrive late during closure: rejected, no movement, then pause.",
        [(0.6, OPEN), (3.0, STALE)],
    ),
    "stop-failure": Scenario("Robot never acknowledges a stop: round aborts.", _catch(), robot={"fail_stop": True}),
    "robot-fault": Scenario("Robot reports a fault on move: round aborts.", _catch(), robot={"fault_on_move": True}),
    "calibration-fail": Scenario("Calibration fails: robot never arms.", [], calibration_ok=False),
}


@dataclass
class SimulationResult:
    """Summary of a simulated round."""

    scenario: str
    outcome: Outcome | None
    reason: str
    catches: int
    progress: int
    episodes: int
    robot_moves: int
    virtual_travel_s: float
    stop_latencies: list[float]
    effects: list[tuple[str, str | None, str | None]]
    game: Game
    robot: FakeRobot
    runner: RoundRunner | None


def run_simulation(
    scenario: str,
    difficulty: int = 2,
    seed: int = 0,
    *,
    round_timeout_s: float | None = None,
    clock: VirtualClock | None = None,
    device_effects: EffectSink | None = None,
) -> SimulationResult:
    """Run one scripted round. Motion is always virtual; no servo is ever used.

    Args:
        scenario: Name in :data:`SCENARIOS`.
        difficulty: 1..3.
        seed: Seed for voice-line variants.
        round_timeout_s: Optional round length override.
        clock: Virtual clock; pass a ``PacedVirtualClock`` to watch it in real time.
        device_effects: Optional extra sink (face display / voice) fed alongside the log.
    """
    spec = SCENARIOS[scenario]
    overrides: dict[str, object] = {}
    if round_timeout_s is not None:
        overrides["round_timeout_s"] = round_timeout_s
    config = GameConfig.for_difficulty(difficulty, **overrides)
    clock = clock if clock is not None else VirtualClock(start=100.0)
    game = Game(config)
    log_sink = LogEffectSink(random.Random(seed))
    effects: EffectSink = log_sink if device_effects is None else TeeEffectSink(log_sink, device_effects)
    robot = FakeRobot(clock, **spec.robot)  # type: ignore[arg-type]

    effects.play("greet")
    for intent in game.begin_calibration(clock.now()):
        effects.play(getattr(intent, "name", ""))
    clock.advance(2.0)
    effects.play("calibrate_close")
    clock.advance(2.0)
    for intent in game.finish_calibration(spec.calibration_ok, clock.now(), "simulated"):
        effects.play(getattr(intent, "name", ""))
    runner: RoundRunner | None = None
    if spec.calibration_ok:
        effects.play("calibration_ok")
        game.arm(clock.now())  # simulated explicit operator action
        vision = ScriptedVision(clock, spec.segments, start=clock.now())
        runner = RoundRunner(game, vision, robot, effects, clock)
        runner.dispatch(game.start_round(clock.now()))
        runner.run(max_s=config.round_timeout_s + 10.0)
        # Let any final stop settle so the summary reflects the robot state.
        for _ in range(10):
            clock.advance(0.05)
            robot.poll()
    return SimulationResult(
        scenario=scenario,
        outcome=game.outcome,
        reason=game.outcome_reason or ("calibration_failed" if not spec.calibration_ok else ""),
        catches=game.catches,
        progress=game.progress,
        episodes=game.episodes_started,
        robot_moves=len(robot.moves),
        virtual_travel_s=robot.virtual_travel_s,
        stop_latencies=list(game.stop_latencies),
        effects=list(log_sink.played),
        game=game,
        robot=robot,
        runner=runner,
    )
