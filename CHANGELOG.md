# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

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
