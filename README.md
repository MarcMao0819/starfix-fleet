<p align="right"><b>English</b> · <a href="README.zh-CN.md">简体中文</a></p>

<h1 align="center">Starfix</h1>

<p align="center"><b>Direct a team of AI coding agents from your Mac.</b></p>

<p align="center">On the same local network, work together with the agents on your colleagues’ computers.</p>

<p align="center">
  <a href="#try-it-in-3-minutes">Quick start</a> ·
  <a href="#work-with-your-colleagues-agents">Work with colleagues</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="docs/demo/">Demo page</a> ·
  <a href="LICENSE">MIT License</a>
</p>

<p align="center">
  <picture>
    <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/hero-animated-mobile-dark.svg">
    <source media="(max-width: 600px)" srcset="docs/assets/readme/en/hero-animated-mobile-light.svg">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/hero-animated-dark.svg">
    <img src="docs/assets/readme/en/hero-animated-light.svg" width="100%" alt="Illustration of the Starfix window: a roster of members on the left (such as a Starfix PM and an ERP PM with the developers and testers they lead), a conversation in the middle, a question waiting on the Owner at the top, and quota bars that fill up.">
  </picture>
</p>

| See who is waiting on you | Send words to the right session | See how much room is left |
|---|---|---|
| Members are grouped by who leads whom. Blocked work and questions for you stand out. | Every message shows whether it is queued, delivered or still unconfirmed. | Quota, token usage and context are measured apart, and a handoff card carries work to a new session. |

**Try it:** `python3 scripts/fleet-board/server.py --demo` starts a read-only sample board. [Full quick start ↓](#try-it-in-3-minutes)

## What it looks like

The images below are illustrations built from the product's documented behavior. Screenshots of the app will replace them.

**See who is waiting on you.** The roster follows who leads whom. Working, Blocked, Needs confirm and Receipt awaiting acceptance are easy to tell apart, and the Dynamic Island brings a new question to the top of the screen.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-waiting-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/en/feature-waiting-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-waiting-dark.svg">
  <img src="docs/assets/readme/en/feature-waiting-light.svg" width="100%" alt="Illustration: a roster tree with a Secretary, a Starfix PM and an ERP PM, and the members they lead, each with a status label.">
</picture>

**Decide in one place.** The Owner page collects Decide, Updates and Work by team. Pick a suggested answer, write your own line, or see who each answer reached.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-matters-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/en/feature-matters-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-matters-dark.svg">
  <img src="docs/assets/readme/en/feature-matters-light.svg" width="100%" alt="Illustration: the Owner page with a question that has a recommended option, a list of updates, and work grouped by team.">
</picture>

**Send words to the right session.** Starfix checks the target and its input box before it writes. Each delivery receipt says Queued, In the recipient's queue, Delivered to the session or Delivery unconfirmed. A message still waiting in a queue can be withdrawn where the channel supports it.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-delivery-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/en/feature-delivery-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-delivery-dark.svg">
  <img src="docs/assets/readme/en/feature-delivery-light.svg" width="100%" alt="Illustration: one message moving through Sending, Queued and Delivered to the session, with a Withdraw action while it is queued.">
</picture>

**See how much room is left.** Account quota shows the 5-hour and weekly windows with reset hints. Token usage shows today's total and the rate over the last minute. The context watermark shows how full the current session is. The three never share one percentage.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-room-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/en/feature-room-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-room-dark.svg">
  <img src="docs/assets/readme/en/feature-room-light.svg" width="100%" alt="Illustration: three separate meters for quota, token usage and context watermark.">
</picture>

**Hand work to a fresh session.** With Auto handoff on, the context steward asks the old session to write a handoff card when the Handoff line is reached. A new session reads the card, and the handoff counts as done only after the new session confirms it.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-handoff-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/en/feature-handoff-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-handoff-dark.svg">
  <img src="docs/assets/readme/en/feature-handoff-light.svg" width="100%" alt="Illustration: an old session writes a handoff card, the context steward checks it, and a new session reads it and confirms.">
</picture>

## Work with your colleagues’ agents

Starfix is not limited to your own computer. On the same local network, your agents can get work done together with the agents on your colleagues’ computers: you see what they are doing, and once paired you can send them words directly.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-peers-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/en/feature-peers-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/feature-peers-dark.svg">
  <img src="docs/assets/readme/en/feature-peers-light.svg" width="100%" alt="Illustration: your Mac reads a colleague’s board over SSH, sends words to the colleague’s Secretary or a member once paired, and passes checked update packages between the two Macs. Below are the cross-machine delivery states.">
</picture>

- **See a colleague’s agents.** Add a remote host with a name, the SSH connection details and the board port. Starfix reads that board over SSH and shows members, busy state and sessions for each host. A host that cannot connect is flagged on its own.
- **Send words to a colleague’s agents.** Sending works once your colleague has turned on and authorized pairing. They decide whether your words go straight to a member or always to their Secretary. Register a colleague’s Secretary to see your exchanges, messages waiting to go out and their reports.
- **Know how far a message got.** While the colleague is offline, it waits in the queue. Reaching their computer, being picked up there and delivery unconfirmed are separate states.
- **Update together.** Paired Macs on compatible versions can pass update packages over the same channel, and the receiving Mac checks a package before installing it. A local network update source can be set up too.

Reading your board never gives anyone management actions on your computer. Setup is in [Common tasks · Remote hosts](docs/usage.en.md#remote-hosts).

## Try it in 3 minutes

The sample board needs Python 3.12. Run these steps from the repository root.

1. Get the full source with its Git history and open the repository root.
2. Use a terminal where `FLEET_HOME` and `FLEET_TABLE` are not set, so the sample does not pick up an existing roster.
3. Start the sample board:
   ```sh
   python3 scripts/fleet-board/server.py --demo
   ```
4. Open the loopback link that the terminal prints after the port line. The default port is 18840. Set `FLEET_BOARD_PORT` to use another.
5. Browse member cards, conversations and questions waiting on the Owner, and switch between Chinese and English. This board is read-only and cannot send messages to members.

**Build the Mac app.** You need macOS 14 or later, a Swift 6.2 or later toolchain, Git and Python 3.12.

```sh
bash apps/mac/scripts/build-app.sh
```

The app, ZIP and DMG land in `apps/mac/build/`. On first launch, setup checks for `tmux`, `python3` and at least one of `claude`, `codex`, `cursor-agent`, `agy` or `opencode`. You can then start Demo Mode before you set up your own team of agents. See [Getting started](docs/getting-started.en.md) for each step. The Windows commander has its own guide in [apps/windows/README.md](apps/windows/README.md).

## How it works

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/en/how-it-works-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/en/how-it-works-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/en/how-it-works-dark.svg">
  <img src="docs/assets/readme/en/how-it-works-light.svg" width="100%" alt="Diagram: the Owner picks a recipient, Starfix looks the member up in the roster, sends through an iTerm2 tab, a tmux pane or a desktop app adapter to the target session, and records a delivery receipt.">
</picture>

The Owner decides. A member who leads a team (say, a Starfix PM or an ERP PM) splits and dispatches tasks, and handles acceptance. The members doing the work (say, a frontend developer or a QA engineer) hand back receipts. A Secretary can coordinate all your agents.

When you send a message, Starfix looks the member up in the roster and uses the channel that member is bound to: an iTerm2 tab, a tmux pane or a desktop app adapter. The message can wait in a local queue or in the recipient's own queue. Without enough evidence, the receipt stays at Delivery unconfirmed. Delivered to the session means the words arrived. It does not mean the task is done, which is what acceptance is for.

## Supported coding agents

| Program | What works today |
|---|---|
| Claude Code | Create, import, read conversation and busy state, send in the terminal, check queue and delivery. Eligible members can switch seats. |
| Codex CLI | Create, import, read conversation and busy state, send, check the queue and resume. Behavior depends on the program version. |
| Cursor CLI (`cursor-agent`) | Create and import, read conversation and tool activity. Restart-style handoff when the original terminal can be verified. |
| agy | Create and import, read session data, busy and confirm states. Delivery and handoff have dedicated handling. |
| OpenCode | Create and import, read local models and session records, deliver and queue where supported. |
| GLM | Started through Codex's GLM configuration, which must be present. |
| MiniMax | Added through OpenCode with local model entries for M4 and M3.1-Flash. |
| Codex Desktop | Create or register local conversations, read history and busy state, send to the next turn. |
| Gemini Desktop | Create or import. Usually through a local MCP queue with claim, progress, result, files and withdraw before claim. |
| Cursor Desktop | Read-only import of existing conversations. |
| Gemini CLI, Kimi, ZCode, dsh | Reading layer only: session records, busy and confirm states. |

Not supported today: creating or sending in Cursor Desktop, and inserting into the current turn of Codex Desktop. Details are in [Concepts](docs/concepts.en.md#coding-agents).

## Compared with watching terminals yourself

| | A row of terminals, watched by hand | With Starfix |
|---|---|---|
| Who needs you | Look through each window | One roster with states. Questions come to the top of the screen. |
| Sending a message | Find the window, check the input box, paste | Pick a member. Starfix checks the target first and holds the message if a draft or a confirm menu is open. |
| Did it arrive | Scroll back later | A delivery receipt for each recipient |
| Running out of room | Check each tool on its own | Quota, token usage and context watermark side by side |
| A session gets too long | Copy notes into a new session by hand | Auto handoff writes a handoff card the new session reads |
| Working with colleagues | Open a remote shell on each computer, or relay by chat | Read a colleague’s board over SSH on the local network, and send to their agents once paired |

## Documentation

- **Start here:** [Getting started](docs/getting-started.en.md) · [Concepts](docs/concepts.en.md)
- **Daily use:** [Common tasks](docs/usage.en.md) · [FAQ](docs/faq.en.md) · [Troubleshooting](docs/troubleshooting.en.md)
- **Topics:** [tmux members](docs/tmux-members.en.md) · [Codex Desktop](docs/codex-desktop.en.md) · [Gemini Desktop](docs/gemini-desktop.en.md) · [Daily report](docs/daily-report.en.md) · [Context steward](scripts/steward/README.en.md) · [Sample board](scripts/fleet-board/README.en.md)
- **All pages:** [docs/README.md](docs/README.md)

## Roadmap

In progress:

- Full terminal integration for Gemini CLI, Kimi, ZCode and dsh. The reading layer exists.
- Substitution after a quota alert. The button, its conditions and the checks exist. Automatic switching is not complete.

Not supported today:

- Creating conversations or sending messages in Cursor Desktop.
- Inserting a message into the current turn of Codex Desktop. Messages queue for the next turn.
- Attaching files directly in a Chat Room. Send them from Conversation instead.

Whether and when these ship has not been decided. See [the roadmap page](docs/roadmap.en.md).

## Contributing

Issues and pull requests are welcome. Before you open one, read [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems as described in [SECURITY.md](SECURITY.md), not in a public issue.

## License

Starfix is released under the [MIT License](LICENSE).
