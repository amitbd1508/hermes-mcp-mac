"""One missing project must not stop the server; malformed or unsafe entries still do."""

import pytest

from hermes_mcp.config import ConfigError, load_config_file

from .conftest import make_xcode_project
from .test_config import write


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
