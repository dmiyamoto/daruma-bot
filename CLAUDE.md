# Claude Code entry point

Read `AGENTS.md` first; it is binding for this project. Then read README and all development documents in `docs/` (the archived template README is a reference, not the product spec).

Implement in the order in `docs/IMPLEMENTATION_PLAN.md`. Start by inspecting the repository and official SDK sources and documenting concrete API compatibility in `docs/SDK_VERIFICATION.md`. Use the existing template, not a new repository. Make a working simulation and deterministic tests before attempting live adapters. If hardware or compatible camera inference is unavailable, implement and test the remaining work and explicitly mark the blocker. Do not use a mock as a claimed live implementation.

The core design is **freeze on open or unknown; never move on stale or ambiguous evidence**. A deliberate sustained hand-cover gesture is a game signal, not consent to unsafe movement. Never execute physical movements in the development session. User-facing text may be Japanese; internal source and documentation are English. Keep the app small and maintainable; no frontend, database, cloud or LLM for MVP.
