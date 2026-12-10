"""Robot ports. The Palmimo adapter is exercised with a compute-only facade
(no driver): the SDK's documented dry-run, which sends nothing to hardware."""

from __future__ import annotations

import time

import pytest
from palmimo_sdk import SAFE_MAX_TICK, SAFE_MIN_TICK, Palmimo

from daruma_bot.app import verify_stop_capability
from daruma_bot.clock import VirtualClock
from daruma_bot.game import RobotState
from daruma_bot.robot_adapter import FakeRobot, PalmimoRobot


def wait_for(pred, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def dry_run():
    frames: list[dict[str, int]] = []
    robot = Palmimo(on_step=frames.append)
    assert robot.driver is None  # compute-only: no hardware
    adapter = PalmimoRobot(robot, max_burst_s=0.25, settle_s=0.1, allow_compute_only=True)
    yield adapter, frames
    adapter.close()


def test_requires_driver_unless_explicit_dry_run() -> None:
    with pytest.raises(RuntimeError):
        PalmimoRobot(Palmimo(), max_burst_s=0.25)


def test_rejects_unknown_gait() -> None:
    with pytest.raises(ValueError):
        PalmimoRobot(Palmimo(), max_burst_s=0.25, allow_compute_only=True, motion="dance")


def test_sdk_exposes_verified_stop_api() -> None:
    assert verify_stop_capability(Palmimo()) == []


def test_burst_is_bounded_and_positions_in_safe_range(dry_run) -> None:
    adapter, frames = dry_run
    adapter.start_move(10.0)  # caller asks for too much; adapter caps at max_burst_s
    assert adapter.poll().state is RobotState.MOVING
    assert wait_for(lambda: adapter.poll().state is RobotState.IDLE)
    assert adapter.frames_streamed <= round(0.25 * 60)
    assert frames, "dry-run produced no frames"
    for pos in frames:
        assert all(SAFE_MIN_TICK <= v <= SAFE_MAX_TICK for v in pos.values())


def test_stop_interrupts_burst_quickly(dry_run) -> None:
    adapter, _ = dry_run
    adapter.start_move(0.25)
    assert wait_for(lambda: adapter.frames_streamed >= 2)
    t0 = time.monotonic()
    adapter.request_stop("test")
    streamed = adapter.frames_streamed
    assert adapter.poll().state in (RobotState.STOPPING, RobotState.IDLE)
    assert wait_for(lambda: adapter.poll().state is RobotState.IDLE)
    # At most one more motion frame after the stop flag (bounded by one frame period).
    assert adapter.frames_streamed - streamed <= 1
    assert time.monotonic() - t0 < 1.0


def test_stop_before_pickup_moves_nothing(dry_run) -> None:
    adapter, _ = dry_run
    adapter.start_move(0.25)
    adapter.request_stop("immediate")
    assert wait_for(lambda: adapter.poll().state is RobotState.IDLE)
    assert adapter.frames_streamed == 0


def test_overlapping_move_faults(dry_run) -> None:
    adapter, _ = dry_run
    adapter.start_move(0.25)
    adapter.start_move(0.25)
    assert adapter.poll().state is RobotState.FAULT


def test_fake_robot_bounds_and_stop_latency() -> None:
    clock = VirtualClock()
    robot = FakeRobot(clock, stop_latency_s=0.05)
    robot.start_move(0.25)
    clock.advance(0.1)
    robot.request_stop("x")
    assert robot.poll().state is RobotState.STOPPING
    clock.advance(0.05)
    assert robot.poll().state is RobotState.IDLE
    assert robot.virtual_travel_s == pytest.approx(0.1)


def test_fake_robot_fail_stop_never_idles() -> None:
    clock = VirtualClock()
    robot = FakeRobot(clock, fail_stop=True)
    robot.start_move(0.25)
    robot.request_stop("x")
    clock.advance(10)
    assert robot.poll().state is RobotState.STOPPING


def test_default_gait_is_creep_and_runs_in_dry_run() -> None:
    frames: list[dict[str, int]] = []
    robot = Palmimo(on_step=frames.append)
    adapter = PalmimoRobot(robot, max_burst_s=0.25, settle_s=0.05, allow_compute_only=True)
    try:
        adapter.start_move(0.25)
        assert wait_for(lambda: adapter.poll().state is RobotState.IDLE)
        assert adapter.frames_streamed > 0
        assert all(SAFE_MIN_TICK <= v <= SAFE_MAX_TICK for pos in frames for v in pos.values())
    finally:
        adapter.close()
