"""Load and validate config.json, the env file, and the runtime settings."""

from __future__ import annotations

import ipaddress
import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from .validation import IDENT_RE

DEFAULT_PORT = 8765
DEFAULT_TIMEOUT = 20 * 60
MIN_TOKEN_LEN = 32

TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")

XCODE_CONTAINER_SUFFIXES = (".xcworkspace", ".xcodeproj")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Project:
    name: str
    path: Path  # resolved absolute directory
    container: Path  # the .xcworkspace or .xcodeproj inside `path`

    @property
    def is_workspace(self) -> bool:
        return self.container.suffix == ".xcworkspace"


@dataclass(frozen=True)
class Settings:
    bind_addr: str
    token: str
    port: int = DEFAULT_PORT
    allowed_hosts: tuple[str, ...] = ()
    projects: dict[str, Project] = field(default_factory=dict)
    build_timeout: int = DEFAULT_TIMEOUT
    test_simulator: str | None = None
    log_dir: Path = Path.home() / "Library" / "Logs" / "hermes-mcp"


# ---------------------------------------------------------------- env file


def load_env_file(path: Path) -> dict[str, str]:
    """Parse a KEY=VALUE file. Refuse it unless it is a regular file owned by us with mode 600.

    No shell is involved: values are taken literally (optional surrounding quotes stripped).
    """
    try:
        st = path.lstat()
    except FileNotFoundError as e:
        raise ConfigError(f"env file not found: {path}") from e
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"env file is not a regular file (symlinks are refused): {path}")
    if st.st_uid != os.getuid():
        raise ConfigError(f"env file must be owned by the current user: {path}")
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise ConfigError(f"env file permissions are too open ({oct(stat.S_IMODE(st.st_mode))}); run: chmod 600 {path}")

    out: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key.replace("_", "").isalnum():
            raise ConfigError(f"{path}:{lineno}: expected KEY=VALUE")  # never print the line: it may hold the token
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


# ---------------------------------------------------------------- bind address / token


def validate_bind_addr(value: str | None) -> str:
    if not value:
        raise ConfigError("BIND_ADDR is not set (use your Mac's Tailscale IP: `tailscale ip -4`)")
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError as e:
        raise ConfigError(f"BIND_ADDR must be a literal IP address, got {value!r}") from e
    if ip.is_unspecified:
        raise ConfigError("BIND_ADDR must not be 0.0.0.0 or ::")
    if not (ip.is_loopback or ip in TAILSCALE_V4 or ip in TAILSCALE_V6):
        raise ConfigError(
            f"BIND_ADDR {ip} is not a Tailscale address (100.64.0.0/10 or fd7a:115c:a1e0::/48) or loopback"
        )
    return str(ip)


def validate_token(value: str | None) -> str:
    if not value:
        raise ConfigError("MCP_TOKEN is not set (generate one with: openssl rand -hex 32)")
    if len(value) < MIN_TOKEN_LEN:
        raise ConfigError(f"MCP_TOKEN is too short (need at least {MIN_TOKEN_LEN} characters)")
    if any(c.isspace() for c in value) or not value.isascii():
        raise ConfigError("MCP_TOKEN must be printable ASCII without whitespace")
    return value


# ---------------------------------------------------------------- projects


def _find_container(directory: Path, explicit: str | None) -> Path:
    if explicit is not None:
        if not isinstance(explicit, str) or "/" in explicit or explicit.startswith(".") or not explicit.endswith(
            XCODE_CONTAINER_SUFFIXES
        ):
            raise ConfigError(f"container must be a file name ending in .xcworkspace or .xcodeproj: {explicit!r}")
        candidate = directory / explicit
        if not candidate.is_dir():
            raise ConfigError(f"container not found: {candidate}")
        return candidate

    workspaces = sorted(p for p in directory.glob("*.xcworkspace") if p.is_dir())
    if len(workspaces) == 1:
        return workspaces[0]
    projects = sorted(p for p in directory.glob("*.xcodeproj") if p.is_dir())
    if len(workspaces) > 1 or len(projects) > 1:
        raise ConfigError(f"{directory} has several Xcode workspaces/projects; set \"container\" in config.json")
    if len(projects) == 1:
        return projects[0]
    raise ConfigError(f"no .xcworkspace or .xcodeproj found in {directory}")


def parse_projects(raw: object, *, check_fs: bool = True) -> dict[str, Project]:
    if not isinstance(raw, dict) or not raw:
        raise ConfigError("config.json: \"projects\" must be a non-empty object of name -> path")
    home = Path.home().resolve()
    projects: dict[str, Project] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not IDENT_RE.fullmatch(name):
            raise ConfigError(f"config.json: invalid project name {name!r} (letters, digits, - and _ only)")
        container_name = None
        if isinstance(value, dict):
            unknown = set(value) - {"path", "container"}
            if unknown:
                raise ConfigError(f"config.json: project {name}: unknown keys {sorted(unknown)}")
            container_name = value.get("container")
            value = value.get("path")
        if not isinstance(value, str) or not value:
            raise ConfigError(f"config.json: project {name}: path must be a string")
        raw_path = Path(value).expanduser()
        if not raw_path.is_absolute():
            raise ConfigError(f"config.json: project {name}: path must be absolute: {value}")
        path = raw_path.resolve() if check_fs else raw_path
        if check_fs:
            if not path.is_dir():
                raise ConfigError(f"config.json: project {name}: not a directory: {path}")
            if path == Path("/") or path == home or path in home.parents:
                raise ConfigError(f"config.json: project {name}: refusing overly broad path {path}")
            container = _find_container(path, container_name)
        else:
            container = path / (container_name or f"{name}.xcodeproj")
        projects[name] = Project(name=name, path=path, container=container)
    return projects


def load_config_file(path: Path, *, check_fs: bool = True) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ConfigError(f"config file not found: {path}") from e
    except json.JSONDecodeError as e:
        raise ConfigError(f"config file is not valid JSON: {path}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError("config.json must be a JSON object")
    unknown = set(data) - {"projects", "build_timeout_seconds", "test_simulator"}
    if unknown:
        raise ConfigError(f"config.json: unknown keys {sorted(unknown)}")
    timeout = data.get("build_timeout_seconds", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 60 <= timeout <= 4 * 3600:
        raise ConfigError("config.json: build_timeout_seconds must be an integer between 60 and 14400")
    sim = data.get("test_simulator")
    if sim is not None and (not isinstance(sim, str) or not 1 <= len(sim) <= 64 or not all(
        c.isalnum() or c in " ()-_.," for c in sim
    )):
        raise ConfigError("config.json: test_simulator must be a simulator name such as \"iPhone 16\"")
    return {
        "projects": parse_projects(data.get("projects"), check_fs=check_fs),
        "build_timeout": timeout,
        "test_simulator": sim,
    }


def load_settings(env: dict[str, str], config_path: Path) -> Settings:
    bind_addr = validate_bind_addr(env.get("BIND_ADDR"))
    token = validate_token(env.get("MCP_TOKEN"))
    port_text = env.get("PORT", str(DEFAULT_PORT))
    if not port_text.isdigit() or not 1024 <= int(port_text) <= 65535:
        raise ConfigError("PORT must be an integer between 1024 and 65535")
    extra_hosts = tuple(h.strip() for h in env.get("ALLOWED_HOSTS", "").split(",") if h.strip())
    for h in extra_hosts:
        if not all(c.isalnum() or c in ".-:[]" for c in h):
            raise ConfigError(f"ALLOWED_HOSTS entry is not a host name: {h!r}")
    cfg = load_config_file(config_path)
    log_dir = Path(env.get("HERMES_MCP_LOG_DIR") or (Path.home() / "Library" / "Logs" / "hermes-mcp")).expanduser()
    return Settings(
        bind_addr=bind_addr,
        token=token,
        port=int(port_text),
        allowed_hosts=extra_hosts,
        projects=cfg["projects"],
        build_timeout=cfg["build_timeout"],
        test_simulator=cfg["test_simulator"],
        log_dir=log_dir,
    )
