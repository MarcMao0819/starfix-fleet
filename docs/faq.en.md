<p align="right"><b>English</b> · <a href="faq.md">简体中文</a></p>

# FAQ

## What is the license?

The MIT License. See [LICENSE](../LICENSE).

## Is there a ready-made installer to download?

The repository does not include a prebuilt download. Build from source as described in [Getting started](getting-started.en.md). Public releases and download links:

〔待核〕

## Which coding agents does it work with?

See [Concepts · Coding agents](concepts.en.md#coding-agents). Each program supports different things. Do not read the table as a count of interchangeable agents.

## Does Delivered to the session mean the task is done?

No. It means the words reached the target session. Whether the task is done depends on the receipt the member hands back and the captain's acceptance.

## Can the web board send messages to members?

The standalone sample board is read-only and cannot send. Sending and management stay with the Mac app that started the board.

## Does Auto handoff copy the whole old context to the new session?

No. A handoff passes on the handoff card and the matters. It is done only when the new session's record confirms it took over.

## When quota runs out, does Starfix switch to another agent automatically?

No. Substitution after a quota alert is still in progress. Automatic switching is not available.

## Can attachments sync between computers?

No. An attachment is passed to the member as a reference to a file on your Mac.

## Can I direct members on another computer?

You can read a remote board. Sending also needs that host to turn on and authorize pairing. That is how colleagues on the same local network work together with your fleet. See [Common tasks · Remote hosts](usage.en.md#remote-hosts).

## Is there a Windows version?

There is a separate Windows commander, described on its own in [apps/windows/README.md](../apps/windows/README.md).

## Do I need tmux just to watch the demo?

Starting Demo Mode from first-run setup goes through the tool check, which needs `tmux`, `python3` and at least one coding agent program. The sample board alone needs only Python 3.12.
