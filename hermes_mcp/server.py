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

import shlex
import shutil
import tempfile

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from . import crashlogs, runner
from .auth import BearerAuthMiddleware, FailureLimiter
from .config import ConfigError, Settings, load_env_file, load_settings
from .redact import redact
from .validation import (
    ANDROID_TEST_TASKS,
    ValidationError,
    clamp_lines,
    resolve_project,
    validate_android_extras,
    validate_android_task,
    validate_branch,
    validate_emulator_serial,
    validate_launch_args,
    validate_udid,
)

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
            "Builds, tests and demos allow-listed iOS projects on this Mac's iOS Simulator. "
            "Call list_projects first. Only one sync, build or test runs at a time. "
            "iOS flow: sync_repo -> build_app -> ios_run_in_simulator -> ios_screenshot. "
            "Android flow: sync_repo -> android_build -> android_emulator_start -> android_install_launch -> "
            "android_screenshot (emulators only)."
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
            argv = runner.build_argv(proj, scheme, configuration, runner.derived_data_path(settings.log_dir, proj))
        except ValidationError as e:
            _audit("build_app", proj.name, "rejected", started, reason=str(e))
            raise ToolError(str(e)) from None
        return await run_xcodebuild(
            "build_app", proj, "build", argv, started, scheme=scheme, configuration=configuration
        )

    @mcp.tool()
    async def run_tests(project: str, scheme: str) -> dict:
        """Run `xcodebuild test` for an allow-listed project on an iOS Simulator.

        Also returns per-bundle total/passed/failed/skipped counts and failing test names (from xcresulttool).
        """
        started = time.monotonic()
        proj = project_or_error("run_tests", project, started)
        try:
            runner.build_argv(proj, scheme, "Debug")  # validates scheme before touching simctl
            code, out = await runner.run_capture(runner.SIMCTL_LIST_ARGV, timeout=60)
            if code != 0:
                raise runner.RunnerError("could not list simulators (is Xcode installed and its license accepted?)")
            sim = runner.choose_simulator(runner.parse_simulators(out), settings.test_simulator)
            bundle = runner.new_log_path(settings.log_dir, proj.name, "test").with_suffix(".xcresult")
            argv = runner.test_argv(proj, scheme, sim["udid"], bundle)
        except (ValidationError, runner.RunnerError, json.JSONDecodeError) as e:
            _audit("run_tests", proj.name, "rejected", started, reason=str(e))
            raise ToolError(safe(str(e))) from None
        except FileNotFoundError:
            raise ToolError("xcrun not found; install Xcode") from None
        out = await run_xcodebuild(
            "run_tests", proj, "test", argv, started, scheme=scheme, simulator=f"{sim['name']} ({sim['runtime']})"
        )
        if bundle.is_dir():
            code, raw = await runner.run_capture(
                [runner.XCRUN, "xcresulttool", "get", "test-results", "tests", "--path", str(bundle)], timeout=120)
            try:
                if code != 0:
                    raise ValueError(f"xcresulttool exit {code}")
                res = runner.summarize_xcresult_tests(json.loads(raw))
                res["failing_tests"] = [safe(n) for b in res["bundles"] for n in b["failing_tests"]]
                out["test_results"] = res
            except (ValueError, json.JSONDecodeError) as e:
                out["test_results"] = {"error": safe(str(e)[:300])}
            out["result_bundle"] = str(bundle)
        else:
            out["test_results"] = {"error": "no result bundle produced"}
        return out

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

    @mcp.tool()
    async def ios_crash_logs(process: str = "KeyboardExtension", limit: int = 1) -> dict:
        """Read-only: newest crash reports (.ips) for KeyboardExtension or LocalAIKeyboard from
        ~/Library/Logs/DiagnosticReports. Returns only timestamp, exception type/codes, termination
        reason and the crashed thread's backtrace (max 80 frames). limit 1-10."""
        started = time.monotonic()
        try:
            proc, n = crashlogs.validate(process, limit)
        except crashlogs.CrashLogError as e:
            _audit("ios_crash_logs", None, "rejected", started, reason=str(e))
            raise ToolError(str(e)) from None
        reports = []
        for path in crashlogs.newest(proc, n):
            try:
                reports.append(crashlogs.summarize(path))
            except (OSError, ValueError) as e:
                reports.append({"file": path.name, "error": safe(str(e)[:200])})
        _audit("ios_crash_logs", None, "ok", started, process=proc, count=len(reports))
        return {"process": proc, "count": len(reports), "reports": reports}

    # ------------------------------------------------------------ demo tools

    timeout = settings.build_timeout  # 20 min per command

    def repo_project():
        """The one allow-listed project that has a git repo configured (LocalAIKeyboard)."""
        with_repo = [p for p in settings.projects.values() if p.repo is not None]
        if len(with_repo) != 1:
            raise ValidationError("exactly one project in config.json must have a \"repo\" for these tools")
        return with_repo[0]

    async def sim_list() -> list[dict]:
        code, out = await runner.run_capture(runner.SIMCTL_LIST_ARGV, timeout=60)
        if code != 0:
            raise runner.RunnerError("could not list simulators (is Xcode installed?)")
        return runner.parse_simulators(out)

    async def pick_udid(udid: object) -> dict:
        sims = await sim_list()
        if udid is not None:
            u = validate_udid(udid)
            match = [s for s in sims if s["udid"].upper() == u]
            if not match:
                raise runner.RunnerError("no available simulator with that udid; see list_simulators")
            return match[0]
        return runner.choose_simulator(sims, None)  # booted iPhone first, else newest iPhone

    @mcp.tool()
    async def sync_repo(branch: str) -> dict:
        """Fetch and check out origin/<branch> (detached) in ~/dev/local-ai-keyboard, then run xcodegen in ios/
        if ios/project.yml exists.

        Never pushes, never deletes files, never touches folders outside the project's repo.
        Returns the checked-out commit (`git log --oneline -1`).
        """
        started = time.monotonic()
        proj = None
        try:
            proj = repo_project()
            br = validate_branch(branch)
        except ValidationError as e:
            _audit("sync_repo", proj.name if proj else None, "rejected", started, reason=str(e))
            raise ToolError(str(e)) from None
        if build_lock.locked():
            _audit("sync_repo", proj.name, "busy", started)
            raise ToolError(f"busy: a {busy.get('action')} of {busy.get('project')} is already running; try later")
        async with build_lock:
            busy.update(project=proj.name, action="sync")
            steps: list[dict] = []
            try:
                plan = [
                    ("fetch", runner.git_argv(proj.repo, "fetch", "--prune", "origin"), proj.repo),
                    ("checkout", runner.git_argv(proj.repo, "checkout", "--detach", f"origin/{br}", "--"), proj.repo),
                ]
                if proj.xcodegen_dir is not None and (proj.xcodegen_dir / "project.yml").is_file():
                    plan.append(("xcodegen", [runner.find_xcodegen(), "generate"], proj.xcodegen_dir))
                plan.append(("log", runner.git_argv(proj.repo, "log", "--oneline", "-1"), proj.repo))
                for label, argv, cwd in plan:
                    code, out = await runner.run_capture(
                        argv, timeout=timeout, cwd=cwd, extra_env=runner.GIT_ENV, merge_stderr=True
                    )
                    steps.append({"step": label, "exit_code": code, "output": safe(out[-2000:])})
                    if code != 0:
                        _audit("sync_repo", proj.name, "failed", started, branch=br, step=label, exit_code=code)
                        return {"project": proj.name, "branch": br, "ok": False, "failed_step": label, "steps": steps}
            except runner.RunnerError as e:
                _audit("sync_repo", proj.name, "error", started, branch=br, reason=str(e))
                raise ToolError(safe(str(e))) from None
            finally:
                busy.clear()
        commit = steps[-1]["output"].strip()
        _audit("sync_repo", proj.name, "ok", started, branch=br, commit=commit)
        return {"project": proj.name, "branch": br, "ok": True, "commit": commit, "steps": steps}

    @mcp.tool()
    async def ios_run_in_simulator(udid: str | None = None, launch_args: list[str] | None = None) -> dict:
        """Boot a simulator (default: the booted iPhone, else the newest iPhone), open Simulator.app, install the
        last build_app result of LocalAIKeyboard and launch com.amitbd1508.localaikeyboard.

        launch_args may contain only: -demo-preview, -demo-bangla, -demo-rewrite, -demo-replies,
        -demo-text <text, max 80 chars>.
        """
        started = time.monotonic()
        proj = None
        try:
            proj = repo_project()
            if not proj.bundle_id:
                raise ValidationError(f"project {proj.name} has no bundle_id configured")
            args = validate_launch_args(launch_args)
            sim = await pick_udid(udid)
            app = runner.find_built_app(runner.derived_data_path(settings.log_dir, proj))
            if runner.app_bundle_id(app) != proj.bundle_id:
                raise runner.RunnerError(f"built app {app.name} is not {proj.bundle_id}; rebuild with build_app")
        except (ValidationError, runner.RunnerError, json.JSONDecodeError) as e:
            _audit("ios_run_in_simulator", proj.name if proj else None, "rejected", started, reason=str(e))
            raise ToolError(safe(str(e))) from None
        u = sim["udid"]
        steps: list[dict] = []

        async def step(label: str, argv: list[str], ok_codes=(0,), ok_text: str | None = None) -> bool:
            code, out = await runner.run_capture(argv, timeout=timeout, merge_stderr=True)
            ok = code in ok_codes or (ok_text is not None and ok_text in out)
            steps.append({"step": label, "exit_code": code, "output": safe(out[-1500:])})
            return ok

        try:
            if not await step("boot", [runner.XCRUN, "simctl", "boot", u], ok_text="current state: Booted"):
                raise runner.RunnerError("boot failed")
            await step("bootstatus", [runner.XCRUN, "simctl", "bootstatus", u, "-b"])
            code, dev = await runner.run_capture(["/usr/bin/xcode-select", "-p"], timeout=30)
            # Xcode <= 26 ships Simulator.app; Xcode 27+ replaced it with Device Hub.
            dev_dir = Path(dev.strip()) if code == 0 else Path("/Applications/Xcode.app/Contents/Developer")
            sim_app = dev_dir / "Applications" / "Simulator.app"
            hub_app = dev_dir.parent / "Applications" / "DeviceHub.app"
            if sim_app.is_dir():
                await step("open Simulator.app",
                           [runner.OPEN, "-a", str(sim_app), "--args", "-CurrentDeviceUDID", u])
            elif hub_app.is_dir():
                await step("open Device Hub", [runner.OPEN, "-a", str(hub_app)])
            else:
                steps.append({"step": "open simulator window", "exit_code": None,
                              "output": "skipped: neither Simulator.app nor Device Hub found (simulator runs headless)"})
            if not await step("install", [runner.XCRUN, "simctl", "install", u, str(app)]):
                raise runner.RunnerError("install failed")
            if not await step("launch", [runner.XCRUN, "simctl", "launch", "--terminate-running-process",
                                         u, proj.bundle_id, *args]):
                raise runner.RunnerError("launch failed")
        except runner.RunnerError as e:
            _audit("ios_run_in_simulator", proj.name, "failed", started, udid=u, reason=str(e))
            return {"project": proj.name, "ok": False, "error": safe(str(e)), "simulator": sim["name"], "udid": u,
                    "steps": steps}
        _audit("ios_run_in_simulator", proj.name, "ok", started, udid=u, launch_args=args)
        return {"project": proj.name, "ok": True, "simulator": f"{sim['name']} ({sim['runtime']})", "udid": u,
                "app": app.name, "bundle_id": proj.bundle_id, "launch_args": args, "steps": steps}

    @mcp.tool()
    async def ios_screenshot(udid: str | None = None) -> Image:
        """PNG screenshot of a simulator (default: the booted iPhone)."""
        started = time.monotonic()
        try:
            sim = await pick_udid(udid)
            if sim["state"] != "Booted":
                raise runner.RunnerError(f"simulator {sim['name']} is not booted; call ios_run_in_simulator first")
        except (ValidationError, runner.RunnerError, json.JSONDecodeError) as e:
            _audit("ios_screenshot", None, "rejected", started, reason=str(e))
            raise ToolError(safe(str(e))) from None
        tmpdir = Path(tempfile.mkdtemp(prefix="hermes-shot-"))
        try:
            out_png = tmpdir / "screen.png"
            code, out = await runner.run_capture(
                [runner.XCRUN, "simctl", "io", sim["udid"], "screenshot", "--type=png", str(out_png)],
                timeout=120, merge_stderr=True,
            )
            if code != 0 or not out_png.is_file():
                _audit("ios_screenshot", None, "failed", started, udid=sim["udid"], exit_code=code)
                raise ToolError("screenshot failed: " + safe(out[-500:]))
            data = out_png.read_bytes()
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        _audit("ios_screenshot", None, "ok", started, udid=sim["udid"], bytes=len(data))
        return Image(data=data, format="png")

    # ------------------------------------------------------------ android tools (emulator only)

    emulator_lock = asyncio.Lock()

    def android_ctx():
        proj = repo_project()
        a = settings.android
        if a is None:
            raise ValidationError("android is not configured in config.json")
        if not (a.sdk / "platform-tools" / "adb").is_file():
            raise ValidationError(f"Android platform-tools not installed in {a.sdk}")
        return proj, a

    async def emulator_serials(a) -> list[str]:
        code, out = await runner.run_capture([runner.adb(a.sdk), "devices"], timeout=60,
                                             extra_env=runner.android_env(a.sdk, a.java_home))
        if code != 0:
            raise runner.RunnerError("adb devices failed")
        return [s for s, state in runner.parse_adb_devices(out) if s.startswith("emulator-") and state == "device"]

    async def target_serial(a) -> str:
        serials = await emulator_serials(a)
        if not serials:
            raise runner.RunnerError("no running emulator; call android_emulator_start first")
        return validate_emulator_serial(serials[0])

    async def adb_run(a, serial: str, *args: str, t: float | None = None) -> tuple[int | None, str]:
        validate_emulator_serial(serial)
        return await runner.run_capture([runner.adb(a.sdk), "-s", serial, *args], timeout=t or timeout,
                                        extra_env=runner.android_env(a.sdk, a.java_home, serial), merge_stderr=True)

    def android_error(tool: str, started: float, e: Exception):
        _audit(tool, None, "rejected", started, reason=str(e))
        return ToolError(safe(str(e)))

    @mcp.tool()
    async def android_build(task: str) -> dict:
        """Run ./gradlew <task> in ~/dev/local-ai-keyboard/android.

        Allowed tasks: assembleDebug, testDebugUnitTest, :languagecore:test, lintDebug,
        connectedDebugAndroidTest (emulator only).
        Returns exit code, the last 100 lines of output and the log path; for test tasks also total/passed/failed/
        skipped counts and failing test names from build/test-results/**/*.xml.
        """
        started = time.monotonic()
        try:
            proj, a = android_ctx()
            t = validate_android_task(task)
            adir = proj.android_dir
            if adir is None:
                raise ValidationError("android_dir is not configured")
            gradlew = adir / "gradlew"
            if not adir.is_dir():
                raise ValidationError(f"android/ folder not found in {proj.repo} (not pushed yet?); run sync_repo after it lands")
            if not gradlew.is_file() or gradlew.is_symlink():
                raise ValidationError(f"{gradlew} not found (or is a symlink)")
            serial = None
            if t == "connectedDebugAndroidTest":
                serial = await target_serial(a)
        except (ValidationError, runner.RunnerError) as e:
            raise android_error("android_build", started, e) from None
        if build_lock.locked():
            _audit("android_build", proj.name, "busy", started)
            raise ToolError(f"busy: a {busy.get('action')} of {busy.get('project')} is already running; try later")
        run_started = time.time() - 1
        async with build_lock:
            busy.update(project=proj.name, action=f"android {t}")
            log_path = runner.new_log_path(settings.log_dir, proj.name, f"android-{t}")
            try:
                result = await runner.run_to_file(
                    ["/bin/sh", str(gradlew), t, "--no-daemon", "--console=plain"] if not gradlew.stat().st_mode & 0o111
                    else [str(gradlew), t, "--no-daemon", "--console=plain"],
                    adir, log_path, timeout, extra_env=runner.android_env(a.sdk, a.java_home, serial),
                )
            finally:
                busy.clear()
        runner.prune_logs(settings.log_dir, proj.name)
        ok = result.exit_code == 0 and not result.timed_out
        _audit("android_build", proj.name, "timeout" if result.timed_out else ("ok" if ok else "failed"), started,
               task=t, exit_code=result.exit_code, log=str(log_path))
        return {"task": t, "ok": ok, "exit_code": result.exit_code, "timed_out": result.timed_out,
                "duration_s": round(result.duration, 1), "last_lines": safe(runner.tail_file(log_path, 100)),
                "log_path": str(log_path),
                **({"test_results": runner.summarize_junit_dir(adir, run_started)} if t in ANDROID_TEST_TASKS else {})}

    @mcp.tool()
    async def android_emulator_start() -> dict:
        """Start the "lak_pixel" AVD headless (creating it once if missing) and wait until it has booted."""
        started = time.monotonic()
        try:
            _, a = android_ctx()
        except ValidationError as e:
            raise android_error("android_emulator_start", started, e) from None
        if emulator_lock.locked():
            raise ToolError("busy: the emulator is already starting")
        env = runner.android_env(a.sdk, a.java_home)
        steps: list[dict] = []
        async with emulator_lock:
            try:
                # Already running?
                for s in await emulator_serials(a):
                    code, out = await adb_run(a, s, "emu", "avd", "name", t=30)
                    if out.splitlines() and out.splitlines()[0].strip() == a.avd:
                        _audit("android_emulator_start", None, "ok", started, serial=s, already_running=True)
                        return {"ok": True, "avd": a.avd, "serial": s, "already_running": True}
                avd_dir = Path.home() / ".android" / "avd" / f"{a.avd}.avd"
                if not avd_dir.is_dir():
                    if not a.system_image:
                        raise runner.RunnerError("AVD missing and android.system_image is not configured")
                    avdmanager = a.sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager"
                    code, out = await runner.run_capture(
                        [str(avdmanager), "create", "avd", "-n", a.avd, "-k", a.system_image, "-d", a.device],
                        timeout=timeout, extra_env=env, merge_stderr=True)
                    steps.append({"step": "create avd", "exit_code": code, "output": safe(out[-1500:])})
                    if code != 0:
                        raise runner.RunnerError("avdmanager create failed")
                before = set(await emulator_serials(a))
                log_dir = settings.log_dir / "emulator"
                log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(log_dir / f"{a.avd}.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    proc = await asyncio.create_subprocess_exec(
                        str(a.sdk / "emulator" / "emulator"), "-avd", a.avd, "-no-window", "-no-audio",
                        "-no-boot-anim", "-no-snapshot-save",
                        stdin=asyncio.subprocess.DEVNULL, stdout=fd, stderr=asyncio.subprocess.STDOUT,
                        env={**runner.child_env(), **env}, start_new_session=True,  # survives server restarts
                    )
                finally:
                    os.close(fd)
                steps.append({"step": "start emulator", "pid": proc.pid, "log": str(log_dir / f"{a.avd}.log")})
                deadline = time.monotonic() + timeout
                serial = None
                while time.monotonic() < deadline:
                    if proc.returncode is not None:
                        raise runner.RunnerError(f"emulator exited with {proc.returncode}; see {log_dir / (a.avd + '.log')}")
                    new = [s for s in await emulator_serials(a) if s not in before]
                    if new:
                        serial = new[0]
                        code, out = await adb_run(a, serial, "shell", "getprop", "sys.boot_completed", t=30)
                        if out.strip() == "1":
                            break
                    await asyncio.sleep(3)
                else:
                    raise runner.RunnerError("emulator did not finish booting within the timeout")
            except (runner.RunnerError, ValidationError) as e:
                _audit("android_emulator_start", None, "failed", started, reason=str(e))
                return {"ok": False, "avd": a.avd, "error": safe(str(e)), "steps": steps}
        _audit("android_emulator_start", None, "ok", started, serial=serial)
        return {"ok": True, "avd": a.avd, "serial": serial, "already_running": False,
                "boot_seconds": round(time.monotonic() - started, 1), "steps": steps}

    @mcp.tool()
    async def android_install_launch(extras: list[str] | None = None) -> dict:
        """adb install -r the debug APK on the emulator, then
        `adb -s emulator-NNNN shell am start -W -n com.amitbd1508.localaikeyboard/.MainActivity <extras>`.

        extras may contain only: demo_preview=true, demo_bangla=true, demo_rewrite=true, demo_replies=true,
        demo_text=<max 80 chars>.
        """
        started = time.monotonic()
        try:
            proj, a = android_ctx()
            if not proj.android_package or proj.android_dir is None:
                raise ValidationError("android_package / android_dir not configured")
            ex = validate_android_extras(extras)
            apk = proj.android_dir / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
            if not apk.is_file() or apk.is_symlink():
                raise ValidationError(f"{apk} not found; run android_build(\"assembleDebug\") first")
            serial = await target_serial(a)
        except (ValidationError, runner.RunnerError) as e:
            raise android_error("android_install_launch", started, e) from None
        steps = []
        code, out = await adb_run(a, serial, "install", "-r", str(apk))
        steps.append({"step": "install", "exit_code": code, "output": safe(out[-1500:])})
        if code == 0:
            # `adb shell` hands a command line to the device's sh, so every word is quoted.
            words = ["am", "start", "-W", "-n", f"{proj.android_package}/.MainActivity"]
            for flag, k, v in ex:
                words += [flag, k, v]
            code, out = await adb_run(a, serial, "shell", " ".join(shlex.quote(w) for w in words))
            steps.append({"step": "launch", "exit_code": code, "output": safe(out[-1500:])})
        ok = all(s["exit_code"] == 0 for s in steps) and "Error" not in steps[-1]["output"]
        _audit("android_install_launch", proj.name, "ok" if ok else "failed", started, serial=serial, extras=ex)
        return {"ok": ok, "serial": serial, "package": proj.android_package, "extras": [f"{k}={v}" for _, k, v in ex],
                "steps": steps}

    @mcp.tool()
    async def android_enable_keyboard() -> dict:
        """Enable and select the app's keyboard (com.amitbd1508.localaikeyboard/.LakImeService) on the emulator."""
        started = time.monotonic()
        try:
            proj, a = android_ctx()
            if not proj.android_package or not proj.android_ime:
                raise ValidationError("android_package / android_ime not configured")
            serial = await target_serial(a)
        except (ValidationError, runner.RunnerError) as e:
            raise android_error("android_enable_keyboard", started, e) from None
        ime_id = f"{proj.android_package}/{proj.android_ime}"
        steps = []
        for verb in ("enable", "set"):
            code, out = await adb_run(a, serial, "shell", "ime", verb, ime_id, t=60)
            steps.append({"step": f"ime {verb}", "exit_code": code, "output": safe(out[-800:])})
        ok = all(s["exit_code"] == 0 for s in steps) and not any("Unknown" in s["output"] or "Error" in s["output"] for s in steps)
        _audit("android_enable_keyboard", proj.name, "ok" if ok else "failed", started, serial=serial)
        return {"ok": ok, "serial": serial, "ime": ime_id, "steps": steps}

    @mcp.tool()
    async def android_screenshot() -> Image:
        """PNG screenshot of the running Android emulator (adb exec-out screencap -p)."""
        started = time.monotonic()
        try:
            _, a = android_ctx()
            serial = await target_serial(a)
            validate_emulator_serial(serial)
            proc = await asyncio.create_subprocess_exec(
                runner.adb(a.sdk), "-s", serial, "exec-out", "screencap", "-p",
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env={**runner.child_env(), **runner.android_env(a.sdk, a.java_home, serial)}, start_new_session=True)
            try:
                data, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
            except asyncio.TimeoutError:
                proc.kill(); await proc.wait()
                raise runner.RunnerError("screencap timed out")
            if proc.returncode != 0 or not data.startswith(b"\x89PNG"):
                raise runner.RunnerError("screencap did not return a PNG")
        except (ValidationError, runner.RunnerError) as e:
            raise android_error("android_screenshot", started, e) from None
        _audit("android_screenshot", None, "ok", started, serial=serial, bytes=len(data))
        return Image(data=data, format="png")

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
    return BearerAuthMiddleware(app, settings.token, limiter, allowed_clients=settings.allowed_clients)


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
    if not settings.allowed_clients:
        logging.getLogger("hermes_mcp").warning(
            "ALLOWED_CLIENTS is not set: any device that can reach this port can try tokens and trigger the "
            "global lockout. Set ALLOWED_CLIENTS to your agent's Tailscale IP in the env file."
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
