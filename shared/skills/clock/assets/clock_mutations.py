#!/usr/bin/env python3
"""Mutation check for clock_run.py: every planted defect must turn the self-test red.

The self-test's Parts B and D replay must-block cases against builds with the guards
removed. This file asks the complementary question: for each guard the design added,
does a realistic one-line defect in THAT guard make some named case fail? A mutation
the self-test survives is a guard nothing pins.

Each mutation replaces one exact snippet in a copy of clock_run.py (in a temporary
folder beside a copy of the self-test) and runs the self-test there. A snippet that is
no longer in the source is reported STALE, which also fails: the mutation would test
nothing.

Run:  python3 clock_mutations.py     (exit 0 = every mutation caught, 1 = not)
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

MUTANTS = {
    'the Fable billing note dropped': ('    if best == "fable":\n        print("  " + FABLE_NOTE)', '    if False:\n        print("  " + FABLE_NOTE)'),
    'logger de-duplication removed': ('and t - float(last.get("ts", 0)) < HEARTBEAT_SECS:', 'and False:', 'clock_statusline.py'),
    'logger drops the session id': ('row = {"ts": t, "session": sid,', 'row = {"ts": t, "session": "",', 'clock_statusline.py'),
    'the pacer writes the log it measures': ('    rows = read_log()\n    measured = measure(rows)\n    rates, k = measured\n', "    rows = read_log()\n    log_path().open('a').write('{}\\n')\n    measured = measure(rows)\n    rates, k = measured\n"),
    'week buffer back to 3 points': ('BUFFER = {"session": 3.0, "week": 5.0}', 'BUFFER = {"session": 3.0, "week": 3.0}'),
    'kill bracket widened to 0-5x': ('KILL_BRACKET = (1.0, 2.0)', 'KILL_BRACKET = (0.0, 5.0)'),
    'no running maximum (flicker counted)': ('peak[(key, rz)] = max(peak.get((key, rz), v), v)', 'peak[(key, rz)] = v'),
    'readings pooled across sessions': ('groups.setdefault(r.get("session") or "?", [])', 'groups.setdefault("?", [])'),
    'typed and clock rows measured': ('if r.get("src") in MEASURED_SOURCES:\n            groups', 'if True:\n            groups'),
    'idle gaps counted as work': ('if 0 < dt <= MAX_GAP_S:', 'if 0 < dt:'),
    'week unchecked until its ratio is measured': ('if "week" in reading["windows"]:\n        kv = k[0] if k else 1.0', 'if "week" in reading["windows"] and k:\n        kv = k[0]'),
    'rounding allowance dropped from the week ratio': ('(kw + 1.0) / ks', 'kw / ks'),
    'verdict line loses its basis tag': ('print(f"PLAN  {mode}: {action}   [{basis}]")', 'print(f"PLAN  {mode}: {action}")'),
    'a stale reading accepted': ('"stale": age > PAYLOAD_STALE_S', '"stale": False'),
}


def run_one(target: str, old: str, new: str) -> str:
    src = (HERE / target).read_text()
    if src.count(old) != 1:
        return "STALE"
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        for name in ("clock_run.py", "clock_selftest.py", "clock_statusline.py", "clock_prices.json"):
            shutil.copy(HERE / name, tmp / name)
        (tmp / target).write_text(src.replace(old, new))
        r = subprocess.run([sys.executable, str(tmp / "clock_selftest.py")],
                           capture_output=True, text=True, timeout=120)
        return "caught" if r.returncode != 0 else "SURVIVED"


def main() -> int:
    clean = subprocess.run([sys.executable, str(HERE / "clock_selftest.py")], capture_output=True, text=True)
    if clean.returncode != 0:
        print("the unmutated self-test is red; fix it before reading any mutation result")
        return 1
    bad = 0
    for name, (old, new, *rest) in MUTANTS.items():
        verdict = run_one(rest[0] if rest else "clock_run.py", old, new)
        bad += verdict != "caught"
        print(f"  {verdict:<9} {name}")
    print(f"\n{len(MUTANTS) - bad}/{len(MUTANTS)} mutations caught")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
