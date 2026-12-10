"""Local hand-over-eyes geometry. No images or identity data are retained."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from .observation import EyeState

Point = tuple[float, float]
Eyes = tuple[tuple[Point, ...], tuple[Point, ...]]


def _cross(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def hull(points: Sequence[Point]) -> list[Point]:
    """Convex outline of a detected hand; reject invalid landmarks."""
    if len(points) != 21 or not all(math.isfinite(v) for p in points for v in p):
        return []
    pts = sorted(set(points))
    if len(pts) < 3:
        return []
    lower: list[Point] = []
    upper: list[Point] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _inside(p: Point, polygon: list[Point]) -> bool:
    return len(polygon) >= 3 and all(
        _cross(a, b, p) >= 0 for a, b in zip(polygon, polygon[1:] + polygon[:1], strict=True)
    )


def _eye_points(eye: tuple[Point, ...]) -> tuple[Point, ...]:
    # Include eye corners and center, rather than accepting a hand near the face.
    a, b = eye[0], eye[3]
    return a, b, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


@dataclass
class CoverTracker:
    """Infer cover from hand/eye overlap, never from missing facial landmarks alone.

    If a hand occludes the face detector, reuse a recent unobstructed eye anchor
    for at most 1.2 s. Expiry, multiple faces and partial cover yield UNKNOWN.
    The same player must stay still; this is 2-D evidence, not depth sensing.
    """

    anchor: Eyes | None = None
    anchor_at: float = -math.inf
    max_anchor_age_s: float = 1.2
    min_span_px: float = 20.0

    def classify(
        self, now: float, face_count: int, eyes: Eyes | None, hands: Sequence[Sequence[Point]]
    ) -> tuple[EyeState, str]:
        if face_count > 1:
            self.anchor = None
            return EyeState.UNKNOWN, "multiple_faces"
        polygons = [hull(hand) for hand in hands]
        if any(len(p) < 3 for p in polygons):
            self.anchor = None
            return EyeState.UNKNOWN, "invalid_hand"
        if eyes is not None:
            if (
                not all(math.isfinite(v) for eye in eyes for p in eye for v in p)
                or math.dist(eyes[0][0], eyes[1][3]) < self.min_span_px
            ):
                self.anchor = None
                return EyeState.UNKNOWN, "face_too_small"
            target = eyes
        elif self.anchor is not None and 0 <= now - self.anchor_at <= self.max_anchor_age_s:
            target = self.anchor
        else:
            self.anchor = None
            return EyeState.UNKNOWN, "no_recent_face"
        hits = [any(_inside(p, poly) for poly in polygons) for eye in target for p in _eye_points(eye)]
        if all(hits):
            # Require a previously visible player, even when the face model predicts
            # landmarks through an occluder. A newly appearing hand cannot arm motion.
            if self.anchor is None:
                return EyeState.UNKNOWN, "no_uncovered_anchor"
            # Reject a sudden face relocation rather than trusting a new subject.
            if eyes is not None and math.dist(eyes[0][0], self.anchor[0][0]) > 0.35 * math.dist(
                self.anchor[0][0], self.anchor[1][3]
            ):
                self.anchor = None
                return EyeState.UNKNOWN, "face_shifted"
            if now - self.anchor_at > self.max_anchor_age_s:
                self.anchor = None
                return EyeState.UNKNOWN, "anchor_expired"
            return EyeState.CLOSED, "hands_cover_both_eyes"
        if any(hits):
            return EyeState.UNKNOWN, "partial_cover"
        if face_count == 1 and eyes is not None:
            self.anchor = eyes
            self.anchor_at = now
            return EyeState.OPEN, "eyes_uncovered"
        self.anchor = None
        return EyeState.UNKNOWN, "face_not_visible"
