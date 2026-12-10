"""Robot ports: a deterministic fake and a guarded Palmimo SDK adapter.

The SDK adapter uses only public ``palmimo_sdk`` calls verified in
docs/SDK_VERIFICATION.md:

* ``Palmimo.forward()`` / ``Palmimo.stop()`` only set the engine motion; frames
  reach the servos only through ``Palmimo.step()``.
* ``Palmimo.cancel()`` is the single facade method documented as safe from
  another thread; ``cancel_checkpoint()`` / ``raise_if_cancelled()`` let a
  hand-rolled ``step()`` loop observe it.
* After a stop, IDLE frames must be streamed so the legs settle on a stance
  (same pattern as ``palmimo_sdk.agent.tools._run_motion``).

A stop acknowledgement here means "IDLE was commanded and settle frames were
streamed". It is NOT a measured physical stop.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from .clock import Clock
from .game import RobotState, RobotStatus

if TYPE_CHECKING:
    from palmimo_sdk import Palmimo

log = logging.getLogger(__name__)


class RobotPort(Protocol):
    """Application interface for bounded motion (not an SDK API)."""

    def start_move(self, duration_s: float) -> None:
        """Begin one bounded burst. Non-blocking. Must not overlap another burst."""
        ...

    def request_stop(self, reason: str) -> None:
        """Revoke motion immediately. Non-blocking and idempotent."""
        ...

    def poll(self) -> RobotStatus:
        """Return the current motion state."""
        ...

    def close(self) -> None:
        """Stop and release resources (best effort)."""
        ...


class FakeRobot:
    """Virtual-time robot for simulation and tests. Never touches hardware.

    Args:
        clock: Clock shared with the game.
        stop_latency_s: Virtual time from stop request to IDLE.
        fail_stop: Never acknowledge stops (simulates a stop failure).
        fault_on_move: Report FAULT when a move starts.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        stop_latency_s: float = 0.05,
        fail_stop: bool = False,
        fault_on_move: bool = False,
    ) -> None:
        self.clock = clock
        self.stop_latency_s = stop_latency_s
        self.fail_stop = fail_stop
        self.fault_on_move = fault_on_move
        self.state = RobotState.IDLE
        self.fault: str | None = None
        self.moves: list[tuple[float, float]] = []
        self.stop_requests: list[tuple[float, str]] = []
        self.overlap_attempts = 0
        self.virtual_travel_s = 0.0
        self._move_end: float | None = None
        self._move_start: float | None = None
        self._idle_at: float | None = None

    def start_move(self, duration_s: float) -> None:
        """Start a virtual burst."""
        now = self.clock.now()
        if self.state is not RobotState.IDLE:
            self.overlap_attempts += 1
            self.state = RobotState.FAULT
            self.fault = "overlapping_move"
            return
        if self.fault_on_move:
            self.state = RobotState.FAULT
            self.fault = "injected_fault"
            return
        self.moves.append((now, duration_s))
        self.state = RobotState.MOVING
        self._move_start = now
        self._move_end = now + duration_s

    def request_stop(self, reason: str) -> None:
        """Stop; IDLE after ``stop_latency_s`` unless ``fail_stop``."""
        now = self.clock.now()
        self.stop_requests.append((now, reason))
        if self.state is RobotState.MOVING:
            self._account_travel(now)
            self.state = RobotState.STOPPING
            self._idle_at = None if self.fail_stop else now + self.stop_latency_s

    def _account_travel(self, until: float) -> None:
        if self._move_start is not None:
            end = min(until, self._move_end if self._move_end is not None else until)
            self.virtual_travel_s += max(0.0, end - self._move_start)
            self._move_start = None

    def poll(self) -> RobotStatus:
        """Advance the virtual state machine to the clock's time."""
        now = self.clock.now()
        if self.state is RobotState.MOVING and self._move_end is not None and now >= self._move_end:
            # Adapter-side hard bound: the burst ends even without a stop request.
            self._account_travel(self._move_end)
            self.state = RobotState.STOPPING
            self._idle_at = None if self.fail_stop else self._move_end + self.stop_latency_s
        if self.state is RobotState.STOPPING and self._idle_at is not None and now >= self._idle_at:
            self.state = RobotState.IDLE
            self._idle_at = None
        return RobotStatus(self.state, self.fault)

    def close(self) -> None:
        """Request stop."""
        self.request_stop("close")


class PalmimoRobot:
    """Guarded adapter driving ``Palmimo`` from one dedicated motor thread.

    Every facade call except ``cancel()`` happens on the motor thread, matching
    the SDK's single-caller-thread contract. Bursts are bounded by frame count
    and by ``max_burst_s`` independent of the game, and checked for stop on
    every frame.

    Args:
        robot: A ``Palmimo`` facade. It must already be connected when a driver is attached.
        max_burst_s: Hard upper bound for a single burst, independent of callers.
        settle_s: IDLE frames streamed after every burst so legs settle on a stance.
        allow_compute_only: Permit a facade without a driver (SDK dry-run tests).
        motion: SDK gait used for sneaking ("creep" by default: one leg at a time, the most stable).
    """

    def __init__(
        self,
        robot: Palmimo,
        *,
        max_burst_s: float,
        settle_s: float = 0.5,
        allow_compute_only: bool = False,
        motion: str = "creep",
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if robot.driver is None and not allow_compute_only:
            raise RuntimeError("PalmimoRobot requires a servo driver; compute-only use must be explicit")
        if motion not in ("forward", "creep"):
            raise ValueError("only the SDK's existing forward/creep gaits are allowed")
        self._robot = robot
        self._max_burst_s = max_burst_s
        self._settle_s = settle_s
        self._motion = motion
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop_flag = threading.Event()
        self._closing = threading.Event()
        self._state = RobotState.IDLE
        self._fault: str | None = None
        self._pending: float | None = None
        self.last_stop_request_at: float | None = None
        self.last_idle_at: float | None = None
        self.frames_streamed = 0
        self._thread = threading.Thread(target=self._loop, name="daruma-motor", daemon=True)
        self._thread.start()

    # -- caller side (game thread) -------------------------------------------
    def start_move(self, duration_s: float) -> None:
        """Queue exactly one burst; refuses overlap by faulting."""
        with self._lock:
            if self._state is not RobotState.IDLE or self._pending is not None:
                self._state = RobotState.FAULT
                self._fault = "overlapping_move"
                self._stop_flag.set()
                self._robot.cancel()
                return
            self._stop_flag.clear()
            self._pending = min(duration_s, self._max_burst_s)
            self._state = RobotState.MOVING
        self._wake.set()

    def request_stop(self, reason: str) -> None:
        """Set the stop flag and cancel the SDK loop. Thread-safe, never blocks on I/O."""
        self._stop_flag.set()
        self._robot.cancel()
        with self._lock:
            self.last_stop_request_at = self._monotonic()
            self._pending = None if self._state is RobotState.MOVING else self._pending
            if self._state is RobotState.MOVING:
                self._state = RobotState.STOPPING
        log.info("event=robot_stop_requested reason=%s", reason)

    def poll(self) -> RobotStatus:
        """Return the motion state."""
        with self._lock:
            return RobotStatus(self._state, self._fault)

    def close(self, timeout: float = 3.0) -> None:
        """Stop the motor thread (does not disconnect the facade)."""
        self.request_stop("close")
        self._closing.set()
        self._wake.set()
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.error("event=motor_thread_join_timeout")

    # -- motor thread ---------------------------------------------------------
    def _loop(self) -> None:
        while not self._closing.is_set():
            self._wake.wait(0.05)
            self._wake.clear()
            with self._lock:
                duration = self._pending
                self._pending = None
                if duration is None and self._state is RobotState.STOPPING:
                    # Stop arrived before the burst was picked up: nothing moved.
                    self._state = RobotState.IDLE
                    self.last_idle_at = self._monotonic()
            if duration is None:
                continue
            self._run_burst(duration)

    def _run_burst(self, duration: float) -> None:
        from palmimo_sdk import MotionCancelled

        robot = self._robot
        dt = 1.0 / robot.fps
        frames = max(1, min(round(duration * robot.fps), round(self._max_burst_s * robot.fps)))
        failed = False
        initial_frames = self.frames_streamed
        try:
            checkpoint = robot.cancel_checkpoint()
            if not self._stop_flag.is_set():
                getattr(robot, self._motion)()
                log.info("event=motor_burst_started gait=%s duration_s=%.3f frames=%d", self._motion, duration, frames)
                start = time.perf_counter()
                for i in range(frames):
                    if self._stop_flag.is_set():
                        break
                    robot.raise_if_cancelled(checkpoint)
                    robot.step()
                    self.frames_streamed += 1
                    remaining = start + (i + 1) * dt - time.perf_counter()
                    if remaining > 0 and self._stop_flag.wait(remaining):
                        break
        except MotionCancelled:
            pass
        except Exception as exc:
            failed = True
            self._set_fault(f"motion_error:{type(exc).__name__}")
            log.exception("event=motion_error")
        finally:
            try:
                robot.stop()
            except Exception:
                failed = True
                self._set_fault("stop_error")
                log.exception("event=stop_error")
        log.info(
            "event=motor_burst_finished gait=%s step_calls=%d fault=%s",
            self._motion,
            self.frames_streamed - initial_frames,
            failed,
        )
        with self._lock:
            if self._state is RobotState.MOVING:
                self._state = RobotState.STOPPING
        if failed:
            # A bus that just failed should not be pushed with more frames.
            return
        try:
            self._settle()
        except Exception as exc:
            self._set_fault(f"settle_error:{type(exc).__name__}")
            log.exception("event=settle_error")
            return
        with self._lock:
            if self._state is not RobotState.FAULT:
                self._state = RobotState.IDLE
                self.last_idle_at = self._monotonic()

    def _settle(self) -> None:
        robot = self._robot
        dt = 1.0 / robot.fps
        frames = round(self._settle_s * robot.fps)
        start = time.perf_counter()
        for i in range(frames):
            robot.step()
            remaining = start + (i + 1) * dt - time.perf_counter()
            if remaining > 0:
                time.sleep(remaining)

    def _set_fault(self, reason: str) -> None:
        with self._lock:
            self._state = RobotState.FAULT
            self._fault = reason
