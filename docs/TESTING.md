# Verification plan

Use `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format --check .`; run simulation CLI and document exact result. All tests use fakes, injected time and synthetic observations. No downloads or devices in test suite.

| Case | Expected |
|---|---|
| Startup, unarmed | No movement |
| Short blink | No movement |
| Sustained valid CLOSED | One bounded movement episode |
| OPEN mid-episode | Stop first, one catch |
| UNKNOWN or stale during motion | Stop, no catch |
| Multiple faces / camera exception / frozen stream | Stop, no movement until fresh valid transition or rearm |
| Duplicate/stale/out-of-order timestamps | Reject, stop |
| Continued CLOSED after burst | No new burst until OPEN then sustained CLOSED |
| Timeout during move | Stop, then terminal result |
| Goal and catch same cycle | Catch wins; no double count |
| Repeated OPEN in same episode | At most one catch |
| Budget reached / stop failure | Abort; no further move |
| Audio blocks/fails | Cannot delay stop |
| SIGTERM / exception | Attempt stop and cleanup, no restart |
| Terminal state and new observation | No movement |
| Manifest | Schema, device declarations, command and params match CLI |

SDK dry-run: inspect official API, use supported dry-run only; verify safe servo range per upstream (200–3900), no hardware attached. Application fake mode tests game logic independently. Record stop request latency in simulation; do not equate it with real physical stop latency.

Manual live checklist (user/operator only): bounded area; approved shutdown; calibration with eyes open/closed and glasses; camera unplug or cover during motion; check no face, multiple faces, poor light; verify actual stop time and distance, total travel, thermal state, Portal stop behavior and safe restart. Begin with smallest supported motion under supervision, stop at any anomaly. Record device/version, conditions, observations and pass/fail. Never fabricate results.
