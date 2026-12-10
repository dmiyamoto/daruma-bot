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


def _center(eye: tuple[Point, ...]) -> Point:
    a, b = eye[0], eye[3]
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def _expand(polygon: list[Point], scale: float) -> list[Point]:
    """Grow a hand outline about its centroid (fingers rarely sit exactly over the eye)."""
    cx = sum(p[0] for p in polygon) / len(polygon)
    cy = sum(p[1] for p in polygon) / len(polygon)
    return [(cx + (x - cx) * scale, cy + (y - cy) * scale) for x, y in polygon]


@dataclass
class CoverTracker:
    """Infer hand cover over the player's eyes; missing facial landmarks alone are never cover.

    During play the player's face is expected to be hidden by their hands. The
    eye positions from the last uncovered frame (the anchor) are therefore
    remembered, and a frame with no visible face counts as CLOSED when hands are
    detected over both remembered eye centres. The anchor has no age limit
    while the player keeps covering or stays visible; it expires after
    ``max_idle_s`` with neither a face nor covering hands (the player left), and
    is dropped on multiple faces. The game still requires an OPEN frame before
    every new closure, so the anchor is refreshed between bursts.

    This is 2-D evidence, not depth sensing: the player must keep their head
    still while covering.
    """

    anchor: Eyes | None = None
    anchor_at: float = -math.inf
    last_evidence_at: float = -math.inf
    max_idle_s: float = 5.0
    min_span_px: float = 20.0
    hand_margin: float = 1.25
    max_shift_ratio: float = 0.5

    def _covered(self, eyes: Eyes, polygons: list[list[Point]]) -> list[bool]:
        grown = [_expand(poly, self.hand_margin) for poly in polygons]
        return [any(_inside(_center(eye), poly) for poly in grown) for eye in eyes]

    def classify(
        self, now: float, face_count: int, eyes: Eyes | None, hands: Sequence[Sequence[Point]]
    ) -> tuple[EyeState, str]:
        """Return (state, reason) for one frame."""
        if face_count > 1:
            self.anchor = None
            return EyeState.UNKNOWN, "multiple_faces"
        polygons = [poly for poly in (hull(hand) for hand in hands) if len(poly) >= 3]
        if eyes is not None:
            if (
                not all(math.isfinite(v) for eye in eyes for p in eye for v in p)
                or math.dist(eyes[0][0], eyes[1][3]) < self.min_span_px
            ):
                return EyeState.UNKNOWN, "face_too_small"
            covered = self._covered(eyes, polygons)
            if not any(covered):
                self.anchor, self.anchor_at, self.last_evidence_at = eyes, now, now
                return EyeState.OPEN, "eyes_uncovered"
            if not all(covered):
                return EyeState.UNKNOWN, "partial_cover"
            # The face model can still predict landmarks through the hands.
            target_ok = self._anchor_matches(eyes)
            if target_ok is None:
                return EyeState.UNKNOWN, "no_uncovered_anchor"
            if not target_ok:
                self.anchor = None
                return EyeState.UNKNOWN, "face_shifted"
            self.last_evidence_at = now
            return EyeState.CLOSED, "hands_cover_both_eyes"
        # Face hidden: expected while the player covers their eyes.
        if self.anchor is None:
            return EyeState.UNKNOWN, "no_uncovered_anchor"
        covered = self._covered(self.anchor, polygons) if polygons else [False, False]
        if all(covered):
            self.last_evidence_at = now
            return EyeState.CLOSED, "hands_cover_eyes_face_hidden"
        if now - self.last_evidence_at > self.max_idle_s:
            self.anchor = None
            return EyeState.UNKNOWN, "anchor_expired"
        if any(covered):
            return EyeState.UNKNOWN, "partial_cover"
        return EyeState.UNKNOWN, "face_not_visible" if not polygons else "hands_not_over_eyes"

    def _anchor_matches(self, eyes: Eyes) -> bool | None:
        if self.anchor is None:
            return None
        span = math.dist(self.anchor[0][0], self.anchor[1][3])
        return math.dist(_center(eyes[0]), _center(self.anchor[0])) <= self.max_shift_ratio * span
