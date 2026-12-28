import json
import os

import pytest

from hermes_mcp import crashlogs as c


def _write(d, name, frames=3):
    body = {"exception": {"type": "EXC_BREAKPOINT", "codes": "0x1"}, "termination": {"indicator": "Trace/BPT trap: 5"},
            "faultingThread": 0, "usedImages": [{"name": "KeyboardExtension"}],
            "threads": [{"frames": [{"imageIndex": 0, "symbol": f"f{i}", "symbolLocation": i} for i in range(frames)]}]}
    (d / name).write_text(json.dumps({"timestamp": "t"}) + "\n" + json.dumps(body))


@pytest.mark.parametrize("p,l", [("Safari", 1), ("../x", 1), (None, 1), ("KeyboardExtension", 0),
                                 ("KeyboardExtension", 11), ("KeyboardExtension", True)])
def test_rejects(p, l):
    with pytest.raises(c.CrashLogError):
        c.validate(p, l)


def test_newest_and_summary(tmp_path):
    _write(tmp_path, "LocalAIKeyboard-2026-12-09-100000.ips")
    _write(tmp_path, "LocalAIKeyboardUITests-Runner-2026-12-09-100000.ips")
    _write(tmp_path, "LocalAIKeyboard-2026-12-09-110000.ips", frames=200)
    os.utime(tmp_path / "LocalAIKeyboard-2026-12-09-100000.ips", (1, 1))
    os.symlink("/etc/hosts", tmp_path / "LocalAIKeyboard-2026-12-09-120000.ips")
    got = c.newest("LocalAIKeyboard", 5, tmp_path)
    assert [p.name for p in got] == ["LocalAIKeyboard-2026-12-09-110000.ips", "LocalAIKeyboard-2026-12-09-100000.ips"]
    s = c.summarize(got[0])
    assert s["exception"]["type"] == "EXC_BREAKPOINT" and len(s["crashed_thread"]["backtrace"]) == 80
