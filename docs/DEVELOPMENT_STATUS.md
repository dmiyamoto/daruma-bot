# Development status

Session date: 2026-12-10. Nothing was committed, pushed, installed to Portal, or run on hardware.

## Commands run and results

| Command | Result |
|---|---|
| `brew install uv` | uv 0.13.13 (uv was not installed) |
| `uv init --app --python 3.13` | created `pyproject.toml`, `.python-version`, `src/daruma_bot/` (uv_build) |
| `uv add palmimo-sdk` then `uv add "palmimo-sdk[hardware,face,speech]>=0.1.5,<0.2" "mediapipe>=1.3,<2"` | `uv.lock` with 50 packages |
| `uv add --dev pytest ruff` | pytest 9.2.0, ruff 0.17.6 |
| `uv lock --check`, `uv sync --locked` | consistent |
| `uv run pytest` | **98 passed** in ~3.2 s |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 35 files already formatted |
| `uv run python main.py` (and all 13 `--scenario` values) | expected outcomes (table below) |
| `uv run python main.py --mode live` | refused, exit 2 (missing safety acknowledgement flag) |
| `... --mode live --i-have-completed-the-safety-checklist < /dev/null` | refused, exit 2 (no operator TTY); no device opened |
| MediaPipe FaceLandmarker on synthetic frames through `MediaPipeFaceMeasurer` | 0 faces, classified UNKNOWN `no_face`; no camera opened |

## Simulation outcomes (difficulty 2, seed 0)

| Scenario | Outcome | Notes |
|---|---|---|
| demo | human_win (catches) | 3 catches, 3 progress, 6 bursts |
| human-win | human_win (catches) | stop dispatched before every "caught" reaction |
| robot-win | robot_win (goal) | 6 completed episodes |
| timeout / blink-only | human_win (timeout) | 0 movement |
| unknown-pause / multiple-faces / stale-frames | paused | 0 movement |
| unknown-during-move | human_win (catches) | unknown stop counted no catch and no progress |
| frozen-camera | paused | watchdog stop during the burst, no catch |
| stop-failure | aborted (stop_ack_timeout) | no further movement |
| robot-fault | aborted | |
| calibration-fail | not armed | 0 movement |

Simulated stop latency is the fake robot's configured 50 ms. It says nothing about physical stop latency.

## Implemented

- Pure game state machine (`game.py`): DISARMED → CALIBRATING → READY → WAIT_OPEN / WAIT_CLOSE / MOVING / STOPPING → WIN_HUMAN / WIN_ROBOT, plus PAUSED and ABORTED. Event priority: safety fault > stop/catch > timeout > goal > new move. At most one catch per episode. Terminal states latch, restart is explicit, and a fresh OPEN → CLOSED transition is required after every burst.
- Movement gate (`safety.py`): requires arming and calibration, an idle robot, fresh single-face CLOSED evidence for 0.5 s, a burst ≤ 0.25 s, enough remaining round time, and episode and motion-time budgets. Rejects stale, future, duplicate and out-of-order observations.
- Watchdog in `Game.on_tick`, independent of vision: a stream with no fresh frame stops motion. Two seconds of invalid evidence pauses the round, which then needs recalibration and re-arming. A stop not acknowledged within 1.5 s aborts the round.
- Vision (`vision.py`): SDK `HeadCamera` consumer feeding MediaPipe FaceLandmarker, then EAR, calibration with hysteresis, and fail-closed classification. Multiple faces, no face, small faces, ambiguous eyes and inference errors all give UNKNOWN. Latest-only mailbox; frames are never stored or logged.
- Robot ports (`robot_adapter.py`): `FakeRobot` (virtual time) and `PalmimoRobot`. `PalmimoRobot` runs one motor thread, a frame-bounded `step()` loop that checks the stop flag and `raise_if_cancelled` every frame, `cancel()` from the game thread, then `stop()` and 0.5 s of IDLE settle frames. A fault latches on any driver error, and overlapping moves fault.
- Effects (`effects.py`): firmware expressions plus seeded Japanese lines. The worker thread uses a bounded queue that drops the oldest effect, so audio or display failures cannot block the game or delay a stop.
- CLI (`cli.py`, `main.py`) and device wiring (`app.py`): live mode needs the acknowledgement flag, a TTY, and a typed `ARM` before the servo driver connects (connecting runs the SDK wake glide). Signals use `palmimo_sdk.shutdown.stop_flag_on_signals`, and `shutdown.park()` runs in `finally`.
- Manifest `palmimo.toml` and `palmimo.toml.i18n.json`, checked against the spec and the CLI by tests.

## Blocked or not done

- **Hardware acceptance (live mode):** not performed, and must not be performed from this session. Unmeasured: stop latency and distance, travel per burst, settle behaviour, thermal state. Live mode stays unvalidated and is not offered in Portal.
- **Vision on a device:** not run. Unverified: camera rotation, Portal device grants, inference frame rate on the Pi, threshold quality with glasses or poor light.
- **Portal operator arming:** Portal has no supported in-app operator input, so live motion cannot be offered there (R6).
- **Portal install:** not performed. The manifest is only validated by local tests against the written spec; the official reference validator is not part of the installed SDK.
- Countdown speech before the round, and on-screen progress beyond logs, are minimal by design (MVP).

## Manual hardware gate (operator only)

Follow docs/SAFETY.md and the checklist in docs/TESTING.md. In short: an enclosed level floor area with a barrier, a second operator, and the shutdown procedure known in advance. Test motions in the air first. Run `vision` mode and confirm eye states are classified correctly, including with glasses and in poor light. Only then run supervised `live` mode with the smallest motion and measure stop time and distance. Record device, versions, conditions and pass/fail. Never fabricate results.

## Next actions

1. Review the diff, then commit and push (only when the user decides to).
2. Install to Portal from GitHub (private repo: register a fine-grained read-only token first) and run `simulation`, then `vision`.
3. Operator-run hardware gate as above; update this file with measured results.

## Device report 2026-12-10: Portal launch "ended instantly"

Symptom: launched from Portal with default parameters, the app logged a complete round within ~5 ms and exited; nothing appeared on the robot.

Cause: not a crash. The default `simulation` mode advanced a virtual clock instantly, and its reactions went only to the log (`LogEffectSink`). The face display was never opened in simulation mode.

Fix:
- `--realtime`: the simulation paces its virtual clock against wall time (`PacedVirtualClock`). Results stay deterministic and the round takes ~15 s. Portal's `command` always passes it.
- `--face` (Portal parameter `face`, default on): simulation reactions are shown on the SDK `FaceDisplay`, plus voice with `voice`. Servos are never constructed. If the display cannot be opened, reactions fall back to logs.
- Before exiting, the app waits up to 15 s for queued expressions and the last spoken line.

Verified locally: `uv run python main.py --mode simulation --difficulty 2 --scenario demo --realtime` takes ~14 s wall time, with the same event timeline as the instant run. The face display path is tested with a fake display only; it has not been re-run on the device yet.

## Optional OpenAI voice (owner request, 2026-12-10)

- The app has **no speech recognition**: the game is driven by eye state only; the microphone is never opened. Nothing was changed for recognition.
- Speech output can use the SDK's built-in `OpenAiEngine` (`--tts openai`, Portal param `tts`). It needs `OPENAI_API_KEY`, set on the Portal environment-variables screen and declared `required = false` in the manifest. The default stays `local` (Piper, offline).
- Only the fixed Japanese game lines are sent to OpenAI. Camera frames and player data are never sent. Speech runs on the effects worker thread, so the extra latency (~1.5 s per line per the SDK docs) cannot delay a stop.
- If the key is missing or the API cannot be reached when the speaker opens, the app falls back to local Piper, then to logs. Errors are logged with `sk-…` tokens redacted.
- **Rule conflict:** AGENTS.md, CLAUDE.md and REQUIREMENTS.md say "no cloud / API keys / LLM for MVP". This opt-in path is an owner-requested exception; those documents have not been edited.
- Not verified: a real OpenAI request (no key used in this session), and playback on the device.

## Device report 2026-12-10: "camera does not start, eyes not detected, legs do not move"

The pasted log was the same 13:46:51 run as before. It lacks the `event=simulation_start` line added in `93c2c57`, so the device was still on the first build, and it ran `mode=simulation`. That mode never opens the camera, scripts the eye states, and never moves the legs. The owner decided to keep real leg motion SSH-only (typed ARM) and to use the `creep` gait.

Changes:
- `camera-check` mode (Portal and CLI): opens only the head camera and logs `event=eye_status` once per second. The line shows fps, inference ms, max frame age, face count, eye ratios (`ear_r`/`ear_l`) and eye span in px. Use it first to see whether frames arrive and whether the eye ratios drop when the eyes close.
- `vision`/`live`: wait up to 15 s for the first analysed frame. If none arrives, log `event=camera_no_frames` and exit with code 4 instead of silently failing calibration. The same `eye_status` line is logged during rounds.
- Calibration: 4 s countdown per phase with explicit log instructions, 3 s of sampling, up to 3 attempts, and a numeric summary (valid frames, median eye ratios) in `event=calibration_result`.
- Distance: camera processing size raised from 640x480 to 960x720, and the minimum eye span lowered from 40 px to 20 px. At 640x480 a player about 1 m away was already at the old limit, so farther players were always UNKNOWN.
- Live gait: `creep` by default (`--gait forward` remains available). SDK dry-run with a 0.25 s burst: creep lifts one leg (3 joints, peak about 580 ticks); forward moves 12 joints. Physical travel per burst is not measured.

Still unverified on the device: real frame rate and inference time on the Pi. If `max_age_ms` in `eye_status` is regularly above 150, every frame is rejected as stale. The safety limit was deliberately not raised without measurements.
