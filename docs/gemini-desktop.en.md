# Gemini Desktop Sessions (Local MCP Bridge)

Through the local `Starfix` MCP server (installed under `~/.local/share/starfix-mcp` by default), Gemini for Mac exchanges tasks, reports progress, delivers files, and updates busy/idle status with Starfix without stealing focus or polling windows.

## Install the Local MCP Server

Install the server and control scripts with executable permissions:

```sh
python3 scripts/sessions/starfix_mcp_ctl.py install
```

Point Gemini for Mac's Local MCP command to `~/.local/share/starfix-mcp/starfix-mcp` (or `starfix_mcp_server.py`).

## Register or Create a Member

Create a member from **New Captain / New Crew → Open in a desktop app → Gemini**, import an existing session under **Import sessions → Gemini desktop**, or register from the CLI:

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/fleet-member.py add \
  --key gem --name "Gemini Captain" --role captain --gemini-desktop \
  --agent-session "$SESSION_ID" --cwd "$WORK_DIR" --execution-location local
```

Passing `--stop` on removal clears unclaimed queued tasks for that session:

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/fleet-member.py remove --stop gem
```

## Change the Work Folder

Once a Gemini desktop member exists, its work folder can be changed: open the member's chat, click ⋯ at the top right, and the **Work folder** row shows the current folder. Click it to open the system folder picker; the choice is saved once a folder is picked. Other member types do not have this row. The note under it is a reminder: whether Gemini can read or write the folder depends on connecting this folder (or a parent folder) in Gemini's own settings. Starfix only records the folder and dispatches work; it never touches Gemini for Mac's own configuration.

Or use the CLI:

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/fleet-member.py set gem --cwd "$NEW_WORK_DIR"
```

The folder must already exist; otherwise the command fails with "Folder not found. Choose it again." and the registration is left untouched. The absolute path is what gets stored. The change also updates `cwd` in the local MCP session metadata (`starfix_mcp_ctl.register_session`). Work dispatched afterwards carries the new folder; tasks already waiting in `inbox/` and not yet claimed keep the folder written when they were dispatched. To move them, withdraw and resend them.

## Queue Lifecycle, Receipts, and Withdrawal

- **Sending and receipts**: Messages enter `inbox/` as `queued` (`via=gemini-desktop` in `dispatch.log`) and upgrade to `delivered` once `wait_for_task` locks the task in `inflight/`.
- **Withdrawal**: While a message is still waiting in `inbox/`, dragging its paper plane back into the composer or running `fleet-member.py recall <id>` withdraws it and restores the text.
- **Heartbeats and lease recovery**: `wait_for_task` returns `idle_retry` within 20 seconds when idle so desktop MCP calls never hit client timeouts; `report_progress` extends the active lease, expired leases return to `inbox/`, and `complete_task` records outcomes and delivered files in `done/` or `failed/`.

## Sending from a Terminal

When a Gemini desktop member has a bound `gemini_chat_title` for background Accessibility (AX) delivery, running `send-desktop.py` from tmux or another terminal usually lacks Starfix's Accessibility permission because macOS attributes that permission to the launching app. Use the standard entry point directly:

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/send-desktop.py gemini "$SESSION_ID" "message body" "$REQUEST_ID"
```

- **Queueing and board relay**: When a non-Starfix caller (such as a tmux or terminal session) gets an Accessibility permission error from background delivery in `gemini_desktop.send()`, it no longer fails immediately. Instead, it enqueues the message onto that session's AX queue under `<request_id>` so the Starfix-launched board can drain and deliver it on its 30-second cycle. Request IDs must match the shared safe ID rule (starts with an ASCII letter or digit, followed by letters, digits, `.`, `_`, or `-`, length 1–80, with identical validation for sending and querying and no implicit trimming). Starfix's own app path (matched only when `FLEET_DISPATCH_SOURCE=client` and `FLEET_DELIVERY_ID` equals `<request_id>`) and board path keep their existing behavior, and all other errors (such as a title mismatch or non-empty composer draft) still fail immediately.
- **Send command output**: When enqueued, the send command itself prints only `QUEUED` (`DELIVERED` on immediate delivery, or `ALREADY_DELIVERED` when resending the same ID and text after delivery).
- **Read-only receipt lookup**: Pass `--receipt` before `<vendor>` (so message text like `--receipt` is never intercepted) to query the current stage from existing queues and receipts without creating new storage, writing files, or triggering a drain:

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/send-desktop.py --receipt gemini "$SESSION_ID" "$REQUEST_ID"
```

- **Receipt command output**: The receipt query prints the stage together with its detail—`QUEUED 已排队：等看板代投` while waiting for the board (or the current wait note if the board later observes busy, hidden, offline, or missing composer), `DELIVERED 已送到会话` once delivered (for MCP tasks, any task ever claimed counts as delivered, with a separate note if its lease was reclaimed), `FAILED 失败：<reason>` if board delivery failed, timed out, or the queued task was cleared, and `UNCONFIRMED <detail>` when the native queue is temporarily unreadable (never failing solely due to missing read permissions).

[中文](gemini-desktop.md)
