# DarumaBot

Don't blink. Your robot is getting closer.

A reverse Red Light, Green Light game for Palmimo. The robot tries to sneak forward while the player covers both eyes with their hands. Uncovering or ambiguous evidence stops the robot. Catch it moving three times before it reaches its virtual goal.

**Status:** hand-cover and Portal live-mode source update. Hardware acceptance is still pending. Portal defaults to `vision`; `live` requires explicit safety acknowledgement. See [docs/HAND_COVER_UPDATE.md](docs/HAND_COVER_UPDATE.md) for the current instructions, which supersede conflicting older development documents.

## Modes

| Mode | Devices | Movement | Where |
|---|---|---|---|
| `simulation` (default) | none | virtual (scripted eyes, fake robot, virtual clock) | CLI, Portal |
| `camera-check` | head camera only | none. Logs eye measurements once per second for 60 s | CLI, Portal |
| `vision` | head camera, face display, optional speaker | virtual. The servo driver is never constructed. | CLI, Portal |
| `live` | as `vision` plus the servo bus | real, bounded 0.25 s `forward()` bursts (`--gait creep` optional) | supervised CLI or Portal, after [docs/SAFETY.md](docs/SAFETY.md) |

## Install and run (development machine)

Requires [uv](https://docs.astral.sh/uv/). Python 3.13 is selected by `.python-version`.

```bash
uv sync
uv run python main.py                          # simulation, scenario "demo"
uv run python main.py --list-scenarios
uv run python main.py --scenario robot-win --difficulty 3
uv run python main.py --realtime --face        # watchable pace; reactions on the robot's face (as Portal runs it)
```

Vision mode on a DevKit. The first run downloads pinned MediaPipe face and hand models (about 11.6 MB total) and verifies their SHA-256. Add `--voice` for Japanese speech; the first run downloads the Piper voice once.

```bash
uv run python main.py --mode vision --voice
OPENAI_API_KEY=... uv run python main.py --mode vision --voice --tts openai   # optional cloud voice
```

`--tts openai` uses the SDK's OpenAI TTS engine; it sends only the fixed game lines (never camera data) and falls back to the local voice when the key or network is unavailable.

## Test

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

Tests use fakes, injected time and synthetic landmarks. They never open a device or the network. The Palmimo adapter is tested against the SDK's compute-only facade (no driver).

## Palmimo Portal

`palmimo.toml` offers `camera-check`, `vision` (Portal default), `simulation` and `live`. For live, choose `live`, enable `live_ack`, choose `forward`, save, and start manually. Never enable auto-start. First follow the safety and diagnostic steps in [docs/HAND_COVER_UPDATE.md](docs/HAND_COVER_UPDATE.md). Installation and update steps are in [docs/TEMPLATE_README.md](docs/TEMPLATE_README.md) (section 2). The manifest consistency is enforced by `tests/test_manifest.py`.

## Development documents

- [Product and game design](docs/GAME_DESIGN.md)
- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Palmimo integration](docs/PALMIMO_INTEGRATION.md)
- [SDK verification](docs/SDK_VERIFICATION.md)
- [Safety](docs/SAFETY.md)
- [Testing](docs/TESTING.md)
- [Development status](docs/DEVELOPMENT_STATUS.md)
- [Demo](docs/DEMO.md)
- [Upstream template instructions](docs/TEMPLATE_README.md)
- [Implementation plan](docs/IMPLEMENTATION_PLAN.md)
- [Claude Code instructions](CLAUDE.md)

Repository: `dmiyamoto/daruma-bot`. Do not run motors before the hardware safety checklist is satisfied.
