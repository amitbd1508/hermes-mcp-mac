import json
import os
from pathlib import Path

import pytest

from hermes_mcp.config import (
    ConfigError,
    load_config_file,
    load_env_file,
    load_settings,
    validate_bind_addr,
    validate_token,
)

from .conftest import TOKEN, make_xcode_project


# ---------------------------------------------------------------- bind address


@pytest.mark.parametrize("addr", ["100.64.0.1", "100.101.102.103", "100.127.255.254", "127.0.0.1", "::1",
                                  "fd7a:115c:a1e0::1"])
def test_bind_addr_accepts_tailscale_and_loopback(addr):
    assert validate_bind_addr(addr)


@pytest.mark.parametrize("addr", ["0.0.0.0", "::", "", None, "192.168.1.10", "10.0.0.5", "8.8.8.8",
                                  "100.128.0.1", "localhost", "my-mac.tailnet.ts.net", "100.64.0.1:8765"])
def test_bind_addr_rejects_everything_else(addr):
    with pytest.raises(ConfigError):
        validate_bind_addr(addr)


# ---------------------------------------------------------------- token


def test_token_rules():
    assert validate_token(TOKEN) == TOKEN
    for bad in [None, "", "short", "a" * 31, "a" * 40 + " b", "ä" * 40]:
        with pytest.raises(ConfigError):
            validate_token(bad)


def test_token_errors_never_contain_the_token():
    bad = "x" * 20
    with pytest.raises(ConfigError) as e:
        validate_token(bad)
    assert bad not in str(e.value)


# ---------------------------------------------------------------- env file


def test_env_file_ok(tmp_path):
    p = tmp_path / "env"
    p.write_text(f"# comment\nBIND_ADDR=100.64.0.7\nexport MCP_TOKEN=\"{TOKEN}\"\n")
    os.chmod(p, 0o600)
    assert load_env_file(p) == {"BIND_ADDR": "100.64.0.7", "MCP_TOKEN": TOKEN}


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_env_file_refuses_open_permissions(tmp_path, mode):
    p = tmp_path / "env"
    p.write_text(f"MCP_TOKEN={TOKEN}\n")
    os.chmod(p, mode)
    with pytest.raises(ConfigError, match="too open"):
        load_env_file(p)


def test_env_file_refuses_symlink(tmp_path):
    real = tmp_path / "real"
    real.write_text(f"MCP_TOKEN={TOKEN}\n")
    os.chmod(real, 0o600)
    link = tmp_path / "env"
    link.symlink_to(real)
    with pytest.raises(ConfigError, match="symlink"):
        load_env_file(link)


def test_env_file_parse_error_does_not_print_line(tmp_path):
    p = tmp_path / "env"
    p.write_text(f"this is {TOKEN} not valid\n")
    os.chmod(p, 0o600)
    with pytest.raises(ConfigError) as e:
        load_env_file(p)
    assert TOKEN not in str(e.value)


# ---------------------------------------------------------------- config.json / allow list


def write(tmp_path, data) -> Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(data))
    return p


def test_config_detects_project_and_prefers_workspace(config_file, projects_dir):
    cfg = load_config_file(config_file)
    assert cfg["projects"]["MyApp"].container.name == "MyApp.xcodeproj"
    assert not cfg["projects"]["MyApp"].is_workspace
    assert cfg["projects"]["WsApp"].container.name == "WsApp.xcworkspace"
    assert cfg["projects"]["WsApp"].is_workspace
    assert cfg["build_timeout"] == 20 * 60


def test_config_explicit_container(tmp_path):
    proj = make_xcode_project(tmp_path, "Multi")
    (proj / "Second.xcodeproj").mkdir()
    with pytest.raises(ConfigError, match="several"):
        load_config_file(write(tmp_path, {"projects": {"Multi": str(proj)}}))
    cfg = load_config_file(write(tmp_path, {"projects": {"Multi": {"path": str(proj), "container": "Second.xcodeproj"}}}))
    assert cfg["projects"]["Multi"].container.name == "Second.xcodeproj"


@pytest.mark.parametrize("container", ["../x.xcodeproj", "/abs/x.xcodeproj", "x.txt", ".hidden.xcodeproj", "a/b.xcodeproj"])
def test_config_rejects_bad_container(tmp_path, container):
    proj = make_xcode_project(tmp_path, "P")
    with pytest.raises(ConfigError):
        load_config_file(write(tmp_path, {"projects": {"P": {"path": str(proj), "container": container}}}))


def test_config_resolves_symlinks(tmp_path):
    real = make_xcode_project(tmp_path, "Real")
    link = tmp_path / "Link"
    link.symlink_to(real)
    cfg = load_config_file(write(tmp_path, {"projects": {"L": str(link)}}))
    assert cfg["projects"]["L"].path == real.resolve()


@pytest.mark.parametrize(
    "projects",
    [
        {},
        [],
        "x",
        {"Bad Name": "/tmp"},
        {"../x": "/tmp"},
        {"-x": "/tmp"},
        {"Rel": "relative/path"},
        {"Missing": "/definitely/not/here"},
        {"Root": "/"},
        {"Home": str(Path.home())},
        {"Users": str(Path.home().parent)},
        {"NoXcode": "__EMPTY__"},
        {"Extra": {"path": "/tmp", "shell": "x"}},
        {"Num": 5},
    ],
)
def test_config_rejects_bad_projects(tmp_path, projects):
    empty = tmp_path / "empty"
    empty.mkdir()
    if isinstance(projects, dict):
        projects = {k: (str(empty) if v == "__EMPTY__" else v) for k, v in projects.items()}
    with pytest.raises(ConfigError):
        load_config_file(write(tmp_path, {"projects": projects}))


@pytest.mark.parametrize(
    "extra",
    [{"unknown": 1}, {"build_timeout_seconds": 5}, {"build_timeout_seconds": "600"}, {"build_timeout_seconds": True},
     {"test_simulator": "iPhone; rm"}, {"test_simulator": ""}],
)
def test_config_rejects_bad_top_level(tmp_path, projects_dir, extra):
    data = {"projects": {"MyApp": str(projects_dir / "MyApp")}, **extra}
    with pytest.raises(ConfigError):
        load_config_file(write(tmp_path, data))


def test_config_accepts_simulator_and_timeout(tmp_path, projects_dir):
    cfg = load_config_file(write(tmp_path, {"projects": {"MyApp": str(projects_dir / "MyApp")},
                                            "build_timeout_seconds": 900, "test_simulator": "iPhone 16 Pro"}))
    assert cfg["build_timeout"] == 900 and cfg["test_simulator"] == "iPhone 16 Pro"


def test_load_settings(config_file):
    s = load_settings({"BIND_ADDR": "100.64.1.2", "MCP_TOKEN": TOKEN, "ALLOWED_HOSTS": "mac.tail1234.ts.net"}, config_file)
    assert s.bind_addr == "100.64.1.2" and s.port == 8765
    assert s.allowed_hosts == ("mac.tail1234.ts.net",)
    with pytest.raises(ConfigError):
        load_settings({"BIND_ADDR": "0.0.0.0", "MCP_TOKEN": TOKEN}, config_file)
    with pytest.raises(ConfigError):
        load_settings({"BIND_ADDR": "100.64.1.2", "MCP_TOKEN": TOKEN, "PORT": "80"}, config_file)
    with pytest.raises(ConfigError):
        load_settings({"BIND_ADDR": "100.64.1.2", "MCP_TOKEN": TOKEN, "ALLOWED_HOSTS": "evil/host"}, config_file)


# ---------------------------------------------------------------- projects missing from disk


def test_missing_project_is_skipped_and_the_rest_still_load(tmp_path, caplog):
    good = make_xcode_project(tmp_path, "Good")
    empty = tmp_path / "Empty"
    empty.mkdir()
    cfg = load_config_file(write(tmp_path, {"projects": {
        "Gone": str(tmp_path / "gone"), "NoXcode": str(empty), "Good": str(good),
        "NoRepo": {"path": str(good), "repo": str(tmp_path)}}}))
    assert list(cfg["projects"]) == ["Good"]
    for name in ("Gone", "NoXcode", "NoRepo"):
        assert f"skipping project {name}:" in caplog.text


def test_no_usable_project_is_still_an_error(tmp_path):
    with pytest.raises(ConfigError, match="no usable projects.*not a directory"):
        load_config_file(write(tmp_path, {"projects": {"Gone": str(tmp_path / "gone")}}))


def test_unsafe_entry_is_an_error_even_next_to_a_good_project(tmp_path):
    good = make_xcode_project(tmp_path, "Good")
    with pytest.raises(ConfigError, match="overly broad"):
        load_config_file(write(tmp_path, {"projects": {"Good": str(good), "Root": "/"}}))
