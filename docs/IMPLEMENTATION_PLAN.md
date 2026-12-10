# Implementation sequence

1. Inspect git status, template and official sources; record verified SDK/runtime APIs and constraints in SDK_VERIFICATION.md. Initialize uv project and lockfile. Do not run hardware. If uv/network unavailable, report blocker; do not invent lock.
2. Build pure game domain and fake simulation CLI (`--mode simulation --difficulty 2 --scenario human-win` suggested; actual CLI documented). Write deterministic tests including fail-closed safety. Validate virtual game outcomes.
3. Implement local vision adapter after dependency/platform check; use synthetic landmarks for tests. Calibration and freshness rules; no raw data saved. Verify real camera API only by source at this stage.
4. Implement guarded SDK adapter only with confirmed bounded/interruptible motion semantics. If unsupported, keep motion disabled and document why. Implement nonblocking expression/audio effects with graceful fallback. No actual device actuation.
5. Update manifest and product README, keep archived template. Verify CLI/manifest match; default simulation and no automatic live arm. Ensure uv lockfile and dependencies consistent.
6. Run tests, lint, formatting, simulation. Produce `docs/DEVELOPMENT_STATUS.md` listing actual commands/results, implemented vs blocked items, installation steps, manual hardware gate and next actions. Do not commit or push.

Completion of this session means runnable/tested simulation where environment allows, documented integration and safe code, not a claim of hardware readiness. Favor a small complete game over extra features.
