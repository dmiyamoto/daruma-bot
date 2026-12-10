"""Synthetic coverage and integration tests; no models, cameras or motors."""

from dataclasses import replace

from daruma_bot.cover import CoverTracker
from daruma_bot.observation import EyeState
from daruma_bot.vision import CameraEyeSource, FaceMeasurement

EYES = (
    ((20, 40), (23, 38), (27, 38), (30, 40), (27, 42), (23, 42)),
    ((60, 40), (63, 38), (67, 38), (70, 40), (67, 42), (63, 42)),
)


def hand(x1, x2, y1=30, y2=50):
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)] + [(x1, y1)] * 17


def test_cover_and_uncover():
    tracker = CoverTracker()
    assert tracker.classify(0, 1, EYES, [])[0] is EyeState.OPEN
    assert tracker.classify(0.1, 1, EYES, [hand(15, 35), hand(55, 75)])[0] is EyeState.CLOSED
    assert tracker.classify(0.2, 1, EYES, [])[0] is EyeState.OPEN


def test_one_hand_over_both():
    tracker = CoverTracker()
    tracker.classify(0, 1, EYES, [])
    assert tracker.classify(0.1, 1, EYES, [hand(15, 75)])[0] is EyeState.CLOSED


def test_partial_cover_and_hands_elsewhere():
    tracker = CoverTracker()
    tracker.classify(0, 1, EYES, [])
    assert tracker.classify(0.1, 1, EYES, [hand(15, 35)])[0] is EyeState.UNKNOWN
    assert tracker.classify(0.2, 1, EYES, [hand(15, 75, 70, 90)])[0] is EyeState.OPEN


def test_missing_face_requires_current_hands_and_recent_anchor():
    tracker = CoverTracker()
    both = [hand(15, 35), hand(55, 75)]
    assert tracker.classify(0, 0, None, both)[0] is EyeState.UNKNOWN
    tracker.classify(0.1, 1, EYES, [])
    assert tracker.classify(0.8, 0, None, both)[0] is EyeState.CLOSED
    assert tracker.classify(1.4, 0, None, both)[0] is EyeState.UNKNOWN
    tracker.classify(1.5, 1, EYES, [])
    assert tracker.classify(1.6, 0, None, [])[0] is EyeState.UNKNOWN


def test_multiple_faces_invalidate_anchor():
    tracker = CoverTracker()
    tracker.classify(0, 1, EYES, [])
    assert tracker.classify(0.1, 2, None, [hand(15, 75)])[0] is EyeState.UNKNOWN
    assert tracker.classify(0.2, 0, None, [hand(15, 75)])[0] is EyeState.UNKNOWN


def test_closed_eyelids_without_hands_are_uncovered():
    # The coverage classifier intentionally ignores EAR, even with zero EAR.
    tracker = CoverTracker()
    assert tracker.classify(0, 1, EYES, [])[0] is EyeState.OPEN


def test_camera_observation_and_game_stop(h):
    from daruma_bot.game import RequestStop, StartMove

    source = CameraEyeSource(None, None)
    tracker = CoverTracker()
    both = [hand(15, 35), hand(55, 75)]

    def feed(face_count, eyes, hands):
        h.clock.advance(1 / 30)
        now = h.clock.now()
        state, reason = tracker.classify(now, face_count, eyes, hands)
        source._latest = FaceMeasurement(now, face_count, cover_state=state, cover_reason=reason)
        out = h.game.on_observation(source.poll(now)[0], now)
        h._apply(out)
        return out

    feed(1, EYES, [])
    intents = []
    for _ in range(17):
        intents += feed(0, None, both)
    assert any(isinstance(i, StartMove) for i in intents)
    assert any(isinstance(i, RequestStop) for i in feed(1, EYES, []))


def test_inference_error_cannot_be_valid_even_if_cover_state_is_set():
    source = CameraEyeSource(None, None)
    source._latest = replace(FaceMeasurement(1, 1, cover_state=EyeState.CLOSED), error="failure")
    assert not source.poll(1)[0].is_valid


def test_forward_adapter_calls_sdk_facade_and_stops(monkeypatch):
    """Exercise real adapter thread against a fake SDK facade, not a real device."""
    import sys
    import time
    from types import SimpleNamespace

    from daruma_bot.game import RobotState
    from daruma_bot.robot_adapter import PalmimoRobot

    class MotionCancelled(Exception):  # noqa: N818 - mirrors palmimo_sdk.MotionCancelled
        pass

    class Facade:
        driver = object()
        fps = 60

        def __init__(self):
            self.motion = "idle"
            self.history = []
            self.generation = 0

        def forward(self):
            self.motion = "forward"

        def step(self):
            self.history.append(self.motion)

        def stop(self):
            self.motion = "idle"

        def cancel(self):
            self.generation += 1

        def cancel_checkpoint(self):
            return self.generation

        def raise_if_cancelled(self, checkpoint):
            if checkpoint != self.generation:
                raise MotionCancelled

    monkeypatch.setitem(sys.modules, "palmimo_sdk", SimpleNamespace(MotionCancelled=MotionCancelled))
    facade = Facade()
    adapter = PalmimoRobot(facade, max_burst_s=0.25, motion="forward", settle_s=0.05)
    try:
        adapter.start_move(0.25)
        deadline = time.monotonic() + 1
        while adapter.frames_streamed < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert "forward" in facade.history
        adapter.request_stop("uncovered")
        deadline = time.monotonic() + 1
        while adapter.poll().state is not RobotState.IDLE and time.monotonic() < deadline:
            time.sleep(0.005)
        assert adapter.poll().state is RobotState.IDLE
        assert facade.history[-1] == "idle"
    finally:
        adapter.close()
