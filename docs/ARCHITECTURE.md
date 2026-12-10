# Architecture

Suggested small layout (adjust if uv packaging requires it):

```
main.py
palmimo.toml
src/daruma_bot/
  __init__.py
  config.py
  game.py
  vision.py
  robot_adapter.py
  safety.py
  effects.py
  simulation.py
tests/
```

Domain has no SDK imports. `Observation` contains eye state, monotonic capture time, confidence/quality, face count; never contains raw frames. `Game` receives observation and time and emits intent (stop, bounded move, effect). `SafetyGate` checks arming, freshness, closure duration, deadline, total motion budget, health and stop status before actuator. Adapter owns SDK lifecycle and translates verified public calls. Separate latest-frame mailbox (size one), control loop, and optional effects queue; no backlog of stale frames. Serialize motor writes with an interruptible bounded control loop; never queue future movement commands. Independent watchdog must invalidate motion permission even if vision stalls; verify stop capability before enabling live. Do not claim software watchdog handles total process/power failure.

States: DISARMED -> CALIBRATING -> READY -> RUNNING (WAIT_OPEN / WAIT_CLOSE / MOVING / STOPPING) -> WIN_HUMAN or WIN_ROBOT; PAUSED/ABORTED possible from any active state. STOPPING waits for verified safe completion; no next move until stopped and a new open-to-closed transition. On simultaneous events: safety fault > stop/catch > timeout > goal > new move. Unknown stops and invalidates closure streak. Terminal state latches; reset clears counters only after safe stop.

Inject `Clock`, `VisionSource`, `RobotPort`, `EffectSink`, RNG. Proposed application interfaces are not SDK methods. Prefer stdlib dataclasses/enums and protocol types. Use structured logs with state, reason, elapsed time, observation age, counts, commanded move duration and stop acknowledgement; no personal data. Handle SIGINT/SIGTERM and exceptions with stop/cleanup in finally; live kill behavior must be verified separately.
