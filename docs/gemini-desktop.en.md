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

[中文](gemini-desktop.md)
