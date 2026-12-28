"""Load and validate config.json, the env file, and the runtime settings."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from .validation import IDENT_RE

log = logging.getLogger("hermes_mcp")

DEFAULT_PORT = 8765
DEFAULT_TIMEOUT = 20 * 60
MIN_TOKEN_LEN = 32

TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")

XCODE_CONTAINER_SUFFIXES = (".xcworkspace", ".xcodeproj")


BUNDLE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*(\.[A-Za-z0-9-]+)+")


class ConfigError(Exception):
    pass


class ProjectUnavailable(ConfigError):
    """The entry is well formed, but its folder, Xcode project or repo isn't on disk right now."""


@dataclass(frozen=True)
class Project:
    name: str
    path: Path  # resolved absolute directory
    container: Path  # the .xcworkspace or .xcodeproj inside `path`
    # Optional, needed only by sync_repo / run_in_simulator:
    repo: Path | None = None  # git checkout that contains `path`
    xcodegen_dir: Path | None = None  # directory (inside repo) where `xcodegen` runs
    bundle_id: str | None = None  # the only bundle id ios_run_in_simulator may install/launch
    scheme: str | None = None
    android_dir: Path | None = None  # folder (inside repo) holding gradlew
    android_package: str | None = None  # the only package adb may install/launch
    android_ime: str | None = None  # IME service, e.g. ".LakImeService"


    @property
    def is_workspace(self) -> bool:
        return self.container.suffix == ".xcworkspace"


@dataclass(frozen=True)
class AndroidSettings:
    sdk: Path
    java_home: Path
    avd: str = "lak_pixel"
    device: str = "pixel_7"
    system_image: str = ""


@dataclass(frozen=True)
class Settings:
    bind_addr: str
    token: str
    port: int = DEFAULT_PORT
    allowed_hosts: tuple[str, ...] = ()
    # Peer IP networks allowed to talk to the server at all. Empty = any peer that can reach the port.
    allowed_clients: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    projects: dict[str, Project] = field(default_factory=dict)
    build_timeout: int = DEFAULT_TIMEOUT
    test_simulator: str | None = None
    log_dir: Path = Path.home() / "Library" / "Logs" / "hermes-mcp"
    android: AndroidSettings | None = None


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


def parse_allowed_clients(value: str | None) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """ALLOWED_CLIENTS: comma-separated IPs or CIDR networks, e.g. "100.101.102.103" or "100.64.0.0/24"."""
    nets = []
    for item in (value or "").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError as e:
            raise ConfigError(f"ALLOWED_CLIENTS entry is not an IP address or CIDR network: {item!r}") from e
        if net.prefixlen == 0:
            raise ConfigError(f"ALLOWED_CLIENTS entry {item!r} allows every address; list your agent's IP instead")
        nets.append(net)
    return tuple(nets)


# ---------------------------------------------------------------- projects


def _find_container(directory: Path, explicit: str | None) -> Path:
    if explicit is not None:
        if not isinstance(explicit, str) or "/" in explicit or explicit.startswith(".") or not explicit.endswith(
            XCODE_CONTAINER_SUFFIXES
        ):
            raise ConfigError(f"container must be a file name ending in .xcworkspace or .xcodeproj: {explicit!r}")
        candidate = directory / explicit
        if not candidate.is_dir():
            raise ProjectUnavailable(f"container not found: {candidate}")
        return candidate

    workspaces = sorted(p for p in directory.glob("*.xcworkspace") if p.is_dir())
    if len(workspaces) == 1:
        return workspaces[0]
    projects = sorted(p for p in directory.glob("*.xcodeproj") if p.is_dir())
    if len(workspaces) > 1 or len(projects) > 1:
        raise ConfigError(f"{directory} has several Xcode workspaces/projects; set \"container\" in config.json")
    if len(projects) == 1:
        return projects[0]
    raise ProjectUnavailable(f"no .xcworkspace or .xcodeproj found in {directory}")


def parse_available_projects(raw: object) -> dict[str, Project]:
    """Like parse_projects, but leave out projects that are missing from disk instead of refusing to start.

    One moved or deleted folder must not take every other project down. Malformed or unsafe entries are still
    errors, and so is a config with no usable project at all.
    """
    if not isinstance(raw, dict) or not raw:
        return parse_projects(raw)
    projects: dict[str, Project] = {}
    skipped: list[str] = []
    for name, value in raw.items():
        try:
            projects.update(parse_projects({name: value}))
        except ProjectUnavailable as e:
            log.error("skipping project %s: %s", name, e)
            skipped.append(str(e))
    if not projects:
        raise ConfigError("config.json: no usable projects: " + "; ".join(skipped))
    return projects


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
            unknown = set(value) - {"path", "container", "repo", "xcodegen_dir", "bundle_id", "scheme",
                                    "android_dir", "android_package", "android_ime"}
            if unknown:
                raise ConfigError(f"config.json: project {name}: unknown keys {sorted(unknown)}")
            container_name = value.get("container")
            extra = {k: value.get(k) for k in ("repo", "xcodegen_dir", "bundle_id", "scheme",
                                               "android_dir", "android_package", "android_ime")}
            value = value.get("path")
        else:
            extra = dict.fromkeys(("repo", "xcodegen_dir", "bundle_id", "scheme",
                                   "android_dir", "android_package", "android_ime"))
        if not isinstance(value, str) or not value:
            raise ConfigError(f"config.json: project {name}: path must be a string")
        raw_path = Path(value).expanduser()
        if not raw_path.is_absolute():
            raise ConfigError(f"config.json: project {name}: path must be absolute: {value}")
        path = raw_path.resolve() if check_fs else raw_path
        if check_fs:
            if not path.is_dir():
                raise ProjectUnavailable(f"config.json: project {name}: not a directory: {path}")
            if path == Path("/") or path == home or path in home.parents:
                raise ConfigError(f"config.json: project {name}: refusing overly broad path {path}")
            container = _find_container(path, container_name)
        else:
            container = path / (container_name or f"{name}.xcodeproj")
        repo = xcodegen_dir = None
        if extra["repo"] is not None:
            if not isinstance(extra["repo"], str) or not Path(extra["repo"]).expanduser().is_absolute():
                raise ConfigError(f"config.json: project {name}: repo must be an absolute path")
            repo = Path(extra["repo"]).expanduser()
            repo = repo.resolve() if check_fs else repo
            if check_fs:
                if not (repo / ".git").exists():
                    raise ProjectUnavailable(f"config.json: project {name}: repo is not a git checkout: {repo}")
                if repo == home or repo in home.parents:
                    raise ConfigError(f"config.json: project {name}: refusing overly broad repo {repo}")
            if path != repo and repo not in path.parents:
                raise ConfigError(f"config.json: project {name}: path must be inside repo")
        xd = extra["xcodegen_dir"]
        if xd is not None:
            if repo is None or not isinstance(xd, str) or not IDENT_RE.fullmatch(xd):
                raise ConfigError(f"config.json: project {name}: xcodegen_dir must be a plain folder name and needs repo")
            xcodegen_dir = repo / xd
        bid = extra["bundle_id"]
        if bid is not None and (not isinstance(bid, str) or not BUNDLE_ID_RE.fullmatch(bid)):
            raise ConfigError(f"config.json: project {name}: invalid bundle_id")
        sch = extra["scheme"]
        if sch is not None and (not isinstance(sch, str) or not IDENT_RE.fullmatch(sch)):
            raise ConfigError(f"config.json: project {name}: invalid scheme")
        ad = extra["android_dir"]
        if ad is not None and (repo is None or not isinstance(ad, str) or not IDENT_RE.fullmatch(ad)):
            raise ConfigError(f"config.json: project {name}: android_dir must be a plain folder name and needs repo")
        apkg = extra["android_package"]
        if apkg is not None and (not isinstance(apkg, str) or not BUNDLE_ID_RE.fullmatch(apkg)):
            raise ConfigError(f"config.json: project {name}: invalid android_package")
        ime = extra["android_ime"]
        if ime is not None and (not isinstance(ime, str) or not re.fullmatch(r"\.?[A-Za-z_][A-Za-z0-9_.]{0,127}", ime)):
            raise ConfigError(f"config.json: project {name}: invalid android_ime")
        projects[name] = Project(name=name, path=path, container=container, repo=repo,
                                 xcodegen_dir=xcodegen_dir, bundle_id=bid, scheme=sch,
                                 android_dir=(repo / ad) if ad else None, android_package=apkg, android_ime=ime)
    return projects


def parse_android(raw: object) -> AndroidSettings | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"sdk", "java_home", "avd", "device", "system_image"}:
        raise ConfigError("config.json: android must be an object with sdk, java_home, avd, device, system_image")
    for k in ("sdk", "java_home"):
        if not isinstance(raw.get(k), str) or not Path(raw[k]).is_absolute():
            raise ConfigError(f"config.json: android.{k} must be an absolute path")
    avd = raw.get("avd", "lak_pixel")
    device = raw.get("device", "pixel_7")
    image = raw.get("system_image", "")
    if not isinstance(avd, str) or not IDENT_RE.fullmatch(avd):
        raise ConfigError("config.json: android.avd must be a plain name")
    if not isinstance(device, str) or not IDENT_RE.fullmatch(device):
        raise ConfigError("config.json: android.device must be a plain name")
    if not isinstance(image, str) or (image and not re.fullmatch(r"system-images;android-[0-9.]+;[a-z_]+;arm64-v8a", image)):
        raise ConfigError("config.json: android.system_image must look like system-images;android-NN;google_apis;arm64-v8a")
    return AndroidSettings(sdk=Path(raw["sdk"]), java_home=Path(raw["java_home"]), avd=avd, device=device,
                           system_image=image)


def load_config_file(path: Path, *, check_fs: bool = True) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ConfigError(f"config file not found: {path}") from e
    except json.JSONDecodeError as e:
        raise ConfigError(f"config file is not valid JSON: {path}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError("config.json must be a JSON object")
    unknown = set(data) - {"projects", "build_timeout_seconds", "test_simulator", "android"}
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
        "android": parse_android(data.get("android")),
        "projects": parse_available_projects(data.get("projects")) if check_fs
        else parse_projects(data.get("projects"), check_fs=False),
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
    allowed_clients = parse_allowed_clients(env.get("ALLOWED_CLIENTS"))
    cfg = load_config_file(config_path)
    log_dir = Path(env.get("HERMES_MCP_LOG_DIR") or (Path.home() / "Library" / "Logs" / "hermes-mcp")).expanduser()
    return Settings(
        bind_addr=bind_addr,
        token=token,
        port=int(port_text),
        allowed_hosts=extra_hosts,
        allowed_clients=allowed_clients,
        projects=cfg["projects"],
        build_timeout=cfg["build_timeout"],
        test_simulator=cfg["test_simulator"],
        log_dir=log_dir,
        android=cfg["android"],
    )
