"""Input validation for every value that arrives from the (untrusted) MCP caller."""

from __future__ import annotations

import re
from typing import Mapping

# Letters, digits, dash, underscore; 1-64 chars; must START with a letter or digit
# so a value can never be mistaken for an xcodebuild option such as "-exportArchive".
# No "=", so a value can never become a build-setting override (KEY=VALUE).
IDENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

MAX_LOG_LINES = 2000


class ValidationError(ValueError):
    """Raised for any rejected caller input. Messages never echo long caller text."""


def _short(value: object) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def validate_identifier(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    if not IDENT_RE.fullmatch(value):
        raise ValidationError(
            f"invalid {field} {_short(value)}: use 1-64 letters, digits, '-' or '_', "
            "starting with a letter or digit"
        )
    return value


def validate_scheme(value: object) -> str:
    return validate_identifier(value, "scheme")


def validate_configuration(value: object) -> str:
    return validate_identifier(value, "configuration")


def resolve_project(name: object, projects: Mapping[str, object]):
    """Return the allow-listed project entry for `name`, or raise.

    Only an exact key match counts; no path, glob, case-folding or prefix matching.
    """
    if not isinstance(name, str) or not IDENT_RE.fullmatch(name):
        raise ValidationError(f"unknown project {_short(name)}")
    entry = projects.get(name)
    if entry is None:
        raise ValidationError(f"unknown project {_short(name)}; call list_projects")
    return entry


def clamp_lines(value: object, default: int = 200) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("lines must be an integer")
    return max(1, min(MAX_LOG_LINES, value))


# ---------------------------------------------------------------- sync_repo / simulator inputs

BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]+")
UDID_RE = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")
DEMO_FLAGS = ("-demo-preview", "-demo-bangla", "-demo-rewrite", "-demo-replies")
DEMO_TEXT_FLAG = "-demo-text"
MAX_DEMO_TEXT = 80


def validate_branch(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 200 or not BRANCH_RE.fullmatch(value):
        raise ValidationError(f"invalid branch {_short(value)}: only A-Z a-z 0-9 . _ / - allowed")
    # Extra hardening: never an option, never a path/ref trick.
    if value.startswith(("-", "/", ".")) or value.endswith(("/", ".", ".lock")) or ".." in value or "//" in value:
        raise ValidationError(f"invalid branch {_short(value)}")
    return value


def validate_udid(value: object) -> str:
    if not isinstance(value, str) or not UDID_RE.fullmatch(value):
        raise ValidationError("udid must be a simulator UDID (8-4-4-4-12 hex)")
    return value.upper()


def validate_launch_args(value: object) -> list[str]:
    """Only the demo flags; -demo-text takes exactly one value of 1-80 printable characters."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 8:
        raise ValidationError("launch_args must be a list of at most 8 strings")
    out: list[str] = []
    i = 0
    while i < len(value):
        a = value[i]
        if not isinstance(a, str):
            raise ValidationError("launch_args must be strings")
        if a in DEMO_FLAGS:
            if a in out:
                raise ValidationError(f"duplicate launch arg {a}")
            out.append(a)
            i += 1
        elif a == DEMO_TEXT_FLAG:
            if DEMO_TEXT_FLAG in out:
                raise ValidationError("duplicate -demo-text")
            if i + 1 >= len(value) or not isinstance(value[i + 1], str):
                raise ValidationError("-demo-text needs a text value")
            text = value[i + 1]
            if not 1 <= len(text) <= MAX_DEMO_TEXT:
                raise ValidationError(f"-demo-text value must be 1-{MAX_DEMO_TEXT} characters")
            if text.startswith("-") or any(not c.isprintable() for c in text):
                raise ValidationError("-demo-text value must be printable and not start with '-'")
            out += [DEMO_TEXT_FLAG, text]
            i += 2
        else:
            raise ValidationError(
                f"launch arg {_short(a)} not allowed; use -demo-preview, -demo-bangla, -demo-rewrite, -demo-replies, -demo-text <text>"
            )
    return out


# ---------------------------------------------------------------- android inputs

ANDROID_TASKS = ("assembleDebug", "testDebugUnitTest", ":languagecore:test", "lintDebug", "connectedDebugAndroidTest")
ANDROID_TEST_TASKS = ("testDebugUnitTest", ":languagecore:test", "connectedDebugAndroidTest")
ANDROID_BOOL_EXTRAS = ("demo_preview", "demo_bangla", "demo_rewrite", "demo_replies")
EMULATOR_SERIAL_RE = re.compile(r"emulator-[0-9]{4,5}")


def validate_android_task(value: object) -> str:
    if value not in ANDROID_TASKS:
        raise ValidationError(f"task {_short(value)} not allowed; use one of {', '.join(ANDROID_TASKS)}")
    return value  # type: ignore[return-value]


def validate_emulator_serial(value: object) -> str:
    if not isinstance(value, str) or not value.startswith("emulator-") or not EMULATOR_SERIAL_RE.fullmatch(value):
        raise ValidationError(f"refusing adb target {_short(value)}: emulators only")
    return value


def validate_android_extras(value: object) -> list[tuple[str, str, str]]:
    """Return (am-flag, key, value) triples. Only demo_preview/bangla/rewrite/replies=true and demo_text=<1-80 chars>."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 5:
        raise ValidationError("extras must be a list of at most 5 strings")
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or "=" not in item:
            raise ValidationError(f"extra {_short(item)} must be key=value")
        key, _, val = item.partition("=")
        if key in seen:
            raise ValidationError(f"duplicate extra {key}")
        seen.add(key)
        if key in ANDROID_BOOL_EXTRAS:
            if val != "true":
                raise ValidationError(f"{key} only accepts true")
            out.append(("--ez", key, "true"))
        elif key == "demo_text":
            if not 1 <= len(val) <= MAX_DEMO_TEXT or any(not c.isprintable() for c in val):
                raise ValidationError(f"demo_text must be 1-{MAX_DEMO_TEXT} printable characters")
            out.append(("--es", key, val))
        else:
            raise ValidationError(
                f"extra {_short(key)} not allowed; use demo_preview=true, demo_bangla=true, demo_rewrite=true, demo_replies=true, demo_text=<text>"
            )
    return out
