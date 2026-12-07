# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Watchdog LaunchAgent (`scripts/watchdog.sh`, `com.me.hermes-mcp.watchdog`) that checks the server
  at 8:00, 14:00 and 20:00 and restarts it if it stops answering. `install.sh` writes it.
- README: copy-paste prompts for installing the server with an AI agent (Claude Code, Hermes) and
  for connecting Hermes Agent, Claude Code, Cursor or Claude Desktop to it.

### Fixed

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
