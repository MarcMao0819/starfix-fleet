<p align="right"><b>English</b> · <a href="troubleshooting.md">简体中文</a></p>

# Troubleshooting

Each entry gives the symptom, then the cause and what to do.

## The sample board shows my own members

`FLEET_HOME` or `FLEET_TABLE` is set in your terminal, so the sample picked up an existing roster. Start it again from a terminal without those two variables.

## The sample board's port is taken

The default port is 18840. Set `FLEET_BOARD_PORT` to another port, start again and open the new link the terminal prints.

## The build cannot fetch Swift dependencies

Packaging needs access to the Swift dependencies or a populated SwiftPM cache. Make sure the dependencies can download, or prepare the cache.

## macOS blocks the first launch

Follow the Privacy & Security steps in the [Mac app guide](../apps/mac/README.en.md).

## First-run setup stops at the tool check

`tmux`, `python3` and at least one of `claude`, `codex`, `cursor-agent`, `agy` or `opencode` must be on PATH. Install what is missing, then check again.

## iTerm2 tabs cannot be imported

Turn on iTerm2's Python API and allow automation when macOS asks. See the [environment guide](../scripts/README-env.en.md).

## A delivery receipt stays at Delivery unconfirmed

Starfix did not get enough evidence that the message arrived. Check the member's conversation record before sending again.

## A message was not sent and the terminal was left as it was

Starfix found someone else's draft, a confirm menu or an unclear state, so it refused to send. Clear the draft or menu in View terminal, then send again.

## A message to Codex Desktop did not appear in the current turn

Codex Desktop only queues messages for the next turn. After it reports the message as queued, the message counts as delivered only once a new record in that session shows the original words.

## A member shows Can’t tell if busy

The readings are not enough, or more than one foreground program matched, so the roster falls back to the registered details. Check the member's terminal or session record.

## Quota or token readings are missing

Quota and tokens are fetched separately. One missing does not affect the other, and a missing value is never drawn as zero. Check the quota source settings described in the [sample board guide](../scripts/fleet-board/README.en.md).

## A tmux member cannot be restored

An empty conversation that never wrote its first turn may not resume. See [tmux members](tmux-members.en.md).

## A remote host cannot connect

Connection failures are shown per host. Check the SSH connection details, the board port and the authorization material. If you can read but not send, check that the remote host has turned on and authorized pairing.
