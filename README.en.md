# Starfix

Starfix is a desktop application for managing AI coding sessions. It brings member status, conversations, message delivery, and tasks into one board and can resume work in iTerm2 or tmux. This source snapshot is based on Starfix build 2010.

## Build on macOS

Use macOS 14 or later, an Apple toolchain with Swift 6.2 or later, Git, and Python 3.12. Install iTerm2 or tmux for the terminal integrations you use. Packaging needs access to the Swift dependencies or a populated SwiftPM cache.

Run `bash apps/mac/scripts/build-app.sh` from the repository root. The app, ZIP, and DMG land in `apps/mac/build/`. The About window reports the build number derived from this repository's commit count and its short commit ID. To configure a local-network update source, set `FLEET_UPDATE_URL` to an address such as `http://<your-mac>.local:8790/`.

## Test

Install the Python `websockets` dependency and make `python3`, `tmux`, and the macOS system tools available on PATH. Follow the [isolated session test command](README.md#运行测试) in the Chinese README. Run `python3 -m compileall -q scripts` for a Python syntax check and `bash apps/mac/scripts/test.sh` for the macOS Swift tests.

## Report an issue

Include the build number and commit ID from About Starfix, the system and relevant tool versions, the steps to reproduce, and the expected and actual results. Attach only the relevant log excerpt after removing names, paths, session IDs, addresses, and credentials.

## Submit a pull request

Branch from main and keep each pull request to one change. Include tests and describe the change, the verification steps, and the results. A maintainer merges after maintainer review and independent review both pass. Keep auto-merge disabled. Run the complete release test suite after merging and align main with formal releases.

See [LICENSE](LICENSE) for licensing terms.
