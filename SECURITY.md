# Security policy

hermes-mcp-mac exposes Xcode builds to a remote AI agent, so security reports are very welcome.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository.

Include what you can: the affected version or commit, the steps to reproduce, and the impact you
think it has. I aim to acknowledge reports within a week.

## In scope

Anything that lets an MCP caller go beyond the five documented tools. For example:

- running a command other than the fixed `xcodebuild` / `xcrun simctl` invocations
- building a project or path that isn't in `config.json`
- passing options or build settings through `scheme` / `configuration`
- reading or writing files other than the caller's own build logs
- getting around authentication or the failed-attempt lockout
- the token, or other secrets, leaking into responses or logs
- device builds, signing, or keychain access

## Out of scope

- Behaviour of the projects you allow-list. `xcodebuild` runs their build-phase scripts by design,
  so only allow-list projects you trust.
- Attacks that need write access to your Mac, `config.json`, or the env file.
- Weaknesses in your Tailscale setup (use ACLs to limit who can reach port 8765).

## Supported versions

Only the latest release on `main` receives fixes.

See the **Security model** section of the [README](README.md) for the design.
