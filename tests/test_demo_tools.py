import pytest

from hermes_mcp.config import ConfigError, parse_projects
from hermes_mcp.config import ConfigError as _CE, parse_android
from hermes_mcp.validation import (ValidationError, validate_android_extras, validate_android_task, validate_branch,
                                   validate_emulator_serial, validate_launch_args, validate_udid)


@pytest.mark.parametrize("b", ["main", "integration/all-drafts", "feat/P1-14_x.y", "release-1.2"])
def test_good_branches(b):
    assert validate_branch(b) == b


@pytest.mark.parametrize("b", ["", "-f", "--upload-pack=x", "a b", "a;rm", "../x", "a..b", "x/", "/x", ".x",
                               "a//b", "x.lock", "a$(id)", "a`id`", "a\nb", "HEAD~1", "a:b", None, 5, "x" * 201])
def test_bad_branches(b):
    with pytest.raises(ValidationError):
        validate_branch(b)


def test_launch_args_allowed():
    assert validate_launch_args(None) == []
    assert validate_launch_args(["-demo-preview"]) == ["-demo-preview"]
    assert validate_launch_args(["-demo-bangla", "-demo-text", "হ্যালো world"]) == ["-demo-bangla", "-demo-text", "হ্যালো world"]
    assert validate_launch_args(["-demo-text", "x" * 80]) == ["-demo-text", "x" * 80]


@pytest.mark.parametrize("args", [
    ["-foo"], ["-demo-text"], ["-demo-text", "x" * 81], ["-demo-text", ""], ["-demo-text", "-demo-preview"],
    ["-demo-text", "a\nb"], ["-demo-preview", "-demo-preview"], ["-demo-text", "a", "-demo-text", "b"],
    ["extra"], "-demo-preview", [1], ["-AppleLanguages", "(bn)"],
])
def test_launch_args_rejected(args):
    with pytest.raises(ValidationError):
        validate_launch_args(args)


def test_udid():
    u = "0123abcd-0000-1111-2222-333344445555"
    assert validate_udid(u) == u.upper()
    for bad in ["booted", "x", u + "0", None]:
        with pytest.raises(ValidationError):
            validate_udid(bad)


def test_config_new_keys(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "ios" / "A.xcodeproj").mkdir(parents=True)
    p = parse_projects({"A": {"path": str(repo / "ios"), "repo": str(repo), "xcodegen_dir": "ios",
                              "bundle_id": "com.x.a", "scheme": "A"}})["A"]
    assert p.repo == repo.resolve() and p.xcodegen_dir == repo.resolve() / "ios" and p.bundle_id == "com.x.a"


@pytest.mark.parametrize("extra", [
    {"xcodegen_dir": "../etc"}, {"xcodegen_dir": "a/b"}, {"bundle_id": "bad id"}, {"repo": "relative"},
    {"scheme": "-x"},
])
def test_config_bad_new_keys(tmp_path, extra):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "ios" / "A.xcodeproj").mkdir(parents=True)
    with pytest.raises(ConfigError):
        parse_projects({"A": {"path": str(repo / "ios"), "repo": str(repo), **extra}})


def test_config_path_must_be_inside_repo(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "other" / "A.xcodeproj").mkdir(parents=True)
    with pytest.raises(ConfigError):
        parse_projects({"A": {"path": str(tmp_path / "other"), "repo": str(tmp_path / "repo")}})


@pytest.mark.parametrize("t", ["assembleDebug", "testDebugUnitTest", "lintDebug", "connectedDebugAndroidTest"])
def test_android_tasks_ok(t):
    assert validate_android_task(t) == t


@pytest.mark.parametrize("t", ["assembleRelease", "publish", "clean", "assembleDebug --init-script=x", "-q", "", None,
                               "bundleRelease", "installDebug"])
def test_android_tasks_rejected(t):
    with pytest.raises(ValidationError):
        validate_android_task(t)


def test_emulator_serial():
    assert validate_emulator_serial("emulator-5554") == "emulator-5554"
    for bad in ["R58M123", "192.168.1.5:5555", "emulator-", "emulator-5554;id", "xemulator-5554", None]:
        with pytest.raises(ValidationError):
            validate_emulator_serial(bad)


def test_android_extras():
    assert validate_android_extras(None) == []
    assert validate_android_extras(["demo_preview=true", "demo_text=a b'c"]) == [
        ("--ez", "demo_preview", "true"), ("--es", "demo_text", "a b'c")]


@pytest.mark.parametrize("ex", [["demo_preview=false"], ["foo=true"], ["demo_text="], ["demo_text=" + "x" * 81],
                                ["demo_text=a\nb"], ["demo_preview"], "demo_preview=true",
                                ["demo_bangla=true", "demo_bangla=true"], ["--es=x"]])
def test_android_extras_rejected(ex):
    with pytest.raises(ValidationError):
        validate_android_extras(ex)


def test_parse_android():
    assert parse_android(None) is None
    a = parse_android({"sdk": "/a", "java_home": "/b", "system_image": "system-images;android-37.0;google_apis;arm64-v8a"})
    assert a.avd == "lak_pixel"
    for bad in [{"sdk": "rel", "java_home": "/b"}, {"sdk": "/a", "java_home": "/b", "avd": "-x"},
                {"sdk": "/a", "java_home": "/b", "system_image": "x;y"}, {"sdk": "/a", "java_home": "/b", "z": 1}]:
        with pytest.raises(_CE):
            parse_android(bad)
