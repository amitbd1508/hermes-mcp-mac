"""End-to-end tests of the real MCP app (auth -> transport -> tools), with a fake xcodebuild."""

import json
import os
import sys
import threading

import pytest
from starlette.testclient import TestClient

from hermes_mcp import runner
from hermes_mcp.server import create_app

from .conftest import TOKEN

BASE = "http://127.0.0.1:8765"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def rpc(client, method, params=None, headers=HEADERS, id_=1):
    r = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}})
    if r.status_code != 200:
        return r.status_code, None
    data = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    return r.status_code, (data[-1] if data else r.json())


def call(client, tool, **args):
    status, msg = rpc(client, "tools/call", {"name": tool, "arguments": args})
    assert status == 200, status
    return msg["result"]


def text_of(result):
    return result["content"][0]["text"]


def data_of(result):
    assert not result["isError"], text_of(result)
    sc = result.get("structuredContent")
    if sc is not None:
        return sc.get("result", sc)
    return json.loads(text_of(result))


@pytest.fixture
def fake_xcodebuild(tmp_path, monkeypatch):
    script = tmp_path / "xcodebuild"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "print('ARGS', sys.argv[1:])\n"
        "print('CWD', os.getcwd())\n"
        "print('HAS_TOKEN', 'MCP_TOKEN' in os.environ)\n"
        "print('password=hunter2hunter2')\n"
        "print('x.swift:1:1: error: something broke')\n"
        "print('** BUILD FAILED **')\n"
        "sys.exit(65)\n"
    )
    os.chmod(script, 0o700)
    monkeypatch.setattr(runner, "XCODEBUILD", str(script))
    return script


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.setenv("MCP_TOKEN", TOKEN)  # to prove it is not passed to children
    with TestClient(create_app(settings), base_url=BASE, client=("100.64.0.9", 4444)) as c:
        yield c


def test_unauthenticated_requests_get_401(client):
    assert rpc(client, "tools/list", headers={**HEADERS, "Authorization": "Bearer nope"})[0] == 401
    no_auth = {k: v for k, v in HEADERS.items() if k != "Authorization"}
    assert rpc(client, "tools/list", headers=no_auth)[0] == 401


def test_foreign_host_header_rejected(client):
    assert rpc(client, "tools/list", headers={**HEADERS, "Host": "evil.example"})[0] == 421


def test_only_the_expected_tools_exist(client):
    _, msg = rpc(client, "tools/list")
    names = sorted(t["name"] for t in msg["result"]["tools"])
    assert names == ["android_build", "android_emulator_start", "android_enable_keyboard", "android_install_launch",
                     "android_screenshot", "build_app", "get_last_log", "ios_crash_logs", "ios_run_in_simulator", "ios_screenshot",
                     "list_projects", "list_simulators", "run_tests", "sync_repo"]


def test_list_projects(client):
    assert data_of(call(client, "list_projects")) == ["MyApp", "WsApp"]


@pytest.mark.parametrize("project", ["Nope", "../MyApp", "/etc", "myapp", "MyApp;id"])
def test_build_rejects_unknown_project(client, project, fake_xcodebuild):
    res = call(client, "build_app", project=project, scheme="MyApp")
    assert res["isError"] and "unknown project" in text_of(res)


@pytest.mark.parametrize("scheme,config", [("-exportArchive", "Debug"), ("MyApp", "Debug;rm"),
                                           ("MyApp", "CODE_SIGNING_ALLOWED=YES"), ("a b", "Debug")])
def test_build_rejects_bad_scheme_or_configuration(client, scheme, config, fake_xcodebuild):
    res = call(client, "build_app", project="MyApp", scheme=scheme, configuration=config)
    assert res["isError"] and "invalid" in text_of(res)


def test_unknown_tool_is_rejected(client):
    _, msg = rpc(client, "tools/call", {"name": "run_shell", "arguments": {"cmd": "id"}})
    assert "error" in msg or msg["result"]["isError"]


def test_build_end_to_end_with_fake_xcodebuild(client, settings, fake_xcodebuild):
    res = call(client, "build_app", project="MyApp", scheme="MyApp")
    assert not res["isError"]
    out = data_of(res)
    assert out["exit_code"] == 65 and out["timed_out"] is False
    assert out["error_count"] == 1 and "FAILED (exit 65)" in out["summary"]
    tail = out["last_lines"]
    assert "'-project'" in tail and "'iphonesimulator'" in tail and "CODE_SIGNING_ALLOWED=NO" in tail
    assert f"CWD {settings.projects['MyApp'].path}" in tail          # runs in the project directory
    assert "HAS_TOKEN False" in tail                                    # token not inherited
    assert "hunter2" not in tail and "REDACTED" in tail                 # redacted
    assert out["log_path"].startswith(str(settings.log_dir))

    last = data_of(call(client, "get_last_log", project="MyApp", lines=5))
    assert last["log_path"] == out["log_path"] and "hunter2" not in last["text"]

    audit_free_of_token = TOKEN not in open(out["log_path"]).read()
    assert audit_free_of_token


def test_get_last_log_without_builds(client):
    out = data_of(call(client, "get_last_log", project="WsApp"))
    assert out["log_path"] is None


def test_only_one_build_at_a_time(settings, tmp_path, monkeypatch):
    gate = tmp_path / "go"
    script = tmp_path / "slow-xcodebuild"
    script.write_text(f"#!{sys.executable}\nimport os,time\nwhile not os.path.exists({str(gate)!r}): time.sleep(0.05)\n")
    os.chmod(script, 0o700)
    monkeypatch.setattr(runner, "XCODEBUILD", str(script))
    with TestClient(create_app(settings), base_url=BASE) as c:
        first = {}
        t = threading.Thread(target=lambda: first.update(r=call(c, "build_app", project="MyApp", scheme="A")))
        t.start()
        try:
            import time
            for _ in range(100):  # wait until the first build holds the lock
                if any((settings.log_dir / "builds" / "MyApp").glob("*.log")):
                    break
                time.sleep(0.05)
            second = call(c, "build_app", project="WsApp", scheme="B")
            assert second["isError"] and "busy" in text_of(second)
        finally:
            gate.touch()
            t.join(30)
        assert data_of(first["r"])["exit_code"] == 0


def test_build_timeout_kills(settings, tmp_path, monkeypatch):
    script = tmp_path / "hang"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(120)\n")
    os.chmod(script, 0o700)
    monkeypatch.setattr(runner, "XCODEBUILD", str(script))
    object.__setattr__(settings, "build_timeout", 1)
    with TestClient(create_app(settings), base_url=BASE) as c:
        out = data_of(call(c, "build_app", project="MyApp", scheme="A"))
    assert out["timed_out"] is True and "TIMED OUT" in out["summary"]


@pytest.mark.parametrize("tool,args", [("sync_repo", {"branch": "main"}), ("ios_run_in_simulator", {})])
def test_demo_tools_reject_and_audit_without_repo_project(client, caplog, tool, args):
    # With no repo-backed project configured, the tool must fail cleanly and still write an audit record.
    caplog.set_level("INFO", logger="hermes_mcp.audit")
    result = call(client, tool, **args)
    assert result["isError"]
    assert "exactly one project" in text_of(result)
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == "hermes_mcp.audit"]
    assert any(r["tool"] == tool and r["result"] == "rejected" and r["project"] is None for r in records)
