# Requirements

## MVP (must)
- R1: CLI simulation with deterministic scripted OPEN/CLOSED/UNKNOWN observations, fake robot, virtual clock, no devices; visible event log and round outcome.
- R2: Local camera via verified SDK; one face with both eyes visible; calibrated eye aperture or supported equivalent; classify OPEN if either eye reliably open, CLOSED only when both reliably closed, UNKNOWN otherwise. No identity recognition. Multiple faces, low quality, invalid timestamps => UNKNOWN. Handle glasses and lighting gracefully; never assume closed when absent.
- R3: Pure state machine and safe movement gate. See GAME_DESIGN and SAFETY. Bounded steps, no overlapping motor calls, stop priority, monotonic time, watchdog, fail-closed.
- R4: Catch count, progress count, timeout, difficulty, explicit restart; one outcome per round, catch at most once per episode; no movement after terminal outcome.
- R5: SDK expression and optional audio after stop, graceful fallback to logs. No arbitrary display image API requirement.
- R6: Portal manifest with actual CLI mapping, `name = "daruma-bot"`, declared `camera`, `motor_display`, optional `audio` only if used; no secrets. Portal starts safe/disarmed; explicit operator action via verified supported input mechanism (if unavailable, keep Portal simulation-only until resolved).
- R7: Installable uv project and lockfile, README installation/run/test steps, verification report and tests.

## Out of scope
Cloud, LLM, mobile/web frontend, accounts, leaderboard server, payment, multi-player, custom firmware/motions, autonomous navigation, precise distance measurement, unattended operation, medical inference. No claims of actual eye tracking accuracy without measurement.

## Acceptance
All simulation tests pass and logs prove stop-first handling; SDK integration verified from actual installed sources, with any incompatible dependency explicitly reported. Hardware acceptance is separate: requires supervised operator testing and measured stop latency/travel under worst conditions; without it mark live mode unvalidated and disabled by default.
