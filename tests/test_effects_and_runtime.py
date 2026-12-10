"""Effects never delay stops; runner stops on exceptions and signals."""

from __future__ import annotations

import random
import threading
import time
from typing import ClassVar

import pytest
from palmimo_sdk.io.display import EXPRESSIONS

from daruma_bot.clock import VirtualClock
from daruma_bot.config import GameConfig
from daruma_bot.effects import EFFECTS, LogEffectSink, PalmimoEffectSink
from daruma_bot.game import Game, Outcome, Phase, RequestStop
from daruma_bot.observation import EyeState, Observation
from daruma_bot.robot_adapter import FakeRobot
from daruma_bot.runtime import RoundRunner
from daruma_bot.simulation import ScriptedVision


def test_expressions_exist_in_installed_sdk_firmware_list() -> None:
    for name, spec in EFFECTS.items():
        if spec.expression is not None:
            assert spec.expression in EXPRESSIONS, name


def test_effect_lines_are_seeded() -> None:
    a, b = LogEffectSink(random.Random(3)), LogEffectSink(random.Random(3))
    for _ in range(5):
        a.play("caught")
        b.play("caught")
    assert a.played == b.played


class BlockingSpeaker:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.calls = 0

    def say(self, text: str, lang: str | None = None) -> None:
        self.calls += 1
        self.release.wait(5)


class FailingDisplay:
    def set_expression(self, name: str, hold_ms: int = 0) -> str:
        raise RuntimeError("display unplugged")


def test_blocking_audio_and_failing_display_never_block_play() -> None:
    speaker = BlockingSpeaker()
    sink = PalmimoEffectSink(FailingDisplay(), speaker, max_queue=2)  # type: ignore[arg-type]
    t0 = time.monotonic()
    for _ in range(50):
        sink.play("caught")
    assert time.monotonic() - t0 < 0.1
    assert sink.dropped > 0
    speaker.release.set()
    sink.close()


def make_runner(segments, **robot_kwargs):
    clock = VirtualClock(start=50.0)
    game = Game(GameConfig())
    game.begin_calibration(clock.now())
    game.finish_calibration(True, clock.now())
    game.arm(clock.now())
    robot = FakeRobot(clock, **robot_kwargs)
    runner = RoundRunner(game, ScriptedVision(clock, segments, start=clock.now()), robot, LogEffectSink(), clock)
    runner.dispatch(game.start_round(clock.now()))
    return runner, game, robot, clock


def test_audio_blocking_cannot_delay_stop_in_runner() -> None:
    clock = VirtualClock(start=50.0)
    game = Game(GameConfig())
    game.begin_calibration(clock.now())
    game.finish_calibration(True, clock.now())
    game.arm(clock.now())
    robot = FakeRobot(clock)
    speaker = BlockingSpeaker()
    sink = PalmimoEffectSink(None, speaker)
    vision = ScriptedVision(clock, [(0.6, "open"), (0.65, "closed")] * 4, start=clock.now())
    runner = RoundRunner(game, vision, robot, sink, clock)
    runner.dispatch(game.start_round(clock.now()))
    t0 = time.monotonic()
    runner.run(max_s=60)
    assert time.monotonic() - t0 < 5
    assert game.outcome is Outcome.HUMAN_WIN
    assert len(robot.stop_requests) >= 3
    speaker.release.set()
    sink.close()


def test_stop_signal_aborts_and_stops_robot() -> None:
    flag = {"stop": False}
    runner, game, robot, clock = make_runner([(0.6, "open"), (5.0, "closed")])
    runner.stop_requested = lambda: flag["stop"]
    for _ in range(120):  # into the burst
        runner.step()
        if game.phase is Phase.MOVING:
            break
        clock.advance(1 / 60)
    assert game.phase is Phase.MOVING
    flag["stop"] = True
    runner.run(max_s=5)
    assert game.outcome is Outcome.ABORTED
    assert robot.stop_requests[-1][1] == "abort:stop_signal"


class ExplodingVision:
    def __init__(self, clock: VirtualClock) -> None:
        self.clock = clock
        self.calls = 0

    def poll(self, now: float) -> list[Observation]:
        self.calls += 1
        if self.calls > 5:
            raise RuntimeError("camera exception")
        return [Observation(EyeState.OPEN, now)]


def test_exception_in_loop_requests_stop_and_no_restart() -> None:
    clock = VirtualClock(start=1.0)
    game = Game(GameConfig())
    game.begin_calibration(1.0)
    game.finish_calibration(True, 1.0)
    game.arm(1.0)
    robot = FakeRobot(clock)
    runner = RoundRunner(game, ExplodingVision(clock), robot, LogEffectSink(), clock)
    runner.dispatch(game.start_round(1.0))
    with pytest.raises(RuntimeError):
        runner.run(max_s=5)
    assert robot.stop_requests and robot.stop_requests[-1][1] == "runner_exception"
    assert game.phase is Phase.ABORTED
    assert game.start_round(clock.now()) == []


def test_dispatch_orders_stop_before_effects() -> None:
    runner, *_ = make_runner([])
    from daruma_bot.game import PlayEffect

    runner.dispatch([PlayEffect("caught"), RequestStop("x")])
    kinds = [type(i).__name__ for _, i in runner.dispatched[-2:]]
    assert kinds == ["RequestStop", "PlayEffect"]


def test_paced_clock_waits_in_wall_time_without_drift() -> None:
    from daruma_bot.clock import PacedVirtualClock

    wall = {"t": 0.0}
    sleeps: list[float] = []

    def fake_sleep(s: float) -> None:
        sleeps.append(s)
        wall["t"] += s

    clock = PacedVirtualClock(start=100.0, wall_sleep=fake_sleep, wall_now=lambda: wall["t"])
    for _ in range(10):
        wall["t"] += 0.01  # compute time is absorbed, not added
        clock.sleep(0.1)
    assert clock.now() == pytest.approx(101.0)
    assert wall["t"] == pytest.approx(1.0)


def test_wait_idle_waits_for_queue_and_speech() -> None:
    class Handle:
        def __init__(self) -> None:
            self.joined = False

        def join(self, timeout: float | None = None) -> None:
            self.joined = True

    class Speaker:
        def __init__(self) -> None:
            self.handle = Handle()

        def say(self, text: str, lang: str | None = None) -> Handle:
            return self.handle

    speaker = Speaker()
    sink = PalmimoEffectSink(None, speaker)  # type: ignore[arg-type]
    sink.play("human_win")
    assert sink.wait_idle(timeout=2.0)
    assert speaker.handle.joined
    sink.close()


class FakeSpeaker:
    """Stands in for palmimo_sdk.Speaker; runs the real engine's preflight only for OpenAI."""

    opened: ClassVar[list[str]] = []

    def __init__(self, config, engine) -> None:
        self.engine = engine

    def open(self) -> None:
        if self.engine.name == "openai":
            self.engine.preflight("ja")  # real SDK check: OPENAI_API_KEY must be set
        FakeSpeaker.opened.append(self.engine.name)


@pytest.fixture
def fake_speaker(monkeypatch: pytest.MonkeyPatch):
    import palmimo_sdk

    FakeSpeaker.opened = []
    monkeypatch.setattr(palmimo_sdk, "Speaker", FakeSpeaker)
    return FakeSpeaker


def test_openai_tts_selected_when_key_present(fake_speaker, monkeypatch: pytest.MonkeyPatch) -> None:
    from daruma_bot.app import open_speaker

    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-real-key")
    speaker = open_speaker(True, "openai")
    assert speaker is not None and speaker.engine.name == "openai"


def test_openai_tts_falls_back_to_local_without_key(fake_speaker, monkeypatch: pytest.MonkeyPatch) -> None:
    from daruma_bot.app import open_speaker

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    speaker = open_speaker(True, "openai")
    assert speaker is not None and speaker.engine.name != "openai"
    assert fake_speaker.opened == [speaker.engine.name]


def test_voice_disabled_opens_nothing(fake_speaker) -> None:
    from daruma_bot.app import open_speaker

    assert open_speaker(False, "openai") is None
    assert fake_speaker.opened == []


def test_redact_masks_openai_keys() -> None:
    from daruma_bot.app import redact

    msg = "HTTP 401: Incorrect API key provided: sk-proj-abc***xyz9. You can find your key"
    assert "abc" not in redact(msg) and "sk-[redacted]" in redact(msg)
