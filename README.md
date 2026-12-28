# hermes-mcp-mac

[![tests](https://github.com/amitbd1508/hermes-mcp-mac/actions/workflows/tests.yml/badge.svg)](https://github.com/amitbd1508/hermes-mcp-mac/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/amitghoshcn)

**Let an AI agent build and test your iOS apps on your Mac, without giving it a shell.**

hermes-mcp-mac is a small [MCP](https://modelcontextprotocol.io) server for macOS. Any MCP client on
your [Tailscale](https://tailscale.com) network (Hermes on a Raspberry Pi, Claude Code on a laptop,
Cursor, Claude Desktop) can ask it to build an allow-listed Xcode project for the iOS Simulator, run
its tests, and read the logs. It can't do anything else.

<!--
  Demo GIF goes here. Record ~20 seconds of an agent calling list_projects -> build_app -> run_tests,
  save it as docs/demo.gif, then replace this comment with:
  <p align="center"><img src="docs/demo.gif" alt="An AI agent building and testing an iOS app through hermes-mcp-mac" width="720"></p>
-->

```
 Your agent (Pi, laptop, …)  ──Tailscale (WireGuard)──▶  Mac  100.x.y.z:8765/mcp
                                                          │  0. Client IP allowlist (ALLOWED_CLIENTS)
                                                          │  1. Bearer token check + lockout
                                                          │  2. Host header check
                                                          │  3. Allow list + strict input validation
                                                          ▼
                                          xcodebuild (iOS Simulator only, no signing)
```

## Why it's safe to point an agent at

The agent is treated as **untrusted**. It gets fourteen narrow tools (see [Tools](#tools)) and nothing more:

- **No shell, ever.** `xcodebuild`, `xcrun simctl`, `git`, `xcodegen`, `gradlew` and `adb` run from
  fixed argument lists. Nothing the agent sends is ever parsed by a shell on the Mac.
- **Emulators and simulators only.** Android tools refuse any adb target that isn't `emulator-NNNN`;
  there are no device, signing, release or store-upload tools on either platform.
- **Allow list only.** The agent picks a project by *name* from your `config.json`. It can't name a
  path, and scheme/configuration must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`, so no `-flags`, no
  `KEY=VALUE` build settings, no spaces.
- **No code signing.** Simulator SDK only, signing forced off. No device builds, archives, exports or
  keychain access.
- **Private network only.** The server refuses to start unless it is bound to a Tailscale (or
  loopback) address, and every request needs a 256-bit bearer token. Wrong tokens trigger a lockout.
  Set `ALLOWED_CLIENTS` to your agent's IP and every other device is refused before it can try a
  token, so it can't trip the lockout and shut your agent out either.
- **Secrets stay out of output.** Build logs are redacted before the agent sees them, the token never
  reaches child processes or logs, and every call is written to an audit log.

The full threat model, including what this does **not** protect against, is in
[SECURITY.md](SECURITY.md).

## Quick start

You need a Mac with **Xcode** (license accepted, one iOS Simulator runtime installed),
**Python 3.12 or 3.13**, and **Tailscale** on both the Mac and the machine your agent runs on.
[Prerequisites](#prerequisites-in-detail) has the exact commands if any of that is missing.

**1. Clone and install** (creates a virtualenv, a mode-600 env file with your Tailscale IP and a fresh
token, a `config.json`, and the LaunchAgent; then runs the tests):

```bash
git clone https://github.com/amitbd1508/hermes-mcp-mac.git ~/hermes-mcp-mac
bash ~/hermes-mcp-mac/scripts/install.sh
```

The last step will say there's a configuration error. That's expected: `config.json` still lists
example projects.

**2. Add your projects** to `~/hermes-mcp-mac/config.json`. Each path is the folder that *contains*
the `.xcodeproj` or `.xcworkspace`:

```json
{
  "projects": {
    "MyApp": "/Users/you/Developer/MyApp"
  }
}
```

**3. Check the config**, then **start the server** (it also starts at every login from now on):

```bash
~/hermes-mcp-mac/.venv/bin/python -m hermes_mcp --env-file ~/.config/hermes-mcp/env --config ~/hermes-mcp-mac/config.json --check
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.me.hermes-mcp.plist
```

`--check` prints `OK: will listen on http://100.x.y.z:8765/mcp with 1 project(s): MyApp`.

**4. Get your URL and token** for the client:

```bash
cat ~/.config/hermes-mcp/env
```

`BIND_ADDR` is your Mac's Tailscale IP and `MCP_TOKEN` is the token. Your server URL is
`http://<BIND_ADDR>:8765/mcp`.

**5. Connect your agent** with one of the configs below, and ask it to "list my projects and build
MyApp".

Or let an AI agent do all of this for you: see [Install with an AI agent](#install-with-an-ai-agent).

## Install with an AI agent

Rather not run the steps yourself? Paste one of these prompts into an AI agent and it will do the
setup for you.

- **Prompt 1** installs the server **on the Mac**. Give it to an agent that can run commands on that
  Mac, such as Claude Code, or Hermes if it has a shell there.
- **Prompt 2** connects an agent **to** the server (Hermes Agent, Claude Code, Cursor or Claude
  Desktop). Run it on the machine where that agent lives.

Both prompts tell the agent to stop and ask before anything that needs `sudo` or a decision from you,
and never to print your token in the chat.

### Prompt 1: install on the Mac

````text
Install and start the hermes-mcp-mac MCP server on this Mac, end to end, from
https://github.com/amitbd1508/hermes-mcp-mac. It's a small MCP server that lets an AI agent build and
test my iOS apps on this Mac's iOS Simulator over Tailscale. Treat the repo's README as the source of
truth. Work step by step, check each step before moving on, and summarize what you did at the end.

Rules:
- Never print, echo, log or paste the token (MCP_TOKEN) in the chat or in command output. Read it
  only from ~/.config/hermes-mcp/env, and only when a step needs it.
- Don't run sudo yourself. If a step needs sudo, give me the exact command and wait for me.
- Don't weaken any security setting: bind only to the Tailscale IP, keep the env file mode 600, keep
  the bearer token and the Host check.
- If something fails, show me the error, explain it in one line, fix it, and continue.

Steps:
1. Prerequisites. Check each one and tell me what's missing:
   - Xcode: `xcode-select -p` prints an Xcode path and `xcodebuild -version` works. If the license
     isn't accepted, ask me to run `sudo xcodebuild -license accept`. Then run
     `xcodebuild -runFirstLaunch`.
   - An iOS Simulator runtime: `xcrun simctl list runtimes` shows an iOS runtime. If none, tell me
     to add one in Xcode > Settings > Components.
   - Python 3.12 or 3.13 (install.sh accepts only these). If missing and Homebrew is installed, run
     `brew install python@3.12`.
   - Tailscale, connected: `tailscale ip -4` (or
     `/Applications/Tailscale.app/Contents/MacOS/Tailscale ip -4`) prints a 100.x.y.z address. If
     not, ask me to install Tailscale and sign in, and wait.
2. Get the code. If ~/hermes-mcp-mac doesn't exist, run
   `git clone https://github.com/amitbd1508/hermes-mcp-mac.git ~/hermes-mcp-mac`.
   If it does, run `git -C ~/hermes-mcp-mac pull --ff-only`.
3. Run `bash ~/hermes-mcp-mac/scripts/install.sh`. It creates the virtualenv, writes
   ~/.config/hermes-mcp/env (mode 600) with my Tailscale IP and a fresh token if that file doesn't
   exist yet, creates config.json, writes the two LaunchAgents (server and watchdog) and runs the
   tests. The tests must pass. A configuration error at the very end is expected on a first install,
   because config.json still lists example projects. If BIND_ADDR in the env file is still
   100.x.y.z, set it to my real Tailscale IP.
4. Allow list. Ask me which Xcode projects the server may build. For each, get a short name and the
   folder that contains the .xcodeproj or .xcworkspace. You may search ~/Developer and ~/Desktop and
   suggest what you find, but let me confirm. Write them to ~/hermes-mcp-mac/config.json with
   absolute paths, in the format from the README's "config.json (the allow list)" section. Use
   "container" only when a folder holds more than one project or workspace. Then run this and make
   sure it prints OK:
   `~/hermes-mcp-mac/.venv/bin/python -m hermes_mcp --env-file ~/.config/hermes-mcp/env --config ~/hermes-mcp-mac/config.json --check`
5. Start it and keep it running:
   - If com.me.hermes-mcp is already loaded (`launchctl print gui/$(id -u)/com.me.hermes-mcp`
     succeeds), run `launchctl bootout gui/$(id -u)/com.me.hermes-mcp` first. Then run
     `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.me.hermes-mcp.plist`.
     RunAtLoad and KeepAlive make it start at every login and restart if it crashes.
   - Do the same for the watchdog, com.me.hermes-mcp.watchdog, with
     ~/Library/LaunchAgents/com.me.hermes-mcp.watchdog.plist. It checks the server at 8:00, 14:00
     and 20:00 and restarts it if it doesn't answer. Run it once now with
     `launchctl kickstart gui/$(id -u)/com.me.hermes-mcp.watchdog` and confirm the last line of
     ~/Library/Logs/hermes-mcp/watchdog.log says "healthy".
6. Verify without printing the token. Load it with `set -a; source ~/.config/hermes-mcp/env; set +a`
   and use "$MCP_TOKEN" in the header (commands are in the README's "Test it with curl" section):
   - A POST to http://$BIND_ADDR:8765/mcp with no token returns 401.
   - With the token, tools/list returns exactly these fourteen tools: list_projects, build_app,
     run_tests, list_simulators, get_last_log, ios_crash_logs, sync_repo, ios_run_in_simulator, ios_screenshot,
     android_build, android_emulator_start, android_install_launch, android_enable_keyboard,
     android_screenshot.
   - list_projects returns the names I chose.
7. Finish with a short summary:
   - What you installed, and anything left for me to do.
   - My server URL: http://<my Tailscale IP>:8765/mcp
   - Where the token is: the MCP_TOKEN line in ~/.config/hermes-mcp/env. Tell me to copy it to the
     agent's machine myself over a safe channel. Don't show it.
   - Recommend the Tailscale ACL from the README so only my agent's machine can reach port 8765.
   - Remind me to give Prompt 2 from the README to the agent that will use this server.
````

### Prompt 2: connect an agent to the server

Replace `<MAC_TAILSCALE_IP>` first. Give the token to the agent only when it asks, and only in a
private session; it saves it to a secret file and never repeats it.

````text
Connect this machine's AI agent to my hermes-mcp-mac MCP server. It runs on my Mac and lets you build
and test my iOS apps on the Mac's iOS Simulator. The setup reference is the "Connect a client"
section of https://github.com/amitbd1508/hermes-mcp-mac.

Server details:
- URL: http://<MAC_TAILSCALE_IP>:8765/mcp
- Transport: Streamable HTTP (stateless, no session ID)
- Auth: every request needs the header  Authorization: Bearer <MCP_TOKEN>
  The token is the MCP_TOKEN line in ~/.config/hermes-mcp/env on the Mac. I'll give it to you.
- Use the IP exactly as given. The server rejects other host names with 421 unless they're in
  ALLOWED_HOSTS on the Mac.

Rules:
- Save the token as a secret (a mode-600 env file or the client's secret store). Never print it in
  the chat or in a config file you show me.
- Five wrong tokens from one IP lock it out for 15 minutes, so don't retry blindly.
- Builds can take several minutes: set the client's tool timeout to at least 1500 seconds where it
  has one.

Steps:
1. Check that this machine is on my tailnet and can reach the Mac: `tailscale status` lists the Mac,
   and `curl -s -o /dev/null -w "%{http_code}\n" -X POST http://<MAC_TAILSCALE_IP>:8765/mcp`
   prints 401 (the server is up and wants the token). If it prints 000, stop and tell me.
2. Ask me for the token and save it as a secret, as described below for this client.
3. Add the server under the name "mac", for whichever agent this is:
   - Hermes Agent (Nous Research): put HERMES_MAC_TOKEN=<token> in ~/.hermes/.env (chmod 600), then
     add this to ~/.hermes/config.yaml, merging with any existing mcp_servers:
       mcp_servers:
         mac:
           url: "http://<MAC_TAILSCALE_IP>:8765/mcp"
           headers:
             Authorization: "Bearer ${HERMES_MAC_TOKEN}"
           timeout: 1500
     Then run /reload-mcp in a Hermes chat, or restart Hermes.
   - Claude Code: with the token loaded into HERMES_MAC_TOKEN in this shell only (not typed into the
     chat), run
       claude mcp add --transport http --scope user mac http://<MAC_TAILSCALE_IP>:8765/mcp --header "Authorization: Bearer $HERMES_MAC_TOKEN"
     and check it with `claude mcp list`.
   - Cursor: export HERMES_MAC_TOKEN in the environment Cursor starts from, and add to
     ~/.cursor/mcp.json:
       { "mcpServers": { "mac": { "url": "http://<MAC_TAILSCALE_IP>:8765/mcp",
         "headers": { "Authorization": "Bearer ${env:HERMES_MAC_TOKEN}" } } } }
   - Claude Desktop (or any stdio-only client), via the mcp-remote bridge (needs Node.js):
     write the header to a mode-600 file,
       umask 077; echo "Authorization: Bearer <token>" > ~/.config/hermes-mcp/client-headers.txt
     then add this to ~/Library/Application Support/Claude/claude_desktop_config.json (Windows:
     %APPDATA%\Claude\claude_desktop_config.json), merging with any existing mcpServers and using
     the absolute path to the headers file:
       { "mcpServers": { "mac": { "command": "npx",
         "args": ["-y", "mcp-remote", "http://<MAC_TAILSCALE_IP>:8765/mcp", "--allow-http",
                  "--header-file", "/Users/<me>/.config/hermes-mcp/client-headers.txt"] } } }
     Then fully quit and reopen Claude Desktop.
   - Any other MCP client: use the URL, Streamable HTTP and the Authorization header above.
4. Test it: call list_projects (should return my project names) and list_simulators (should return
   iOS simulators). Don't start a build unless I ask.
5. Tell me what you configured and where, without showing the token. Remind me that the server only
   builds projects in its allow list, only for the iOS Simulator or Android emulator, one build at a
   time.
````

## Connect a client

All clients need the same three things:

- **URL:** `http://<your-mac-tailscale-ip>:8765/mcp` (use the IP, not `localhost`, or the Host check
  rejects it)
- **Header:** `Authorization: Bearer <MCP_TOKEN>`
- **Transport:** Streamable HTTP

Builds can take several minutes, so raise the client's tool timeout where it has one. Store the token
on the client machine like any other secret (a mode-600 file or a secret store, never in a prompt).

### Hermes Agent

In `~/.hermes/config.yaml`, with `HERMES_MAC_TOKEN=<MCP_TOKEN>` in `~/.hermes/.env`:

```yaml
mcp_servers:
  mac:
    url: "http://100.x.y.z:8765/mcp"
    headers:
      Authorization: "Bearer ${HERMES_MAC_TOKEN}"
    timeout: 1500   # seconds; the default (300) is shorter than a cold build
```

### Claude Code

```bash
claude mcp add --transport http mac http://100.x.y.z:8765/mcp --header "Authorization: Bearer <MCP_TOKEN>"
```

### Cursor

In `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "mac": {
      "url": "http://100.x.y.z:8765/mcp",
      "headers": { "Authorization": "Bearer ${env:HERMES_MAC_TOKEN}" }
    }
  }
}
```

### Claude Desktop (or any stdio-only client)

Use the [`mcp-remote`](https://github.com/geelen/mcp-remote) bridge. Put the header in a mode-600
file so the token stays out of the process list:

```bash
umask 077; echo "Authorization: Bearer <MCP_TOKEN>" > ~/.config/hermes-mcp/client-headers.txt
```

Then in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mac": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://100.x.y.z:8765/mcp", "--allow-http",
               "--header-file", "/Users/you/.config/hermes-mcp/client-headers.txt"]
    }
  }
}
```

`--allow-http` is needed because the URL is plain HTTP. That's fine here: the traffic runs inside
Tailscale's encrypted WireGuard tunnel.

### Lock it down with a Tailscale ACL (recommended)

Allow only your agent's machine to reach port 8765 (and set `ALLOWED_CLIENTS` in the env file as a
second layer on the Mac itself):

```json
{ "action": "accept", "src": ["tag:hermes-pi"], "dst": ["tag:mac-builder:8765"] }
```

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `list_projects` | none | The project names in the allow list |
| `build_app` | `project`, `scheme`, `configuration` (default `"Debug"`) | `exit_code`, `timed_out`, `summary`, `error_count`, `warning_count`, `first_errors`, `last_lines` (last 100 lines), `log_path` |
| `run_tests` | `project`, `scheme` | Same as `build_app`, plus `simulator`, `test_results` (total / passed / failed / skipped per bundle and failing test names, from `xcresulttool`) and `result_bundle` |
| `list_simulators` | none | Available iOS simulators: `name`, `udid`, `state`, `runtime`, newest runtime first |
| `get_last_log` | `project`, `lines` (default 200, max 2000) | `log_path` and the tail of the most recent build or test log for that project |
| `ios_crash_logs` | `process`: `KeyboardExtension` (default) or `LocalAIKeyboard`; `limit` (1–10, default 1) | Newest crash reports from `~/Library/Logs/DiagnosticReports`: timestamp, exception, termination reason and the crashed thread's backtrace (max 80 frames). Read-only |

`project` must be an exact name from `list_projects`. Anything invalid is rejected before any process
starts. Only one `build_app` or `run_tests` runs at a time; a second call gets a `busy` error
immediately rather than queueing. Builds are killed after 20 minutes by default.

### Demo tools (repo sync, iOS Simulator, Android emulator)

These work only on the one project in `config.json` that has a `repo` (for example `LocalAIKeyboard`).
They share the one-at-a-time lock with builds and tests (except the screenshot and launch tools), and
every command they run times out after `build_timeout_seconds`.

| Tool | Arguments | What it does |
|---|---|---|
| `sync_repo` | `branch` (must match `^[A-Za-z0-9._/-]+$`, no leading `-`, no `..`) | `git fetch`, `git checkout --detach origin/<branch>`, then `xcodegen` in `ios/` if `ios/project.yml` exists. Returns `commit` (`git log --oneline -1`). Never pushes, resets or deletes; git refuses the checkout if it would overwrite local changes. |
| `ios_run_in_simulator` | `udid` (optional), `launch_args` (optional) | Boots the simulator (default: booted iPhone, else newest iPhone), opens the simulator window (Simulator.app, or Device Hub on Xcode 27+), installs the `.app` from the last `build_app`, launches the fixed `bundle_id`. `launch_args`: only `-demo-preview`, `-demo-bangla`, `-demo-rewrite`, `-demo-replies`, `-demo-text <1-80 chars>`. |
| `ios_screenshot` | `udid` (optional) | PNG of the simulator as MCP image content. |
| `android_build` | `task`: `assembleDebug`, `testDebugUnitTest`, `:languagecore:test`, `lintDebug` or `connectedDebugAndroidTest` | `./gradlew <task>` in `android/`. Returns `exit_code`, `last_lines` (100), `log_path`, and for test tasks `test_results` (counts and failing test names). Connected tests are pinned to the emulator via `ANDROID_SERIAL`. |
| `android_emulator_start` | none | Starts the `lak_pixel` AVD headless (creates it once from the configured Pixel 7 / Google APIs arm64 image if missing) and waits for boot. The emulator keeps running across server restarts. |
| `android_install_launch` | `extras` (optional) | `adb install -r` of `android/app/build/outputs/apk/debug/app-debug.apk`, then launches the fixed `android_package`. `extras`: only `demo_preview=true`, `demo_bangla=true`, `demo_rewrite=true`, `demo_replies=true`, `demo_text=<1-80 chars>`. |
| `android_enable_keyboard` | none | `ime enable` + `ime set` for `<android_package>/<android_ime>`. Emulator only. |
| `android_screenshot` | none | PNG of the emulator (`adb exec-out screencap -p`) as MCP image content. |

Typical agent flows:

- iOS: `sync_repo` → `build_app` → `ios_run_in_simulator` → `ios_screenshot`
- Android: `sync_repo` → `android_build("assembleDebug")` → `android_emulator_start` →
  `android_install_launch` → `android_enable_keyboard` → `android_screenshot`

If `android/` isn't in the repo yet, `android_build` returns a clear "android/ folder not found" error.
Images are returned as MCP `image` content (base64 PNG), so a remote agent such as Hermes on a
Raspberry Pi can view or forward them without any file access on the Mac.

## Configuration

### `config.json` (the allow list)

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

- A single workspace is preferred over a project automatically. Set `container` only when the folder
  has several.
- `build_timeout_seconds` is optional (60 to 14400, default 1200).
- `test_simulator` is optional. Without it, tests run on a booted iPhone simulator, or else the iPhone
  with the newest iOS runtime. `list_simulators` shows the names.
- The server reads `config.json` only at startup. Restart it after editing (see below).

#### Demo project and Android settings (optional)

```json
{
  "projects": {
    "LocalAIKeyboard": {
      "path": "/Users/you/dev/local-ai-keyboard/ios",
      "container": "LocalAIKeyboard.xcodeproj",
      "scheme": "LocalAIKeyboard",
      "bundle_id": "com.amitbd1508.localaikeyboard",
      "repo": "/Users/you/dev/local-ai-keyboard",
      "xcodegen_dir": "ios",
      "android_dir": "android",
      "android_package": "com.amitbd1508.localaikeyboard",
      "android_ime": ".LakImeService"
    }
  },
  "android": {
    "sdk": "/opt/homebrew/share/android-commandlinetools",
    "java_home": "/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home",
    "avd": "lak_pixel",
    "device": "pixel_7",
    "system_image": "system-images;android-37.0;google_apis;arm64-v8a"
  }
}
```

- `repo` must be a git checkout that contains `path`. `xcodegen_dir` and `android_dir` are plain
  folder names inside it. Exactly one project may have a `repo`.
- `bundle_id` / `android_package` are the only apps the demo tools will install or launch.
- `android.sdk` and `android.java_home` become `ANDROID_HOME` and `JAVA_HOME` for Android commands
  only; the LaunchAgent and env file are unchanged.

### `~/.config/hermes-mcp/env` (secrets, mode 600)

```bash
BIND_ADDR=100.101.102.103        # tailscale ip -4
MCP_TOKEN=<64 hex characters>    # openssl rand -hex 32
ALLOWED_CLIENTS=100.90.80.70    # recommended: your agent's Tailscale IP (comma-separated IPs/CIDRs)
# ALLOWED_HOSTS=my-mac.tail1234.ts.net   # optional: accept your MagicDNS name too
# PORT=8765                              # optional
```

`ALLOWED_CLIENTS` is checked before the token. Any other peer gets `403` and doesn't count toward the
lockout, so a stray or hostile device on your tailnet can't lock your agent out. Without it, any
device that can reach the port can make 30 bad attempts and lock **everyone** out for 15 minutes; the
server logs a warning at startup when it isn't set.

`install.sh` writes this for you. The server refuses to start if the file is a symlink, isn't owned by
you, or is readable by anyone else. To create it by hand, copy [`env.example`](env.example), then
`chmod 600` it.

## Start / stop

| | Command |
|---|---|
| Start (and at every login) | `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.me.hermes-mcp.plist` |
| Status | `launchctl print gui/$(id -u)/com.me.hermes-mcp \| grep -E "state\|pid\|last exit"` |
| Restart (after editing config or env) | `launchctl kickstart -k gui/$(id -u)/com.me.hermes-mcp` |
| Stop (until the next bootstrap) | `launchctl bootout gui/$(id -u)/com.me.hermes-mcp` |

Run in the foreground for debugging (stop the LaunchAgent first, since they share the port):

```bash
cd ~/hermes-mcp-mac && .venv/bin/python -m hermes_mcp --env-file ~/.config/hermes-mcp/env
```

`KeepAlive` restarts the server if it crashes. If Tailscale isn't up yet at login, the bind fails and
launchd retries every 10 seconds until it works.

### Watchdog

`KeepAlive` only helps when the process exits. To also catch a server that's still running but no
longer answering, `install.sh` writes a second LaunchAgent that runs `scripts/watchdog.sh` at 8:00,
14:00 and 20:00. Any HTTP answer (including `401`) counts as healthy. If the server doesn't answer
twice in a row, the watchdog restarts it with `launchctl kickstart -k`, and if the server isn't
loaded at all, it loads it. The watchdog never reads or logs the token.

| | Command |
|---|---|
| Enable | `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.me.hermes-mcp.watchdog.plist` |
| Run a check now | `launchctl kickstart gui/$(id -u)/com.me.hermes-mcp.watchdog` |
| See results | `tail ~/Library/Logs/hermes-mcp/watchdog.log` |
| Disable | `launchctl bootout gui/$(id -u)/com.me.hermes-mcp.watchdog` |

To check more or less often, edit the hours in `launchd/com.me.hermes-mcp.watchdog.plist.template`,
re-run `install.sh`, then disable and enable the watchdog again.

## Test it with curl

Load the values into this terminal only (keeps the token out of your shell history):

```bash
set -a; source ~/.config/hermes-mcp/env; set +a
```

No token, expect `401`:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST "http://$BIND_ADDR:8765/mcp"
```

Call `list_projects`:

```bash
curl -s -X POST "http://$BIND_ADDR:8765/mcp" -H "Authorization: Bearer $MCP_TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_projects","arguments":{}}}'
```

Build (replace `MyApp` and the scheme). This can take minutes:

```bash
curl -s --max-time 1500 -X POST "http://$BIND_ADDR:8765/mcp" -H "Authorization: Bearer $MCP_TOKEN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"build_app","arguments":{"project":"MyApp","scheme":"MyApp"}}}'
```

Responses arrive as Server-Sent Events (`event: message` / `data: {...}`). The server is stateless,
so no `initialize` or session ID is needed between calls. Five wrong tokens lock your IP out for 15
minutes; `launchctl kickstart -k` clears the lockout. If you set `ALLOWED_CLIENTS`, run curl from an
allowed machine, or you'll get `403`.

## Files and logs

| What | Where |
|---|---|
| Secrets (`BIND_ADDR`, `MCP_TOKEN`) | `~/.config/hermes-mcp/env` (mode 600) |
| Allow list | `config.json` in the folder you cloned into |
| LaunchAgent | `~/Library/LaunchAgents/com.me.hermes-mcp.plist` |
| Watchdog LaunchAgent (8:00, 14:00, 20:00) | `~/Library/LaunchAgents/com.me.hermes-mcp.watchdog.plist` |
| Watchdog log | `~/Library/Logs/hermes-mcp/watchdog.log` |
| Audit log (one JSON line per call: tool, project, time, result) | `~/Library/Logs/hermes-mcp/audit.log` |
| Server log | `~/Library/Logs/hermes-mcp/server.log`, `launchd.out.log`, `launchd.err.log` |
| Build/test logs (newest 30 per project kept) | `~/Library/Logs/hermes-mcp/builds/<project>/<timestamp>-build.log` (Android: `-android-<task>.log`) |
| iOS DerivedData used by `build_app` / `ios_run_in_simulator` | `~/Library/Logs/hermes-mcp/derived/<project>/` |
| Android emulator log | `~/Library/Logs/hermes-mcp/emulator/lak_pixel.log` |
| Android Virtual Device | `~/.android/avd/lak_pixel.avd/` |

The token is never written to any log. uvicorn's access log records method, path and status only.

## Prerequisites in detail

```bash
xcode-select -p
```

If that doesn't print an Xcode path, install Xcode from the App Store, then:

```bash
sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
sudo xcodebuild -license accept
xcodebuild -runFirstLaunch
```

Install at least one iOS Simulator runtime (Xcode → Settings → Components). For Python,
`brew install python@3.12` (3.12 and 3.13 are the versions CI tests and `install.sh` looks for).

For the Android tools (optional), no sudo is needed:

```bash
brew install openjdk@17 xcodegen
brew install --cask android-commandlinetools
export JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools
yes | "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --licenses   # read them first
"$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" platform-tools emulator \
  "system-images;android-37.0;google_apis;arm64-v8a"
```

Then add the `android` section to `config.json` (see Configuration) and restart the server.

For your Tailscale IP, run `tailscale ip -4`. If `tailscale` isn't on your PATH, use the CLI inside
the app: `/Applications/Tailscale.app/Contents/MacOS/Tailscale ip -4`.

## Optional: run it as a separate, limited macOS user

Running as your normal user is the default. For extra isolation, a dedicated **Standard** (non-admin)
account means a compromise of the server, or of a build script, can't read your personal files, SSH
keys, browser data or keychain.

1. Create the user (or use System Settings → Users & Groups → Add User, type **Standard**):
   ```bash
   sudo sysadminctl -addUser hermesbuild -fullName "Hermes Build" -password -
   ```
   (`-password -` prompts for the password so it doesn't land in your shell history.) Do **not** make
   it an admin.
2. Log in as `hermesbuild` once (Fast User Switching), open Xcode once so it finishes its first-launch
   setup, and install a Simulator runtime if needed. Xcode and the license are system-wide; simulators
   and DerivedData are per-user.
3. Give it its own copies of the projects, e.g. `git clone` them into `/Users/hermesbuild/Developer/`,
   and pull updates there. That's cleaner than granting it access to your home folder. If you must
   share a folder instead, give that one folder read/write access:
   ```bash
   chmod -R +a "hermesbuild allow list,search,readattr,readextattr,readsecurity,read,write,append,add_file,add_subdirectory,delete_child,file_inherit,directory_inherit" /Users/you/Developer/MyApp
   ```
4. As `hermesbuild`, clone this repo, run `scripts/install.sh`, point `config.json` at the copies, and
   run `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.me.hermes-mcp.plist` from that
   user's session.
5. LaunchAgents and the Simulator need a GUI login session for that user. Leave `hermesbuild` logged
   in in the background (Fast User Switching) after a reboot; the agent starts when that user logs
   in. (A system LaunchDaemon with `UserName` can start without a login, but the Simulator is
   unreliable without a GUI session, so it isn't recommended here.)
6. Don't add `hermesbuild` to your Apple ID or give it signing certificates. Simulator builds don't
   need them.

## Troubleshooting

- **`install.sh` ends with `configuration error`:** expected until `config.json` lists real project
  folders. Fix what the message names, then run the `--check` command again.
- **`Bootstrap failed: 5: Input/output error`:** the agent is already loaded. Use
  `launchctl kickstart -k …` to restart it, or `bootout` then `bootstrap` after re-running the
  installer.
- **`launchd.err.log` says `configuration error`:** the server refuses bad config on purpose. The
  message names the problem (env file permissions, `BIND_ADDR`, a project path).
- **`421 Misdirected Request`:** the Host header didn't match. Connect by IP, or add your MagicDNS
  name to `ALLOWED_HOSTS` and restart.
- **`429`:** too many wrong tokens. Check the token in your client, then `launchctl kickstart -k`.
- **The client times out during a build:** raise the client's tool timeout (see
  [Connect a client](#connect-a-client)).
- **`busy`:** another build or test is running. Only one runs at a time.
- **A package plugin or macro "must be enabled":** open the project in Xcode once and trust it. The
  server deliberately doesn't auto-trust them.
- **Tests fail with entitlement errors:** some apps (App Groups, Keychain sharing) need signing even
  on the Simulator. This server keeps signing off by design.

## Running the tests

```bash
cd ~/hermes-mcp-mac && .venv/bin/python -m pytest -q
```

The suite covers input validation, the allow list, config and env-file checks, auth and rate limiting,
redaction, argv construction, the timeout kill, the one-build lock, and the full MCP request path with
a fake `xcodebuild`. It never runs the real `xcodebuild`. CI runs it on macOS for every push and pull
request.

## Contributing and security

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first: this project deliberately
does very little, and new capabilities have to keep it that way. To report a vulnerability, use
GitHub's private reporting as described in [SECURITY.md](SECURITY.md), not a public issue. Changes are
listed in [CHANGELOG.md](CHANGELOG.md).

## Support

If this project saved you time, you can [buy me a coffee](https://buymeacoffee.com/amitghoshcn) ☕

<a href="https://buymeacoffee.com/amitghoshcn"><img src="https://img.buymeacoffee.com/button-api/?text=Buy%20me%20a%20coffee&emoji=%E2%98%95&slug=amitghoshcn&button_colour=FFDD00&font_colour=000000&font_family=Inter&outline_colour=000000&coffee_colour=ffffff" alt="Buy Me a Coffee" height="45"></a>

## License

[MIT](LICENSE)
