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
