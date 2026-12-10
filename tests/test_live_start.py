"""Live start-up ordering and failure handling, with fake SDK objects only (no hardware)."""

import sys
from types import SimpleNamespace

import pytest

from daruma_bot import app
from daruma_bot.clock import VirtualClock
from daruma_bot.effects import LogEffectSink
from daruma_bot.vision import FaceMeasurement


class FakeSource:
    """Feeds one measurement per take; ``face_count`` follows a function of time."""

    def __init__(self, clock: VirtualClock, faces_at) -> None:
        self.clock = clock
        self.faces_at = faces_at

    def take_measurement(self) -> FaceMeasurement:
        now = self.clock.now()
        return FaceMeasurement(now, self.faces_at(now), eye_span_px=60.0)


def test_wait_for_face_waits_until_player_is_in_view() -> None:
    clock = VirtualClock(start=0.0)
    effects = LogEffectSink()
    source = FakeSource(clock, lambda t: 1 if t >= 5.0 else 0)
    assert app.wait_for_face(source, effects, clock, timeout_s=30.0)  # type: ignore[arg-type]
    assert 5.5 <= clock.now() < 6.0
    assert effects.played[0][0] == "find_face"


def test_wait_for_face_times_out_and_explains() -> None:
    clock = VirtualClock(start=0.0)
    effects = LogEffectSink()
    source = FakeSource(clock, lambda t: 0)
    assert not app.wait_for_face(source, effects, clock, timeout_s=3.0)  # type: ignore[arg-type]
    assert [name for name, *_ in effects.played] == ["find_face", "calibration_failed"]


def test_wait_for_face_rejects_multiple_faces() -> None:
    clock = VirtualClock(start=0.0)
    source = FakeSource(clock, lambda t: 2)
    assert not app.wait_for_face(source, LogEffectSink(), clock, timeout_s=2.0)  # type: ignore[arg-type]


class WakeAbortedError(RuntimeError):
    pass


class ReservationError(Exception):
    pass


class ResourceBusyError(ReservationError):
    def __init__(self) -> None:
        super().__init__("servo_bus is busy")
        self.resource, self.holder_app, self.holder_pid, self.holder_user = "servo_bus", "palmimo-mcp", 4242, "pi"


def install_fake_sdk(monkeypatch, *, wake_fails: bool) -> list[str]:
    calls: list[str] = []

    class FakePalmimo:
        def __init__(self, driver) -> None:
            calls.append("construct")

        def connect(self) -> None:
            calls.append("connect")
            if wake_fails:
                raise WakeAbortedError("neck_pitch2 got only to 2396 (needed 2565)")

    def park(robot, *, legs: bool = True, out=None) -> None:
        calls.append(f"park legs={legs}")

    fake = SimpleNamespace(
        DynamixelDriver=lambda: object(),
        Palmimo=FakePalmimo,
        WakeAbortedError=WakeAbortedError,
        shutdown=SimpleNamespace(park=park),
    )
    monkeypatch.setitem(sys.modules, "palmimo_sdk", fake)
    monkeypatch.setitem(sys.modules, "palmimo_sdk.reservation", SimpleNamespace(ReservationError=ReservationError))
    monkeypatch.setattr(app, "verify_stop_capability", lambda robot: [])
    monkeypatch.setattr(app, "probe_servo_bus", lambda factory: calls.append("probe"))
    return calls


def test_wake_abort_is_parked_without_leg_motion_and_reported(monkeypatch) -> None:
    calls = install_fake_sdk(monkeypatch, wake_fails=True)
    with pytest.raises(app.WakeFailed, match="neck_pitch2"):
        app._connect_live_robot(0.25, "forward")
    assert calls == ["probe", "construct", "connect", "park legs=False"]


def test_successful_wake_returns_adapter(monkeypatch) -> None:
    calls = install_fake_sdk(monkeypatch, wake_fails=False)
    created = []
    monkeypatch.setattr(app, "PalmimoRobot", lambda robot, **kw: created.append(kw) or "adapter")
    _robot, adapter = app._connect_live_robot(0.25, "creep")
    assert adapter == "adapter" and created == [{"max_burst_s": 0.25, "motion": "creep"}]
    assert "park legs=False" not in calls


def test_live_wakes_before_calibrating_and_stops_on_wake_abort(monkeypatch) -> None:
    """Order matters: the head camera only faces the player after the wake glide lifts the head."""
    order: list[str] = []

    class Camera:
        def __init__(self, cfg) -> None: ...
        def close(self) -> None: ...

    class Stop: ...

    from contextlib import contextmanager

    @contextmanager
    def stop_flag_on_signals(stop):
        yield lambda: False

    fake = SimpleNamespace(
        HeadCamera=Camera,
        HeadCameraConfig=lambda **kw: kw,
        shutdown=SimpleNamespace(
            StopRequest=Stop, stop_flag_on_signals=stop_flag_on_signals, park=lambda *a, **k: None
        ),
    )
    monkeypatch.setitem(sys.modules, "palmimo_sdk", fake)
    monkeypatch.setenv("PALMIMO_APP_ID", "dmiyamoto.daruma-bot")
    monkeypatch.setattr(app, "_interactive", lambda: False)
    monkeypatch.setattr(app, "ensure_model", lambda path, **kw: path)
    monkeypatch.setattr(app, "MediaPipeFaceMeasurer", lambda *a, **k: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(app, "open_display", lambda: None)
    monkeypatch.setattr(app, "open_speaker", lambda *a, **k: None)
    monkeypatch.setattr(app, "CameraEyeSource", lambda cam, m: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr(app, "wait_for_camera", lambda source, clock: True)
    monkeypatch.setattr(app, "MonotonicClock", lambda: VirtualClock(start=0.0))
    monkeypatch.setattr(app.time, "sleep", lambda s: None)

    def connect(max_burst_s, gait):
        order.append("wake")
        raise app.WakeFailed("head caught on torso plate")

    def calibrate(*a, **k):
        order.append("calibrate")
        return True

    monkeypatch.setattr(app, "_connect_live_robot", connect)
    monkeypatch.setattr(app, "calibrate_with_retries", calibrate)
    from daruma_bot.config import GameConfig

    code = app.run_device_mode(
        "live",
        GameConfig.for_difficulty(2),
        seed=1,
        voice=False,
        model_path=app.Path("face.task"),
        allow_model_download=False,
        live_ack=True,
    )
    assert code == 5
    assert order == ["wake"]  # never calibrated or armed a game on a robot that could not stand up


class FakeDriver:
    """Scripted DynamixelDriver stand-in: each instance takes the next behaviour from *script*."""

    def __init__(self, script: list, log: list[str]) -> None:
        self.behaviour = script.pop(0)
        self.log = log

    def connect(self) -> None:
        self.log.append("connect")
        if isinstance(self.behaviour, BaseException):
            raise self.behaviour

    def disconnect(self) -> None:
        self.log.append("disconnect")

    def read_hardware_errors(self):
        b = self.behaviour
        return SimpleNamespace(errors=b.get("errors", {"leg_1_yaw": 0}), silent=b.get("silent", ()), unreached=())

    def read_telemetry(self):
        b = self.behaviour
        return SimpleNamespace(
            temperature=b.get("temperature", {"leg_1_yaw": 35}),
            voltage={"leg_1_yaw": 11.9},
            silent=(),
            unreached=(),
        )


def run_probe(monkeypatch, script: list) -> tuple[list[str], list[float]]:
    monkeypatch.setitem(sys.modules, "palmimo_sdk.reservation", SimpleNamespace(ReservationError=ReservationError))
    monkeypatch.setitem(
        sys.modules, "palmimo_sdk", SimpleNamespace(describe_hardware_error=lambda bits: f"0x{bits:02x}")
    )
    log: list[str] = []
    sleeps: list[float] = []
    app.probe_servo_bus(lambda: FakeDriver(script, log), sleep=sleeps.append)
    return log, sleeps


def test_probe_retries_transient_bus_failure_like_official_teleop(monkeypatch) -> None:
    log, sleeps = run_probe(monkeypatch, [OSError("bus noise"), {}])
    assert log == ["connect", "connect", "disconnect"]
    assert sleeps == [1.0]


def test_probe_retries_silent_servo_then_refuses(monkeypatch) -> None:
    with pytest.raises(app.ServoPreflightError, match=r"not usable after 3 attempts.*neck_pitch1"):
        run_probe(monkeypatch, [{"silent": ("neck_pitch1",)}] * 3)


def test_probe_reports_reservation_holder_without_retry(monkeypatch) -> None:
    with pytest.raises(app.ServoPreflightError, match="holder_app=palmimo-mcp, holder_pid=4242"):
        run_probe(monkeypatch, [ResourceBusyError(), {}])


def test_probe_refuses_latched_hardware_error(monkeypatch) -> None:
    with pytest.raises(app.ServoPreflightError, match="neck_pitch2=0x20"):
        run_probe(monkeypatch, [{"errors": {"neck_pitch2": 0x20}}])


def test_probe_refuses_hot_servos(monkeypatch) -> None:
    with pytest.raises(app.ServoPreflightError, match="too hot"):
        run_probe(monkeypatch, [{"temperature": {"leg_2_pitch1": 72}}])


def test_portal_pause_keeps_servos_and_camera_until_game_over(monkeypatch) -> None:
    """A paused round resumes in the same process; servos are parked only when the game ends."""
    from contextlib import contextmanager

    from daruma_bot.config import GameConfig
    from daruma_bot.game import Outcome, Phase

    events: list[str] = []

    class Camera:
        def __init__(self, cfg) -> None:
            events.append("camera_open")

        def close(self) -> None:
            events.append("camera_close")

    @contextmanager
    def stop_flag_on_signals(stop):
        yield lambda: False

    fake = SimpleNamespace(
        HeadCamera=Camera,
        HeadCameraConfig=lambda **kw: kw,
        shutdown=SimpleNamespace(
            StopRequest=object,
            stop_flag_on_signals=stop_flag_on_signals,
            park=lambda robot, **k: events.append("park"),
        ),
    )
    monkeypatch.setitem(sys.modules, "palmimo_sdk", fake)
    monkeypatch.setenv("PALMIMO_APP_ID", "dmiyamoto.daruma-bot")
    monkeypatch.setattr(app, "_interactive", lambda: False)
    monkeypatch.setattr(app, "ensure_model", lambda path, **kw: path)
    monkeypatch.setattr(app, "MediaPipeFaceMeasurer", lambda *a, **k: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(app, "open_display", lambda: None)
    monkeypatch.setattr(app, "open_speaker", lambda *a, **k: None)
    monkeypatch.setattr(app, "CameraEyeSource", lambda cam, m: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr(app, "wait_for_camera", lambda source, clock: True)
    monkeypatch.setattr(app, "MonotonicClock", lambda: VirtualClock(start=0.0))
    monkeypatch.setattr(app.time, "sleep", lambda s: None)

    class Robot:
        def request_stop(self, reason) -> None: ...

        def close(self) -> None:
            events.append("robot_close")

        def poll(self):
            from daruma_bot.game import RobotState, RobotStatus

            return RobotStatus(RobotState.IDLE, None)

    def connect(max_burst_s, gait):
        events.append("wake")
        return "palmimo", Robot()

    def calibrate(game, *a, **k):
        events.append("calibrate")
        game.begin_calibration(0.0)
        game.finish_calibration(True, 0.0)
        return True

    rounds = iter(["pause", "pause", "win"])

    class Runner:
        def __init__(self, game, *a, **k) -> None:
            self.game = game

        def dispatch(self, intents) -> None: ...

        def run(self, max_s=None) -> None:
            what = next(rounds)
            events.append(f"round:{what}")
            if what == "pause":
                self.game._pause(1.0)
            else:
                self.game.phase = Phase.WIN_HUMAN
                self.game.outcome = Outcome.HUMAN_WIN

    monkeypatch.setattr(app, "_connect_live_robot", connect)
    monkeypatch.setattr(app, "calibrate_with_retries", calibrate)
    monkeypatch.setattr(app, "RoundRunner", Runner)
    code = app.run_device_mode(
        "live",
        GameConfig.for_difficulty(2),
        seed=1,
        voice=False,
        model_path=app.Path("face.task"),
        allow_model_download=False,
        live_ack=True,
    )
    assert code == 0
    assert events == [
        "camera_open",
        "wake",  # servos connected once
        "calibrate",
        "round:pause",
        "calibrate",  # resumed without disconnecting
        "round:pause",
        "calibrate",
        "round:win",
        "robot_close",  # only after the game is over
        "park",
        "camera_close",
    ]
