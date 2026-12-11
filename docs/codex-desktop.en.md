# Codex Desktop sessions

In Fleet, open **Import Existing Agent Sessions** and select **Codex 桌面版** in the program filter. Sessions are grouped by working directory and show their title, last activity and turn count. Select a session, choose its role and import it. Crew members also need a captain. The conversation stays in its desktop window.

To register a session from the command line, supply the fleet directory, working directory and full lowercase thread UUID.

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/fleet-member.py add \
  --key desk --name "Desktop assistant" --role captain --codex-desktop \
  --agent-session "$THREAD_ID" --cwd "$WORK_DIR"
```

**Conversation and activity.** Fleet uses the matching rollout when available. For a thread with paginated history, the member page reads user and assistant messages in record order and can load earlier pages. The catalog identifies locally owned desktop threads by client origin. SQLite reads operate on private snapshots including the WAL. Requests reuse copies while file identity, size and modification time match.

The board shares one Unix WebSocket to read registered threads from the local app-server. An active or idle response provides the current status. If the service is unavailable, the thread is unloaded or Python lacks a compatible websockets synchronous client, Fleet uses the latest recorded turn. A started turn is busy. Completion, interruption or failure ends it. Missing evidence leaves the status unknown.

**Sending.** Fleet runs Codex CLI queue with the local server socket and full thread UUID. A busy recipient gets the message after the current turn. A queue ID for that thread establishes **queued**. A new user item matching the complete text after the pre-send position establishes **delivered to the session**. Opening or refreshing member history rechecks pending receipts. A command failure, timeout or invalid queue receipt displays **could not send**. Each attempt adds a dispatch.log row marked via=codex-desktop.

Delivery confirms the session recorded the message. Desktop-window synchronization and human read status are unverified. Sending supports next-turn queuing. In-turn steering is outside this implementation.

[中文](codex-desktop.md)
