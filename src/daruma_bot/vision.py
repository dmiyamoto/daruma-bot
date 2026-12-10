"""Local hand-cover and legacy eye-state detection.

Pipeline: SDK HeadCamera -> local MediaPipe face and hand landmarks ->
hand/eye overlap -> OPEN (uncovered), CLOSED (covered), or UNKNOWN. The
legacy EAR classifier is retained for unit tests and diagnostics.

Frames stay in memory inside the camera consumer callback; only numeric
measurements leave it. No identity recognition, no image storage.

The pure parts (EAR, calibration, classification) have no third-party imports
and are unit-tested with synthetic landmarks. ``mediapipe`` / ``cv2`` are
imported lazily by :class:`MediaPipeFaceMeasurer` only.
"""

from __future__ import annotations

import hashlib
import logging
import math
import statistics
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .cover import CoverTracker
from .observation import EyeState, Observation

if TYPE_CHECKING:
    from palmimo_sdk import HeadCamera

log = logging.getLogger(__name__)

# MediaPipe face-mesh canonical topology indices (p1..p6 for EAR). These are the
# widely used indices for the 468/478-point mesh; they are not exposed by the
# mediapipe package itself, so per-player calibration absorbs small offsets.
# Unverified on the Palmimo head camera (see SDK_VERIFICATION.md).
RIGHT_EYE_IDX: tuple[int, int, int, int, int, int] = (33, 160, 158, 133, 153, 144)
LEFT_EYE_IDX: tuple[int, int, int, int, int, int] = (362, 385, 387, 263, 373, 380)
MIN_LANDMARKS = 468

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
)
MODEL_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
DEFAULT_MODEL_PATH = Path.home() / ".cache" / "daruma-bot" / "face_landmarker.task"

HAND_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
)
HAND_MODEL_SHA256 = "fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1"
DEFAULT_HAND_MODEL_PATH = DEFAULT_MODEL_PATH.with_name("hand_landmarker.task")

Point = tuple[float, float]


@dataclass(frozen=True)
class FaceMeasurement:
    """Numeric result of one frame; never contains pixels.

    Attributes:
        captured_at: Monotonic frame time from the SDK camera drain.
        face_count: Faces detected.
        right_ear: Eye aspect ratio of the player's right eye, if measurable.
        left_ear: Eye aspect ratio of the player's left eye, if measurable.
        eye_span_px: Distance between outer eye corners in pixels (face size proxy).
        error: Set when the measurement failed.
        inference_ms: Time spent in face-landmark inference for this frame.
    """

    captured_at: float
    face_count: int
    right_ear: float | None = None
    left_ear: float | None = None
    eye_span_px: float = 0.0
    error: str | None = None
    inference_ms: float = 0.0
    cover_state: EyeState | None = None
    cover_reason: str = ""
    hand_count: int = 0


def _dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def eye_aspect_ratio(points: Sequence[Point], idx: Sequence[int]) -> float | None:
    """Compute EAR = (|p2-p6| + |p3-p5|) / (2 |p1-p4|) from pixel landmarks.

    Returns ``None`` when the indices are missing or the eye width is degenerate.
    """
    if len(idx) != 6 or max(idx) >= len(points):
        return None
    p1, p2, p3, p4, p5, p6 = (points[i] for i in idx)
    width = _dist(p1, p4)
    if width <= 1e-6:
        return None
    return (_dist(p2, p6) + _dist(p3, p5)) / (2.0 * width)


def measure_landmarks(faces: Sequence[Sequence[Point]], captured_at: float) -> FaceMeasurement:
    """Turn per-face pixel landmarks into a measurement. Only one face is measured."""
    if len(faces) != 1:
        return FaceMeasurement(captured_at, len(faces))
    pts = faces[0]
    if len(pts) < MIN_LANDMARKS:
        return FaceMeasurement(captured_at, 1, error="too_few_landmarks")
    span = _dist(pts[RIGHT_EYE_IDX[0]], pts[LEFT_EYE_IDX[3]])
    return FaceMeasurement(
        captured_at,
        1,
        right_ear=eye_aspect_ratio(pts, RIGHT_EYE_IDX),
        left_ear=eye_aspect_ratio(pts, LEFT_EYE_IDX),
        eye_span_px=span,
    )


@dataclass(frozen=True)
class EyeThresholds:
    """Hysteresis thresholds for one eye."""

    closed_max: float
    open_min: float


@dataclass(frozen=True)
class Calibration:
    """Per-player thresholds for both eyes."""

    right: EyeThresholds
    left: EyeThresholds
    min_eye_span_px: float


@dataclass(frozen=True)
class CalibrationResult:
    """Outcome of :meth:`Calibrator.result`."""

    ok: bool
    reason: str
    calibration: Calibration | None = None


class Calibrator:
    """Collects open-eye and closed-eye samples (motors disabled) and derives thresholds.

    Args:
        min_samples: Minimum valid single-face samples per phase.
        min_valid_ratio: Minimum fraction of valid frames per phase.
        min_gap_ratio: Required (open - closed) / open separation per eye.
        min_eye_span_px: Faces smaller than this are rejected as low quality.
    """

    def __init__(
        self,
        min_samples: int = 10,
        min_valid_ratio: float = 0.6,
        min_gap_ratio: float = 0.25,
        min_eye_span_px: float = 20.0,
    ) -> None:
        self.min_samples = min_samples
        self.min_valid_ratio = min_valid_ratio
        self.min_gap_ratio = min_gap_ratio
        self.min_eye_span_px = min_eye_span_px
        self._samples: dict[str, list[FaceMeasurement]] = {"open": [], "closed": []}
        self._totals: dict[str, int] = {"open": 0, "closed": 0}

    def add(self, phase: str, m: FaceMeasurement) -> None:
        """Add a measurement for phase ``"open"`` or ``"closed"``."""
        self._totals[phase] += 1
        if (
            m.error is None
            and m.face_count == 1
            and m.right_ear is not None
            and m.left_ear is not None
            and m.eye_span_px >= self.min_eye_span_px
        ):
            self._samples[phase].append(m)

    def summary(self) -> dict[str, object]:
        """Numeric summary for logs (no image data): valid/total counts and median EARs."""
        out: dict[str, object] = {}
        for phase in ("open", "closed"):
            samples = self._samples[phase]
            out[f"{phase}_valid"] = f"{len(samples)}/{self._totals[phase]}"
            for eye in ("right", "left"):
                values = [getattr(m, f"{eye}_ear") for m in samples]
                out[f"{phase}_{eye}_ear"] = f"{statistics.median(values):.3f}" if values else "na"
        return out

    def result(self) -> CalibrationResult:
        """Validate sample quality and compute thresholds; fail closed."""
        for phase in ("open", "closed"):
            valid = len(self._samples[phase])
            total = self._totals[phase]
            if valid < self.min_samples:
                return CalibrationResult(False, f"{phase}_too_few_samples:{valid}")
            if valid / max(total, 1) < self.min_valid_ratio:
                return CalibrationResult(False, f"{phase}_low_valid_ratio:{valid}/{total}")
        eyes: dict[str, EyeThresholds] = {}
        for eye in ("right", "left"):
            attr = f"{eye}_ear"
            open_med = statistics.median(getattr(m, attr) for m in self._samples["open"])
            closed_med = statistics.median(getattr(m, attr) for m in self._samples["closed"])
            gap = open_med - closed_med
            if open_med <= 0 or gap < self.min_gap_ratio * open_med:
                return CalibrationResult(False, f"{eye}_eye_separation_too_small")
            eyes[eye] = EyeThresholds(closed_max=closed_med + 0.35 * gap, open_min=closed_med + 0.65 * gap)
        span = statistics.median(m.eye_span_px for m in self._samples["open"])
        return CalibrationResult(
            True,
            "ok",
            Calibration(eyes["right"], eyes["left"], min_eye_span_px=max(self.min_eye_span_px, 0.5 * span)),
        )


class EyeClassifier:
    """Fail-closed classifier: CLOSED only when both eyes are reliably closed."""

    def __init__(self, calibration: Calibration) -> None:
        self.calibration = calibration

    @staticmethod
    def _eye(ear: float | None, th: EyeThresholds) -> EyeState:
        if ear is None:
            return EyeState.UNKNOWN
        if ear >= th.open_min:
            return EyeState.OPEN
        if ear <= th.closed_max:
            return EyeState.CLOSED
        return EyeState.UNKNOWN

    def classify(self, m: FaceMeasurement) -> Observation:
        """Classify one measurement."""
        if m.error is not None:
            return Observation(EyeState.UNKNOWN, m.captured_at, m.face_count, 0.0, m.error)
        if m.face_count == 0:
            return Observation(EyeState.UNKNOWN, m.captured_at, 0, 0.0, "no_face")
        if m.face_count > 1:
            return Observation(EyeState.UNKNOWN, m.captured_at, m.face_count, 0.0, "multiple_faces")
        if m.eye_span_px < self.calibration.min_eye_span_px:
            return Observation(EyeState.UNKNOWN, m.captured_at, 1, 0.0, "face_too_small")
        right = self._eye(m.right_ear, self.calibration.right)
        left = self._eye(m.left_ear, self.calibration.left)
        if EyeState.OPEN in (right, left):
            return Observation(EyeState.OPEN, m.captured_at, 1, 1.0)
        if right is EyeState.CLOSED and left is EyeState.CLOSED:
            return Observation(EyeState.CLOSED, m.captured_at, 1, 1.0)
        return Observation(EyeState.UNKNOWN, m.captured_at, 1, 0.5, "ambiguous")


# --------------------------------------------------------------------------- model
def file_sha256(path: Path) -> str:
    """Hex sha256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_model(
    path: Path = DEFAULT_MODEL_PATH,
    *,
    allow_download: bool = True,
    url: str = MODEL_URL,
    sha256: str = MODEL_SHA256,
) -> Path:
    """Return a verified local model path, downloading once if allowed.

    The model is cached; it is never fetched again once present and verified.

    Raises:
        FileNotFoundError: Model missing and download not allowed.
        OSError: Download failed or checksum mismatch.
    """
    if path.exists():
        if file_sha256(path) == sha256:
            return path
        raise OSError(f"model checksum mismatch at {path}; delete it and fetch again")
    if not allow_download:
        raise FileNotFoundError(f"face model not found at {path}; enable model download")
    from palmimo_sdk.download import download_atomic

    log.info("event=model_download url=%s dest=%s", url, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    download_atomic(url, path, timeout=30.0, sha256=sha256)
    return path


# ---------------------------------------------------------------------- mediapipe
class MediaPipeFaceMeasurer:
    """MediaPipe FaceLandmarker (VIDEO mode) wrapped as a measurement function.

    Args:
        model_path: Verified ``face_landmarker.task``.
        max_faces: Detect up to this many faces so multiple faces can be rejected.
    """

    def __init__(self, model_path: Path, max_faces: int = 2, hand_model_path: Path | None = None) -> None:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions
        from mediapipe.tasks.python.vision import FaceLandmarker, FaceLandmarkerOptions, RunningMode

        self._mp = mp
        options = FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model_path)),
            running_mode=RunningMode.VIDEO,
            num_faces=max_faces,
        )
        self._landmarker = FaceLandmarker.create_from_options(options)
        self._last_ts_ms = -1
        self._hand_landmarker = None
        self._cover = CoverTracker()
        if hand_model_path is not None:
            from mediapipe.tasks.python.vision import HandLandmarker, HandLandmarkerOptions

            try:
                self._hand_landmarker = HandLandmarker.create_from_options(
                    HandLandmarkerOptions(
                        base_options=BaseOptions(model_asset_path=str(hand_model_path)),
                        running_mode=RunningMode.VIDEO,
                        num_hands=2,
                    )
                )
            except BaseException:
                self._landmarker.close()
                raise

    def measure(self, frame_bgr: Any, captured_at: float) -> FaceMeasurement:
        """Measure one BGR frame (from ``HeadCamera``). The frame is not retained."""
        import time

        import cv2

        started = time.perf_counter()
        ts_ms = max(int(captured_at * 1000), self._last_ts_ms + 1)
        self._last_ts_ms = ts_ms
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        height, width = rgb.shape[:2]
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self._landmarker.detect_for_video(image, ts_ms)
        faces = [[(lm.x * width, lm.y * height) for lm in face] for face in result.face_landmarks]
        m = measure_landmarks(faces, captured_at)
        if self._hand_landmarker is not None:
            hand_result = self._hand_landmarker.detect_for_video(image, ts_ms)
            hands = [[(lm.x * width, lm.y * height) for lm in hand] for hand in hand_result.hand_landmarks]
            eyes = None
            if len(faces) == 1 and len(faces[0]) >= MIN_LANDMARKS:
                eyes = tuple(faces[0][i] for i in RIGHT_EYE_IDX), tuple(faces[0][i] for i in LEFT_EYE_IDX)
            state, reason = self._cover.classify(captured_at, len(faces), eyes, hands)
            m = replace(m, cover_state=state, cover_reason=reason, hand_count=len(hands))
        return replace(m, inference_ms=(time.perf_counter() - started) * 1000.0)

    def close(self) -> None:
        """Release the landmarker."""
        if self._hand_landmarker is not None:
            self._hand_landmarker.close()
        self._landmarker.close()


class CameraEyeSource:
    """Latest-only mailbox fed by the SDK camera drain thread.

    ``HeadCamera.add_consumer`` callbacks receive ``(frame, time.monotonic())``;
    inference runs inside the callback, so frames that arrive while it runs are
    simply skipped (no backlog of stale frames).
    """

    def __init__(self, camera: HeadCamera, measurer: MediaPipeFaceMeasurer) -> None:
        self._camera = camera
        self._measurer = measurer
        self._lock = threading.Lock()
        self._latest: FaceMeasurement | None = None
        self.classifier: EyeClassifier | None = None
        self.frames = 0
        self.last: FaceMeasurement | None = None
        self._stat_frames = 0
        self._stat_infer_ms = 0.0

    def start(self) -> None:
        """Register the consumer and start the SDK drain thread."""
        self._camera.add_consumer(self._on_frame)
        self._camera.start_drain()

    def _on_frame(self, frame: Any, captured_at: float) -> None:
        try:
            m = self._measurer.measure(frame, captured_at)
        except Exception as exc:  # noqa: BLE001 - any failure becomes UNKNOWN evidence
            m = FaceMeasurement(captured_at, 0, error=f"inference_error:{type(exc).__name__}")
        with self._lock:
            self._latest = m
            self.last = m
            self.frames += 1
            self._stat_frames += 1
            self._stat_infer_ms += m.inference_ms

    def take_stats(self) -> tuple[int, float]:
        """Frames and mean inference ms since the previous call (for status logs)."""
        with self._lock:
            frames, total = self._stat_frames, self._stat_infer_ms
            self._stat_frames, self._stat_infer_ms = 0, 0.0
        return frames, (total / frames if frames else 0.0)

    def take_measurement(self) -> FaceMeasurement | None:
        """Return the newest unseen measurement, or ``None``."""
        with self._lock:
            m, self._latest = self._latest, None
        return m

    def poll(self, now: float) -> list[Observation]:
        """Runner interface: newest observation (UNKNOWN until calibrated)."""
        m = self.take_measurement()
        if m is None:
            return []
        if m.cover_state is not None:
            # A recent eye anchor plus current hand evidence represents the one
            # tracked player even when their face is occluded. Raw count is logged.
            valid = m.cover_state is not EyeState.UNKNOWN and m.error is None
            return [
                Observation(
                    m.cover_state if valid else EyeState.UNKNOWN,
                    m.captured_at,
                    1 if valid else m.face_count,
                    1.0 if valid else 0.0,
                    m.cover_reason,
                )
            ]
        if self.classifier is None:
            return [Observation(EyeState.UNKNOWN, m.captured_at, m.face_count, 0.0, "uncalibrated")]
        return [self.classifier.classify(m)]
