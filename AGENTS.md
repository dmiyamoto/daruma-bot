# DarumaBot engineering rules

- Product owner repository: `dmiyamoto/daruma-bot`. Preserve Git history and existing remote. Never push, commit, install to Portal, or actuate hardware without explicit user approval.
- Read all documents linked in README before implementation. Safety requirements override game behavior. Actual installed SDK and current upstream reference override guessed signatures.
- Use Python 3.13, uv (`uv init --app --python 3.13`, `uv add`, `uv run`, `uv sync`); do not use pip or bare python. Commit-ready `uv.lock`, `pyproject.toml`, `.python-version` must be produced, not fabricated. Add pytest/ruff via uv dev dependencies. Type annotate functions; Google-style docstrings where useful; English code/comments/logs, Japanese player-facing speech.
- Use public `palmimo_sdk` facade only; no direct servo, camera backend or bus access bypassing SDK, no SDK modifications, no new gait, no hardware ID hardcoding. Verify all API names against installed version. Respect upstream AGENTS.md, especially guards, neutral transitions and dry-run first.
- Default CLI to simulation; live motion needs explicit opt-in and operator arming. No automatic live movement at process start, on missing face, stale frame, ambiguity, errors, timeouts or lost tracking. A stop is higher priority than effects and audio. Avoid blocking motion calls unless verified interruptible and bounded. Never assume instant physical stop.
- No cloud/API keys/LLM or image storage for MVP. Camera frames in memory only. No face identity recognition. No raw images in logs.
- Keep domain logic independent of SDK, vision and wall time. Injectable monotonic clock, seeded RNG, fake adapters. Tests must never touch real hardware.
- Do not claim live tests passed without actual evidence. Report exact commands, failures, unverified assumptions and remaining gates. Preserve upstream template documentation and images.
