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


def test_hidden_face_with_hands_over_remembered_eyes_is_closed_for_long_covers():
    """Device log 2026-12-10 16:34: faces=0 hands=2 while covering is the normal play state."""
    tracker = CoverTracker()
    both = [hand(15, 35), hand(55, 75)]
    assert tracker.classify(0, 0, None, both) == (EyeState.UNKNOWN, "no_uncovered_anchor")
    tracker.classify(0.1, 1, EYES, [])
    for t in (0.5, 1.4, 3.0, 10.0):  # no age limit while the cover continues
        assert tracker.classify(t, 0, None, both) == (EyeState.CLOSED, "hands_cover_eyes_face_hidden")
    assert tracker.classify(10.1, 1, EYES, []) == (EyeState.OPEN, "eyes_uncovered")


def test_hidden_face_without_covering_hands_is_unknown_never_closed():
    tracker = CoverTracker()
    tracker.classify(0, 1, EYES, [])
    assert tracker.classify(0.1, 0, None, []) == (EyeState.UNKNOWN, "face_not_visible")
    assert tracker.classify(0.2, 0, None, [hand(100, 120, 80, 100)]) == (EyeState.UNKNOWN, "hands_not_over_eyes")
    assert tracker.classify(0.3, 0, None, [hand(15, 35)]) == (EyeState.UNKNOWN, "partial_cover")


def test_one_bad_frame_does_not_drop_the_anchor():
    # Old tracker: a single frame with the hands off the eye points cleared the anchor,
    # so the rest of the cover became "no_recent_face". Now the cover simply resumes.
    tracker = CoverTracker()
    both = [hand(15, 35), hand(55, 75)]
    tracker.classify(0, 1, EYES, [])
    assert tracker.classify(0.3, 0, None, both)[0] is EyeState.CLOSED
    assert tracker.classify(0.4, 0, None, [])[0] is EyeState.UNKNOWN
    assert tracker.classify(0.5, 0, None, both)[0] is EyeState.CLOSED


def test_anchor_expires_when_player_is_gone():
    tracker = CoverTracker()
    both = [hand(15, 35), hand(55, 75)]
    tracker.classify(0, 1, EYES, [])
    assert tracker.classify(6.0, 0, None, []) == (EyeState.UNKNOWN, "anchor_expired")
    assert tracker.classify(6.1, 0, None, both) == (EyeState.UNKNOWN, "no_uncovered_anchor")


def test_hands_slightly_off_eye_centre_still_count():
    tracker = CoverTracker()
    tracker.classify(0, 1, EYES, [])
    # Hand outlines end 2 px short of each eye centre; the margin absorbs it.
    assert tracker.classify(0.1, 0, None, [hand(5, 23), hand(45, 63)])[0] is EyeState.CLOSED


def test_visible_face_far_from_anchor_with_hands_is_rejected():
    tracker = CoverTracker()
    tracker.classify(0, 1, EYES, [])
    moved = tuple(tuple((x + 40, y) for x, y in eye) for eye in EYES)
    assert tracker.classify(0.1, 1, moved, [hand(50, 120)]) == (EyeState.UNKNOWN, "face_shifted")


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


def test_long_face_hidden_cover_completes_a_full_burst_and_scores(h):
    """At the device's ~10 fps, a 2.2 s cover with the face hidden finishes one 1.4 s burst."""
    from daruma_bot.game import RequestStop, StartMove

    source = CameraEyeSource(None, None)
    tracker = CoverTracker()
    both = [hand(15, 35), hand(55, 75)]
    stops: list[RequestStop] = []

    def feed(face_count, eyes, hands):
        h.clock.advance(0.1)
        now = h.clock.now()
        state, reason = tracker.classify(now, face_count, eyes, hands)
        source._latest = FaceMeasurement(now, face_count, cover_state=state, cover_reason=reason)
        out = h.game.on_observation(source.poll(now)[0], now)
        h._apply(out)
        out += h.tick()
        stops.extend(i for i in out if isinstance(i, RequestStop))

    for _ in range(3):
        feed(1, EYES, [])
    for _ in range(22):
        feed(0, None, both)
        if h.game.phase.value == "stopping":
            h.ack_stop()
    assert h.count(StartMove) == 1
    assert [s.reason for s in stops] == ["burst_done"]
    assert h.game.progress == 1
