import pytest

from hermes_mcp.validation import (
    ValidationError,
    clamp_lines,
    resolve_project,
    validate_configuration,
    validate_scheme,
)

GOOD = ["MyApp", "Debug", "Release", "My-App_2", "a", "A" * 64, "9Lives"]
BAD = [
    "",
    "A" * 65,
    "-exportArchive",          # would look like an xcodebuild option
    "_leading",
    "My App",                  # space
    "MyApp;rm -rf ~",          # shell metacharacters
    "$(whoami)",
    "`id`",
    "a|b",
    "a&b",
    "../etc",
    "a/b",
    "CODE_SIGNING_ALLOWED=YES",  # build-setting injection
    "Debug\n",
    "Debug\x00",
    "Débug",                   # non-ASCII
    "ｍｙapp",                  # full-width look-alike
    "a.b",
    "*",
]


@pytest.mark.parametrize("value", GOOD)
def test_identifiers_accept_good(value):
    assert validate_scheme(value) == value
    assert validate_configuration(value) == value


@pytest.mark.parametrize("value", BAD)
def test_identifiers_reject_bad(value):
    with pytest.raises(ValidationError):
        validate_scheme(value)
    with pytest.raises(ValidationError):
        validate_configuration(value)


@pytest.mark.parametrize("value", [None, 1, ["Debug"], {"a": 1}, b"Debug", True])
def test_identifiers_reject_non_strings(value):
    with pytest.raises(ValidationError):
        validate_scheme(value)


def test_error_message_does_not_echo_long_input():
    with pytest.raises(ValidationError) as e:
        validate_scheme("x;" * 500)
    assert len(str(e.value)) < 200


PROJECTS = {"MyApp": object(), "Other": object()}


def test_allow_list_exact_match():
    assert resolve_project("MyApp", PROJECTS) is PROJECTS["MyApp"]


@pytest.mark.parametrize(
    "name",
    ["myapp", "MYAPP", "MyApp ", " MyApp", "MyApp/", "My", "MyAppX", "/Users/me/Developer/MyApp",
     "../MyApp", "~/MyApp", "*", "", None, 5, "__class__", "get", "items"],
)
def test_allow_list_rejects_everything_else(name):
    with pytest.raises(ValidationError):
        resolve_project(name, PROJECTS)


@pytest.mark.parametrize("given,expected", [(None, 200), (1, 1), (200, 200), (0, 1), (-5, 1), (10**9, 2000)])
def test_clamp_lines(given, expected):
    assert clamp_lines(given) == expected


@pytest.mark.parametrize("given", ["10", 1.5, True])
def test_clamp_lines_rejects_non_int(given):
    with pytest.raises(ValidationError):
        clamp_lines(given)
