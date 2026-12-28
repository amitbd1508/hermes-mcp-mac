"""Read-only summaries of iOS crash reports (.ips) for two allow-listed process names."""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

CRASH_PROCESSES = ("KeyboardExtension", "LocalAIKeyboard")
MAX_FRAMES = 80
MAX_LIMIT = 10
MAX_FILE_BYTES = 8 * 1024 * 1024
REPORTS_DIR = Path.home() / "Library" / "Logs" / "DiagnosticReports"


class CrashLogError(ValueError):
    pass


def validate(process: object, limit: object) -> tuple[str, int]:
    if not isinstance(process, str) or process not in CRASH_PROCESSES:
        raise CrashLogError(f"process must be one of: {', '.join(CRASH_PROCESSES)}")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise CrashLogError(f"limit must be an integer 1-{MAX_LIMIT}")
    return process, limit


def _name_re(process: str) -> re.Pattern:
    # Exact process name followed by the date stamp, so "LocalAIKeyboard" never matches
    # "LocalAIKeyboardUITests-Runner-...".
    return re.compile(rf"^{re.escape(process)}-\d{{4}}-\d{{2}}-\d{{2}}-\d{{6}}(\.\d{{3}})?\.ips$")


def newest(process: str, limit: int, directory: Path = REPORTS_DIR) -> list[Path]:
    pat = _name_re(process)
    found = []
    try:
        entries = list(os.scandir(directory))
    except FileNotFoundError:
        return []
    for e in entries:
        if not pat.match(e.name):
            continue
        st = e.stat(follow_symlinks=False)
        if stat.S_ISREG(st.st_mode):  # no symlinks, no dirs
            found.append((st.st_mtime, e.name))
    found.sort(reverse=True)
    return [directory / n for _, n in found[:limit]]


def summarize(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        raw = f.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise CrashLogError("crash report too large")
    header_txt, _, body_txt = raw.decode("utf-8", "replace").partition("\n")
    header = json.loads(header_txt)
    body = json.loads(body_txt)
    exc = body.get("exception") or {}
    term = body.get("termination") or {}
    images = body.get("usedImages") or []
    threads = body.get("threads") or []
    idx = body.get("faultingThread")
    thread = threads[idx] if isinstance(idx, int) and 0 <= idx < len(threads) else {}
    frames = []
    for i, fr in enumerate((thread.get("frames") or [])[:MAX_FRAMES]):
        ii = fr.get("imageIndex")
        img = images[ii].get("name") if isinstance(ii, int) and 0 <= ii < len(images) else None
        line = f"{i:<3} {img or '???'}  {fr.get('symbol') or hex(fr.get('imageOffset', 0))}"
        if fr.get("symbolLocation") is not None:
            line += f" + {fr['symbolLocation']}"
        if fr.get("sourceFile"):
            line += f" ({fr['sourceFile']}:{fr.get('sourceLine', '?')})"
        frames.append(line)
    return {
        "file": path.name,
        "timestamp": header.get("timestamp") or body.get("captureTime"),
        "exception": {"type": exc.get("type"), "codes": exc.get("codes"), "signal": exc.get("signal"),
                      "subtype": exc.get("subtype")},
        "termination_reason": {"namespace": term.get("namespace"), "code": term.get("code"),
                               "indicator": term.get("indicator"), "reasons": term.get("reasons")},
        "crashed_thread": {"index": idx, "frames_total": len(thread.get("frames") or []), "backtrace": frames},
    }
