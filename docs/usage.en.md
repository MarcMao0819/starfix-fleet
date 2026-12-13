<p align="right"><b>English</b> · <a href="usage.md">简体中文</a></p>

# Common tasks

Each section says how to do it first, then where it stops. Topic pages linked at the end of a section go deeper.

## Send a message

- **Fleet Room**: mention one or more members, and Starfix delivers to each recipient separately. With no mention, it goes to the primary captain, or else the first captain.
- **Conversation**: click a member to open a one-to-one view with the original session record and new replies.
- **Chat Room**: for a local captain or Secretary with a Chat Room enabled, switch between Conversation and Chat Room. A Chat Room collects only the exchanges between that member and the Owner.
- **Attachments**: the Conversation input accepts files, images and pasted images. The app saves the attachment and passes a local file reference with your text. This is not file sync between computers. Chat Rooms cannot take attachments yet, so send them from Conversation.
- **Withdraw**: a message that is still queued, whose ownership can be verified, on a channel that supports it, can be dragged back to the input box and edited. A message the recipient has already taken cannot be withdrawn.

Before delivering to a terminal, Starfix checks the target and its input box. If it finds someone else's draft, a confirm menu or an unclear state, it refuses to send and leaves everything as it was.

## Answer questions

- The **Dynamic Island** at the top of the screen shows new questions, blocked members and receipts. Expand it to pick and confirm an answer to an ordinary question. A matter question opens that question, and a terminal question takes you to View terminal.
- Click the Owner to see Decide, Updates and Work by team. You can take a suggested answer, write your own, see the delivery result for each recipient, **Retry** recipients that failed, and dismiss reminders. Dismiss on a terminal question only hides it on this Mac.

## Matters and the daily report

- Members register, update and close matters. Each team is summed up as Active, Waiting, Blocked and Overdue. Matters can be imported from an older board.
- The **Secretary’s daily report** shows the latest report and up to 30 earlier ones, split into Decide, Done today, In flight and First tomorrow. The Secretary writes the content. See [Secretary’s daily report](daily-report.en.md).
- **Away mode** can pass questions with options to a separately configured card assistant. For an ordinary question, whichever answer comes first, on the card or on the board, counts. You configure the external assistant yourself.

## Quota and usage

- Click the usage area in the top bar to open the Quota and usage panel. Quota and tokens are fetched separately. If one is missing, the other still shows, and a missing value is never drawn as zero.
- **Quota alerts** fire by default at 80%, 90% and 95% of the 5-hour window and 85% and 95% of the weekly window. You can change the levels. The top bar, member avatars and member pages show them.
- **Switch seats**: an eligible local Claude Code member can move between Main and Seat 2, then resume the original conversation once idle. Busy members, unhandled drafts or unclear session bindings are skipped or refused.
- OpenCode has fixed profiles that need extra installation and configuration.

## Auto handoff

Turn on the fleet-wide switch first. It is off by default and can cover non-Claude members only, or all members. Then turn on **Auto handoff** for each member. The Handoff line comes from the member, the fleet setting or the program default. See the [context steward](../scripts/steward/README.en.md).

## Terminals

- Terminal members opened on a Mac can keep running in a background tmux session and can be reattached after you close the viewer. Use View terminal or a separate window. See [tmux members](tmux-members.en.md).
- Eligible Claude Code and Codex sessions can move from iTerm2 to tmux. If verification fails, Starfix tries to restore the session. Anything it cannot restore needs a manual look.
- Registered tmux members can be reopened one at a time or restored as a group. An empty conversation that never wrote its first turn may not resume.

## Remote hosts

To add a remote host, enter a name, the SSH connection details and the board port, then choose the authorization material. Starfix reads the remote board through SSH forwarding and shows members, busy state and sessions for each host.

Sending to a remote member also depends on whether that host has turned on and authorized pairing. A remote reader never gains management actions on your Mac this way.

This lets colleagues on the same local network work together with your fleet:

- The colleague decides whether your words go straight to a member or always to their Secretary.
- Register a colleague’s Secretary to see your exchanges, messages waiting to go out and their reports.
- While the colleague is offline, words wait in the queue. The delivery receipt tells apart reaching their computer and being picked up there. Without enough evidence it stays at Delivery unconfirmed.
- Paired Macs on compatible versions can pass update packages, and the receiving Mac checks each package. A local network update source can be set up too.

## Interface

Choose the Full window, the Minimal floating window, a docked Member bar or a Floating composer. Modules can be split out, and positions are saved per screen layout. The interface supports Chinese and English.
