#!/usr/bin/env python3
"""Self-test for clock_run.py.

Two halves, and the second is the one that matters.

  PART A  must-pass and must-block cases, each asserting a SPECIFIC exit code.
  PART B  non-vacuity. Every must-block case is re-run against a DELIBERATELY
          BROKEN build of the module -- the window check removed, the deadline
          check removed, the duration parser made to accept anything, a missing
          state file invented. Under that build every must-block case MUST turn
          green. One that stays red was blocking for some unrelated reason and
          proves nothing about the guard; it is reported VACUOUS and the suite
          fails.

Part B exists because a must-fail case can pass vacuously: the assertion
helper is the least-reviewed code in any suite and every verdict passes through
it. A green suite whose must-block cases block for the wrong reason is worse than
no suite, because it stops anyone from looking again.

Run:  python3 clock_selftest.py     (exit 0 = all clear, 1 = a case is wrong)
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

T0 = 1_700_000_000.0          # a fixed epoch, so every case is deterministic
STATE = Path(tempfile.gettempdir()) / "clock_selftest_state.json"
ABSENT = Path(str(STATE) + ".absent")

OK, REFUSE, OVERRUN, NOCLOCK = 0, 1, 2, 3
NAMES = {0: "OK", 1: "REFUSE", 2: "OVERRUN", 3: "NOCLOCK"}

# A 10-minute box at 15% reserve: work window 0 -> 510s, deadline 600s.
# Each case is DATA, so Part B can replay it against the broken build.
#   (name, argv, at, expected, must_block, setup)
# setup: None = no clock; otherwise (duration, reserve_pct) started at T0.
BOX = ("10", 15.0)

CASES = [
    # ---- must-pass -------------------------------------------------------
    ("status at the start",                 ["status"],                        0,   OK,      False, BOX),
    ("1m unit at the start fits",           ["fits", "--need", "1m"],          0,   OK,      False, BOX),
    ("8m unit fits the 8m30 window",        ["fits", "--need", "8m"],          0,   OK,      False, BOX),
    ("8m30 unit exactly fills the window",  ["fits", "--need", "510s"],        0,   OK,      False, BOX),
    ("1m unit still fits 7 minutes in",     ["fits", "--need", "1m"],        420,   OK,      False, BOX),
    ("status inside the work window",       ["status"],                       60,   OK,      False, BOX),
    ("status inside the reserve",           ["status"],                      540,   OK,      False, BOX),
    ("bare number is minutes: 9m in a 20m box", ["fits", "--need", "9m"],      0,   OK,      False, ("20", 15.0)),
    ("no reserve widens the window to 10m", ["fits", "--need", "9m"],          0,   OK,      False, ("10", 0.0)),
    ("stop closes the box",                 ["stop"],                         60,   OK,      False, BOX),

    # ---- must-block ------------------------------------------------------
    ("9m unit does NOT fit an 8m30 window", ["fits", "--need", "9m"],          0,   REFUSE,  True,  BOX),
    ("1m unit refused inside the reserve",  ["fits", "--need", "1m"],        540,   REFUSE,  True,  BOX),
    ("30s unit refused with 20s of window", ["fits", "--need", "30s"],       490,   REFUSE,  True,  BOX),
    ("1m unit refused past the deadline",   ["fits", "--need", "1m"],        700,   OVERRUN, True,  BOX),
    ("status reports overrun",              ["status"],                      700,   OVERRUN, True,  BOX),
    ("fits with no clock running",          ["fits", "--need", "1m"],          0,   NOCLOCK, True,  None),
    ("status with no clock running",        ["status"],                        0,   NOCLOCK, True,  None),
    ("stop with no clock running",          ["stop"],                          0,   NOCLOCK, True,  None),
    ("unparseable duration on start",       ["start", "banana"],               0,   NOCLOCK, True,  None),
    ("zero duration refused",               ["start", "0"],                    0,   NOCLOCK, True,  None),
    ("negative reserve refused",            ["start", "10", "--reserve-pct", "-5"],  0, NOCLOCK, True, None),
    ("150% reserve refused",                ["start", "10", "--reserve-pct", "150"], 0, NOCLOCK, True, None),
    ("unknown unit refused",                ["fits", "--need", "10 fortnights"], 0, NOCLOCK, True,  BOX),
    ("duration with no number refused",     ["fits", "--need", "minutes"],     0,   NOCLOCK, True,  BOX),
]


def fresh_module():
    import importlib
    import clock_run
    return importlib.reload(clock_run)


def invoke(mod, argv, at, setup):
    """Run one case against the given module build. Returns the exit code."""
    STATE.unlink(missing_ok=True)
    ABSENT.unlink(missing_ok=True)
    os.environ["CLOCK_STATE_FILE"] = str(STATE if setup else ABSENT)
    if setup:
        os.environ["CLOCK_NOW_EPOCH"] = str(T0)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            mod.main(["start", setup[0], "--reserve-pct", str(setup[1])])
    os.environ["CLOCK_NOW_EPOCH"] = str(T0 + at)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            return mod.main(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else NOCLOCK


def break_the_guards(mod):
    """Remove every check a must-block case could be firing on.

    Window and deadline comparisons are what `fits` and `status` block on; the
    parser is what the malformed-input cases block on; a missing state file is
    what the no-clock cases block on. All four are neutralised together, so a
    case that survives is not testing any of them.
    """
    mod.parse_duration = lambda text: 1.0                       # accepts anything
    mod.phase = lambda state, t: "WORK"                         # never overrun
    mod.load = lambda: {"started": T0, "deadline": T0 + 1e9, "work_until": T0 + 1e9,
                        "span_s": 1e9, "reserve_s": 0.0, "reserve_pct": 0.0, "task": ""}

    def permissive_fits(args):
        print("OK (guard removed)")
        return OK

    def permissive_status(args):
        print("CLOCK WORK (guard removed)")
        return OK

    def permissive_start(args):
        print("CLOCK OPEN (guard removed)")
        return OK

    def permissive_stop(args):
        print("CLOCK CLOSED (guard removed)")
        return OK

    mod.cmd_fits, mod.cmd_status = permissive_fits, permissive_status
    mod.cmd_start, mod.cmd_stop = permissive_start, permissive_stop
    return mod


def parse_checks(mod):
    want = {"10": 600, "10m": 600, "10 minutes": 600, "90s": 90,
            "1h": 3600, "1h30m": 5400, "1.5h": 5400, "2 min": 120,
            "2d": 172800, "3d4h": 273600}
    out = [(f"parse {text!r} -> {sec}s", mod.parse_duration(text) == sec)
           for text, sec in want.items()]
    out.append(("--hours 3 means three hours", mod.parse_hours("3") == 3.0))
    out.append(("--hours 90m means 1.5 hours", mod.parse_hours("90m") == 1.5))
    return out


# =================================================================== v2: pacer ===
#
# Fixtures. "Now" is T0. A payload is the status-line JSON; a log is the readings
# history. The measured history below is one Opus session spending 24 points of the
# 5-hour window per working hour, with the week moving 1 point per 3 readings, over
# one hour of readings five minutes apart. So every rate in these cases is known:
#   5-hour: Opus 24/h; Fable 48, Sonnet 12, Haiku 3 (list-price prior from Opus).
#   week-per-session ratio k = (4 + 1) / 24 = 0.2083 (the +1 is whole-percent rounding),
#   so 7-day rates are 5-hour rates x 0.2083.
#   Buffers: 3 points on the 5-hour, 5 on the 7-day.

PAYLOAD = Path(tempfile.gettempdir()) / "clock_selftest_payload.json"
ULOG = Path(tempfile.gettempdir()) / "clock_selftest_usage.jsonl"
H, D = 3600, 86400


def history(model="opus", session="s1", per_row=2.0, resets5=T0 + 1 * H, resets7=T0 + 4 * D, start=T0 - 3600):
    rows = []
    for i in range(13):                       # start .. start+60m, every 5 minutes
        rows.append({"ts": start + 300 * i, "session": session, "model": model, "src": "statusline",
                     "five_hour": 0.0 + per_row * i, "five_hour_resets_at": resets5,
                     "seven_day": 5.0 + (i // 3), "seven_day_resets_at": resets7})
    return rows


def payload(five=None, seven=None, model="claude-opus-5-5", age=0):
    """five/seven: (used_pct, seconds_to_reset). age: seconds since the status line wrote it."""
    rl = {}
    if five:
        rl["five_hour"] = {"used_percentage": five[0], "resets_at": T0 + five[1]}
    if seven:
        rl["seven_day"] = {"used_percentage": seven[0], "resets_at": T0 + seven[1]}
    return {"model": {"id": model}, "effort": {"level": "high"}, "rate_limits": rl, "_age": age}


BURN = payload(five=(20, 1 * H), seven=(10, 4 * D))
STRETCH = payload(five=(80, 4 * H), seven=(10, 4 * D))
MIXED = payload(five=(40, 4 * H), seven=(10, 4 * D))
WEEKBIND = payload(five=(10, 2 * H), seven=(93, 3 * D))
WEEKCOLD = payload(five=(5, 4 * H), seven=(90, 4 * D))      # no history: k = 1, so-far 5/h
WEEKBUF = payload(five=(20, 1 * H), seven=(90, 4 * D))      # Fable 10 week points/h
EMPTY = payload(five=(99, 4 * H), seven=(10, 4 * D))
STALE = payload(five=(20, 1 * H), seven=(10, 4 * D), age=30 * 60)
ROLLED = payload(five=(70, -60), seven=(10, 4 * D))
TWO_TERMINALS = history() + history(session="s2", start=T0 - 900)[:3]
KILLED = history() + history(model="fable", session="s2", per_row=6.0)      # Fable 72/h = 3x Opus

# (name, argv, payload or None, log rows, expected rc, text that must appear, must_block)
# A text starting with "^" must be the START of the output (the verdict line comes first).
PACER = [
    ("usage reads the live payload",          ["usage"], BURN, history(), OK, "5-hour", False),
    ("burn: plenty left, reset near -> Fable", ["plan"], BURN, history(), OK, "type /model fable", False),
    ("the verdict line comes first, tagged",  ["plan"], BURN, history(), OK,
                                              "^PLAN  BURN: run Fable 5.2  ->  type /model fable   [estimate: list-price prior]", False),
    ("a Fable verdict carries the billing note", ["plan"], BURN, history(), OK, "bills to pay-as-you-go usage credits", False),
    ("mixed plan names a switch",             ["plan"], MIXED, history(), OK, "or mixed: Opus 5.5 until", False),
    ("typed reading with no payload",         ["plan", "--session-used", "50", "--session-left", "2h",
                                               "--model", "opus"], None, history(), OK, "source: typed", False),
    ("--hours 3 plans three hours",           ["plan", "--hours", "3"], BURN, history(), OK, "3h00m of work (as asked)", False),
    ("--exclude fable keeps Opus in a burn",  ["plan", "--exclude", "fable"], BURN, history(), OK,
                                              "stay on Opus 5.5", False),
    ("a rolled-over window reads as 0%",      ["usage"], ROLLED, history(), OK, "back to 0%", False),
    ("start session opens a box to the reset", ["start", "session"], BURN, [], OK, "to the session reset", False),
    ("no history: session-so-far still plans", ["plan"], payload(five=(30, 3 * H), seven=(10, 4 * D)), [], OK,
                                              "this session so far", False),
    ("two terminals are named",               ["plan"], BURN, TWO_TERMINALS, OK, "2 terminals wrote readings", False),
    ("the no-reading message names /usage",   ["plan"], None, [], NOCLOCK, "Type /usage", False),

    ("stretch: Opus would run out -> Haiku",  ["plan"], STRETCH, history(), OK, "run Haiku 5.5", True),
    ("the 7-day limit binds when it is short", ["plan"], WEEKBIND, history(), OK, "the 7-day limit binds", True),
    ("the week binds from day one (k = 1)",   ["plan"], WEEKCOLD, [], OK, "the 7-day limit binds", True),
    # Fable for 36m spends 6 week points: over a 5-point buffer's budget (5), under a 3-point one's (7).
    ("the week keeps a 5-point buffer",       ["plan", "--hours", "36m"], WEEKBUF, history(), OK,
                                              "stay on Opus 5.5", True),
    ("a ratio outside 1-2x retires the advice", ["plan"], BURN, KILLED, OK, "NO MODEL ADVICE", True),
    ("no model lasts -> REFUSE",              ["plan"], EMPTY, history(), REFUSE, "REFUSE", True),
    ("stale reading refused",                 ["plan"], STALE, history(), NOCLOCK, "", True),
    ("no reading at all refused",             ["plan"], None, history(), NOCLOCK, "", True),
    ("used over 100% refused",                ["plan", "--session-used", "120", "--session-left", "2h"],
                                              None, history(), NOCLOCK, "", True),
    ("time left longer than the window refused", ["plan", "--session-used", "50", "--session-left", "6h"],
                                              None, history(), NOCLOCK, "", True),
    ("half a typed reading refused",          ["plan", "--session-used", "50"], None, history(), NOCLOCK, "", True),
    ("start session with no reading refused", ["start", "session"], None, [], NOCLOCK, "", True),
    ("unknown model in --exclude refused",    ["plan", "--exclude", "banana"], BURN, history(), NOCLOCK, "", True),
]


def text_ok(out: str, text: str) -> bool:
    return out.startswith(text[1:]) if text.startswith("^") else text in out


def invoke_pacer(mod, argv, pl, rows):
    for f in (STATE, ABSENT, PAYLOAD, ULOG):
        f.unlink(missing_ok=True)
    os.environ["CLOCK_STATE_FILE"] = str(STATE)
    os.environ["CLOCK_USAGE_LOG"] = str(ULOG)
    os.environ["CLOCK_NOW_EPOCH"] = str(T0)
    if pl is None:
        os.environ["CLOCK_PAYLOAD_FILE"] = str(ABSENT)
    else:
        body = {k: v for k, v in pl.items() if k != "_age"}
        PAYLOAD.write_text(json.dumps(body))
        os.utime(PAYLOAD, (T0 - pl["_age"], T0 - pl["_age"]))
        os.environ["CLOCK_PAYLOAD_FILE"] = str(PAYLOAD)
    if rows:
        ULOG.write_text("".join(json.dumps(r) + "\n" for r in rows))
    before = ULOG.read_bytes() if ULOG.exists() else b""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = mod.main(argv)
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else NOCLOCK
    after = ULOG.read_bytes() if ULOG.exists() else b""
    if after != before:
        rc = "WROTE-THE-LOG"          # the pacer must never write the log it measures
    return rc, buf.getvalue()


def rate_checks(mod):
    """Unit checks on measure(): what is and is not counted as work."""
    base = {"model": "opus", "session": "s1", "src": "statusline",
            "five_hour_resets_at": 1.0, "seven_day_resets_at": 2.0}
    def rows(spec):
        return [{**base, "ts": T0 + ts, "five_hour": u, "seven_day": w, **extra} for ts, u, w, extra in spec]
    steady = rows([(300 * i, 2.0 * i, 5.0 + i // 3, {}) for i in range(13)])
    gap = rows([(0, 0.0, 5.0, {}), (3600, 24.0, 6.0, {})])                       # one hour apart: idle, not work
    switch = rows([(300 * i, 2.0 * i, 5.0, {"model": "opus" if i % 2 else "fable"}) for i in range(13)])
    rolled = rows([(300 * i, 2.0 * i, 5.0, {"five_hour_resets_at": float(i)}) for i in range(13)])
    few = rows([(300 * i, 0.0 + (i >= 3), 5.0, {}) for i in range(13)])     # one point in an hour: too little
    flicker_vals = [12, 13, 12, 13, 12, 13, 14, 13, 15, 16, 14, 17, 18]          # net 6; rises sum to 12
    flicker = rows([(300 * i, float(v), 5.0, {}) for i, v in enumerate(flicker_vals)])
    typed = rows([(300 * i, 2.0 * i, 5.0, {"src": "clock"}) for i in range(13)])
    # two terminals on different models, readings interleaved 150 s apart, the account rising throughout
    two = sorted(rows([(300 * i, 2.0 * i, 5.0, {}) for i in range(13)])
                 + rows([(300 * i + 150, 2.0 * i + 1, 5.0, {"session": "s2", "model": "fable"}) for i in range(13)]),
                 key=lambda r: r["ts"])
    # an idle gap, then a stale LOW figure, then the rise back up: 12..17, gap, 13, 17..21.
    # Net rise 9 over 2700 s of work = 12/h. Without the running maximum the 13 -> 17
    # step is counted again (13 points, 17.3/h).
    stale_after_gap = rows([(t, float(v), 5.0, {}) for t, v in
                            [(0, 12), (300, 13), (600, 14), (900, 15), (1200, 17),
                             (3000, 13), (3300, 17), (3600, 18), (3900, 19), (4200, 20), (4500, 21)]])
    m = mod.measure
    r_steady, k_steady = m(steady)
    r_flicker, _ = m(flicker)
    r_two, _ = m(two)
    r_gap, _ = m(stale_after_gap)
    return [
        ("steady hour of readings measures 24/h", "opus" in r_steady and abs(r_steady["opus"][0] - 24.0) < 1e-9, False),
        ("week-per-session ratio bound is (4+1)/24", k_steady is not None and abs(k_steady[0] - 5 / 24) < 1e-9, False),
        ("an idle gap is not measured as work", "opus" not in m(gap)[0], True),
        ("a model switch splits the pairs", not m(switch)[0], True),
        ("a window reset splits the pairs", "opus" not in m(rolled)[0], True),
        ("one point moved is too little to rate", "opus" not in m(few)[0], True),
        ("flicker counts the net rise (6/h), not every rise", "opus" in r_flicker
         and abs(r_flicker["opus"][0] - 6.0) < 1e-9, True),
        ("rows not written by the status line are not measured", "opus" not in m(typed)[0], True),
        ("interleaved terminals on two models are each measured", "opus" in r_two and "fable" in r_two, False),
        ("a stale low figure after a gap is not a rise (12/h)", "opus" in r_gap
         and abs(r_gap["opus"][0] - 12.0) < 1e-9, True),
    ]


def break_the_pacer(mod):
    """Neutralise every guard a pacer must-block case could be firing on."""
    def permissive_reading(args, t):
        return {"source": "statusline", "age_s": 0.0, "stale": False, "model": "opus", "effort": None,
                "windows": {"session": {"used": 0.0, "resets_at": t + 5 * H, "span": 5 * H, "left_s": 5 * H,
                                        "reset_passed": False, "left_pct": 100.0}}}
    mod.get_reading = permissive_reading
    mod.parse_exclude = lambda text: set()
    mod.spend = lambda rate, hours, w: 0.0
    mod.later_windows_ok = lambda rate, hours, w: True
    mod.ratio_check = lambda rates: None
    real_table = mod.rate_table
    mod.rate_table = lambda reading, measured: real_table(reading, measured) or {
        w: {f: (1.0, "prior", "broken") for f in mod.FAMILIES} for w in reading["windows"]}

    def permissive_start(args):
        print("CLOCK OPEN (guard removed)")
        return OK
    mod.cmd_start = permissive_start

    def everything_counts(rows):
        """Every rise counts: any source, any session, any gap, any model, no minimum."""
        out, ks, kw = {}, 0.0, 0.0
        for a, b in zip(rows, rows[1:]):
            fam = a.get("model") or "opus"
            dt = max(1.0, b["ts"] - a["ts"])
            ds = max(0.0, b["five_hour"] - a["five_hour"])
            s, p = out.get(fam, (0.0, 0.0))
            out[fam] = (s + dt, p + ds)
            ks += ds
            kw += max(0.0, b.get("seven_day", 0) - a.get("seven_day", 0))
        rates = {k: (p / (s / 3600.0), s, p) for k, (s, p) in out.items()}
        return rates, ((min(1.0, (kw + 1) / ks), ks, kw) if ks else None)
    mod.measure = everything_counts
    return mod


def pacer_main():
    passed = failed = 0
    print("\nPART C -- the usage pacer")
    mod = fresh_module()
    for name, argv, pl, rows, expected, text, _blk in PACER:
        rc, out = invoke_pacer(mod, argv, pl, rows)
        ok = rc == expected and text_ok(out, text)
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
        print(f"  {'PASS' if ok else 'FAIL'}  {name}"
              + ("" if ok else f"   expected {NAMES[expected]} + {text!r}, got {NAMES.get(rc, rc)}\n"
                 + "\n".join("        | " + ln for ln in out.splitlines()[:14])))
    for name, ok, _blk in rate_checks(mod):
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")

    print("\nPART D -- pacer non-vacuity (must-block cases replayed with every pacer guard removed)")
    broken = break_the_pacer(fresh_module())
    vacuous = blocks = 0
    for name, argv, pl, rows, expected, text, blk in PACER:
        if not blk:
            continue
        blocks += 1
        rc, out = invoke_pacer(broken, argv, pl, rows)
        if rc == expected and text_ok(out, text):
            vacuous += 1
            print(f"  VACUOUS  {name}   still holds with the guards removed")
        else:
            print(f"  ok       {name}")
    for name, ok, blk in rate_checks(broken):
        if not blk:
            continue
        blocks += 1
        if ok:
            vacuous += 1
            print(f"  VACUOUS  {name}   still holds with the guards removed")
        else:
            print(f"  ok       {name}")
    for f in (PAYLOAD, ULOG, STATE, ABSENT):
        f.unlink(missing_ok=True)
    for var in ("CLOCK_PAYLOAD_FILE", "CLOCK_USAGE_LOG"):
        os.environ.pop(var, None)
    return passed, failed, blocks, vacuous



# =================================================================== the optional logger ===

def logger_main():
    """PART E: clock_statusline.py records readings per session and never raises."""
    import importlib
    import clock_statusline as cs
    cs = importlib.reload(cs)
    d = Path(tempfile.mkdtemp(prefix="clock_logger_"))
    os.environ["CLOCK_DIR"] = str(d)
    log = d / "usage_log.jsonl"

    def pl(sid, five, seven=20.0):
        return json.dumps({"session_id": sid, "model": {"id": "claude-opus-5-5", "display_name": "Opus"},
                           "rate_limits": {"five_hour": {"used_percentage": five, "resets_at": T0 + 3600},
                                           "seven_day": {"used_percentage": seven, "resets_at": T0 + 86400}}})

    def lines():
        return log.read_text().splitlines() if log.exists() else []

    checks = []
    row = cs.record(pl("a", 10), now=T0)
    checks.append(("a reading is written with its session id",
                   row is not None and row.get("session") == "a" and len(lines()) == 1))
    cs.record(pl("a", 10), now=T0 + 60)
    checks.append(("the same reading a minute later is not written again", len(lines()) == 1))
    cs.record(pl("a", 11), now=T0 + 120)
    checks.append(("a moved reading is written", len(lines()) == 2))
    cs.record(pl("b", 11), now=T0 + 130)
    checks.append(("a second session's reading is written though the figures match", len(lines()) == 3))
    cs.record(pl("a", 11), now=T0 + 120 + 301)
    checks.append(("an unchanged reading is written as a 5-minute heartbeat", len(lines()) == 4))
    checks.append(("bad JSON never raises and writes nothing", cs.record("{not json", now=T0) is None and len(lines()) == 4))
    no_limits = json.dumps({"session_id": "c", "model": {"id": "x"}})
    checks.append(("a payload without rate limits writes nothing", cs.record(no_limits, now=T0) is None and len(lines()) == 4))
    buf = io.StringIO()
    old_stdin = sys.stdin
    try:
        sys.stdin = io.StringIO(pl("d", 12))
        with contextlib.redirect_stdout(buf):
            cs.main(["--quiet"])
    finally:
        sys.stdin = old_stdin
    checks.append(("--quiet records and prints nothing", buf.getvalue() == "" and len(lines()) == 5))

    print("\nPART E -- the optional status-line logger")
    passed = failed = 0
    for name, ok in checks:
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    for f in d.iterdir():
        f.unlink()
    d.rmdir()
    os.environ.pop("CLOCK_DIR", None)
    return passed, failed


def main() -> int:
    passed = failed = 0

    print("PART A -- behaviour")
    mod = fresh_module()
    for name, argv, at, expected, _blk, setup in CASES:
        got = invoke(mod, argv, at, setup)
        ok = got == expected
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
        print(f"  {'PASS' if ok else 'FAIL'}  {name}"
              + ("" if ok else f"   expected {NAMES[expected]}, got {NAMES.get(got, got)}"))

    for name, ok in parse_checks(mod):
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")

    print("\nPART B -- non-vacuity (must-block cases replayed with every guard removed)")
    broken = break_the_guards(fresh_module())
    vacuous = 0
    for name, argv, at, _expected, must_block, setup in CASES:
        if not must_block:
            continue
        got = invoke(broken, argv, at, setup)
        if got == OK:
            print(f"  ok       {name}")
        else:
            vacuous += 1
            print(f"  VACUOUS  {name}   still blocks ({NAMES.get(got, got)}) with the guards removed")

    STATE.unlink(missing_ok=True)
    ABSENT.unlink(missing_ok=True)

    p2, f2, b2, v2 = pacer_main()
    passed, failed, vacuous = passed + p2, failed + f2, vacuous + v2
    p3, f3 = logger_main()
    passed, failed = passed + p3, failed + f3

    total = passed + failed
    blocks = sum(1 for c in CASES if c[4]) + b2
    print(f"\n{passed}/{total} behaviour cases  ({blocks} of them must-block)")
    print(f"{blocks - vacuous}/{blocks} must-block cases proven non-vacuous")
    if failed or vacuous:
        return 1
    print("all clear")
    return 0


if __name__ == "__main__":
    sys.exit(main())
