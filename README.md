# DarumaBot

Don't blink. Your robot is getting closer.

A reverse Red Light, Green Light game for Palmimo. The robot tries to sneak forward while the player deliberately closes both eyes. Opening either eye freezes the robot. Catch it moving three times before it reaches its virtual goal.

**Status:** the simulation is playable and tested. Vision mode (real camera and face display, virtual motion) is implemented but has not been run on a device. Live motion is implemented behind safety gates and is **unvalidated on hardware**: it is disabled by default and never offered from Portal. See [docs/DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md).

## Modes

| Mode | Devices | Movement | Where |
|---|---|---|---|
| `simulation` (default) | none | virtual (scripted eyes, fake robot, virtual clock) | CLI, Portal |
| `camera-check` | head camera only | none. Logs eye measurements once per second for 60 s | CLI, Portal |
| `vision` | head camera, face display, optional speaker | virtual. The servo driver is never constructed. | CLI, Portal |
| `live` | as `vision` plus the servo bus | real, bounded 0.25 s `creep()` bursts (`--gait forward` optional) | supervised CLI only, after [docs/SAFETY.md](docs/SAFETY.md) |

## Install and run (development machine)

Requires [uv](https://docs.astral.sh/uv/). Python 3.13 is selected by `.python-version`.

```bash
uv sync
uv run python main.py                          # simulation, scenario "demo"
uv run python main.py --list-scenarios
uv run python main.py --scenario robot-win --difficulty 3
uv run python main.py --realtime --face        # watchable pace; reactions on the robot's face (as Portal runs it)
```

Vision mode on a DevKit. The first run downloads the 3.7 MB MediaPipe face model once and verifies its sha256. Add `--voice` for Japanese speech; the first run downloads the Piper voice once.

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

`palmimo.toml` offers `mode` (`simulation` / `vision`), `difficulty` (1–3), `scenario` and `voice`. Installation and update steps are in [docs/TEMPLATE_README.md](docs/TEMPLATE_README.md) (section 2). The manifest consistency is enforced by `tests/test_manifest.py`.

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
