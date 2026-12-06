# hermes-mcp-mac

[![tests](https://github.com/amitbd1508/hermes-mcp-mac/actions/workflows/tests.yml/badge.svg)](https://github.com/amitbd1508/hermes-mcp-mac/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/amitghoshcn)

A small MCP server that lets **Hermes** (an AI agent on a Raspberry Pi) build and test your iOS apps on this Mac's **iOS Simulator** over **Tailscale**, and do nothing else.

- Streamable HTTP MCP at `http://<tailscale-ip>:8765/mcp`, bound **only** to the Tailscale IP
- `Authorization: Bearer <token>` required on every request (constant-time compare, failed-attempt lockout)
- Exactly five tools: `list_projects`, `build_app`, `run_tests`, `list_simulators`, `get_last_log`
- Built on the official MCP Python SDK (`mcp` 2.x, where FastMCP is now called `MCPServer`)

```
 Raspberry Pi (Hermes)  ──Tailscale (WireGuard)──▶  Mac  100.x.y.z:8765/mcp
                                                     │  1. Bearer token check + lockout
                                                     │  2. Host header check
                                                     │  3. allow list + strict input validation
                                                     ▼
                                     xcodebuild (iOS Simulator only, no signing)
```

## Requirements

- macOS with Xcode (license accepted) and at least one iOS Simulator runtime
- Python 3.12 or 3.13
- Tailscale on both the Mac and the calling machine

## Quick start

```bash
git clone https://github.com/amitbd1508/hermes-mcp-mac.git ~/hermes-mcp-mac
```

```bash
bash ~/hermes-mcp-mac/scripts/install.sh
```

Then list your projects in `~/hermes-mcp-mac/config.json` and start the agent (see [Setup](#setup) and [Start / stop](#start--stop)).

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `list_projects` | none | The project names in the allow list |
| `build_app` | `project`, `scheme`, `configuration` (default `"Debug"`) | `exit_code`, `timed_out`, `summary`, `error_count`, `warning_count`, `first_errors`, `last_lines` (last 100 lines), `log_path` |
| `run_tests` | `project`, `scheme` | Same as `build_app`, plus `simulator` and XCTest / Swift Testing counts when found |
| `list_simulators` | none | Available iOS simulators: `name`, `udid`, `state`, `runtime`, newest runtime first |
| `get_last_log` | `project`, `lines` (default 200, max 2000) | `log_path` and the tail of the most recent build or test log for that project |

`project` must be an exact name from `list_projects`. `scheme` and `configuration` must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`. Anything else is rejected with an error before any process starts. Only one `build_app` or `run_tests` runs at a time; a second call gets a `busy` error immediately rather than queueing.

## Security model

The caller is treated as **untrusted**. What it can and cannot do:

| It can | It cannot |
|---|---|
| Build or test a project **whose name is in `config.json`** | Name a path, or any project not in the allow list |
| Pick a scheme/configuration matching `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` | Pass options (`-foo`), build settings (`KEY=VALUE`), spaces or shell characters |
| Build for the iOS Simulator with signing disabled | Build for devices, archive, export, sign, or touch the keychain |
| Read the tail of *its own* build/test logs (redacted) | Read or write any other file |
| Run one build at a time, killed after 20 minutes | Run any other command, install software, or start a shell |

Under the hood:

- **No shell, ever.** `xcodebuild` and `xcrun simctl` run from fixed argument lists (`create_subprocess_exec`, never `shell=True`), with the working directory set to the project folder.
- **Minimal child environment.** Builds get only `PATH`, `HOME`, `LANG`, `USER`, `LOGNAME`, `TMPDIR` and `DEVELOPER_DIR`. `MCP_TOKEN` is never inherited (it is also removed from the server's own environment at startup).
- **Signing off:** `CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=` plus `-sdk iphonesimulator`. `-hideShellScriptEnvironment` keeps build-phase environment dumps out of the logs.
- **Swift package plugins and macros are NOT auto-trusted** (no `-skipPackagePluginValidation` / `-skipMacroValidation`). Trust them once in Xcode yourself.
- **Redaction** of PEM blocks (keys, certificates), Bearer/Basic credentials, `password=`/`token=`/`secret=`-style pairs, URL credentials, JWTs, AWS/GitHub/Slack/Google/Stripe key shapes, 32+ character hex strings, and the live token, before any output is returned. This is a safety net, not a guarantee.
- **Host header check** (DNS-rebinding protection): only `BIND_ADDR[:8765]` and anything in `ALLOWED_HOSTS` are accepted. Browsers (Origin header) are refused.
- **Bind check:** the server refuses to start unless `BIND_ADDR` is a Tailscale address (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) or loopback. `0.0.0.0` and `::` are rejected.
- **Env file check:** the server refuses an env file that isn't a regular file owned by you with mode `600` (symlinks are refused too).
- **Rate limiting:** 5 failed auth attempts from one IP within 5 minutes lock that IP out for 15 minutes (HTTP 429, even with the right token). 30 failures across all IPs lock everyone out for 15 minutes.

Remember that `xcodebuild` runs your project's own build-phase scripts. That's fine because the caller can't change your project files, but only allow-list projects you trust.

## Files

```
~/hermes-mcp-mac/
├── hermes_mcp/            server code (server.py, auth.py, config.py, runner.py, redact.py, validation.py)
├── tests/                 pytest suite (validation, allow list, auth, rate limit, redaction, end-to-end)
├── config.example.json    allow-list example → copy to config.json
├── env.example            env file example  → ~/.config/hermes-mcp/env (mode 600)
├── launchd/               LaunchAgent template + a rendered example
├── scripts/install.sh     venv + deps + env file + plist + tests + config check
├── .github/workflows/     CI: tests on macOS (Python 3.12 and 3.13)
├── SECURITY.md · CONTRIBUTING.md · CHANGELOG.md · LICENSE
└── README.md
```

Runtime locations:

| What | Where |
|---|---|
| Secrets (`BIND_ADDR`, `MCP_TOKEN`) | `~/.config/hermes-mcp/env` (mode 600) |
| Allow list | `~/hermes-mcp-mac/config.json` |
| LaunchAgent | `~/Library/LaunchAgents/com.me.hermes-mcp.plist` |
| Audit log (one JSON line per call: tool, project, time, result) | `~/Library/Logs/hermes-mcp/audit.log` |
| Server log | `~/Library/Logs/hermes-mcp/server.log`, `launchd.out.log`, `launchd.err.log` |
| Build/test logs (newest 30 per project kept) | `~/Library/Logs/hermes-mcp/builds/<project>/<timestamp>-build.log` |

The token is never written to any log. uvicorn's access log records method, path and status only, never headers.

## Setup

### 1. Prerequisites

```bash
xcode-select -p
```

If that doesn't print an Xcode path, install Xcode from the App Store, then:

```bash
sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
```

```bash
sudo xcodebuild -license accept
```

```bash
xcodebuild -runFirstLaunch
```

Install at least one iOS Simulator runtime (Xcode → Settings → Components). You also need Python 3.12 or 3.13 (`brew install python@3.12`). Python 3.15 is too new for some dependencies.

### 2. Generate a strong token

```bash
openssl rand -hex 32
```

That prints 64 hex characters (256 bits). `install.sh` does this for you if the env file doesn't exist yet.

### 3. Find your Tailscale IP

```bash
tailscale ip -4
```

If `tailscale` isn't on your PATH, use the CLI inside the app: `/Applications/Tailscale.app/Contents/MacOS/Tailscale ip -4`. You get something like `100.101.102.103`.

### 4. Install

```bash
bash ~/hermes-mcp-mac/scripts/install.sh
```

It creates `.venv`, installs dependencies, creates `~/.config/hermes-mcp/env` (mode 600) with your Tailscale IP and a fresh token if the file doesn't exist, creates `config.json` from the example if missing, writes the LaunchAgent plist, runs the tests, and validates the configuration. It does not start anything.

To write the env file by hand instead:

```bash
mkdir -p ~/.config/hermes-mcp && chmod 700 ~/.config/hermes-mcp
```

```bash
cp ~/hermes-mcp-mac/env.example ~/.config/hermes-mcp/env && chmod 600 ~/.config/hermes-mcp/env
```

Then edit the two values.

### 5. Edit the allow list

`~/hermes-mcp-mac/config.json`:

```json
{
  "projects": {
    "MyApp": "/Users/you/Developer/MyApp",
    "OtherApp": { "path": "/Users/you/Developer/OtherApp", "container": "OtherApp.xcworkspace" }
  },
  "build_timeout_seconds": 1200,
  "test_simulator": "iPhone 16"
}
```

- The path is the folder that **contains** the `.xcodeproj` / `.xcworkspace`. A single workspace is preferred over a project automatically. Set `container` only when the folder has several.
- `test_simulator` is optional. Without it, tests run on a booted iPhone simulator, or else the iPhone with the newest iOS runtime. `list_simulators` shows the names.
- The server re-reads `config.json` only on restart.

Check it:

```bash
~/hermes-mcp-mac/.venv/bin/python -m hermes_mcp --env-file ~/.config/hermes-mcp/env --config ~/hermes-mcp-mac/config.json --check
```

## Start / stop

Start (and enable at login):

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.me.hermes-mcp.plist
```

Status:

```bash
launchctl print gui/$(id -u)/com.me.hermes-mcp | grep -E "state|pid|last exit"
```

Restart (after editing `config.json` or the env file):

```bash
launchctl kickstart -k gui/$(id -u)/com.me.hermes-mcp
```

Stop (and keep it stopped until the next bootstrap):

```bash
launchctl bootout gui/$(id -u)/com.me.hermes-mcp
```

Run in the foreground for debugging (stop the LaunchAgent first, since they share the port):

```bash
cd ~/hermes-mcp-mac && .venv/bin/python -m hermes_mcp --env-file ~/.config/hermes-mcp/env
```

`KeepAlive` restarts the server if it crashes. If Tailscale isn't up yet at login, the bind fails and launchd retries every 10 seconds until it works.

## Test it locally with curl

Load the values into your shell (this terminal only):

```bash
set -a; source ~/.config/hermes-mcp/env; set +a
```

No token, expect `401`:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST "http://$BIND_ADDR:8765/mcp"
```

Initialize:

```bash
curl -s -X POST "http://$BIND_ADDR:8765/mcp" -H "Authorization: Bearer $MCP_TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

List the tools:

```bash
curl -s -X POST "http://$BIND_ADDR:8765/mcp" -H "Authorization: Bearer $MCP_TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
```

Call `list_projects`:

```bash
curl -s -X POST "http://$BIND_ADDR:8765/mcp" -H "Authorization: Bearer $MCP_TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"list_projects","arguments":{}}}'
```

Build (replace `MyApp`/scheme). This can take minutes:

```bash
curl -s --max-time 1500 -X POST "http://$BIND_ADDR:8765/mcp" -H "Authorization: Bearer $MCP_TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"build_app","arguments":{"project":"MyApp","scheme":"MyApp"}}}'
```

Responses arrive as Server-Sent Events (`event: message` / `data: {...}`). The server runs in stateless mode, so no session ID is needed between calls. Avoid putting the token on the command line on a shared machine (it shows up in `ps`). Sourcing the env file as above keeps it out of your shell history.

The Host check means you must use the IP you bound to (not `localhost`). Repeated wrong tokens will lock you out for 15 minutes; `launchctl kickstart -k` clears the lockout.

## Connect Hermes

- **URL:** `http://<your-mac-tailscale-ip>:8765/mcp`
- **Header:** `Authorization: Bearer <the MCP_TOKEN value>`
- **Transport:** Streamable HTTP

The traffic is plain HTTP inside Tailscale's WireGuard tunnel, which is encrypted end to end between the Pi and the Mac. Store the token on the Pi with the same care (a 600 file or a secret store, not in a prompt).

**Strongly recommended:** add a Tailscale ACL so only the Pi can reach this port, for example:

```json
{ "action": "accept", "src": ["tag:hermes-pi"], "dst": ["tag:mac-builder:8765"] }
```

## Optional: run it as a separate, limited macOS user

Running as your normal user is the default. For extra isolation, a dedicated **Standard** (non-admin) account means a compromise of the server, or of a build script, can't read your personal files, SSH keys, browser data or keychain.

1. Create the user (or use System Settings → Users & Groups → Add User, type **Standard**):
   ```bash
   sudo sysadminctl -addUser hermesbuild -fullName "Hermes Build" -password -
   ```
   (`-password -` prompts for the password so it doesn't land in your shell history.) Do **not** make it an admin.
2. Log in as `hermesbuild` once (Fast User Switching), open Xcode once so it finishes its first-launch setup, and install a Simulator runtime if needed. Xcode and the license are system-wide; simulators and DerivedData are per-user.
3. Give it its own copies of the projects, e.g. `git clone` them into `/Users/hermesbuild/Developer/`, and pull updates there. That's cleaner than granting it access to your home folder. If you must share a folder instead, give that one folder read/write access:
   ```bash
   chmod -R +a "hermesbuild allow list,search,readattr,readextattr,readsecurity,read,write,append,add_file,add_subdirectory,delete_child,file_inherit,directory_inherit" /Users/you/Developer/MyApp
   ```
4. As `hermesbuild`, copy this folder to `/Users/hermesbuild/hermes-mcp-mac`, run `scripts/install.sh`, point `config.json` at the copies, and `launchctl bootstrap gui/$(id -u hermesbuild) ...` from that user's session.
5. LaunchAgents and the Simulator need a GUI login session for that user. Leave `hermesbuild` logged in in the background (Fast User Switching) after a reboot; the agent starts when that user logs in. (A system LaunchDaemon with `UserName` can start without a login, but the Simulator is unreliable without a GUI session, so it isn't recommended here.)
6. Don't add `hermesbuild` to your Apple ID or give it signing certificates. Simulator builds don't need them.

## Troubleshooting

- `launchd.err.log` says `configuration error`: the server refuses bad config on purpose. The message names the problem (env file perms, `BIND_ADDR`, a project path).
- `421 Misdirected Request`: the Host header didn't match. Use the IP, or add your MagicDNS name to `ALLOWED_HOSTS`.
- `busy`: another build or test is running. Only one runs at a time.
- A build fails on a package plugin/macro "must be enabled": open the project in Xcode once and trust it.
- Tests fail with entitlement errors: some apps (App Groups, Keychain sharing) need signing even on the Simulator. This server keeps signing off by design.

## Running the tests

```bash
cd ~/hermes-mcp-mac && .venv/bin/python -m pytest -q
```

The suite covers input validation, the allow list, config/env-file checks, auth and rate limiting, redaction, argv construction, the timeout kill, the one-build lock, and the full MCP request path with a fake `xcodebuild`. It never runs the real `xcodebuild`. CI runs it on macOS for every push and pull request.

## Contributing and security

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first: this project deliberately does very little, and new capabilities have to keep it that way. To report a vulnerability, use GitHub's private reporting as described in [SECURITY.md](SECURITY.md), not a public issue. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Support

If this project saved you time, you can [buy me a coffee](https://buymeacoffee.com/amitghoshcn) ☕

<a href="https://buymeacoffee.com/amitghoshcn"><img src="https://img.buymeacoffee.com/button-api/?text=Buy%20me%20a%20coffee&emoji=%E2%98%95&slug=amitghoshcn&button_colour=FFDD00&font_colour=000000&font_family=Inter&outline_colour=000000&coffee_colour=ffffff" alt="Buy Me a Coffee" height="45"></a>

## License

[MIT](LICENSE)
