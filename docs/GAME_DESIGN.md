# Game design

## Concept
DarumaBot is a mischievous robot playing reverse Red Light, Green Light with one person. The person stays seated or standing still outside a bounded play zone; the robot tries to sneak forward when both eyes are deliberately closed. When either eye opens it freezes. The audience can watch. No blindfold, touching the robot, chasing or walking with eyes closed.

## Round
1. Operator checks the play area and arms the robot explicitly. Player faces it with eyes open. Robot greets: 「ぼくがゴールする前に、動いているところを見つけてね！」
2. Calibrate open eyes, then deliberate closure with motors disabled. Fail safely if signal quality is insufficient.
3. Start countdown (stationary). Require fresh, sustained closure before each bounded move. Normal blinks do not initiate movement.
4. On OPEN, UNKNOWN, lost face or stale frame, cancel the move immediately through verified SDK mechanism; request safe stop. No speech or expression may delay the stop.
5. If reliable OPEN arrives while a move is active, count one catch for the current movement episode. A catch is a gameplay proxy for being spotted, not a claim about physical motion or human perception. Surprise face; after stopping, a short voice line such as 「えっ、見てたの！？」. Wait until eyes are open again before accepting a fresh deliberate closure.
6. Three catches = human win; six completed bounded movement episodes = robot win, but only after safe stop and no simultaneous catch. A 45-second round timeout = human win. Unknown/invalid data persisting for 2 seconds pauses the round and requires recalibration/rearm; never award a catch from unknown data. Safety failure = aborted round, not a win. Stop wins priority over all other outcomes.
7. Celebrate with face and speech after stop; no dance or extra steps in MVP. Return to neutral as SDK permits. Restart explicitly, never automatically.

## Tuning (provisional)
Easy/normal/hard: catch limits 2/3/4, virtual goal episodes 8/6/5. Keep hardware safety limits identical across difficulties. Default 45 s, 500 ms deliberate closure, open detection on first reliable frame, maximum frame age 150 ms, max commanded movement burst 250 ms (only if supported and demonstrably interruptible; otherwise disable walking). These are engineering starting points, not validated device capabilities. Physical goal is not measured: show progress as episodes, not centimetres. Operator establishes a safe travel budget independent of score.

## Character
Use supported SDK expressions (verify enum names). Sneaky: thinking or playful expression; caught: surprised if available, otherwise sad; victory: happy; defeat: sad. Audio is optional, queued and non-blocking. No LLM. Use short Japanese lines, seeded random variants. Audience sees the physical freeze and reaction clearly. No motion-based feints in MVP.
