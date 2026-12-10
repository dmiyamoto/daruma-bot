"""Face expressions and Japanese voice lines.

Effects are fire-and-forget. The SDK sink runs on its own worker thread with a
small bounded queue, so a slow display, TTS model or speaker can never delay a
stop: stops go to the motor thread, effects only ever go here.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import random
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from palmimo_sdk import FaceDisplay, Speaker

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EffectSpec:
    """Expression (firmware name, verified in SDK_VERIFICATION.md) and line variants."""

    expression: str | None
    lines: tuple[str, ...] = ()
    hold_ms: int = 0


EFFECTS: dict[str, EffectSpec] = {
    "greet": EffectSpec("SMILE", ("ぼくがゴールする前に、動いているところを見つけてね！",)),
    "calibrate_open": EffectSpec("IDEA", ("手を目から離して、こっちを見てね。",)),
    "calibrate_close": EffectSpec("THINKING", ("両目を手で隠してね。",)),
    "calibration_ok": EffectSpec("HAPPY", ("準備できたよ！",)),
    "calibration_failed": EffectSpec("SAD", ("うまく目が見えなかったよ。明るさや位置を確かめてね。",)),
    "start": EffectSpec("SMILE", ("よーい、スタート！両目を手で隠したら、こっそり近づくよ。",)),
    "sneak": EffectSpec("THINKING"),
    "caught": EffectSpec("SURPRISED", ("えっ、見てたの！？", "うわっ、バレちゃった！", "ひえっ、見つかった！")),
    "progress": EffectSpec("SMILE", ("しめしめ…", "ふふふ、ちょっと進んだよ。", "まだ気づいてないね…")),
    "human_win": EffectSpec("SAD", ("まいった！きみの勝ちだよ。",)),
    "timeout": EffectSpec("SAD", ("時間切れ！きみの勝ちだよ。",)),
    "robot_win": EffectSpec("HAPPY", ("ゴール！ぼくの勝ちだよ！",)),
    "paused": EffectSpec("THINKING", ("顔がよく見えないよ。いったん止まるね。",)),
    "aborted": EffectSpec("SAD", ("安全のため、ここで止まるね。",)),
    "wake_failed": EffectSpec(
        "SAD", ("頭が引っかかって起き上がれないよ。手で頭を持ち上げてから、もう一度起動してね。",)
    ),
    "servo_failed": EffectSpec("SAD", ("モーターにつながらないよ。ログを確かめてね。",)),
    "find_face": EffectSpec("IDEA", ("ぼくの前に来て、顔を見せてね。",)),
}


class EffectSink(Protocol):
    """Consumer of effect names. Must never block the caller."""

    def play(self, name: str) -> None:
        """Queue an effect by name."""
        ...

    def close(self) -> None:
        """Release resources."""
        ...


def resolve(name: str, rng: random.Random) -> tuple[str | None, str | None, int]:
    """Pick the expression and a seeded line variant for *name*."""
    spec = EFFECTS.get(name)
    if spec is None:
        return None, None, 0
    line = rng.choice(spec.lines) if spec.lines else None
    return spec.expression, line, spec.hold_ms


class LogEffectSink:
    """Deterministic sink that only records and logs (simulation, tests, fallback)."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self.rng = rng or random.Random(0)
        self.played: list[tuple[str, str | None, str | None]] = []

    def play(self, name: str) -> None:
        """Record the effect."""
        expression, line, _ = resolve(name, self.rng)
        self.played.append((name, expression, line))
        log.info("event=effect name=%s expression=%s line=%s", name, expression, line or "")

    def close(self) -> None:
        """Nothing to release."""


class PalmimoEffectSink:
    """Worker-thread sink using the SDK ``FaceDisplay`` and optional ``Speaker``.

    Args:
        display: Connected face display, or ``None``.
        speaker: Opened speaker, or ``None`` (voice disabled or unavailable).
        rng: Seeded RNG for line variants.
        max_queue: Queue bound; when full the oldest pending effect is dropped.
    """

    def __init__(
        self,
        display: FaceDisplay | None,
        speaker: Speaker | None,
        rng: random.Random | None = None,
        max_queue: int = 4,
    ) -> None:
        self._display = display
        self._speaker = speaker
        self._rng = rng or random.Random(0)
        self._queue: queue.Queue[str | None] = queue.Queue(maxsize=max_queue)
        self.dropped = 0
        self._outstanding = 0
        self._cond = threading.Condition()
        self._last_speech: Any = None
        self._thread = threading.Thread(target=self._loop, name="daruma-effects", daemon=True)
        self._thread.start()

    def play(self, name: str) -> None:
        """Queue without blocking; drop the oldest entry when full."""
        with self._cond:
            self._outstanding += 1
        while True:
            try:
                self._queue.put_nowait(name)
                return
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    self.dropped += 1
                    self._done_one()
                except queue.Empty:
                    pass

    def _done_one(self) -> None:
        with self._cond:
            self._outstanding -= 1
            self._cond.notify_all()

    def wait_idle(self, timeout: float) -> bool:
        """Wait until queued effects were shown and the last line finished speaking.

        Returns:
            True if everything finished within *timeout*.
        """
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._outstanding > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
        handle = self._last_speech
        if handle is not None:
            handle.join(max(0.0, deadline - time.monotonic()))
        return time.monotonic() < deadline

    def close(self, timeout: float = 1.0) -> None:
        """Stop the worker (pending effects may be discarded)."""
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(None)
        self._thread.join(timeout)

    def _loop(self) -> None:
        while True:
            name = self._queue.get()
            if name is None:
                return
            try:
                self._show(name)
            finally:
                self._done_one()

    def _show(self, name: str) -> None:
        expression, line, hold_ms = resolve(name, self._rng)
        log.debug("event=effect_device name=%s expression=%s", name, expression)
        if expression and self._display is not None:
            try:
                self._display.set_expression(expression, hold_ms)
            except Exception:
                log.warning("event=expression_failed name=%s", name, exc_info=True)
        if line and self._speaker is not None:
            try:
                self._last_speech = self._speaker.say(line, lang="ja")
            except Exception:
                log.warning("event=speech_failed name=%s", name, exc_info=True)


class TeeEffectSink:
    """Forwards every effect to several sinks (e.g. the log and the face display)."""

    def __init__(self, *sinks: EffectSink) -> None:
        self.sinks = sinks

    def play(self, name: str) -> None:
        """Forward to every sink."""
        for sink in self.sinks:
            sink.play(name)

    def close(self) -> None:
        """Close every sink."""
        for sink in self.sinks:
            sink.close()
