"""Eye aspect ratio, calibration and fail-closed classification with synthetic landmarks."""

from __future__ import annotations

import pytest

from daruma_bot.observation import EyeState
from daruma_bot.vision import (
    LEFT_EYE_IDX,
    RIGHT_EYE_IDX,
    Calibrator,
    EyeClassifier,
    FaceMeasurement,
    eye_aspect_ratio,
    measure_landmarks,
)


def eye_points(cx: float, width: float, ear: float) -> list[tuple[float, float]]:
    """p1..p6 for an eye of *width* px whose EAR equals *ear*."""
    half_h = ear * width / 2
    return [
        (cx - width / 2, 100.0),
        (cx - width / 6, 100.0 - half_h),
        (cx + width / 6, 100.0 - half_h),
        (cx + width / 2, 100.0),
        (cx + width / 6, 100.0 + half_h),
        (cx - width / 6, 100.0 + half_h),
    ]


def face(right_ear: float, left_ear: float, eye_w: float = 30.0) -> list[tuple[float, float]]:
    pts = [(0.0, 0.0)] * 478
    pts = list(pts)
    for idx, cx, ear in ((RIGHT_EYE_IDX, 100.0, right_ear), (LEFT_EYE_IDX, 180.0, left_ear)):
        for i, p in zip(idx, eye_points(cx, eye_w, ear), strict=True):
            pts[i] = p
    return pts


def test_eye_aspect_ratio_matches_construction() -> None:
    pts = face(0.3, 0.1)
    assert eye_aspect_ratio(pts, RIGHT_EYE_IDX) == pytest.approx(0.3)
    assert eye_aspect_ratio(pts, LEFT_EYE_IDX) == pytest.approx(0.1)


def test_eye_aspect_ratio_degenerate_is_none() -> None:
    assert eye_aspect_ratio([(0.0, 0.0)] * 478, RIGHT_EYE_IDX) is None
    assert eye_aspect_ratio([(0.0, 0.0)] * 10, RIGHT_EYE_IDX) is None


def test_measure_landmarks_face_counts() -> None:
    assert measure_landmarks([], 1.0).face_count == 0
    assert measure_landmarks([face(0.3, 0.3), face(0.3, 0.3)], 1.0).face_count == 2
    m = measure_landmarks([face(0.3, 0.28)], 1.0)
    assert m.face_count == 1 and m.right_ear == pytest.approx(0.3) and m.eye_span_px > 40


def calibrated() -> EyeClassifier:
    cal = Calibrator()
    for i in range(30):
        cal.add("open", measure_landmarks([face(0.30, 0.31)], i))
        cal.add("closed", measure_landmarks([face(0.08, 0.09)], 100 + i))
    result = cal.result()
    assert result.ok, result.reason
    assert result.calibration is not None
    return EyeClassifier(result.calibration)


def classify(clf: EyeClassifier, r: float, left: float) -> EyeState:
    return clf.classify(measure_landmarks([face(r, left)], 1.0)).state


def test_open_if_either_eye_open_closed_only_if_both() -> None:
    clf = calibrated()
    assert classify(clf, 0.30, 0.30) is EyeState.OPEN
    assert classify(clf, 0.30, 0.08) is EyeState.OPEN  # one eye open (wink) -> OPEN
    assert classify(clf, 0.08, 0.08) is EyeState.CLOSED
    assert classify(clf, 0.19, 0.08) is EyeState.UNKNOWN  # ambiguous eye never counts as closed


def test_missing_eye_is_never_closed() -> None:
    clf = calibrated()
    m = FaceMeasurement(1.0, 1, right_ear=0.08, left_ear=None, eye_span_px=80)
    assert clf.classify(m).state is EyeState.UNKNOWN
    m = FaceMeasurement(1.0, 1, right_ear=0.30, left_ear=None, eye_span_px=80)
    assert clf.classify(m).state is EyeState.OPEN


@pytest.mark.parametrize(
    ("m", "reason"),
    [
        (FaceMeasurement(1.0, 0), "no_face"),
        (FaceMeasurement(1.0, 2, 0.08, 0.08, 80), "multiple_faces"),
        (FaceMeasurement(1.0, 1, 0.08, 0.08, 5), "face_too_small"),
        (FaceMeasurement(1.0, 0, error="inference_error:RuntimeError"), "inference_error:RuntimeError"),
    ],
)
def test_invalid_measurements_are_unknown(m: FaceMeasurement, reason: str) -> None:
    obs = calibrated().classify(m)
    assert obs.state is EyeState.UNKNOWN and obs.reason == reason and not obs.is_valid


def test_calibration_fails_without_separation() -> None:
    cal = Calibrator()
    for i in range(30):
        cal.add("open", measure_landmarks([face(0.25, 0.25)], i))
        cal.add("closed", measure_landmarks([face(0.22, 0.22)], i))
    result = cal.result()
    assert not result.ok and "separation" in result.reason


def test_calibration_fails_with_too_few_valid_frames() -> None:
    cal = Calibrator()
    for i in range(30):
        cal.add("open", measure_landmarks([face(0.3, 0.3)], i) if i < 5 else FaceMeasurement(i, 0))
        cal.add("closed", measure_landmarks([face(0.08, 0.08)], i))
    result = cal.result()
    assert not result.ok and result.reason.startswith("open_too_few_samples")


def test_calibration_rejects_multiple_faces_frames() -> None:
    cal = Calibrator()
    for i in range(30):
        cal.add("open", measure_landmarks([face(0.3, 0.3), face(0.3, 0.3)], i))
        cal.add("closed", measure_landmarks([face(0.08, 0.08)], i))
    assert not cal.result().ok


class FakeEyeSource:
    """Stands in for CameraEyeSource: open eyes first, closed after *switch_at*."""

    def __init__(self, clock, switch_at: float, closed_ear: float = 0.08) -> None:
        self.clock = clock
        self.switch_at = switch_at
        self.closed_ear = closed_ear
        self.classifier = None

    def take_measurement(self) -> FaceMeasurement:
        t = self.clock.now()
        ear = 0.30 if t < self.switch_at else self.closed_ear
        return measure_landmarks([face(ear, ear)], t)


def _run_calibration(closed_ear: float):
    from daruma_bot.app import calibrate
    from daruma_bot.clock import VirtualClock
    from daruma_bot.config import GameConfig
    from daruma_bot.effects import LogEffectSink
    from daruma_bot.game import Game

    clock = VirtualClock()
    game = Game(GameConfig())
    # open phase: 4 s countdown + 3 s samples; the player closes during the closed countdown.
    source = FakeEyeSource(clock, switch_at=8.0, closed_ear=closed_ear)
    effects = LogEffectSink()
    ok = calibrate(game, source, effects, clock)  # type: ignore[arg-type]
    return ok, game, source, effects


def test_calibrate_routine_installs_classifier_and_readies_game() -> None:
    from daruma_bot.game import Phase

    ok, game, source, effects = _run_calibration(0.08)
    assert ok and game.phase is Phase.READY and not game.armed
    assert source.classifier is not None
    assert [n for n, _, _ in effects.played][:2] == ["calibrate_open", "calibrate_close"]


def test_calibrate_routine_fails_closed_without_eye_closure() -> None:
    from daruma_bot.game import Phase

    ok, game, source, _ = _run_calibration(0.29)  # player never really closes
    assert not ok and game.phase is Phase.DISARMED and source.classifier is None
    assert not game.arm(0.0)


def test_calibration_accepts_player_about_two_meters_away() -> None:
    # Eye span ~26 px at 960x720 when the player sits ~1.5-2 m from the head camera.
    cal = Calibrator()
    for i in range(30):
        cal.add("open", measure_landmarks([face(0.30, 0.30, eye_w=8.0)], i))
        cal.add("closed", measure_landmarks([face(0.08, 0.08, eye_w=8.0)], 100 + i))
    result = cal.result()
    assert result.ok, result.reason
    assert result.calibration is not None
    clf = EyeClassifier(result.calibration)
    assert clf.classify(measure_landmarks([face(0.08, 0.08, eye_w=8.0)], 1.0)).state is EyeState.CLOSED


def test_calibration_summary_is_numeric_only() -> None:
    cal = Calibrator()
    cal.add("open", measure_landmarks([face(0.3, 0.3)], 1.0))
    cal.add("closed", FaceMeasurement(2.0, 0))
    summary = cal.summary()
    assert summary["open_valid"] == "1/1" and summary["closed_valid"] == "0/1"
    assert summary["open_right_ear"] == "0.300" and summary["closed_left_ear"] == "na"


class FakeCamera:
    def __init__(self) -> None:
        self.consumers = []
        self.drained = False

    def add_consumer(self, fn) -> None:
        self.consumers.append(fn)

    def start_drain(self) -> None:
        self.drained = True


class FakeMeasurer:
    def measure(self, frame, captured_at: float) -> FaceMeasurement:
        m = measure_landmarks([face(0.3, 0.3)], captured_at)
        return FaceMeasurement(m.captured_at, 1, m.right_ear, m.left_ear, m.eye_span_px, inference_ms=40.0)


def test_wait_for_camera_and_status_log(caplog) -> None:
    import logging

    from daruma_bot.app import StatusLoggingSource, wait_for_camera
    from daruma_bot.clock import VirtualClock
    from daruma_bot.vision import CameraEyeSource

    clock = VirtualClock(start=10.0)
    camera = FakeCamera()
    source = CameraEyeSource(camera, FakeMeasurer())  # type: ignore[arg-type]
    source.start()
    assert camera.drained and len(camera.consumers) == 1
    with caplog.at_level(logging.ERROR):
        assert not wait_for_camera(source, clock, timeout_s=1.0)
    assert "camera_no_frames" in caplog.text
    camera.consumers[0](object(), clock.now())
    assert wait_for_camera(source, clock, timeout_s=1.0)

    status = StatusLoggingSource(source, clock, interval_s=1.0)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        for _ in range(12):
            clock.advance(0.1)
            camera.consumers[0](object(), clock.now())
            status.poll(clock.now())
    line = next(r.getMessage() for r in caplog.records if "eye_status" in r.getMessage())
    assert "infer_ms=40" in line and "faces=1" in line and "ear_r=0.300" in line
    assert "states=unknown:" in line and "last_reason=uncalibrated" in line
