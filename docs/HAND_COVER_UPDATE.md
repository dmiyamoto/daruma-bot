# Hand-cover and Portal live update

This document supersedes older statements that Portal cannot offer live mode, that device input is eyelid closure, or that creep is the default live gait. The original log showed mode=simulation and simulated stop latency, not hardware I/O. This update does not change dependencies or require a new lockfile. Preserve the repository's existing uv.lock and .python-version (not present in the supplied archive).

## First run / staged verification

1. Stop DarumaBot in Portal and disable automatic startup. Read SAFETY.md; use a level physically enclosed test area, a second operator with eyes open, and keep all body parts outside the movement zone. Check manufacturer instructions and test motions in the air before surface testing.
2. Apply the source update, run `uv sync`, `uv run pytest`, `uv run ruff check .`, commit and push after review. Update the installed app from Portal (stop it before update). Verify the installed commit. Portal can retain old parameter values: explicitly save the new ones.
3. Choose `camera-check`, save and start. The initial online run downloads and SHA-256 verifies the pinned face and hand `.task` models into the app user's cache. Hold your face still and large enough in the frame. With hands away, expect `cover=open cover_reason=eyes_uncovered`; cover both eyes completely for about 0.7–1 second, expect `cover=closed cover_reason=hands_cover_both_eyes`; uncover, expect `cover=open`. Partial cover, missing evidence, multiple faces or an old anchor yields unknown. Logs aggregate frames once per second; look at `states` as well as the last state. If `infer_ms` / `max_age_ms` consistently exceed 150 ms, no movement should be allowed; investigate inference performance rather than relaxing the watchdog.
4. Choose `vision` and repeat gestures. Expect `calibration_result ok=True`, `eyes_open_ready`, `move_started` and `stop_requested` on uncover, with virtual movement only. Keep face uncovered for calibration and until the round starts.
5. Only after the safety checklist and dry-run checks are complete, choose `live`, `live_ack=true`, `gait=forward`, save and manually start. Never enable auto-start. Use the enclosed area and second operator. After calibration and a five-second cancelable countdown, the SDK connects the servos and stands up. The game requires a fresh uncovered frame before allowing a sustained hand cover to start movement. Verify `event=startup mode=live`, `event=servo_connected gait=forward`, `event=motor_burst_started`, and `event=motor_burst_finished ... step_calls=N`. These are software command logs, not proof of displacement or physical stop latency. Observe actual feet and verify stopping distance. If movement is abnormal, stop via Portal and use the manufacturer-approved emergency shutdown procedure. Do not increase the burst limit before measuring the device.
6. In CLI, live still requires the explicit `--i-have-completed-the-safety-checklist` flag plus a typed ARM in a terminal. Portal live uses its launch-time acknowledgement instead of terminal input; a persisted acknowledgement is not a substitute for performing the safety check before every launch.

## Live start-up order and wake failures (device log 2026-12-10 14:47)

- Live now runs countdown, then servo connect (wake glide), then calibration. The head camera is mounted on the head. Before the wake glide the head rests on the torso plate, so calibrating first saw the player from below (`first_frame_faces=0`, `valid=0 total=41`).
- Before each calibration attempt the app waits up to 30 s for exactly one face, held for 0.5 s. It logs `event=waiting_for_face faces=N` every 2 s, then `event=face_found`.
- If the SDK aborts the wake glide (`WakeAbortedError`, e.g. "neck_pitch2 got only to 2396 ... pushing the head off the torso plate"), the app logs `event=wake_aborted` and calls `shutdown.park(robot, legs=False)`. That call is idempotent; `connect()` already rolled back torque. The app then says the `wake_failed` line and exits with code 5. It never retries the wake on its own. Operator action: stop the app, free the head from the torso plate by hand, check that nothing blocks the neck, then start again. If a hardware error latched, power-cycle the robot.

## Servo bus preflight (checked against the official docs, 2026-12-10)

Sources: the devkit `doc/ja/guides/motion-development-guide.md`, the README.ja safety notes, the api-reference sections on resource reservation and `connect()`, and `examples/teleop/palmimo_teleop/main.py`.

- Before `Palmimo.connect()`, live mode probes the bus the way the official teleop example does. Each attempt connects and then disconnects a fresh `DynamixelDriver`, for up to 3 attempts 1 s apart. A single attempt can lose a servo reply to bus noise left by a force-killed process.
- Each probe reads `read_hardware_errors()` and `read_telemetry()` and logs `event=servo_probe` with the motor count, silent motors, minimum voltage, maximum temperature and latched errors.
- Live start is refused (`event=servo_unavailable`, exit code 5, `servo_failed` line) in these cases:
  - Another program holds `servo_bus`. The SDK `ReservationError` holder app, pid and user are logged, so a running `palmimo-mcp` or another app can be identified and stopped. The guide says to resolve reservation errors before hardware work.
  - A servo latched a hardware error. Unplug the AC adapter, which the README says is the only reliable way to make the robot safe.
  - A servo is at or above 70 °C, the README warning level.
  - Servos still do not answer after 3 attempts.
- Any other `connect()` failure (for example `DynamixelConnectTimeoutError`) is reported the same way, after an idempotent torque-off `park(legs=False)`.
- Operator rules from the README still apply: test motions with the legs lifted first; keep fingers away from the legs and neck while torque is on; a closed program does not mean the servos are limp, so unplug the AC adapter to make the robot safe.
- Not implemented: temperature monitoring during a round. Temperature is only checked at start.

## Semantics

- `open` = eyes not covered by detected hands; blinking or closing the eyelids alone does not trigger a move.
- `closed` = both eye regions positively overlap the detected hand outlines (one or two hands). This is an approximate 2-D heuristic, not reliable proof that vision is blocked.
- `unknown` = partial cover, stale or missing evidence, multiple faces, inference error or expired anchor. Stop and do not move. With full occlusion of the face detector, a recent visible eye anchor may be used for at most 1.2 s with positive hand evidence. Uncover between attempts. The anchor expires rather than trusting an indefinite occlusion. Do not move the head during cover.
- The existing safety gate requires 0.5 s continuous fresh cover evidence, a 150 ms freshness watchdog and 0.25 s max movement burst. Uncover or uncertainty revokes motion immediately in software; SDK neutral settling is not instantaneous physical stopping. The robot does not drive continuously while eyes are covered; repeat uncover/cover to progress.
- Face+hand inference stays on the device. No raw images are written. The version-pinned hand model URL is from Google MediaPipe; checksum matches published provenance at https://github.com/vercel-labs/vgpu/blob/canary/apps/docs/public/models/mediapipe-hands/provenance.md. The model download was not possible in the source-edit environment.

References: https://docs.palmimo.dev/reference/api-reference/ ; https://docs.palmimo.dev/reference/app-manifest/ ; https://docs.palmimo.dev/reference/motions/ ; https://developers.google.com/edge/mediapipe/solutions/vision/hand_landmarker
