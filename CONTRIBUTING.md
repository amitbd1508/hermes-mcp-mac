# Contributing

Thanks for your interest! This project's main feature is how **little** it can do, so the bar for
new capability is high.

## Ground rules

- **No new tools that widen what a caller can do.** No arbitrary commands, no arbitrary file
  access, no device builds, signing, archiving, or software installs. If you think a new tool is
  needed, open an issue first to discuss it.
- **Never build a shell string.** Subprocesses take fixed argument lists, and every caller value is
  validated against a strict pattern before it gets near an argument list.
- **Never log or return the token.** New output paths go through `redact()`.
- **Every security-relevant change needs a test** that shows a hostile input being rejected.

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The tests never run the real `xcodebuild`. They use a fake one, so they run quickly in CI.

## Pull requests

1. Fork the repo and create a branch from `main`.
2. Keep the change focused, and add tests.
3. Make sure `python -m pytest -q` passes.
4. Describe what changed and why, and mention anything that affects the security model.

Security problems: please follow [SECURITY.md](SECURITY.md) instead of opening a public issue.
