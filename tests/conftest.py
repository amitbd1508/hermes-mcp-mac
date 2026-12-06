import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TOKEN = "a" * 16 + "0123456789abcdef" * 3  # 64 chars, test-only


def make_xcode_project(root: Path, name: str, kind: str = ".xcodeproj") -> Path:
    proj = root / name
    proj.mkdir(parents=True)
    (proj / f"{name}{kind}").mkdir()
    return proj


@pytest.fixture
def projects_dir(tmp_path):
    root = tmp_path / "Developer"
    make_xcode_project(root, "MyApp")
    ws = make_xcode_project(root, "WsApp")
    (ws / "WsApp.xcworkspace").mkdir()
    return root


@pytest.fixture
def config_file(tmp_path, projects_dir):
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"projects": {"MyApp": str(projects_dir / "MyApp"), "WsApp": str(projects_dir / "WsApp")}})
    )
    return cfg


@pytest.fixture
def settings(tmp_path, config_file):
    from hermes_mcp.config import load_settings

    return load_settings(
        {"BIND_ADDR": "127.0.0.1", "MCP_TOKEN": TOKEN, "HERMES_MCP_LOG_DIR": str(tmp_path / "logs")}, config_file
    )
