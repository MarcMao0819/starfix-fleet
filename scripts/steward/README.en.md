# Context steward v2

Reference implementation: `steward2.py`, `run.sh`, `targets.sample.json`.

Once the context line is reached: notify the session to finish the handoff card → check the card and `HANDOFF-READY` → `/clear` → tell the new session to read the card.

The message that tells the new session to read the card ends with the fleet quota: remaining subscription and reset time for every vendor, the same line for every captain. The steward calls `scripts/usage/quota.py line --fleet`. If the quota cannot be read, the line is only “舰队额度这次没读到”; the handoff still proceeds and never stops there.

The secretary's steward is a separate copy outside this repository. It can get the same line by calling:

```bash
/Applications/Fleet.app/Contents/Resources/scripts/usage/quota.py line --fleet
```

`line --member <member-key>` still reads one member's seat. The member key is a key in `$FLEET_HOME/fleet-table.json`. The roster `seat` field wins: `pro` is “Claude 2” and `main` is “Claude”. Only when that field is absent does `CC_SEAT=pro` in the original command select “Claude 2”. `line --fleet` does not read the roster. Both commands wait at most 3 seconds, always exit 0, and print one line.

The steward in this repository calls `scripts/usage/quota.py` in the same tree by default; a separate copy can point `STEWARD_QUOTA` at the command above.

## Board-managed handoffs

The board starts `universal_steward.py`. The team scope defaults to off. A member also needs `auto_handoff` enabled. Deputies are eligible. The secretary keeps its existing handoff procedure.

With scope `all`, Claude seats stay with the legacy steward while its live heartbeat is less than 180 seconds old or its command and start time match the process snapshot. A reused process ID counts as an exit. A live heartbeat within ten minutes still blocks a new notice. If the process matches after ten minutes of silence, the board reports `ctxsteward2-pid-stale` and raises one alert. Missing or unreadable status also keeps the seats with the legacy steward. After cancellation, a live status with no process ID requires evidence of release before the same session can resume. The board remembers these decisions across restarts and waits ten minutes after resuming a Claude seat or adopting a changed Claude session.

The Claude meter checks the request limit and recorded model. It checks the foreground `argv`, `resume_argv` and `cmd` in order, stopping at the first valid `--model` that matches the record. A matching bare alias (`opus`, `sonnet`, `default` or `opusplan`) leaves the window unknown. With no model argument it reads `model` from `CLAUDE_CONFIG_DIR/settings.json`. Both `[1m]` and `-1m` indicate a million tokens and can match a versioned record. Haiku always uses 200,000 tokens, as do explicit full Opus and Sonnet launch IDs without a window suffix. A bare Opus or Sonnet record alone leaves the window unknown. A configured token threshold can still trigger on measured input. If the request limit contradicts a million-token variant, the steward pauses all new notices. The board distinguishes these two states and the steward logs each warning once until it changes or clears.

The steward checks the foreground process and session record on the registered tmux or iTerm terminal. An agy substitute in a Claude seat uses the agy limit of 150,000 input tokens. A percentage setting can trigger earlier. GLM and MiniMax default to 75% of the rollout window. The meter reports input, window, percentage and estimation status. A Cursor result totals every request of its turn, so it counts only when no tool ran and at most one start row was logged since the previous result and the total fits the window; otherwise the reading is unknown. Member and team overrides are resolved by `resolve_threshold`.

The current session updates the card and replies with `HANDOFF-READY`. The steward then uses the native reset or the verified cursor-crew shell restart. Before a Cursor clear the steward reads the meter again; an unknown reading or one below the threshold drops the round without a clear, retry or failure count. A confirmed empty terminal can receive the read-card prompt before its new record exists. A Codex-family rollout appears only after the first turn, so the switch is confirmed on the target terminal: its newest `/status` panel names one new session, the old record has not grown since the clear, and the composer holds no draft. The new record must then begin a user turn with this round's read-card sentence before it is adopted. If no proof arrives within the confirm window, the member's direct captain is told once for that cycle. The new session must acknowledge with `TAKEOVER-DONE`. A substitute only updates steward state. An ambiguous target or send result pauses the handoff for inspection.
