import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from hermes_mcp import runner
from hermes_mcp.config import Project
from hermes_mcp.redact import redact
from hermes_mcp.validation import ValidationError

from .conftest import TOKEN

PROJ = Project(name="MyApp", path=Path("/Users/me/Developer/MyApp"),
               container=Path("/Users/me/Developer/MyApp/MyApp.xcodeproj"))
WS = Project(name="WsApp", path=Path("/Users/me/Developer/WsApp"),
             container=Path("/Users/me/Developer/WsApp/WsApp.xcworkspace"))
UDID = "12345678-ABCD-EF01-2345-6789ABCDEF01"


def test_build_argv_is_a_fixed_list():
    argv = runner.build_argv(PROJ, "MyApp", "Release")
    assert argv == [
        "/usr/bin/xcodebuild", "-project", str(PROJ.container), "-scheme", "MyApp", "-configuration", "Release",
        "-sdk", "iphonesimulator", "-destination", "generic/platform=iOS Simulator", "-hideShellScriptEnvironment",
        "build", "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO", "CODE_SIGN_IDENTITY=",
    ]


def test_workspace_flag():
    assert runner.build_argv(WS, "WsApp", "Debug")[1:3] == ["-workspace", str(WS.container)]


def test_argv_never_targets_devices_or_archives():
    for argv in (runner.build_argv(PROJ, "S", "Debug"), runner.test_argv(PROJ, "S", UDID)):
        joined = " ".join(argv)
        for forbidden in ("iphoneos", "archive", "-exportArchive", "allowProvisioning", "CODE_SIGNING_ALLOWED=YES",
                          "skipPackagePluginValidation", "skipMacroValidation"):
            assert forbidden not in joined
        assert "CODE_SIGNING_ALLOWED=NO" in argv


@pytest.mark.parametrize("scheme", ["-exportArchive", "A=B", "x y", "a;b", ""])
def test_argv_rejects_bad_scheme(scheme):
    with pytest.raises(ValidationError):
        runner.build_argv(PROJ, scheme, "Debug")
    with pytest.raises(ValidationError):
        runner.test_argv(PROJ, scheme, UDID)


def test_test_argv_requires_real_udid():
    assert f"platform=iOS Simulator,id={UDID}" in runner.test_argv(PROJ, "S", UDID)
    with pytest.raises(runner.RunnerError):
        runner.test_argv(PROJ, "S", "name=iPhone,OS=latest")


SIMCTL = json.dumps({"devices": {
    "com.apple.CoreSimulator.SimRuntime.iOS-17-5": [
        {"name": "iPhone 15", "udid": "11111111-1111-1111-1111-111111111111", "state": "Shutdown", "isAvailable": True}],
    "com.apple.CoreSimulator.SimRuntime.iOS-18-2": [
        {"name": "iPad Air", "udid": "22222222-2222-2222-2222-222222222222", "state": "Shutdown", "isAvailable": True},
        {"name": "iPhone 16", "udid": "33333333-3333-3333-3333-333333333333", "state": "Shutdown", "isAvailable": True}],
    "com.apple.CoreSimulator.SimRuntime.watchOS-11-0": [
        {"name": "Apple Watch", "udid": "44444444-4444-4444-4444-444444444444", "state": "Shutdown", "isAvailable": True}],
}})


def test_parse_and_choose_simulator():
    sims = runner.parse_simulators(SIMCTL)
    assert [s["name"] for s in sims] == ["iPhone 16", "iPad Air", "iPhone 15"]  # iOS only, newest first
    assert sims[0]["runtime"] == "iOS 18.2"
    assert runner.choose_simulator(sims, None)["name"] == "iPhone 16"
    assert runner.choose_simulator(sims, "iPhone 15")["udid"].startswith("1111")
    with pytest.raises(runner.RunnerError):
        runner.choose_simulator(sims, "iPhone 99")


def test_child_env_excludes_token(monkeypatch):
    monkeypatch.setenv("MCP_TOKEN", TOKEN)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    env = runner.child_env()
    assert "MCP_TOKEN" not in env and "AWS_SECRET_ACCESS_KEY" not in env
    assert env["PATH"] == "/usr/bin:/bin:/usr/sbin:/sbin"


def test_run_to_file_records_exit_code(tmp_path):
    log = tmp_path / "logs" / "x.log"
    argv = [sys.executable, "-c", "import sys; print('hello; $(not a shell)'); sys.exit(3)"]
    res = asyncio.run(runner.run_to_file(argv, tmp_path, log, timeout=30))
    assert res.exit_code == 3 and not res.timed_out
    text = log.read_text()
    assert "hello; $(not a shell)" in text
    assert oct(os.stat(log).st_mode & 0o777) == "0o600"


def test_run_to_file_kills_on_timeout(tmp_path):
    log = tmp_path / "t.log"
    # Parent spawns a child; both must die when the group is killed.
    code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"
    res = asyncio.run(runner.run_to_file([sys.executable, "-c", code], tmp_path, log, timeout=1))
    assert res.timed_out and res.duration < 30


def test_tail_file(tmp_path):
    p = tmp_path / "big.log"
    p.write_text("".join(f"line {i}\n" for i in range(100_000)))
    assert runner.tail_file(p, 3).splitlines() == ["line 99997", "line 99998", "line 99999"]


def test_latest_log_and_prune(tmp_path):
    for i in range(35):
        p = runner.new_log_path(tmp_path, "MyApp", "build")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(i))
        os.utime(p, (1000 + i, 1000 + i))
    runner.prune_logs(tmp_path, "MyApp", keep=30)
    assert len(list((tmp_path / "builds" / "MyApp").glob("*.log"))) == 30
    assert runner.latest_log(tmp_path, "MyApp").read_text() == "34"
    assert runner.latest_log(tmp_path, "Nope") is None


def test_summarize():
    out = "a.swift:1:1: error: boom\na.swift:1:1: error: boom\nb.swift:2:2: warning: meh\n** BUILD FAILED **\n"
    s = runner.summarize(out, "build", runner.ProcessResult(65, False, 12.0))
    assert not s["succeeded"] and s["error_count"] == 1 and s["warning_count"] == 1
    assert "FAILED (exit 65)" in s["text"]
    t = runner.summarize("Executed 12 tests, with 2 failures (0 unexpected)\n", "test", runner.ProcessResult(65, False, 3))
    assert t["xctest"] == {"executed": 12, "failures": 2}
    assert "TIMED OUT" in runner.summarize("", "build", runner.ProcessResult(None, True, 1200))["text"]


# ---------------------------------------------------------------- redaction


@pytest.mark.parametrize(
    "secret_text",
    [
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END PRIVATE KEY-----",
        "-----BEGIN CERTIFICATE-----\nMIIDdzCCAl+gAw\n-----END CERTIFICATE-----",
        "Authorization: Bearer abcdefghijklmnop",
        "password=hunter2hunter2",
        "API_KEY: sk-abcdefghijklmnopqrstuvwxyz",
        'client_secret="s3cr3tvalue"',
        "https://user:pa55word@github.com/me/repo.git",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "AKIAIOSFODNN7EXAMPLE",
        "ghp_" + "A" * 36,
        "xoxb-1234567890-abcdefghij",
        "AIza" + "B" * 35,
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    ],
)
def test_redaction(secret_text):
    out = redact(f"before {secret_text} after")
    assert "REDACTED" in out
    for fragment in ("hunter2", "pa55word", "MIIEvQ", "MIIDdz", "abcdefghijklmnop", "IOSFODNN", "s3cr3t", "e3b0c442"):
        assert fragment not in out
    assert out.startswith("before")


def test_redaction_of_live_token_and_normal_output_untouched():
    assert TOKEN not in redact(f"token is {TOKEN[:40]}..{TOKEN}", extra_secrets=[TOKEN])
    normal = "CompileSwift normal arm64 /Users/me/Developer/MyApp/ContentView.swift\n** BUILD SUCCEEDED **"
    assert redact(normal) == normal
