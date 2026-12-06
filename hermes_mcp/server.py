"""The MCP server: five narrow tools behind bearer auth, bound to the Tailscale IP only."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from . import runner
from .auth import BearerAuthMiddleware, FailureLimiter
from .config import ConfigError, Settings, load_env_file, load_settings
from .redact import redact
from .validation import ValidationError, clamp_lines, resolve_project

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config.json"
DEFAULT_ENV_FILE = Path.home() / ".config" / "hermes-mcp" / "env"

audit = logging.getLogger("hermes_mcp.audit")


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(log_dir, 0o700)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")

    server_handler = logging.handlers.RotatingFileHandler(log_dir / "server.log", maxBytes=5_000_000, backupCount=3)
    server_handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(server_handler)

    audit_handler = logging.handlers.RotatingFileHandler(log_dir / "audit.log", maxBytes=5_000_000, backupCount=5)
    audit_handler.setFormatter(logging.Formatter("%(message)s"))
    audit.addHandler(audit_handler)
    audit.propagate = False
    for name in ("server.log", "audit.log"):
        try:
            os.chmod(log_dir / name, 0o600)
        except OSError:
            pass


def _audit(tool: str, project: str | None, result: str, started: float, **extra) -> None:
    record = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": tool,
        "project": project,
        "result": result,
        "duration_s": round(time.monotonic() - started, 2),
        **extra,
    }
    audit.info(json.dumps(record, default=str))


def create_server(settings: Settings) -> MCPServer:
    mcp = MCPServer(
        name="hermes-mcp-mac",
        instructions=(
            "Builds and tests allow-listed iOS projects on this Mac's iOS Simulator. "
            "Call list_projects first. Only one build or test runs at a time."
        ),
    )
    build_lock = asyncio.Lock()
    busy: dict[str, str] = {}
    secrets = [settings.token]

    def safe(text: str) -> str:
        return redact(text, extra_secrets=secrets)

    def project_or_error(tool: str, name: object, started: float):
        try:
            return resolve_project(name, settings.projects)
        except ValidationError as e:
            _audit(tool, str(name)[:64], "rejected", started, reason=str(e))
            raise ToolError(str(e)) from None

    async def run_xcodebuild(tool: str, project, action: str, argv: list[str], started: float, **meta) -> dict:
        if build_lock.locked():
            _audit(tool, project.name, "busy", started)
            raise ToolError(f"busy: a {busy.get('action')} of {busy.get('project')} is already running; try later")
        async with build_lock:
            busy.update(project=project.name, action=action)
            log_path = runner.new_log_path(settings.log_dir, project.name, action)
            try:
                result = await runner.run_to_file(argv, project.path, log_path, settings.build_timeout)
            except FileNotFoundError:
                _audit(tool, project.name, "error", started, reason="xcodebuild not found")
                raise ToolError("xcodebuild not found; install Xcode and run xcode-select") from None
            finally:
                busy.clear()
            runner.prune_logs(settings.log_dir, project.name)
            tail = runner.tail_file(log_path, runner.TAIL_LINES)
            full = runner.tail_file(log_path, 20000)  # bounded read for the summary
            summary = runner.summarize(full, action, result)
            outcome = "timeout" if result.timed_out else ("ok" if summary["succeeded"] else "failed")
            _audit(tool, project.name, outcome, started, exit_code=result.exit_code, log=str(log_path), **meta)
            return {
                "project": project.name,
                "action": action,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "summary": safe(summary["text"]),
                "error_count": summary["error_count"],
                "warning_count": summary["warning_count"],
                "first_errors": [safe(e) for e in summary["first_errors"]],
                **{k: summary[k] for k in ("xctest", "swift_testing") if k in summary},
                "last_lines": safe(tail),
                "log_path": str(log_path),
                **meta,
            }

    @mcp.tool()
    async def list_projects() -> list[str]:
        """Names of the projects this server is allowed to build."""
        started = time.monotonic()
        _audit("list_projects", None, "ok", started)
        return sorted(settings.projects)

    @mcp.tool()
    async def build_app(project: str, scheme: str, configuration: str = "Debug") -> dict:
        """Build an allow-listed project for the iOS Simulator (no signing, no device builds).

        Returns exit code, a short summary, the last 100 lines of output and the full log path.
        """
        started = time.monotonic()
        proj = project_or_error("build_app", project, started)
        try:
            argv = runner.build_argv(proj, scheme, configuration)
        except ValidationError as e:
            _audit("build_app", proj.name, "rejected", started, reason=str(e))
            raise ToolError(str(e)) from None
        return await run_xcodebuild(
            "build_app", proj, "build", argv, started, scheme=scheme, configuration=configuration
        )

    @mcp.tool()
    async def run_tests(project: str, scheme: str) -> dict:
        """Run `xcodebuild test` for an allow-listed project on an iOS Simulator."""
        started = time.monotonic()
        proj = project_or_error("run_tests", project, started)
        try:
            runner.build_argv(proj, scheme, "Debug")  # validates scheme before touching simctl
            code, out = await runner.run_capture(runner.SIMCTL_LIST_ARGV, timeout=60)
            if code != 0:
                raise runner.RunnerError("could not list simulators (is Xcode installed and its license accepted?)")
            sim = runner.choose_simulator(runner.parse_simulators(out), settings.test_simulator)
            argv = runner.test_argv(proj, scheme, sim["udid"])
        except (ValidationError, runner.RunnerError, json.JSONDecodeError) as e:
            _audit("run_tests", proj.name, "rejected", started, reason=str(e))
            raise ToolError(safe(str(e))) from None
        except FileNotFoundError:
            raise ToolError("xcrun not found; install Xcode") from None
        return await run_xcodebuild(
            "run_tests", proj, "test", argv, started, scheme=scheme, simulator=f"{sim['name']} ({sim['runtime']})"
        )

    @mcp.tool()
    async def list_simulators() -> list[dict]:
        """Available iOS simulators (from `xcrun simctl list devices available -j`), newest runtime first."""
        started = time.monotonic()
        try:
            code, out = await runner.run_capture(runner.SIMCTL_LIST_ARGV, timeout=60)
            if code != 0:
                raise runner.RunnerError("simctl failed (is Xcode installed and its license accepted?)")
            sims = runner.parse_simulators(out)
        except (runner.RunnerError, json.JSONDecodeError, FileNotFoundError) as e:
            _audit("list_simulators", None, "error", started, reason=str(e))
            raise ToolError("could not list simulators: " + safe(str(e))) from None
        _audit("list_simulators", None, "ok", started, count=len(sims))
        return [{k: v for k, v in s.items() if not k.startswith("_")} for s in sims]

    @mcp.tool()
    async def get_last_log(project: str, lines: int = 200) -> dict:
        """Tail of the most recent build or test log for an allow-listed project (max 2000 lines)."""
        started = time.monotonic()
        proj = project_or_error("get_last_log", project, started)
        try:
            n = clamp_lines(lines)
        except ValidationError as e:
            _audit("get_last_log", proj.name, "rejected", started, reason=str(e))
            raise ToolError(str(e)) from None
        path = runner.latest_log(settings.log_dir, proj.name)
        if path is None:
            _audit("get_last_log", proj.name, "no_log", started)
            return {"project": proj.name, "log_path": None, "lines": 0, "text": "", "note": "no builds logged yet"}
        text = safe(runner.tail_file(path, n))
        _audit("get_last_log", proj.name, "ok", started, lines=n)
        return {"project": proj.name, "log_path": str(path), "lines": n, "text": text}

    return mcp


def create_app(settings: Settings, limiter: FailureLimiter | None = None):
    mcp = create_server(settings)
    host_port = f"[{settings.bind_addr}]" if ":" in settings.bind_addr else settings.bind_addr
    allowed_hosts = [f"{host_port}:{settings.port}", host_port]
    for h in settings.allowed_hosts:
        allowed_hosts += [h, f"{h}:{settings.port}"]
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        host=settings.bind_addr,
        max_request_body_size=256 * 1024,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=[],  # no browsers
        ),
    )
    return BearerAuthMiddleware(app, settings.token, limiter)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hermes-mcp", description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(os.environ.get("HERMES_MCP_CONFIG", DEFAULT_CONFIG)))
    parser.add_argument("--env-file", type=Path, default=None, help=f"KEY=VALUE file, mode 600 (default {DEFAULT_ENV_FILE} if it exists)")
    parser.add_argument("--check", action="store_true", help="validate configuration and exit")
    args = parser.parse_args(argv)

    env = dict(os.environ)
    env_file = args.env_file or (DEFAULT_ENV_FILE if DEFAULT_ENV_FILE.exists() else None)
    try:
        if env_file is not None:
            env.update(load_env_file(env_file.expanduser()))
        settings = load_settings(env, args.config.expanduser())
    except ConfigError as e:
        print(f"hermes-mcp: configuration error: {e}", file=sys.stderr)
        return 2
    # Keep the token out of this process's environment so nothing inherits it by accident.
    os.environ.pop("MCP_TOKEN", None)

    if args.check:
        print(f"OK: will listen on http://{settings.bind_addr}:{settings.port}/mcp with {len(settings.projects)} project(s): "
              + ", ".join(sorted(settings.projects)))
        return 0

    setup_logging(settings.log_dir)
    logging.getLogger("hermes_mcp").info(
        "starting on %s:%s, projects=%s", settings.bind_addr, settings.port, sorted(settings.projects)
    )

    import uvicorn

    uvicorn.run(
        create_app(settings),
        host=settings.bind_addr,
        port=settings.port,
        log_level="info",
        access_log=True,  # logs method/path/status only; headers (and the token) are never logged
        server_header=False,
        proxy_headers=False,  # never trust X-Forwarded-For: the rate limiter keys on the real peer IP
        timeout_graceful_shutdown=5,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
