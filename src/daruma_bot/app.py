"""Device-backed modes: ``vision`` (camera + face/voice, virtual motion) and ``live``.

``vision`` never constructs a servo driver, so the legs cannot move.
``live`` connects the servo driver only after an operator types ARM on a TTY,
and is unvalidated on hardware (see docs/SAFETY.md and docs/DEVELOPMENT_STATUS.md).
"""

from __future__ import annotations

import logging
import random
import re
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .clock import MonotonicClock
from .config import GameConfig
from .effects import EffectSink, PalmimoEffectSink
from .game import Game, Outcome, Phase
from .robot_adapter import FakeRobot, PalmimoRobot, RobotPort
from .runtime import RoundRunner
from .vision import (
    Calibrator,
    CameraEyeSource,
    EyeClassifier,
    MediaPipeFaceMeasurer,
    ensure_model,
)

if TYPE_CHECKING:
    from palmimo_sdk import Palmimo

log = logging.getLogger(__name__)

LIVE_ARM_WORD = "ARM"
REQUIRED_STOP_API = ("cancel", "cancel_checkpoint", "raise_if_cancelled", "stop", "step", "forward")


def verify_stop_capability(robot: object) -> list[str]:
    """Return missing SDK stop/motion APIs (empty when all verified names exist)."""
    return [name for name in REQUIRED_STOP_API if not callable(getattr(robot, name, None))]


def calibrate(
    game: Game,
    source: CameraEyeSource,
    effects: EffectSink,
    clock: MonotonicClock,
    *,
    instruction_s: float = 2.5,
    sample_s: float = 2.5,
) -> bool:
    """Collect open/closed samples with motors disabled and install the classifier."""
    calibrator = Calibrator()
    now = clock.now()
    for intent in game.begin_calibration(now):
        effects.play(getattr(intent, "name", ""))
    log.info("event=calibration_step step=open instruction='look at the robot with eyes open'")
    for phase, effect in (("open", None), ("closed", "calibrate_close")):
        if effect:
            effects.play(effect)
            log.info("event=calibration_step step=closed instruction='close both eyes'")
        clock.sleep(instruction_s)
        source.take_measurement()  # drop anything captured during the instruction
        end = clock.now() + sample_s
        while clock.now() < end:
            m = source.take_measurement()
            if m is not None:
                calibrator.add(phase, m)
            clock.sleep(0.01)
    result = calibrator.result()
    for intent in game.finish_calibration(result.ok, clock.now(), result.reason):
        effects.play(getattr(intent, "name", ""))
    if result.ok and result.calibration is not None:
        source.classifier = EyeClassifier(result.calibration)
        effects.play("calibration_ok")
    log.info("event=calibration_result ok=%s reason=%s", result.ok, result.reason)
    return result.ok


def _interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def open_display() -> Any | None:
    from palmimo_sdk import FaceDisplay

    display = FaceDisplay()
    try:
        display.connect()
        return display
    except Exception:
        log.warning("event=display_unavailable", exc_info=True)
        return None


TTS_ENGINES = ("local", "openai")
_KEY_PATTERN = re.compile(r"sk-[A-Za-z0-9_\-*.]+")


def redact(text: str) -> str:
    """Remove anything that looks like an OpenAI key from a log message."""
    return _KEY_PATTERN.sub("sk-[redacted]", text)


def _make_engine(name: str) -> Any:
    """Build the SDK TTS engine. ``openai`` sends only the fixed game lines, never player data."""
    from palmimo_sdk import OpenAiEngine, PiperEngine

    if name == "openai":
        return OpenAiEngine()
    return PiperEngine()


def open_speaker(enabled: bool, tts: str = "local") -> Any | None:
    """Open the SDK speaker with the chosen TTS engine.

    ``openai`` needs ``OPENAI_API_KEY`` (SDK ``OpenAiEngine.preflight`` checks it) and
    network access; if it cannot be opened, the local Piper voice is tried instead.
    Returns ``None`` when no voice is available (effects then degrade to logs).
    """
    if not enabled:
        return None
    if tts not in TTS_ENGINES:
        raise ValueError(f"unknown tts engine: {tts}")
    from palmimo_sdk import Speaker, SpeakerConfig

    for name in (tts, "local") if tts != "local" else ("local",):
        speaker = Speaker(SpeakerConfig(lang="ja"), engine=_make_engine(name))
        try:
            speaker.open()
            log.info("event=speaker_ready tts=%s", name)
            return speaker
        except Exception as exc:  # noqa: BLE001 - any voice failure degrades to the next engine / logs
            # SDK HTTP errors carry the API response body, which can echo a masked key: redact it.
            log.warning("event=speaker_unavailable tts=%s error=%s: %s", name, type(exc).__name__, redact(str(exc)))
    return None


def _connect_live_robot(max_burst_s: float) -> tuple[Palmimo, PalmimoRobot]:
    from palmimo_sdk import DynamixelDriver, Palmimo

    robot = Palmimo(driver=DynamixelDriver())
    missing = verify_stop_capability(robot)
    if missing:
        raise RuntimeError(f"SDK stop capability not verified; missing: {missing}")
    log.warning("event=servo_connect note='wake glide: the robot stands up to neutral'")
    robot.connect()
    return robot, PalmimoRobot(robot, max_burst_s=max_burst_s)


def run_device_mode(
    mode: str,
    config: GameConfig,
    *,
    seed: int,
    voice: bool,
    tts: str = "local",
    model_path: Path,
    allow_model_download: bool,
) -> int:
    """Run ``vision`` or ``live`` mode. Returns a process exit code."""
    from palmimo_sdk import HeadCamera, HeadCameraConfig, shutdown

    live = mode == "live"
    if live and not _interactive():
        log.error("event=live_refused reason='live mode needs an operator at a TTY to type ARM'")
        return 2

    clock = MonotonicClock()
    stop = shutdown.StopRequest()
    palmimo: Palmimo | None = None
    robot: RobotPort | None = None
    exit_code = 0
    with ExitStack() as stack:
        try:
            model = ensure_model(model_path, allow_download=allow_model_download)
            measurer = MediaPipeFaceMeasurer(model)
            stack.callback(measurer.close)
            camera = HeadCamera(HeadCameraConfig(proc_width=640, proc_height=480))
            stack.callback(camera.close)
            display = open_display()
            if display is not None:
                stack.callback(display.disconnect)
            speaker = open_speaker(voice, tts)
            if speaker is not None:
                stack.callback(speaker.close)
            effects = PalmimoEffectSink(display, speaker, random.Random(seed))
            stack.callback(effects.close)
            source = CameraEyeSource(camera, measurer)
            source.start()
            stop_requested: Callable[[], bool] = stack.enter_context(shutdown.stop_flag_on_signals(stop))

            game = Game(config)
            effects.play("greet")
            clock.sleep(3.0)
            while not stop_requested():
                if not calibrate(game, source, effects, clock):
                    if _interactive() and _ask("Calibration failed. Type RETRY to try again: ") == "RETRY":
                        continue
                    exit_code = 3
                    break
                if live:
                    if _ask(f"Area checked, second operator ready? Type {LIVE_ARM_WORD} to connect servos: ") != (
                        LIVE_ARM_WORD
                    ):
                        log.info("event=live_not_armed")
                        break
                    if palmimo is None:
                        palmimo, live_robot = _connect_live_robot(config.safety.max_burst_s)
                        robot = live_robot
                elif robot is None:
                    log.info("event=vision_mode note='servos are never connected; motion is virtual'")
                    robot = FakeRobot(clock)
                game.arm(clock.now())
                runner = RoundRunner(game, source, robot, effects, clock, stop_requested=stop_requested)
                runner.dispatch(game.start_round(clock.now()))
                runner.run(max_s=config.round_timeout_s + 30.0)
                _report(game)
                if not _interactive() or stop_requested():
                    break
                if game.phase is Phase.PAUSED:
                    if _ask("Round paused. Type RESUME to recalibrate and continue: ") != "RESUME":
                        break
                    continue
                if _ask("Type AGAIN for a new round (anything else quits): ") != "AGAIN":
                    break
                game.reset(clock.now())
        except Exception:
            log.exception("event=fatal_error")
            exit_code = 1
        finally:
            if robot is not None:
                robot.request_stop("shutdown")
                time.sleep(0.6)
                robot.close()
            if palmimo is not None:
                shutdown.park(palmimo)
    return exit_code


def _report(game: Game) -> None:
    outcome = game.outcome or Outcome.ABORTED
    log.info(
        "event=round_summary outcome=%s reason=%s catches=%d progress=%d episodes=%d",
        outcome,
        game.outcome_reason,
        game.catches,
        game.progress,
        game.episodes_started,
    )
