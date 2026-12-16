# Security policy

hermes-mcp-mac exposes Xcode builds to a remote AI agent, so security reports are very welcome.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository.

Include what you can: the affected version or commit, the steps to reproduce, and the impact you
think it has. I aim to acknowledge reports within a week.

## Supported versions

Only the latest release on `main` receives fixes.

---

## Threat model

### What we're protecting

1. **The Mac and your account on it**: files, SSH keys, browser data, the keychain, other processes.
2. **Your signing identity and Apple account**: certificates, provisioning profiles, the ability to
   ship a build to a real device or the App Store.
3. **The bearer token** (`MCP_TOKEN`), which is the only thing standing between the network and the
   tools.
4. **Secrets that show up in build output**: API keys in build settings, credentials in URLs, tokens
   printed by build scripts.

### Who we assume might attack

| Adversary | Assumed capability |
|---|---|
| **The MCP caller itself** (a prompt-injected or misbehaving agent) | Holds a valid token and can send any tool name and any argument values, as often as the rate limits allow. This is the main threat the design targets. |
| **Another device on your tailnet** | Can reach port 8765 if your Tailscale ACLs allow it, but doesn't have the token. |
| **A web page open in a browser on your tailnet** | Can make the browser send requests to the Mac's IP (DNS rebinding, cross-origin POSTs). |
| **Another local user on the Mac** | Can list processes and read world-readable files. |

### Trust boundaries

```
 untrusted                 │  trusted (you control these)
───────────────────────────┼─────────────────────────────────────────────
 MCP caller, its arguments │  config.json, the env file, the LaunchAgent,
 network peers             │  the allow-listed projects and their build scripts,
 browsers                  │  Xcode, Tailscale, your macOS account
```

Everything on the left is validated before it reaches anything on the right. Everything on the right
is assumed to be under your control.

### Threats and mitigations

| Threat | Mitigation |
|---|---|
| Caller runs an arbitrary command | No tool takes a command. `xcodebuild`, `xcrun simctl`, `git`, `xcodegen`, `gradlew`, `avdmanager`, `emulator` and `adb` run via `create_subprocess_exec` from fixed argument lists; `shell=True` is never used. |
| Caller abuses `sync_repo` (option injection, other repos, pushing) | `branch` must match `^[A-Za-z0-9._/-]+$` and may not start with `-`, `/` or `.`, or contain `..`. The repo path comes only from `config.json`. Only `fetch`, `checkout --detach origin/<branch>` and `log` are run; there is no push, reset, clean or delete. git prompts are disabled. |
| Caller launches arbitrary apps or passes arbitrary arguments | iOS and Android launch only the `bundle_id` / `android_package` from `config.json`. Launch args and intent extras come from a fixed allow-list (`-demo-*` / `demo_*`); the free-text value is limited to 80 printable characters and shell-quoted before `adb shell`, because adb re-parses it on the device. |
| Caller reaches a real Android device | Every adb call is pinned with `-s` to a serial matching `emulator-NNNN`; anything else is refused. `connectedDebugAndroidTest` runs with `ANDROID_SERIAL` set to that emulator. |
| Caller runs arbitrary Gradle tasks | Only `assembleDebug`, `testDebugUnitTest`, `lintDebug` and `connectedDebugAndroidTest`. No release, signing, install-to-device or publish tasks. |
| Caller injects options or build settings (`-exportArchive`, `CODE_SIGN_IDENTITY=…`, `OTHER_SWIFT_FLAGS=…`) | `scheme` and `configuration` must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`: no leading dash, no `=`, no spaces or shell characters. Rejected before any process starts. |
| Caller builds an arbitrary path or project | The caller passes a project *name*; the path comes only from `config.json`. Unknown names are rejected. Config paths must be absolute directories, and overly broad paths (such as `/` or your home folder) are refused. |
| Caller reads or writes arbitrary files | No tool takes a path. `get_last_log` reads only the newest log the server itself wrote for an allow-listed project, capped at 2000 lines. Screenshots are written to a private temp folder (iOS) or streamed (Android) and returned as image content; nothing else is read. |
| Caller produces a signed or device build | Builds always use `-sdk iphonesimulator` with `CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=`. There is no archive, export, install or device tool. |
| Caller exhausts the Mac (fork bombs of builds, endless builds) | One build or test at a time (a second call gets `busy`, it isn't queued). Builds are killed after the timeout (20 minutes by default), whole process group included. Request bodies are capped at 256 KiB. |
| Token is guessed or brute-forced | 256-bit random token (minimum 32 characters enforced), constant-time comparison. 5 failures from one IP in 5 minutes locks that IP for 15 minutes; 30 failures from all IPs locks everyone out for 15 minutes. |
| Another tailnet device locks the agent out (abusing the global lockout) | `ALLOWED_CLIENTS` (env file) is checked before the token and the limiter: peers outside it get `403` and never count as failures. The server warns at startup when it isn't set. |
| Token leaks to build scripts or child processes | `MCP_TOKEN` is removed from the server's own environment at startup, and children get a minimal environment (`PATH`, `HOME`, `LANG`, `USER`, `LOGNAME`, `TMPDIR`, `DEVELOPER_DIR` only). |
| Token leaks through logs or responses | Headers are never logged (uvicorn access log has method, path and status only). All tool output passes through redaction, which also scrubs the live token value. |
| Other secrets leak through build output | Redaction of PEM blocks, Bearer/Basic credentials, `password=`/`token=`/`secret=` pairs, URL credentials, JWTs, common cloud and SaaS key formats, and long hex strings. `-hideShellScriptEnvironment` keeps build-phase environment dumps out of the logs. |
| Server is exposed to the internet or LAN | Refuses to start unless `BIND_ADDR` is a Tailscale address (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) or loopback. `0.0.0.0` and `::` are rejected. |
| DNS rebinding or a browser on the tailnet | Host header must be the bound IP (or an `ALLOWED_HOSTS` entry); requests with an `Origin` header are refused. |
| Rate limiter bypass via spoofed `X-Forwarded-For` | Proxy headers are ignored; limits key on the real peer IP. |
| Tampered or world-readable secrets file | The env file must be a regular file (no symlinks), owned by you, mode `600`. New files are created with umask `077`. |
| Malicious Swift package plugins or macros run unattended | Plugins and macros are **not** auto-trusted (`-skipPackagePluginValidation` / `-skipMacroValidation` are never passed). You trust them once in Xcode. |
| Misuse goes unnoticed | Every tool call, including rejected ones, is written to `~/Library/Logs/hermes-mcp/audit.log` as one JSON line. |

### What this does not protect against (residual risk)

Be honest with yourself about these before you turn it on:

- **Your projects' own build scripts run.** `xcodebuild` executes Run Script phases, package plugins
  you have trusted, and macros, with your user's permissions. The caller can't change your project
  files directly through this server (but see `sync_repo` below), and if a project's code comes from someone you don't trust, a build *is*
  code execution. Only allow-list projects you trust, and consider the
  [separate macOS user](README.md#optional-run-it-as-a-separate-limited-macos-user) setup.
- **`sync_repo` can check out any branch on `origin`.** The caller can't write files, but it can pick
  which pushed branch gets built, and `xcodegen generate` runs right after checkout, including any
  `preGenCommand` / `postGenCommand` in that branch's `project.yml`. So anyone who can push a branch to
  the configured repo's `origin` can run code on the Mac through `sync_repo` + `build_app` /
  `android_build`. Keep push access to that repo to people you trust, and protect it like the Mac.
- **Anyone with the token can build and test.** Treat the token like a password on the client side
  too. A prompt-injected agent with the token can still start builds (within the limits above) and
  read redacted build logs.
- **Redaction is a safety net, not a guarantee.** A secret in an unusual format can appear in a log
  tail. Keep secrets out of build settings and scripts that print them.
- **No encryption of its own.** The server speaks plain HTTP and relies on Tailscale's WireGuard
  tunnel for confidentiality. Don't bind it to anything else (it won't let you, except loopback).
- **Tailnet access control is up to you.** Without an ACL, every device on your tailnet can reach
  the port. Add an ACL that allows only your agent's machine, and set `ALLOWED_CLIENTS` so the Mac
  enforces the same rule itself.
- **Builds can still be expensive.** One build at a time and a timeout limit the damage, but a
  caller can keep the Mac busy building in a loop.
- **A compromised Mac account, Xcode install, or Tailscale client** is out of scope: those sit on the
  trusted side of the boundary.

## In scope for reports

Anything that lets an MCP caller go beyond the thirteen documented tools. For example:

- running a command other than the fixed `xcodebuild` / `xcrun simctl` invocations
- building a project or path that isn't in `config.json`
- passing options or build settings through `scheme` / `configuration`
- reading or writing files other than the caller's own build logs
- getting around authentication or the failed-attempt lockout
- the token, or other secrets, leaking into responses or logs
- device builds, signing, or keychain access
- adb reaching anything other than a local emulator, or launching an app other than the configured one
- Gradle tasks other than the four allowed ones

## Out of scope for reports

- Behaviour of the projects you allow-list. `xcodebuild` runs their build-phase scripts by design,
  so only allow-list projects you trust.
- Attacks that need write access to your Mac, `config.json`, or the env file.
- Weaknesses in your Tailscale setup (use ACLs to limit who can reach port 8765).
