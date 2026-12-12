<p align="right"><b>English</b> · <a href="concepts.md">简体中文</a></p>

# Concepts

Starfix lets one person direct several AI coding agents from a Mac. This page explains a few words: who decides, who does the work, how work is tracked, how messages travel, and what happens when a session fills up.

## Fleet and roles

- **Owner**: the person who decides, sends messages and reviews results. That is you.
- **Fleet**: the group of members the Owner directs. Its data lives in the fleet folder you choose.
- **Member**: any agent on the roster, including the Secretary and captains.
- **Secretary**: a fleet can have one Secretary, who coordinates all teams and writes the Secretary’s daily report.
- **Captain**: leads one team, splits and dispatches tasks, and handles acceptance. One captain can be the **primary captain**, the default recipient of your messages.
- **Deputy**: led by a captain, and can lead crew members.
- **Crew member**: a single agent that takes tasks and hands back receipts. A crew member can report to the Secretary, a captain or a deputy.
- **Roster**: records each member's identity, parent and session.

Members appear in the sidebar grouped by who leads them. The roster shows states such as Working, Idle, Needs confirm, Can’t tell if busy, Blocked and Receipt awaiting acceptance.

## Tasks, matters and receipts

- **Task**: work with a concrete deliverable. The written assignment is a **task book**. Handing a task to a member is a **dispatch**.
- **Receipt**: the result record a member hands back. Receiving a receipt and passing **acceptance** are two different states. The captain does the acceptance.
- **Matter**: an item that needs follow-up and can be updated and closed. Members register, update and close matters. Each team's matters are summed up as Active, Waiting, Blocked and Overdue.
- **Question waiting on the Owner**: something only you can decide. Find it under Decide on the Owner page, or reach it from the Dynamic Island at the top of the screen.

## Message delivery

When you pick a member and send a message, Starfix looks that member up in the roster and uses the channel it is bound to: an iTerm2 tab, a tmux pane or a desktop app adapter. The message goes to the target session, and Starfix records a **delivery receipt**.

A delivery receipt can show Sending, Queued, In the recipient’s queue, Delivered to the session, Delivery unconfirmed and Delivery failed. The queue can be on your Mac or in the recipient program. Without enough evidence, the receipt stays at Delivery unconfirmed.

Delivered to the session means the words arrived. It does not mean the task is done. Whether a task is done is decided by its receipt and acceptance.

When you send to a colleague’s agents on another computer, the receipt also tells apart reaching their computer and being picked up there.

A delivery receipt and a task receipt are different things.

## Quota, tokens and context

Three things are measured separately and never share one percentage:

- **Quota**: how much an account has used in a time window, shown for this week and for 5 hours.
- **Token usage**: how much work was done, shown as Tokens today, Token rate and the recent trend.
- **Context watermark**: how much room is left in the current session.

## Handoff

When a session gets too long, the **context steward** can hand the work to a new session. The old session registers its in-flight work as matters and writes a **handoff card**. The steward checks it and clears the session. The new session reads the card, and the handoff is done only when the new record confirms it took over.

A handoff passes on the handoff card and the matters. It does not copy the whole old context. The fleet-wide switch is off by default, and **Auto handoff** must also be turned on for each member.

## Coding agents

First-run setup checks for five programs: `claude`, `codex`, `cursor-agent`, `agy` and `opencode`. The new member form offers extra model options that depend on those programs. Desktop apps use their own session services or records.

| Program | What works today |
|---|---|
| Claude Code | Create, import, read conversation and busy state, send in the terminal, check queue and delivery. Eligible members can switch seats between two seats. |
| Codex CLI | Create, import, read conversation and busy state, send, check the queue and resume. Behavior depends on the program version and the input box state. |
| Cursor CLI (`cursor-agent`) | Create and import, read conversation and tool activity. Restart-style handoff when the original terminal can be verified. |
| agy | Create and import, read session data, busy and confirm states. Terminal delivery and handoff have dedicated handling. |
| OpenCode | Create and import, read local models and session records, recognize questions, deliver, and queue where supported. |
| GLM | Started from the new member form through Codex's GLM configuration, which must be present. |
| MiniMax | Added from the new member form through OpenCode with local model entries, offering M4 and M3.1-Flash. |
| Codex Desktop | Create or register local conversations, read history and busy state, send to the next turn. |
| Gemini Desktop | Create or import. Usually through a local MCP queue with claim, progress, result, files and withdraw before claim. |
| Cursor Desktop | Read-only import of existing conversations and their saved messages. |
| Gemini CLI, Kimi, ZCode, dsh | Reading layer only: session records, busy and confirm states. |

Not supported today: creating or sending in Cursor Desktop, and inserting into the current turn of Codex Desktop (messages queue for the next turn). Each row is a different program with different abilities. Do not read the table as a count of interchangeable agents.

## More

- [Common tasks](usage.en.md)
