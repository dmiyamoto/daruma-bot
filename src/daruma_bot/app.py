"""Device-backed modes: ``vision`` (camera + face/voice, virtual motion) and ``live``.

``vision`` never constructs a servo driver, so the legs cannot move.
``live`` requires explicit safety acknowledgement and a supervised CLI or Portal launch,
and is unvalidated on hardware (see docs/SAFETY.md and docs/DEVELOPMENT_STATUS.md).
"""

from __future__ import annotations

import logging
import os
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
from .observation import EyeState
from .robot_adapter import FakeRobot, PalmimoRobot, RobotPort
from .runtime import RoundRunner
from .vision import (
    DEFAULT_HAND_MODEL_PATH,
    HAND_MODEL_SHA256,
    HAND_MODEL_URL,
    CameraEyeSource,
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


CAMERA_CONFIG = {"proc_width": 640, "proc_height": 480}


def wait_for_camera(source: CameraEyeSource, clock: MonotonicClock, timeout_s: float = 15.0) -> bool:
    """Wait for the first analysed frame; log clearly when the head camera never delivers."""
    deadline = clock.now() + timeout_s
    while clock.now() < deadline:
        if source.frames > 0:
            last = source.last
            log.info(
                "event=camera_ready first_frame_faces=%s inference_ms=%.0f",
                last.face_count if last else "na",
                last.inference_ms if last else 0.0,
            )
            return True
        clock.sleep(0.05)
    log.error(
        "event=camera_no_frames timeout_s=%.0f hint='check the head camera cable, that no other app holds the "
        "camera, and that the app has the camera device in Portal'",
        timeout_s,
    )
    return False


class StatusLoggingSource:
    """Wraps the camera source and logs one numeric eye-status line per interval (no image data)."""

    def __init__(self, source: CameraEyeSource, clock: MonotonicClock, interval_s: float = 1.0) -> None:
        self.source = source
        self.clock = clock
        self.interval_s = interval_s
        self._next = clock.now() + interval_s
        self._counts: dict[str, int] = {}
        self._last_reason = ""
        self._max_age_ms = 0.0

    def poll(self, now: float) -> list:
        """Forward observations, accumulating per-interval statistics."""
        out = self.source.poll(now)
        for obs in out:
            self._counts[str(obs.state)] = self._counts.get(str(obs.state), 0) + 1
            self._max_age_ms = max(self._max_age_ms, (now - obs.captured_at) * 1000.0)
            if obs.reason:
                self._last_reason = obs.reason
        if now >= self._next:
            frames, infer_ms = self.source.take_stats()
            last = self.source.last
            log.info(
                "event=eye_status fps=%.1f infer_ms=%.0f max_age_ms=%.0f states=%s last_reason=%s faces=%s "
                "ear_r=%s ear_l=%s eye_span_px=%s hands=%s cover=%s cover_reason=%s",
                frames / self.interval_s,
                infer_ms,
                self._max_age_ms,
                ",".join(f"{k}:{v}" for k, v in sorted(self._counts.items())) or "none",
                self._last_reason or "-",
                last.face_count if last else "na",
                f"{last.right_ear:.3f}" if last and last.right_ear is not None else "na",
                f"{last.left_ear:.3f}" if last and last.left_ear is not None else "na",
                f"{last.eye_span_px:.0f}" if last else "na",
                last.hand_count if last else "na",
                last.cover_state if last else "na",
                last.cover_reason if last else "na",
            )
            self._counts.clear()
            self._last_reason = ""
            self._max_age_ms = 0.0
            self._next = now + self.interval_s
        return out


def calibrate(
    game: Game,
    source: CameraEyeSource,
    effects: EffectSink,
    clock: MonotonicClock,
    *,
    instruction_s: float = 4.0,
    sample_s: float = 3.0,
    stop_requested: Callable[[], bool] = lambda: False,
) -> bool:
    """Validate fresh uncovered-face observations before arming the game."""
    # Hand-cover mode calibrates a clearly visible, uncovered player only.
    # Covering during the live round is checked against fresh hand landmarks.
    for intent in game.begin_calibration(clock.now()):
        effects.play(getattr(intent, "name", ""))
    log.info("event=calibration_step step=uncovered instruction='look at robot with hands away from eyes'")
    deadline = clock.now() + instruction_s
    while clock.now() < deadline:
        if stop_requested():
            return False
        clock.sleep(0.05)
    source.take_measurement()
    valid = total = 0
    end = clock.now() + sample_s
    while clock.now() < end:
        if stop_requested():
            return False
        m = source.take_measurement()
        if m is not None:
            total += 1
            if (
                m.cover_state is EyeState.OPEN
                and m.face_count == 1
                and m.error is None
                and 0 <= clock.now() - m.captured_at <= game.config.safety.max_frame_age_s
            ):
                valid += 1
        clock.sleep(0.01)
    ok = valid >= 5 and valid / max(total, 1) >= 0.6
    reason = "ok" if ok else "uncovered_face_not_reliably_detected"
    for intent in game.finish_calibration(ok, clock.now(), reason):
        effects.play(getattr(intent, "name", ""))
    if ok:
        effects.play("calibration_ok")
    log.info("event=calibration_result ok=%s reason=%s valid=%d total=%d", ok, reason, valid, total)
    return ok


def calibrate_with_retries(
    game: Game,
    source: CameraEyeSource,
    effects: EffectSink,
    clock: MonotonicClock,
    attempts: int = 3,
    stop_requested: Callable[[], bool] = lambda: False,
) -> bool:
    """Calibrate up to *attempts* times (no motion is involved, so retrying is safe)."""
    for attempt in range(1, attempts + 1):
        log.info("event=calibration_attempt attempt=%d of=%d", attempt, attempts)
        if stop_requested():
            return False
        if calibrate(game, source, effects, clock, stop_requested=stop_requested):
            return True
        if stop_requested():
            return False
        clock.sleep(2.0)
    return False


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


def _connect_live_robot(max_burst_s: float, gait: str) -> tuple[Palmimo, PalmimoRobot]:
    from palmimo_sdk import DynamixelDriver, Palmimo

    robot = Palmimo(driver=DynamixelDriver())
    missing = verify_stop_capability(robot)
    if missing:
        raise RuntimeError(f"SDK stop capability not verified; missing: {missing}")
    log.warning("event=servo_connect note='wake glide: the robot stands up to neutral'")
    robot.connect()
    log.info("event=servo_connected gait=%s", gait)
    return robot, PalmimoRobot(robot, max_burst_s=max_burst_s, motion=gait)


def run_device_mode(
    mode: str,
    config: GameConfig,
    *,
    seed: int,
    voice: bool,
    tts: str = "local",
    model_path: Path,
    allow_model_download: bool,
    gait: str = "forward",
    live_ack: bool = False,
) -> int:
    """Run ``vision`` or ``live`` mode. Returns a process exit code."""
    from palmimo_sdk import HeadCamera, HeadCameraConfig, shutdown

    live = mode == "live"
    portal_live = live and bool(os.environ.get("PALMIMO_APP_ID")) and not _interactive()
    if live and (not live_ack or (not _interactive() and not portal_live)):
        log.error("event=live_refused reason='explicit safety acknowledgement and Portal or TTY required'")
        return 2

    clock = MonotonicClock()
    stop = shutdown.StopRequest()
    palmimo: Palmimo | None = None
    robot: RobotPort | None = None
    exit_code = 0
    with ExitStack() as stack:
        try:
            model = ensure_model(model_path, allow_download=allow_model_download)
            hand_model = ensure_model(
                DEFAULT_HAND_MODEL_PATH,
                allow_download=allow_model_download,
                url=HAND_MODEL_URL,
                sha256=HAND_MODEL_SHA256,
            )
            measurer = MediaPipeFaceMeasurer(model, hand_model_path=hand_model)
            stack.callback(measurer.close)
            camera = HeadCamera(HeadCameraConfig(**CAMERA_CONFIG))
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
            if not wait_for_camera(source, clock):
                effects.play("calibration_failed")
                return 4
            status_source = StatusLoggingSource(source, clock)

            game = Game(config)
            effects.play("greet")
            clock.sleep(3.0)
            while not stop_requested():
                if not calibrate_with_retries(game, source, effects, clock, stop_requested=stop_requested):
                    if _interactive() and _ask("Calibration failed. Type RETRY to try again: ") == "RETRY":
                        continue
                    exit_code = 3
                    break
                if live:
                    if portal_live:
                        log.warning(
                            "event=portal_arm_countdown seconds=5 "
                            "note='supervised area only; use Portal Stop to cancel'"
                        )
                        deadline = clock.now() + 5.0
                        while clock.now() < deadline and not stop_requested():
                            clock.sleep(0.05)
                    elif (
                        _ask(f"Area checked, second operator ready? Type {LIVE_ARM_WORD} to connect servos: ")
                        != LIVE_ARM_WORD
                    ):
                        log.info("event=live_not_armed")
                        break
                    if stop_requested():
                        break
                    if palmimo is None:
                        palmimo, live_robot = _connect_live_robot(config.safety.max_burst_s, gait)
                        robot = live_robot
                elif robot is None:
                    log.info("event=vision_mode note='servos are never connected; motion is virtual'")
                    robot = FakeRobot(clock)
                game.arm(clock.now())
                runner = RoundRunner(game, status_source, robot, effects, clock, stop_requested=stop_requested)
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


def run_camera_check(*, model_path: Path, allow_model_download: bool, seconds: float = 60.0) -> int:
    """Log real camera hand-cover states once per second; no motors or display."""
    from palmimo_sdk import HeadCamera, HeadCameraConfig, shutdown

    clock = MonotonicClock()
    stop = shutdown.StopRequest()
    with ExitStack() as stack:
        model = ensure_model(model_path, allow_download=allow_model_download)
        hand_model = ensure_model(
            DEFAULT_HAND_MODEL_PATH, allow_download=allow_model_download, url=HAND_MODEL_URL, sha256=HAND_MODEL_SHA256
        )
        measurer = MediaPipeFaceMeasurer(model, hand_model_path=hand_model)
        stack.callback(measurer.close)
        camera = HeadCamera(HeadCameraConfig(**CAMERA_CONFIG))
        stack.callback(camera.close)
        source = CameraEyeSource(camera, measurer)
        source.start()
        stop_requested = stack.enter_context(shutdown.stop_flag_on_signals(stop))
        if not wait_for_camera(source, clock):
            return 4
        log.info(
            "event=camera_check seconds=%.0f instruction='cover both eyes with hands then uncover; "
            "watch cover and cover_reason'",
            seconds,
        )
        status = StatusLoggingSource(source, clock)
        end = clock.now() + seconds
        while clock.now() < end and not stop_requested():
            status.poll(clock.now())
            clock.sleep(0.02)
    return 0
