<p align="right"><b>English</b> · <a href="getting-started.md">简体中文</a></p>

# Getting started

Use the sample board to learn the screens, build the Mac app, watch a fleet run in Demo Mode, then create your own fleet. Run every command from the root of `starfix-fleet`.

## 1. Look at the sample board

You need Python 3.12.

1. Get the full source and open the repository root.
2. Use a terminal where `FLEET_HOME` and `FLEET_TABLE` are not set, so the sample does not pick up a roster you already have.
3. Start the sample board:

   ```sh
   python3 scripts/fleet-board/server.py --demo
   ```

4. The terminal prints a port line, then a loopback link. Open that link. The default port is 18840. Set `FLEET_BOARD_PORT` to use another.
5. Browse member cards, conversations and questions waiting on the Owner, and switch between Chinese and English.

This board is read-only and cannot send messages to members. It does not start the desktop app. The sample data lives in `scripts/fleet-board/demo/`.

## 2. Build the Mac app

You need macOS 14 or later, a Swift 6.2 or later toolchain, Git and Python 3.12. Packaging needs access to the Swift dependencies or a populated SwiftPM cache.

```sh
bash apps/mac/scripts/build-app.sh
```

The output lands in `apps/mac/build/`: `Starfix.app`, `Starfix.zip` and `Starfix.dmg`. The repository does not include a prebuilt download.

Double-click `Starfix.app` to open it, or open the DMG and run the installer package inside. If macOS blocks the first launch, follow the Privacy & Security steps in the [Mac app guide](../apps/mac/README.en.md).

## 3. First-run setup, then Demo Mode

First-run setup goes through four steps: read the role overview, check tools, choose a fleet folder, and choose an interface style.

The tool check looks for `tmux`, `python3` and at least one of `claude`, `codex`, `cursor-agent`, `agy` or `opencode`. Install what is missing, then check again. This step is required even if you only want to see the demo.

On the last step, start Demo Mode. If you are already in the main window, start it from the Fleet menu. Demo Mode creates a temporary roster with one captain and two crew members, and loops dispatch, blocked, answer and receipt events in a separate tmux environment. Leaving Demo Mode cleans up that run.

## 4. Create your own fleet

After you leave Demo Mode, there are two ways to start:

- **New members.** When you create a captain, you can write the duties and hand them to a registered Secretary to set up, or create the captain directly. Terminal members are created in steps: register, start, wait until ready, send the first message, finish.
- **Import fleet.** Import from recent session records, iTerm2 tabs or an existing roster. Filter by working directory and program, rename, and set each member's role and parent.

Importing from iTerm2 needs its Python API turned on and automation allowed when macOS asks. See the [environment guide](../scripts/README-env.en.md).

## Next

- [Concepts](concepts.en.md): what the Owner, captains, crew members, matters and handoffs are.
- [Common tasks](usage.en.md): send messages, answer questions, check quota, turn on Auto handoff.
- The Windows commander has its own guide in [apps/windows/README.md](../apps/windows/README.md). Do not follow the macOS steps there.
