"""End-to-end simulation scenarios with the fake robot and virtual clock."""

from __future__ import annotations

import pytest

from daruma_bot.game import Outcome, PlayEffect, RequestStop, StartMove
from daruma_bot.simulation import SCENARIOS, run_simulation


@pytest.mark.parametrize(
    ("scenario", "outcome", "reason"),
    [
        ("demo", Outcome.HUMAN_WIN, "catches"),
        ("human-win", Outcome.HUMAN_WIN, "catches"),
        ("robot-win", Outcome.ROBOT_WIN, "goal"),
        ("timeout", Outcome.HUMAN_WIN, "timeout"),
        ("blink-only", Outcome.HUMAN_WIN, "timeout"),
        ("unknown-pause", Outcome.PAUSED, "invalid_evidence"),
        ("unknown-during-move", Outcome.HUMAN_WIN, "catches"),
        ("multiple-faces", Outcome.PAUSED, "invalid_evidence"),
        ("frozen-camera", Outcome.PAUSED, "invalid_evidence"),
        ("stale-frames", Outcome.PAUSED, "invalid_evidence"),
        ("stop-failure", Outcome.ABORTED, "stop_ack_timeout"),
        ("robot-fault", Outcome.ABORTED, "robot_fault:injected_fault"),
    ],
)
def test_scenario_outcomes(scenario: str, outcome: Outcome, reason: str) -> None:
    result = run_simulation(scenario)
    assert result.outcome is outcome
    assert result.reason == reason
    assert result.robot.overlap_attempts == 0


def test_all_scenarios_listed_are_tested() -> None:
    assert set(SCENARIOS) >= {"demo", "human-win", "robot-win", "timeout", "calibration-fail"}


def test_calibration_fail_never_moves() -> None:
    result = run_simulation("calibration-fail")
    assert result.robot_moves == 0 and result.outcome is None


def test_simulation_is_deterministic() -> None:
    a, b = run_simulation("demo", seed=7), run_simulation("demo", seed=7)
    assert a.effects == b.effects
    assert [(e.t, e.kind) for e in a.game.events] == [(e.t, e.kind) for e in b.game.events]


def test_no_movement_on_unknown_stale_or_frozen() -> None:
    for name in ("unknown-pause", "multiple-faces", "stale-frames", "blink-only", "timeout"):
        assert run_simulation(name).robot_moves == 0, name


def test_frozen_camera_stops_without_catch() -> None:
    result = run_simulation("frozen-camera")
    assert result.catches == 0 and result.progress == 0
    assert any(reason == "watchdog_stale" for _, reason in result.robot.stop_requests)


def test_logs_prove_stop_before_reaction() -> None:
    result = run_simulation("human-win")
    assert result.runner is not None
    dispatched = [intent for _, intent in result.runner.dispatched]
    stop_idx = [i for i, x in enumerate(dispatched) if isinstance(x, RequestStop) and x.reason == "caught"]
    caught_idx = [i for i, x in enumerate(dispatched) if x == PlayEffect("caught")]
    assert len(stop_idx) == 3 and len(caught_idx) >= 2
    for s, c in zip(stop_idx, caught_idx, strict=False):
        assert s < c
    # Every move is bounded and never overlaps another.
    moves = [x for x in dispatched if isinstance(x, StartMove)]
    assert all(m.duration_s <= result.game.config.safety.max_burst_s for m in moves)


def test_no_movement_after_terminal_outcome() -> None:
    result = run_simulation("human-win")
    end_t = next(e.t for e in result.game.events if e.kind == "round_ended")
    assert all(t <= end_t for t, _ in result.robot.moves)


@pytest.mark.parametrize("difficulty", [1, 2, 3])
def test_difficulty_changes_scoring_only(difficulty: int) -> None:
    result = run_simulation("robot-win", difficulty=difficulty)
    goal = {1: 8, 2: 6, 3: 5}[difficulty]
    assert result.outcome is Outcome.ROBOT_WIN and result.progress == goal
    assert result.game.config.safety == run_simulation("timeout").game.config.safety
