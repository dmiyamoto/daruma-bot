# SDK verification

Verified on 2026-12-10 against the **installed** package, which takes precedence over upstream `main`.

| Item | Value |
|---|---|
| Runtime | CPython 3.13.1 (uv-managed venv), macOS arm64 development machine |
| uv | 0.13.13 |
| `palmimo-sdk` | 0.1.5 from PyPI (locked in `uv.lock`), extras `hardware`, `face`, `speech` |
| `mediapipe` | 1.3.0 (locked) |
| Upstream reference | `Jizai-inc/palmimo-devkit` @ `2528bb8`, `Jizai-inc/palmimo-app-template` @ `b048971` |

The installed 0.1.5 wheel differs from devkit `main` in `robot.py`, `engine.py`, `io/dynamixel.py`, `io/tts/piper.py` and `agent/tools.py`. Every API below was re-checked in the installed copy (`.venv/lib/python3.13/site-packages/palmimo_sdk/`). Line numbers refer to that copy.

## APIs used and how

| API | Location | Finding | Used in |
|---|---|---|---|
| `Palmimo(driver=None, on_step=...)` | `robot.py` constructor | No driver = compute-only; nothing is sent to hardware. | SDK dry-run tests |
| `Palmimo.forward()` / `stop()` | `robot.py:1650`, `robot.py:1745` | Only set the engine motion (`_request_motion`); no frames are sent. | `PalmimoRobot` |
| `Palmimo.step()` | `robot.py:2481` | One control cycle; writes to the driver only when connected; runs the thermal, overload and rail guards before writing. | `PalmimoRobot` burst + settle loop |
| `Palmimo.cancel()` | `robot.py:1749` | The **only** facade method documented as safe from another thread (increments a counter under a lock). | `PalmimoRobot.request_stop` |
| `cancel_checkpoint()` / `raise_if_cancelled()` | `robot.py:1840`, `robot.py:1852` | Supported way for a hand-rolled `step()` loop to observe `cancel()`. | burst loop |
| `MotionCancelled` | `robot.py:376` | Exported from `palmimo_sdk`. | burst loop |
| `run()` / `_pace()` | `robot.py:2846`, `robot.py:2802` | Checks cancellation once per frame (≈1/fps). Not used: it blocks for the whole duration and cannot observe our own stop flag. | — |
| Stop-then-settle pattern | `agent/tools.py:235` `_run_motion`, `_STANCE_SETTLE_SECONDS = 0.5` (`:232`) | After `stop()`, IDLE frames must be streamed or legs stay mid-stride. | `PalmimoRobot._settle` (0.5 s) |
| `connect()` | `robot.py:772` | With a driver and `auto_wake=True`, runs the `wake()` glide (the robot stands up). | live mode, only after the operator types ARM |
| `shutdown.park(robot)` | `shutdown.py:395` | Uninterruptible leg return, neck soft-release, torque off; never raises; idempotent. | live mode `finally` |
| `shutdown.StopRequest`, `stop_flag_on_signals()` | `shutdown.py:106`, `shutdown.py:241` | Context manager; SIGINT/SIGTERM/SIGHUP set a polled flag, a second signal restores the default. | vision/live loop |
| `HeadCamera`, `HeadCameraConfig` | `io/camera.py` | `read()` -> `(ok, BGR frame)`, rotated 180° by default (`:104`, mount-dependent). `add_consumer(fn(frame, ts))` (`:278`) where `ts = time.monotonic()` taken **after** read/resize/rotate (`:373`). `latest()` (`:330`) has no timestamp, so it is not used. | `CameraEyeSource` |
| `FaceDisplay.set_expression(name, hold_ms)` | `io/display.py:274` | Firmware list `EXPRESSIONS` (`:62`): HAPPY, SMILE, LAUGH, LOVE, SAD, ANGRY, SURPRISED, THINKING, SLEEPY, SLEEP, IDEA, HEART. A test checks every expression we use is in this list. | `PalmimoEffectSink` |
| `Speaker(SpeakerConfig(lang="ja"))`, `open()`, `say(text, lang)` | `io/speaker.py:379`, `:789` | `open()` preflights and may **download** the Piper voice once into `~/.cache/palmimo/models/piper/`. `say()` is non-blocking (background worker). | optional voice |
| `OpenAiEngine(voice, model, speed, volume, instructions, timeout_s, api_key_env)` | `io/tts/openai.py:207` | stdlib `urllib` only (no extra dependency); defaults `gpt-4o-mini-tts`, voice `marin`, 15 s timeout; `preflight()` only checks `OPENAI_API_KEY` (`:239`). HTTP errors include the response body (`:80`), so the app redacts `sk-…` before logging. | optional `--tts openai` |
| `palmimo_sdk.download.download_atomic(url, dest, sha256=)` | `download.py:57` | Atomic download with checksum; used by the official companion example for MediaPipe models. | `ensure_model` |
| `SAFE_MIN_TICK` / `SAFE_MAX_TICK` | `io/base.py:122-123` | 200 / 3900. Dry-run test asserts every computed position is inside this range. | tests |

Thread model chosen from these facts: one motor thread owns the `Palmimo` facade (driver only) and makes every facade call except `cancel()`. The face display, speaker and camera are separate, standalone SDK backend objects. The SDK documents them as usable standalone with the same resource reservations. Each is used from its own thread: effects worker or camera drain.

## Manifest (`palmimo.toml`)

Checked against `doc/reference/app-manifest.md`: schema 1, `name` pattern, description ≤ 200 chars, `command` as an array run through `uv run` in the app directory, `devices` subset, `enum`/`int`/`bool` parameter keys, bool placeholder as a whole element, no undeclared placeholders, no `env` (no secrets). `thumbnail`/`tags` are omitted because the spec warns that older Portal releases reject unknown keys. Display translations are in `palmimo.toml.i18n.json`. `tests/test_manifest.py` enforces these rules and checks that the parameters match the argparse choices and defaults.

**Portal arming:** the manifest spec only offers launch-time parameters and the Portal Start/Stop buttons. There is no supported operator input while the app runs. A launch-time parameter cannot serve as "explicit arming after successful calibration". So Portal exposes only `simulation` and `vision`, and neither mode builds a servo driver. Live motion is CLI-only and needs a TTY.

## Compatibility findings

1. **MediaPipe on Python 3.13:** the official companion example pins `mediapipe==0.10.18` with `requires-python <3.13`; 0.10.18 has no `cp313` wheels (verified with `uv pip compile`). This app uses `mediapipe>=1.3,<2` (1.3.0). `FaceLandmarker`, `FaceLandmarkerOptions(running_mode=VIDEO, num_faces=...)`, `detect_for_video(image, ts_ms)`, `mp.Image(image_format=SRGB, data=...)` were verified in the installed source. A real inference on synthetic frames returned 0 faces, which classifies as UNKNOWN.
2. **OpenCV conflict:** `mediapipe` depends on `opencv-contrib-python`; `palmimo-sdk[vision]` would add `opencv-python`. Both install the same `cv2` module. This app does **not** request the `vision` extra. `HeadCamera` imports `cv2` lazily and gets it from `opencv-contrib-python`.
3. **Wheels for the DevKit:** `uv pip compile --only-binary :all: --python-version 3.13 --python-platform aarch64-manylinux_2_28` (and `_2_36`) resolves every locked runtime dependency without source builds. Not install-tested on a DevKit.
4. **Model asset:** `face_landmarker.task` float16 **version 1** (pinned URL, not `latest`), sha256 `64184e22…0bc9ff`, 3,758,596 bytes, Apache-2.0 (MediaPipe model zoo). Downloaded once to `~/.cache/daruma-bot/` and verified by checksum. A cached file with a wrong checksum is refused. `--no-model-download` forbids network use.

## Unverified / open items

- Eye landmark indices (33/160/158/133/153/144 and 362/385/387/263/373/380) come from the MediaPipe canonical face mesh. The `mediapipe` package does not expose them, and they were not validated on a real face here. Per-player calibration absorbs small offsets. A wrong index would make calibration fail, which is fail-closed.
- The camera timestamp is taken after the read and downscale, so the real frame age is somewhat larger than measured. Inference time is counted in the age, but the grab time is not.
- The camera rotation (180°) depends on how the camera is mounted. It must be checked on the device.
- Physical stop latency, travel per 0.25 s `forward()` burst, behaviour of the 0.5 s IDLE settle under load, the wake glide on a table surface, and Portal Stop behaviour (signal plus park) are **not measured**. Live mode is unvalidated.
- `FaceDisplay` on a Portal `motor_display` grant, and `HeadCamera` under the Portal `camera` grant, have not been run on a device.
- Leg thermal protection does not exist in the SDK (upstream AGENTS.md). Operators must watch leg temperature by hand.
