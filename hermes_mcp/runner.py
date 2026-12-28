"""Runs xcodebuild / simctl with fixed argument lists. No shell is ever involved."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import Project
from .validation import validate_configuration, validate_scheme

XCODEBUILD = "/usr/bin/xcodebuild"
XCRUN = "/usr/bin/xcrun"

# Simulator-only, signing fully disabled. These come AFTER the action so they are
# build-setting overrides; caller input can never add more because "=" is rejected.
SIGNING_OFF = ["CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO", "CODE_SIGN_IDENTITY="]
GENERIC_SIM_DESTINATION = "generic/platform=iOS Simulator"
UDID_RE = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")

KEEP_LOGS_PER_PROJECT = 30
TAIL_LINES = 100


class RunnerError(Exception):
    pass


# ---------------------------------------------------------------- argv construction


def _container_args(project: Project) -> list[str]:
    flag = "-workspace" if project.is_workspace else "-project"
    return [flag, str(project.container)]


def derived_data_path(log_dir: Path, project: Project) -> Path:
    """Fixed per-project DerivedData so run_in_simulator can find the last build's .app."""
    return log_dir / "derived" / project.name


def build_argv(project: Project, scheme: str, configuration: str, derived_data: Path | None = None) -> list[str]:
    scheme = validate_scheme(scheme)
    configuration = validate_configuration(configuration)
    dd = ["-derivedDataPath", str(derived_data)] if derived_data is not None else []
    return [
        XCODEBUILD,
        *_container_args(project),
        "-scheme", scheme,
        "-configuration", configuration,
        "-sdk", "iphonesimulator",
        "-destination", GENERIC_SIM_DESTINATION,
        *dd,
        "-hideShellScriptEnvironment",
        "build",
        *SIGNING_OFF,
    ]


def test_argv(project: Project, scheme: str, simulator_udid: str, result_bundle: Path | None = None) -> list[str]:
    scheme = validate_scheme(scheme)
    if not UDID_RE.fullmatch(simulator_udid):
        raise RunnerError("internal error: bad simulator id")
    return [
        XCODEBUILD,
        *_container_args(project),
        "-scheme", scheme,
        "-sdk", "iphonesimulator",
        "-destination", f"platform=iOS Simulator,id={simulator_udid}",
        "-hideShellScriptEnvironment",
        *(["-resultBundlePath", str(result_bundle)] if result_bundle else []),
        "test",
        *SIGNING_OFF,
    ]


SIMCTL_LIST_ARGV = [XCRUN, "simctl", "list", "devices", "available", "-j"]


# ---------------------------------------------------------------- simulators


def parse_simulators(raw_json: str) -> list[dict]:
    data = json.loads(raw_json)
    out: list[dict] = []
    for runtime, devices in (data.get("devices") or {}).items():
        if "iOS" not in runtime:
            continue
        # com.apple.CoreSimulator.SimRuntime.iOS-18-2 -> iOS 18.2
        m = re.search(r"iOS-(\d+)(?:-(\d+))?(?:-(\d+))?$", runtime)
        version = tuple(int(x) for x in m.groups() if x) if m else ()
        for d in devices:
            if not d.get("isAvailable", True):
                continue
            out.append(
                {
                    "name": str(d.get("name", "")),
                    "udid": str(d.get("udid", "")),
                    "state": str(d.get("state", "")),
                    "runtime": "iOS " + ".".join(map(str, version)) if version else runtime.rsplit(".", 1)[-1],
                    "_version": version,
                }
            )
    out.sort(key=lambda d: (d["_version"], d["name"]), reverse=True)
    return out


def choose_simulator(sims: list[dict], preferred: str | None) -> dict:
    candidates = [s for s in sims if UDID_RE.fullmatch(s["udid"])]
    if preferred:
        named = [s for s in candidates if s["name"] == preferred]
        if not named:
            raise RunnerError(f"configured test_simulator {preferred!r} is not an available simulator")
        return named[0]  # newest runtime first
    booted = [s for s in candidates if s["state"] == "Booted" and s["name"].startswith("iPhone")]
    if booted:
        return booted[0]
    iphones = [s for s in candidates if s["name"].startswith("iPhone")]
    if iphones:
        return iphones[0]
    if candidates:
        return candidates[0]
    raise RunnerError("no available iOS simulators; install a runtime in Xcode > Settings > Components")


# ---------------------------------------------------------------- process execution


def child_env() -> dict[str, str]:
    """A minimal environment for xcodebuild. MCP_TOKEN and everything else is left out."""
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(Path.home()),
        "LANG": "en_US.UTF-8",
    }
    for key in ("USER", "LOGNAME", "TMPDIR", "DEVELOPER_DIR"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


@dataclass
class ProcessResult:
    exit_code: int | None
    timed_out: bool
    duration: float


def _kill_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


async def run_to_file(
    argv: list[str], cwd: Path, log_path: Path, timeout: float, extra_env: dict[str, str] | None = None
) -> ProcessResult:
    """Run argv (no shell) with stdout+stderr to log_path; kill the whole process group on timeout."""
    start = time.monotonic()
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        header = f"$ {' '.join(argv)}\n# cwd: {cwd}\n# started: {datetime.now().isoformat(timespec='seconds')}\n\n"
        os.write(fd, header.encode())
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=fd,
            stderr=asyncio.subprocess.STDOUT,
            env={**child_env(), **(extra_env or {})},
            start_new_session=True,  # own process group, so the timeout kills xcodebuild's children too
        )
    finally:
        os.close(fd)

    timed_out = False
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
    finally:
        # Also runs if this task is cancelled (e.g. the client disconnected): never leave a build running.
        if proc.returncode is None:
            _kill_group(proc, signal.SIGTERM)
            try:
                await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                _kill_group(proc, signal.SIGKILL)
                await proc.wait()

    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n# finished: exit={proc.returncode} timed_out={timed_out}\n")
    return ProcessResult(exit_code=proc.returncode, timed_out=timed_out, duration=time.monotonic() - start)


async def run_capture(
    argv: list[str], timeout: float, cwd: Path | None = None, extra_env: dict[str, str] | None = None,
    merge_stderr: bool = False,
) -> tuple[int | None, str]:
    env = child_env()
    if extra_env:
        env.update(extra_env)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd) if cwd is not None else None,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
        env=env,
        start_new_session=True,
    )
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        _kill_group(proc, signal.SIGKILL)
        await proc.wait()
        raise RunnerError(f"{argv[0]} timed out after {timeout:.0f}s")
    return proc.returncode, out.decode("utf-8", "replace")


# ---------------------------------------------------------------- logs


def new_log_path(log_dir: Path, project: str, action: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    directory = log_dir / "builds" / project
    path = directory / f"{stamp}-{action}.log"
    n = 1
    while path.exists():
        path = directory / f"{stamp}-{action}-{n}.log"
        n += 1
    return path


def latest_log(log_dir: Path, project: str) -> Path | None:
    directory = log_dir / "builds" / project
    if not directory.is_dir():
        return None
    logs = [p for p in directory.glob("*.log") if p.is_file() and not p.is_symlink()]
    return max(logs, key=lambda p: p.stat().st_mtime, default=None)


def prune_logs(log_dir: Path, project: str, keep: int = KEEP_LOGS_PER_PROJECT) -> None:
    directory = log_dir / "builds" / project
    logs = sorted((p for p in directory.glob("*.log") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in logs[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def tail_file(path: Path, lines: int, max_bytes: int = 4 * 1024 * 1024) -> str:
    """Return the last `lines` lines, reading backwards in blocks (never loads a huge log)."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        pos, data = end, b""
        while pos > 0 and data.count(b"\n") <= lines and end - pos < max_bytes:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data
    text = data.decode("utf-8", "replace")
    return "\n".join(text.splitlines()[-lines:])


# ---------------------------------------------------------------- summaries

_ERROR_RE = re.compile(r"(?:^|\s)(?:error|fatal error):\s", re.M)
_WARNING_RE = re.compile(r"(?:^|\s)warning:\s", re.M)
_XCTEST_RE = re.compile(r"Executed (\d+) tests?, with (\d+) failures?")
_SWIFT_TESTING_RE = re.compile(r"Test run with (\d+) tests?(?: in \d+ suites?)? (passed|failed)(?:.*?with (\d+) issues?)?")


def summarize(output: str, action: str, result: ProcessResult) -> dict:
    errors = [ln.strip() for ln in output.splitlines() if _ERROR_RE.search(ln)]
    unique_errors = list(dict.fromkeys(errors))
    summary: dict = {
        "succeeded": (result.exit_code == 0 and not result.timed_out),
        "error_count": len(unique_errors),
        "warning_count": len(_WARNING_RE.findall(output)),
        "first_errors": [e[:300] for e in unique_errors[:5]],
    }
    if action == "test":
        m = _XCTEST_RE.findall(output)
        if m:
            total, failures = m[-1]
            summary["xctest"] = {"executed": int(total), "failures": int(failures)}
        s = _SWIFT_TESTING_RE.findall(output)
        if s:
            total, status, issues = s[-1]
            summary["swift_testing"] = {"tests": int(total), "status": status, "issues": int(issues or 0)}
    if result.timed_out:
        text = f"{action} TIMED OUT after {result.duration:.0f}s and was killed"
    elif summary["succeeded"]:
        text = f"{action} succeeded in {result.duration:.0f}s"
    else:
        text = f"{action} FAILED (exit {result.exit_code}) in {result.duration:.0f}s with {len(unique_errors)} error(s)"
    if "xctest" in summary:
        text += f"; XCTest: {summary['xctest']['executed']} run, {summary['xctest']['failures']} failed"
    if "swift_testing" in summary:
        st = summary["swift_testing"]
        text += f"; Swift Testing: {st['tests']} tests {st['status']}"
    summary["text"] = text
    return summary


# ---------------------------------------------------------------- sync_repo / simulator helpers

GIT = "/usr/bin/git"
XCODEGEN_CANDIDATES = ("/opt/homebrew/bin/xcodegen", "/usr/local/bin/xcodegen")
OPEN = "/usr/bin/open"
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/usr/bin/false"}


def find_xcodegen() -> str:
    for c in XCODEGEN_CANDIDATES:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise RunnerError("xcodegen not found (brew install xcodegen)")


def git_argv(repo: Path, *args: str) -> list[str]:
    return [GIT, "-C", str(repo), *args]


def find_built_app(derived: Path, configuration: str = "Debug") -> Path:
    products = derived / "Build" / "Products" / f"{configuration}-iphonesimulator"
    apps = sorted(
        (p for p in products.glob("*.app") if p.is_dir() and not p.is_symlink()),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    if not apps:
        raise RunnerError("no built .app found; run build_app first")
    return apps[0]


def app_bundle_id(app: Path) -> str | None:
    import plistlib
    try:
        with open(app / "Info.plist", "rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier")
    except (OSError, plistlib.InvalidFileException):
        return None


# ---------------------------------------------------------------- android helpers


def android_env(sdk: Path, java_home: Path, serial: str | None = None) -> dict[str, str]:
    env = {
        "ANDROID_HOME": str(sdk),
        "ANDROID_SDK_ROOT": str(sdk),
        "JAVA_HOME": str(java_home),
        "PATH": f"{java_home}/bin:{sdk}/platform-tools:{sdk}/emulator:/usr/bin:/bin:/usr/sbin:/sbin",
    }
    if serial:
        env["ANDROID_SERIAL"] = serial  # gradle/adb target this emulator only
    return env


def adb(sdk: Path) -> str:
    return str(sdk / "platform-tools" / "adb")


def parse_adb_devices(out: str) -> list[tuple[str, str]]:
    rows = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            rows.append((parts[0], parts[1]))
    return rows


# ---------------------------------------------------------------- test result parsing


def summarize_xcresult_tests(data: dict) -> dict:
    """Per-bundle counts and failing test names from `xcresulttool get test-results tests` JSON."""
    bundles: list[dict] = []

    def walk(node: dict, acc: dict, path: list[str]) -> None:
        kind = node.get("nodeType")
        if kind == "Test Case":
            r = (node.get("result") or "").lower()
            acc["total"] += 1
            if r in ("passed", "expected failure"):
                acc["passed"] += 1
            elif r == "skipped":
                acc["skipped"] += 1
            else:
                acc["failed"] += 1
                if len(acc["failing_tests"]) < 50:
                    acc["failing_tests"].append("/".join([*path, node.get("name", "?")]))
            return
        sub_path = path + [node["name"]] if kind == "Test Suite" and node.get("name") else path
        for c in node.get("children") or []:
            walk(c, acc, sub_path)

    def find(node: dict) -> None:
        if node.get("nodeType") in ("Unit test bundle", "UI test bundle"):
            acc = {"bundle": node.get("name", "?"), "total": 0, "passed": 0, "failed": 0, "skipped": 0,
                   "failing_tests": []}
            for c in node.get("children") or []:
                walk(c, acc, [])
            bundles.append(acc)
            return
        for c in node.get("children") or []:
            find(c)

    for n in data.get("testNodes") or []:
        find(n)
    totals = {k: sum(b[k] for b in bundles) for k in ("total", "passed", "failed", "skipped")}
    return {"bundles": bundles, "totals": totals}


def summarize_junit_dir(root: Path, since: float) -> dict:
    """Counts from Gradle JUnit XML files (build/test-results/**/*.xml) written after `since`."""
    import xml.etree.ElementTree as ET

    totals = {"total": 0, "passed": 0, "failed": 0, "skipped": 0}
    failing: list[str] = []
    files = 0
    for f in sorted(root.glob("**/build/test-results/**/*.xml")):
        if f.is_symlink() or not f.is_file() or f.stat().st_mtime < since:
            continue
        try:
            el = ET.parse(f).getroot()
        except ET.ParseError:
            continue
        suites = [el] if el.tag == "testsuite" else el.findall("testsuite")
        files += 1
        for s in suites:
            for tc in s.findall("testcase"):
                totals["total"] += 1
                if tc.find("skipped") is not None:
                    totals["skipped"] += 1
                elif tc.find("failure") is not None or tc.find("error") is not None:
                    totals["failed"] += 1
                    if len(failing) < 50:
                        failing.append(f"{tc.get('classname', '?')}.{tc.get('name', '?')}")
                else:
                    totals["passed"] += 1
    return {"result_files": files, **totals, "failing_tests": failing}
