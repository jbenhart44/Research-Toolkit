#!/usr/bin/env python3
"""clock_statusline.py -- the OPTIONAL usage logger for /clock.

/clock works without this file: type /usage in Claude Code and pass the numbers
(`clock_run.py plan --session-used 40 --session-left 2h ...`). This logger adds two
things: /clock can read the limits itself, and it can MEASURE how fast each model
spends them instead of relying on list prices.

Claude Code hands the status-line command a JSON payload on every refresh. On a
Claude subscription it carries `rate_limits.five_hour` and `.seven_day`, each with
`used_percentage` and `resets_at`. This script saves the payload where clock_run.py
reads it, and appends one reading to the readings log whenever a figure moves for
that session (plus a heartbeat every 5 minutes of activity, so a long gap in the log
means idle time).

Use it as your status line (it prints one short line), in ~/.claude/settings.json:

    "statusLine": {"type": "command",
                   "command": "python3 ~/.claude/skills/clock/assets/clock_statusline.py"}

Or, if you already have a status-line script, pipe the same payload into it with
--quiet, which records and prints nothing.

Never raises: a status line that crashes blanks the bar.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

HEARTBEAT_SECS = 300


def clock_dir() -> Path:
    return Path(os.environ.get("CLOCK_DIR", Path.home() / ".claude" / "clock"))


def record(raw: str, now: float | None = None) -> dict | None:
    """Save the payload and log a reading if one moved. Returns the row written, or None."""
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    try:
        base = clock_dir()
        base.mkdir(parents=True, exist_ok=True)
        (base / "last_payload.json").write_text(raw)
        rl = d.get("rate_limits") or {}
        sid = str(d.get("session_id") or "")
        mid = ((d.get("model") or {}).get("id") or "").lower()
        fam = next((f for f in ("fable", "opus", "sonnet", "haiku") if f in mid), None)
        row = {"model": fam, "effort": (d.get("effort") or {}).get("level")}
        for key in ("five_hour", "seven_day"):
            w = rl.get(key) or {}
            if w.get("used_percentage") is not None and w.get("resets_at") is not None:
                row[key] = float(w["used_percentage"])
                row[key + "_resets_at"] = float(w["resets_at"])
        if "five_hour" not in row and "seven_day" not in row:
            return None
        t = time.time() if now is None else now
        last_path = base / "usage_last.json"
        try:
            last_all = json.loads(last_path.read_text())
            if not isinstance(last_all, dict):
                last_all = {}
        except (OSError, ValueError):
            last_all = {}
        last = last_all.get(sid) or {}
        if all(last.get(k) == v for k, v in row.items()) and t - float(last.get("ts", 0)) < HEARTBEAT_SECS:
            return None
        row = {"ts": t, "session": sid, **row, "src": "statusline"}
        with (base / "usage_log.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        last_all[sid] = row
        last_all = {k: v for k, v in last_all.items() if t - float(v.get("ts", 0)) < 86400}
        last_path.write_text(json.dumps(last_all))
        return row
    except Exception:
        return None


def line(raw: str) -> str:
    try:
        d = json.loads(raw)
    except ValueError:
        return ""
    name = (d.get("model") or {}).get("display_name") or "?"
    rl = d.get("rate_limits") or {}
    bits = [name]
    for label, key in (("5h", "five_hour"), ("7d", "seven_day")):
        v = (rl.get(key) or {}).get("used_percentage")
        if v is not None:
            bits.append(f"{label} {float(v):.0f}%")
    return " · ".join(bits)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    raw = sys.stdin.read()
    record(raw)
    if "--quiet" not in argv:
        print(line(raw))
    return 0


if __name__ == "__main__":
    sys.exit(main())
