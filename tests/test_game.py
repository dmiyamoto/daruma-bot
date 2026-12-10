"""Game state machine cases from docs/TESTING.md."""

from __future__ import annotations

from conftest import FRAME, Harness, make_harness

from daruma_bot.clock import VirtualClock
from daruma_bot.config import GameConfig
from daruma_bot.game import (
    Game,
    Outcome,
    Phase,
    PlayEffect,
    RequestStop,
    RobotState,
    RobotStatus,
    RoundEnded,
    StartMove,
)
from daruma_bot.observation import EyeState, Observation

O, C, U = EyeState.OPEN, EyeState.CLOSED, EyeState.UNKNOWN


def start_burst(h: Harness) -> None:
    h.hold(O, 0.2)
    h.hold(C, 0.45)
    for _ in range(10):
        if h.game.phase is Phase.MOVING:
            break
        h.hold(C, FRAME)
    assert h.game.phase is Phase.MOVING, h.game.events[-3:]


def test_startup_unarmed_never_moves() -> None:
    clock = VirtualClock()
    game = Game(GameConfig())
    assert game.phase is Phase.DISARMED
    assert game.start_round(clock.now()) == []
    for _ in range(60):
        clock.advance(FRAME)
        assert game.on_observation(Observation(C, clock.now()), clock.now()) == []
        assert game.on_tick(clock.now()) == []


def test_arm_requires_successful_calibration() -> None:
    game = Game(GameConfig())
    assert not game.arm(0.0)
    game.begin_calibration(0.0)
    game.finish_calibration(False, 1.0, "low_quality")
    assert game.phase is Phase.DISARMED
    assert not game.arm(1.0)


def test_short_blink_does_not_move(h: Harness) -> None:
    for _ in range(10):
        h.hold(O, 0.5)
        h.hold(C, 0.2)
    assert h.count(StartMove) == 0


def test_sustained_closed_starts_one_bounded_move(h: Harness) -> None:
    h.hold(O, 0.2)
    h.hold(C, 0.45)
    assert h.count(StartMove) == 0
    h.hold(C, 0.1)
    moves = [i for i in h.intents if isinstance(i, StartMove)]
    assert len(moves) == 1
    assert moves[0].duration_s <= h.game.config.safety.max_burst_s


def test_closure_must_start_after_open(h: Harness) -> None:
    # Eyes already closed at round start: WAIT_OPEN never accepts closure.
    h.hold(C, 2.0)
    assert h.count(StartMove) == 0


def test_open_mid_episode_stops_first_and_counts_one_catch(h: Harness) -> None:
    start_burst(h)
    out = h.observe(O)
    assert isinstance(out[0], RequestStop) and out[0].reason == "caught"
    assert not any(isinstance(i, PlayEffect) and i.name == "caught" for i in out)
    assert h.game.catches == 1
    # Repeated OPEN in the same episode never counts twice.
    h.hold(O, 0.1)
    assert h.game.catches == 1
    out = h.ack_stop()
    assert PlayEffect("caught") in out
    assert h.game.catches == 1 and h.game.progress == 0


def test_unknown_during_move_stops_without_catch(h: Harness) -> None:
    start_burst(h)
    out = h.observe(U, faces=0)
    assert out and isinstance(out[0], RequestStop) and out[0].reason.startswith("unknown")
    h.ack_stop()
    assert h.game.catches == 0 and h.game.progress == 0


def test_stale_frame_during_move_stops_without_catch(h: Harness) -> None:
    start_burst(h)
    h.clock.advance(0.3)  # camera lagging: next frame is newer than the last, but old
    out = h.observe(O, age=0.25)
    assert isinstance(out[0], RequestStop) and out[0].reason == "unknown:stale"
    assert h.game.catches == 0


def test_multiple_faces_during_move_stops(h: Harness) -> None:
    start_burst(h)
    out = h.observe(O, faces=2)
    assert isinstance(out[0], RequestStop)
    assert h.game.catches == 0


def test_frozen_stream_watchdog_stops(h: Harness) -> None:
    start_burst(h)
    h.clock.advance(0.2)  # no frames
    out = h.tick()
    assert RequestStop("watchdog_stale") in out


def test_duplicate_and_out_of_order_rejected_and_stop(h: Harness) -> None:
    start_burst(h)
    last = h.game._last_captured_at
    assert last is not None
    out = h.observe(C, captured_at=last)
    assert isinstance(out[0], RequestStop) and out[0].reason == "unknown:duplicate"
    h2 = make_harness()
    start_burst(h2)
    last2 = h2.game._last_captured_at
    assert last2 is not None
    out = h2.observe(O, captured_at=last2 - 0.01)
    assert isinstance(out[0], RequestStop) and out[0].reason == "unknown:out_of_order"
    assert h2.game.catches == 0


def test_future_timestamp_is_rejected(h: Harness) -> None:
    h.hold(O, 0.2)
    h.observe(C, captured_at=h.clock.now() + 1.0)
    h.hold(C, 0.3)
    assert h.count(StartMove) == 0


def test_continued_closed_after_burst_needs_open_then_closure(h: Harness) -> None:
    start_burst(h)
    h.hold(C, h.game.config.burst_s + 0.05)  # burst ends while eyes stay closed
    assert h.game.phase is Phase.STOPPING
    h.ack_stop()
    assert h.game.progress == 1
    h.hold(C, 2.0)
    assert h.count(StartMove) == 1
    h.hold(O, 0.2)
    h.hold(C, 0.6)
    assert h.count(StartMove) == 2


def test_timeout_during_move_stops_then_human_wins() -> None:
    h = make_harness(round_timeout_s=10.0)
    h.hold(O, 8.0)  # leaves 2.0 s, enough for one 1.4 s burst to start
    h.hold(C, 0.55)
    assert h.game.phase is Phase.MOVING
    h.clock.advance(10.0 - h.game.round_elapsed(h.clock.now()))
    out = h.observe(C)
    out += h.tick()
    assert any(isinstance(i, RequestStop) for i in out)
    assert h.game.phase is Phase.STOPPING
    out = h.ack_stop()
    assert RoundEnded(Outcome.HUMAN_WIN, "timeout") in out


def test_move_not_started_if_burst_exceeds_remaining_time() -> None:
    h = make_harness(round_timeout_s=10.0)
    h.hold(O, 9.3)
    h.hold(C, 0.55)
    assert h.count(StartMove) == 0


def test_goal_and_catch_same_episode_catch_wins() -> None:
    h = make_harness(goal_episodes=1)
    start_burst(h)
    h.hold(C, h.game.config.burst_s + 0.05)  # burst_done stop requested, goal would be reached on ack
    h.observe(O)  # seen while still stopping
    out = h.ack_stop()
    assert h.game.catches == 1 and h.game.progress == 0
    assert h.game.phase is Phase.WAIT_OPEN
    assert not any(isinstance(i, RoundEnded) for i in out)


def test_three_catches_human_win_effect_after_stop(h: Harness) -> None:
    for _ in range(3):
        start_burst(h)
        h.observe(O)
        out = h.ack_stop()
    assert h.game.phase is Phase.WIN_HUMAN
    assert out[0] == RoundEnded(Outcome.HUMAN_WIN, "catches")
    assert PlayEffect("human_win") in out


def test_robot_win_after_goal_episodes(h: Harness) -> None:
    for _ in range(6):
        start_burst(h)
        h.hold(C, 0.3)
        h.ack_stop()
    assert h.game.outcome is Outcome.ROBOT_WIN


def test_terminal_state_ignores_new_observations(h: Harness) -> None:
    for _ in range(3):
        start_burst(h)
        h.observe(O)
        h.ack_stop()
    assert h.game.is_terminal
    before = len(h.intents)
    h.hold(O, 0.2)
    h.hold(C, 2.0)
    assert len(h.intents) == before


def test_stop_ack_timeout_aborts_and_latches(h: Harness) -> None:
    start_burst(h)
    h.observe(O)
    h.clock.advance(2.0)
    out = h.tick()
    assert out[0] == RequestStop("abort:stop_ack_timeout")
    assert h.game.phase is Phase.ABORTED and h.game.outcome is Outcome.ABORTED
    h.hold(O, 0.5)
    h.hold(C, 1.0)
    assert h.count(StartMove) == 1


def test_robot_fault_aborts(h: Harness) -> None:
    start_burst(h)
    out = h.game.on_robot_status(RobotStatus(RobotState.FAULT, "bus"), h.clock.now())
    assert isinstance(out[0], RequestStop)
    assert h.game.outcome is Outcome.ABORTED


def test_motion_budget_reached_aborts() -> None:
    h = make_harness()
    h.game.motion_s_total = h.game.config.safety.max_motion_s_per_round
    h.hold(O, 0.2)
    h.hold(C, 0.6)
    assert h.count(StartMove) == 0
    assert h.game.outcome is Outcome.ABORTED and h.game.outcome_reason == "motion_budget"


def test_unknown_for_two_seconds_pauses_and_needs_rearm(h: Harness) -> None:
    h.hold(O, 0.3)
    h.hold(U, 2.1)
    assert h.game.phase is Phase.PAUSED
    assert not h.game.armed and not h.game.calibrated
    h.hold(O, 0.2)
    h.hold(C, 1.0)
    assert h.count(StartMove) == 0
    # Explicit recalibration + arm resumes with counts kept.
    now = h.clock.now()
    h.game.begin_calibration(now)
    h.game.finish_calibration(True, now)
    assert h.game.arm(now)
    h.game.start_round(now)
    assert h.game.phase is Phase.WAIT_OPEN
    h.hold(O, 0.2)
    h.hold(C, 0.6)
    assert h.count(StartMove) == 1


def test_no_frames_at_all_pauses() -> None:
    h = make_harness()
    for _ in range(int(2.2 / FRAME)):
        h.clock.advance(FRAME)
        h.tick()
    assert h.game.phase is Phase.PAUSED


def test_external_fault_aborts_with_stop_first(h: Harness) -> None:
    start_burst(h)
    out = h.game.on_fault("stop_signal", h.clock.now())
    assert out[0] == RequestStop("abort:stop_signal")
    assert h.game.phase is Phase.ABORTED


def test_reset_only_after_terminal_and_requires_rearm(h: Harness) -> None:
    assert not h.game.reset(h.clock.now())
    for _ in range(3):
        start_burst(h)
        h.observe(O)
        h.ack_stop()
    assert h.game.reset(h.clock.now())
    assert h.game.phase is Phase.READY and not h.game.armed
    assert h.game.catches == 0
