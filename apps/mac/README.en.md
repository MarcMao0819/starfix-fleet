# Starfix (macOS client)

**语言 / Language:** [中文](README.md) · [English](README.en.md)

## Three steps for a new user

1. Download `Starfix-<version>-<build>.zip`, unpack it, and you get `Starfix.app`.
2. Double-click `Starfix.app`. The first time the system blocks it, open System Settings → Privacy & Security and choose Open Anyway. Or run `xattr -dr com.apple.quarantine Starfix.app` in Terminal, then double-click again.
3. Follow the guide on screen. It checks this computer, asks you to pick a fleet folder, then offers a demo, a first captain, or bringing in sessions you already use.

The bundle already contains the scripts, the operating rules and the templates. You do not set environment variables first, and you do not build from source. If tmux, Python 3, or any program that can serve as captain or crew is missing, the screen says what it is for and gives you a command you can copy. After installing, click the button to check again. The app does not quit just because something is missing.

The fleet folder defaults to `fleet-data` in your home directory. You can change it. If that folder has no roster yet, the app creates an empty one.

When you bring in sessions that are open in iTerm2, macOS asks once whether Starfix may control iTerm2. Choose Allow: that is how the app finds the original tab and delivers what you type. If you chose Don't Allow, turn on iTerm2 under Starfix in System Settings → Privacy & Security → Automation.

### How many members fit on this Mac?

| Mac memory | Claude only | Codex only |
|---|---:|---:|
| 8 GB | Up to 2 | Up to 4 |
| 16 GB | Up to 4 | Up to 8 |
| 32 GB | Up to 8 | Up to 10 |


When macOS reports memory pressure, Starfix shows how many members are open and suggests up to three idle members, longest idle first. You decide which sessions to close. Warnings appear at most once every 30 minutes. Escalation to critical pressure triggers an immediate alert. Memory pressure alerts are enabled by default in Settings.

## For developers

`Starfix.app` packages the window-following member drawer, the top island, and the main window into one native macOS app, with a Move Mode that lets you reposition every module and remembers positions per display arrangement. Agent sessions stay in tmux, so closing the window does not drop them.

Use Swift 6.2 or later. Build the app and disk image from the repository root:

```bash
bash apps/mac/scripts/build-app.sh
```

The script embeds the [public version and build number](../../docs/blueprint/release.md) in the app. It writes `Starfix.app`, `Starfix-<version>-<build>.zip`, and `Starfix-<version>-<build>.dmg` under `apps/mac/build/`. The build uses the local code-signing identity named “Fleet 本机签名” when it is available in the keychain and uses ad hoc signing on other machines. Set `FLEET_REQUIRE_LOCAL_SIGNATURE=1` to require the local identity.

Open the DMG, double-click “安装 Starfix-<version>-<build>.pkg”, and follow the installer prompts. For first-open instructions in English and Chinese, see “先看我.txt” on the disk image. You can also run `bash apps/mac/scripts/install-app.sh` to wait for the copy being replaced (Starfix, or an older `Fleet.app`) to quit (at most 60 seconds; on timeout nothing is installed and the running program is left alone; copies opened elsewhere are not waited for), back up the installed copy into `.fleet-backups.noindex/`, install `/Applications/Starfix.app`, and place a hidden compatibility symlink `Fleet.app -> Starfix.app` so existing scripts calling `/Applications/Fleet.app/Contents/Resources/scripts/fleet-member.py` keep working. Use `--no-open` to skip launching after installation or `--target-dir <directory>` to install somewhere else for testing. An update adds `--wait-pid` to wait for one process and `--exec` to start the new program directly; without those flags it is a manual install with the usage above. While waiting, stderr names the process being waited for (pid and path); if the swap fails, the program already at the target location is reopened. On a manual install, if another Starfix is open elsewhere, `open` usually just brings that one forward instead of starting a second copy.

The LAN manifest points to a separate compatibility archive. Fleet verifies its checksum and signature, backs up the installed copy, and starts the update under the old name. On launch, Starfix atomically exchanges the bundle and its hidden link, then runs from Starfix.app. Existing script paths remain usable. The download page offers the regular archive containing Starfix.app.

If `FLEET_UPDATE_URL` is set while building, it is stored in the app as the default update address. `update_url` in the fleet folder's `config.json` overrides it. A blank value or a broken file does not. With neither address, the app does not check. It checks one minute after launch and then every 30 minutes. An update is available only when the published build number is higher than the installed one. Before replacing itself, the app checks the download and requires the new package to be signed with the same certificate as the running copy. Anything else is refused. The install script's output is written to ~/Library/Logs/Starfix/, and only the 10 most recent logs are kept. “Starfix → Check for Updates…” checks immediately. A failed automatic check stays quiet. `--check-update` checks once, then the program quits after the dialog closes and does not open the main window. When `FLEET_PREFERENCES_SUITE` is set, preferences are stored under that separate name instead of the usual system preferences. `FLEET_ALLOW_PARALLEL=1` starts a side-by-side copy that does not bring an already running copy forward and does not open the main window.

```bash
bash apps/mac/scripts/publish-lan.sh
```

This copies the archive and the disk image into the release folder (by default `release` under the fleet data folder, or `FLEET_RELEASE_DIR`), writes the version file and a download page, and serves them on port 8790. If that port is taken, publishing stops instead of taking it. `FLEET_RELEASE_PORT` changes the port. `--status` prints both download addresses and `--stop` unloads the service. Publishing stops if the app contains a home-directory path.

When `FLEET_SCRIPTS_DIR` is unset, the app uses `Contents/Resources/scripts` inside the bundle. The onboarding message from a copy installed in Applications uses `/Applications/Starfix.app/Contents/Resources/scripts/fleet-member.py` (and the legacy path `/Applications/Fleet.app/Contents/Resources/scripts/fleet-member.py` resolves to the same file via the compatibility symlink).

Checks:

```bash
bash apps/mac/scripts/test.sh
node apps/mac/web-tests/run.mjs
bash apps/mac/scripts/smoke.sh
bash apps/mac/scripts/smoke-bundle.sh
```

Pass the path to an installed `Starfix.app` to `smoke-bundle.sh` to check that copy with isolated data.

`run.mjs` runs the same `node --test apps/mac/web-tests/` with an overall timeout: when the group has not finished by the limit (600 seconds by default, `WEB_TEST_TIMEOUT` changes it), it kills the whole group, exits with code 124 and reports the file it was loading and the test that had not finished. A test file that throws while loading is the only red (`load './x.test.mjs'`); the rest still run.

### Resource checks

Run in a logged-in macOS GUI session with tmux and Python 3 installed. The script uses this checkout’s local app bundle and builds it if missing or from a different commit. Set `STARFIX_CHECK_APP` to test a separate local build.

```bash
bash apps/mac/scripts/resource-check.sh              # 0, 5 and 10 members, two minutes each
bash apps/mac/scripts/resource-check.sh --minutes 10 # all three tiers, ten minutes each
bash apps/mac/scripts/resource-check.sh --hour       # pre-release, ten members for one hour
bash apps/mac/scripts/resource-check.sh --self-test  # test thresholds and fork accounting
```

The first command is the entry point for full-suite check 12. Each threshold prints a `PASS` or `FAIL` line with the measured value and limit. Exit codes are 0 for pass, 1 for a breached limit and 2 for an invalid measurement. Each tier also emits a `MEASURE` line with per-minute births, the maximum rolling-minute CPU for each PID, and CPU and RSS for the whole family. CPU uses one core as 100%, with a one-second sampled peak. RSS statistics use MiB and the budget uses decimal MB. The fork limit applies to any rolling minute.

The mean family CPU budgets for 0, 5 and 10 members are 4%, 8% and 9% of one core. The limits are 25% for any process over one minute, 800 MB peak family RSS and six new PIDs in any minute. The hour check also limits growth from the initial to the final RSS sample to 10%.

Each run creates a temporary fleet with its own tmux socket and LOWSPEC preferences. Timing starts after a warm-up of at least ten seconds and verification of the test fleet. Every synthetic member appends a transcript message each second. The harness verifies the first and last messages through its own board. Measurements cover the app tree and private tmux server, including CPU of reaped children. They exclude placeholder members, the harness, WindowServer and system-managed WebKit processes. The counter combines kernel fork events with child PID lists. Simultaneous very short children reaped before one coalesced kernel event is delivered can lead to an undercount.

### Environment variables and saved settings

The fleet folder and the tmux path are resolved in this order: environment variable, then the value saved in Settings, then the first-run guide. Token and quota sources read `FLEET_TOKENS_URL`, `FLEET_QUOTA_CMD`, and `FLEET_QUOTA_URL` first, then `config.json` in the fleet folder. A broken file is treated as unset.

| Variable | Description |
|---|---|
| `FLEET_HOME` | Fleet directory. The bundled app can leave this unset and use saved settings or the guide |
| `FLEET_SCRIPTS_DIR` | Scripts directory. Unset means the copy inside the bundle |
| `FLEET_TMUX` / `FLEET_TMUX_SOCKET` | tmux executable, and an isolated socket for tests. Without a socket the app uses `-L fleet` |
| `FLEET_BOARD_PORT` | Starting board port, default `18840`. If another program holds it, the app scans upward |
| `FLEET_BOARD_DEMO` | Set to `1` to serve the repository sample data instead of the live files in the fleet folder |
| `FLEET_PREFERENCES_SUITE` | Store preferences under this separate name instead of the usual system preferences |
| `FLEET_ALLOW_PARALLEL` | Set to `1` to run alongside an existing copy without bringing it forward or opening the main window |

The full script table is in `scripts/README-env.en.md`.

A hand-built demo fleet still exports `FLEET_HOME` and `FLEET_SCRIPTS_DIR`, and gives tmux its own socket so a fleet already in use is left alone. Copy `scripts/fleet-board/demo/` into a temporary directory, write a three-row `fleet-table.json`, then run `scripts/tmux/fleet-tmux.sh up`. The in-app demo does that itself, and also starts `scripts/fleet-board/demo/play.py --loop` when that file is in the bundle.

### Known limitations

- macOS 14 and newer only.
- The local certificate and ad hoc signatures are intended for local builds. macOS may still prompt on first open.
- The context steward and recovery scripts do not attach to tmux in this version. With no watermark, member avatars omit the outer ring and do not report an error.
