# Starfix release metadata

The release maintainer edits [`VERSION`](../../VERSION) at the repository root before building a new public version. This three-part number identifies the release users see. The build number is the commit count from `git rev-list --count HEAD`. Several builds can share a public version. The updater compares build numbers only.

The Mac build writes both numbers to the app bundle. The installer and LAN publisher read the bundle so that a later edit to the source tree cannot relabel a package. The download ZIP, disk image, installer and update ZIP include both numbers in their filenames. The update ZIP still contains `Fleet.app` for older clients. The LAN manifest keeps `build`, `commit`, `built_at`, `zip`, `zip_sha256` and `dmg`. Its optional `version` string supplies the public version.

The peer card combines the remote snapshot’s optional `app_version` with its existing integer `version`. The local manifest supplies `release_version` alongside the existing `release` build. Push history retains the original build preview and records `app_version` when available. The signed push order stays unchanged. After verifying the archive digest, the receiving board copies the bundled public version to the optional `version` field of `update-push.json` only if the bundled build matches the requested build. Without this metadata the prompt shows the build alone.

The MCP implementation reports the version with build metadata as `major.minor.patch+build`. A local bridge install saves this value in `server-info.json` beside the installed scripts. Protocol revision negotiation is independent of the Starfix version.
