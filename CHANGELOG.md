# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.1.0] - 2026-12-16

### Security

- New `ALLOWED_CLIENTS` setting (env file): a comma-separated list of peer IPs or CIDR networks that
  may talk to the server. It is checked before the token and the failed-attempt limiter, so another
  device on the tailnet can no longer make 30 bad attempts and lock the real agent out for 15
  minutes. The server logs a warning at startup when it isn't set. `install.sh` and `env.example`
  now mention it.
- `sync_repo` and `ios_run_in_simulator` crashed in their error path when no repo-backed project was
  configured, so those rejected calls never reached the audit log. They now fail cleanly and are
  audited. `ios_run_in_simulator` errors also go through redaction now.
- SECURITY.md: documents that `sync_repo` lets the caller choose any branch on `origin` to build,
  and that `xcodegen` runs that branch's `project.yml` hooks during the sync, so push access to the
  repo is code execution on the Mac.

### Added

- Demo tools for one repo-backed project: `sync_repo(branch)` (git fetch + detached checkout +
  xcodegen), `ios_run_in_simulator` (install and launch the last build with allow-listed `-demo-*`
  args), `ios_screenshot` (PNG image content).
- Android tools, emulator only: `android_build` (four allowed Gradle tasks), `android_emulator_start`
  (headless `lak_pixel` AVD, created once), `android_install_launch` (allow-listed `demo_*` extras),
  `android_enable_keyboard`, `android_screenshot`.
- `config.json`: optional per-project `repo`, `xcodegen_dir`, `scheme`, `bundle_id`, `android_dir`,
  `android_package`, `android_ime`, and a top-level `android` section (`sdk`, `java_home`, `avd`,
  `device`, `system_image`).
- `build_app` now uses a fixed per-project `-derivedDataPath` so the run tool can find the app.

- `ios_crash_logs(process, limit)`: read-only summaries of the newest crash reports for two
  allow-listed process names.
- `run_tests` and the Android test tasks return `test_results`: total/passed/failed/skipped counts and
  failing test names. `android_build` also accepts `:languagecore:test`.
- Demo flags `-demo-replies` (iOS) and `demo_replies=true` (Android).

- Watchdog LaunchAgent (`scripts/watchdog.sh`, `com.me.hermes-mcp.watchdog`) that checks the server
  at 8:00, 14:00 and 20:00 and restarts it if it stops answering. `install.sh` writes it.
- README: copy-paste prompts for installing the server with an AI agent (Claude Code, Hermes) and
  for connecting Hermes Agent, Claude Code, Cursor or Claude Desktop to it.

### Fixed

- A project whose folder, Xcode project or git repo is missing is now skipped with an error in the log.
  Before, one moved folder stopped the whole server. Malformed or unsafe entries still stop it, and so
  does a config with no usable project.
- The watchdog log shows the server's own configuration error when a restart doesn't help.
- `install.sh` now writes the LaunchAgent with the folder you actually cloned into. Before, the
  LaunchAgent always pointed at `~/hermes-mcp-mac`, so a clone anywhere else failed to start.

### Changed

- README rewritten for first-time users: why it's safe, a five-step quick start, and client configs
  for Hermes Agent, Claude Code, Cursor and Claude Desktop.
- SECURITY.md now includes a full threat model (assets, adversaries, mitigations, residual risk).

## [1.0.0] - 2026-12-06

### Added

- Streamable HTTP MCP server (official `mcp` Python SDK 2.x) on port 8765, endpoint `/mcp`, bound
  only to a Tailscale or loopback address.
- Bearer-token authentication with constant-time comparison, plus per-client and global lockout
  after failed attempts.
- Host header (DNS-rebinding) protection.
- Tools: `list_projects`, `build_app`, `run_tests`, `list_simulators`, `get_last_log`.
- Allow-listed projects from `config.json`, strict validation of scheme and configuration,
  Simulator-only builds with signing disabled.
- One build at a time, a 20-minute timeout that kills the whole process group, and a minimal child
  environment.
- Redaction of secret-looking output.
- JSON-lines audit log and per-project build logs in `~/Library/Logs/hermes-mcp/`.
- launchd LaunchAgent template, `scripts/install.sh`, test suite, and CI on macOS.

[Unreleased]: https://github.com/amitbd1508/hermes-mcp-mac/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/amitbd1508/hermes-mcp-mac/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/amitbd1508/hermes-mcp-mac/commits/v1.0.0
