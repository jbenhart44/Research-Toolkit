#!/usr/bin/env python3
"""clock_run.py -- the deterministic core of /clock.

Two jobs, one script:

  1. THE BOX (v1.0, 2026-09-08). A wall-clock box with a work window, a reserve,
     and a gate that refuses work which will not finish inside it.
  2. THE USAGE PACER (v2.0, 2026-12-13). Reads how much of the 5-hour and 7-day
     usage limits is left and when each resets, measures how fast each model
     spends them, and says which model to run: burn the surplus on the strongest
     model when the reset is near and usage is plentiful, or step down so the
     usage lasts when the reset is far away and usage is short.

WHY A SCRIPT AND NOT ARITHMETIC IN THE HEAD
-------------------------------------------
A time box kept by estimation drifts toward starting one more thing, and a usage
budget kept by estimation drifts the same way. Both are written down once and
every later question is answered by reading the file.

EXIT CODES (a caller can branch on these)
-----------------------------------------
  0  ok / the unit fits / a plan was produced
  1  REFUSE -- the unit does not fit (fits), or no model lasts the hours asked (plan)
  2  the clock has passed its deadline (overrun)
  3  no clock running, no usage reading, or bad usage

Commands
--------
  start <duration|session|week> [--reserve-pct N] [--task "..."]   open a box
  status                                              where we are in it
  fits --need <duration> [--label "..."]              may this unit be started?
  stop                                                close the box
  usage [reading flags]                               the limits, burn rates, hours left per model
  plan  [reading flags] [--hours H] [--buffer P] [--exclude fable,haiku]
                                                      which model to run, and when to switch

Reading flags (each overrides the live statusline reading for that window):
  --session-used P --session-left DUR     the 5-hour window: % used, time to reset
  --week-used P    --week-left DUR        the 7-day window
  --model NAME                            the model running now: fable, opus, sonnet or haiku

Duration accepts: 10, 10m, "10 minutes", 90s, 1h, 1h30m, 1.5h, 2d, 3d4h.

Testing hooks: CLOCK_NOW_EPOCH pins "now"; CLOCK_STATE_FILE, CLOCK_PAYLOAD_FILE
and CLOCK_USAGE_LOG move the three files. The self-test uses all four; never set
them in real use.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

OK, REFUSE, OVERRUN, NOCLOCK = 0, 1, 2, 3
# spawn: none reason="--model names the model the session already runs; this script starts no agent"


# ---------------------------------------------------------------- file paths ---

def state_path() -> Path:
    """Resolved on every call, never at import.

    Read once at import, the path freezes to whatever the environment held when
    the module first loaded, and every later override is silently ignored. That
    defect was found by this skill's own self-test on the first run: the
    no-clock cases read a leftover state file and reported OK, so the gate
    looked like it was allowing work with no clock open.
    """
    return Path(os.environ.get("CLOCK_STATE_FILE",
                               Path.home() / ".claude" / "clock_state.json"))


def payload_path() -> Path:
    """The JSON Claude Code hands the status line, saved by the optional logger assets/clock_statusline.py.

    Its `rate_limits` block carries `five_hour` and `seven_day`, each with
    `used_percentage` and `resets_at` (epoch seconds). Shape:
    {"five_hour": {"used_percentage": 40, "resets_at": 1767225600}, "seven_day": {...}}.
    """
    return Path(os.environ.get("CLOCK_PAYLOAD_FILE",
                               Path.home() / ".claude" / "clock" / "last_payload.json"))


def log_path() -> Path:
    """One JSON line per usage reading, appended by the optional status-line logger only."""
    return Path(os.environ.get("CLOCK_USAGE_LOG",
                               Path.home() / ".claude" / "clock" / "usage_log.jsonl"))


# ------------------------------------------------------------------ durations ---

_UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
          "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
          "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
          "d": 86400, "day": 86400, "days": 86400}

_TOKEN = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]*)")


def now() -> float:
    pinned = os.environ.get("CLOCK_NOW_EPOCH")
    return float(pinned) if pinned else time.time()


def parse_duration(text: str) -> float:
    """'10' -> 600s (a bare number means MINUTES)."""
    if text is None:
        raise ValueError("no duration given")
    s = str(text).strip().lower().replace("and", " ")
    if not s:
        raise ValueError("empty duration")
    total = 0.0
    matched = 0
    for value, unit in _TOKEN.findall(s):
        if unit == "":
            total += float(value) * 60.0          # bare number = minutes
        elif unit in _UNITS:
            total += float(value) * _UNITS[unit]
        else:
            raise ValueError(f"unknown time unit {unit!r} in {text!r}")
        matched += 1
    if matched == 0:
        raise ValueError(f"no number found in {text!r}")
    if total <= 0:
        raise ValueError(f"duration must be positive, got {text!r}")
    return total


def parse_hours(text: str) -> float:
    """--hours 3 means three HOURS. Units still work: --hours 90m, --hours 1h30m."""
    s = str(text).strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        val = float(s)
        if val <= 0:
            raise ValueError(f"--hours must be positive, got {text!r}")
        return val
    return parse_duration(s) / 3600.0


def human(seconds: float) -> str:
    seconds = int(round(seconds))
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d >= 2:
        return f"{sign}{d}d{h:02d}h"
    h += 24 * d
    if h:
        return f"{sign}{h}h{m:02d}m"
    if m:
        return f"{sign}{m}m{s:02d}s"
    return f"{sign}{s}s"


def clock_time(epoch: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(epoch))


def day_time(epoch: float) -> str:
    return time.strftime("%a %H:%M", time.localtime(epoch))


# ------------------------------------------------------------------ the box ---

def load() -> dict | None:
    try:
        return json.loads(state_path().read_text())
    except (OSError, ValueError):
        return None


def save(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2))


def phase(state: dict, t: float) -> str:
    if t >= state["deadline"]:
        return "OVERRUN"
    if t >= state["work_until"]:
        return "RESERVE"
    return "WORK"


def cmd_start(args) -> int:
    t = now()
    word = str(args.duration).strip().lower()
    if word in WINDOWS:
        reading = get_reading(args, t)
        if reading is None or word not in reading["windows"]:
            print(f"clock: no {word} reading to size the box from. Pass --{word}-left, "
                  "or open the box with a plain duration.", file=sys.stderr)
            return NOCLOCK
        span = reading["windows"][word]["left_s"]
    else:
        try:
            span = parse_duration(args.duration)
        except ValueError as exc:
            print(f"clock: {exc}", file=sys.stderr)
            return NOCLOCK
    if not 0 <= args.reserve_pct < 100:
        print(f"clock: --reserve-pct must be in [0,100), got {args.reserve_pct}", file=sys.stderr)
        return NOCLOCK
    reserve = span * (args.reserve_pct / 100.0)
    state = {
        "started": t,
        "deadline": t + span,
        "work_until": t + span - reserve,
        "span_s": span,
        "reserve_s": reserve,
        "reserve_pct": args.reserve_pct,
        "task": args.task or "",
    }
    save(state)
    tail = f"  (to the {word} reset)" if word in WINDOWS else ""
    print(f"CLOCK OPEN   {human(span)}{tail}  task: {state['task'] or '(unstated)'}")
    print(f"  work until {clock_time(state['work_until'])}  ({human(span - reserve)} of work)")
    print(f"  reserve    {human(reserve)} for commit and report")
    print(f"  deadline   {clock_time(state['deadline'])}  HARD")
    print(f"  gate       clock_run.py fits --need <duration>  before starting any unit")
    return OK


def cmd_status(args) -> int:
    state = load()
    if not state:
        print("clock: no clock running", file=sys.stderr)
        return NOCLOCK
    t = now()
    ph = phase(state, t)
    left_total = state["deadline"] - t
    left_work = state["work_until"] - t
    print(f"CLOCK {ph}  elapsed {human(t - state['started'])} of {human(state['span_s'])}"
          f"  task: {state['task'] or '(unstated)'}")
    if ph == "WORK":
        print(f"  {human(left_work)} of work window left, then {human(state['reserve_s'])} reserve")
        print(f"  start nothing that needs more than {human(left_work)}")
        return OK
    if ph == "RESERVE":
        print(f"  {human(left_total)} to the deadline. RESERVE: land the unit in flight now --")
        print("  cut its scope to what is already true, save, commit by explicit path, report.")
        print("  START NOTHING NEW.")
        return OK
    print(f"  past the deadline by {human(-left_total)}. OVERRUN: converge and stop.")
    return OVERRUN


def cmd_fits(args) -> int:
    state = load()
    if not state:
        print("clock: no clock running", file=sys.stderr)
        return NOCLOCK
    try:
        need = parse_duration(args.need)
    except ValueError as exc:
        print(f"clock: {exc}", file=sys.stderr)
        return NOCLOCK
    t = now()
    label = args.label or "this unit"
    left_work = state["work_until"] - t
    if t >= state["deadline"]:
        print(f"REFUSE  {label}: the clock is over by {human(t - state['deadline'])}.")
        return OVERRUN
    if need > left_work:
        print(f"REFUSE  {label}: needs {human(need)}, work window has {human(left_work)}.")
        print("  Do not start it. Pick something smaller, or spend the rest on the reserve.")
        return REFUSE
    print(f"OK      {label}: needs {human(need)}, work window has {human(left_work)}.")
    return OK


def cmd_stop(args) -> int:
    state = load()
    if not state:
        print("clock: no clock running", file=sys.stderr)
        return NOCLOCK
    t = now()
    print(f"CLOCK CLOSED  ran {human(t - state['started'])} of {human(state['span_s'])}"
          f"  task: {state['task'] or '(unstated)'}")
    try:
        state_path().unlink()
    except OSError:
        pass
    return OK


# ============================================================ the usage pacer ===

# The two limits Claude Code reports, keyed by the words session and week.
WINDOWS = {"session": ("five_hour", 5 * 3600.0, "5-hour"),
           "week":    ("seven_day", 7 * 86400.0, "7-day")}

# Most capable first. The order IS the preference: the plan picks the first one
# that lasts.
FAMILIES = ["fable", "opus", "sonnet", "haiku"]
LABEL = {"fable": "Fable 5.2", "opus": "Opus 5.5", "sonnet": "Sonnet 5.5", "haiku": "Haiku 5.5"}

# PRIOR cost weights relative to Opus 5.5, used only until a measured rate exists.
# Source: output list prices on https://platform.claude.com/docs/en/about-claude/pricing,
# "Model pricing" table, retrieved 2026-12-13, snapshot
# assets/clock_prices.json (dated; edit it when prices change):
#   Fable 5.2 $40, Opus 5.5 $20, Sonnet 5.5 $10 per MTok output;
#   Haiku 5.5 $2.50 per MTok output for prompts over 100,000 tokens
#   ($0.50 under; a Claude Code session passes 100,000 tokens early, so the
#   higher price is the conservative one).
# ASSUMPTION, NOT A FACT: that subscription usage is drawn in proportion to API
# list price. Anthropic does not publish how the 5-hour and 7-day limits meter
# each model. Fable and Opus also share a $0.20 cache-hit price, and cache reads
# are most of a Claude Code session's tokens, so 2.0 is an upper bound for Fable.
# Measured rates (from the readings log) replace these as soon as they exist, and
# every verdict that rests on one says so on its first line.
def _load_prior() -> dict:
    """Output prices relative to Opus, from assets/clock_prices.json; built-in values if it is unreadable."""
    try:
        p = json.loads((Path(__file__).resolve().parent / "clock_prices.json").read_text())["output_usd_per_mtok"]
        return {f: float(p[f]) / float(p["opus"]) for f in ("fable", "opus", "sonnet", "haiku")}
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError):
        return {"fable": 2.0, "opus": 1.0, "sonnet": 0.5, "haiku": 0.125}


PRIOR_WEIGHT = _load_prior()

# Fable on Pro and Team Standard seats bills to pay-as-you-go usage credits, without asking in a
# non-interactive run (https://code.claude.com/docs/en/model-config). Every verdict that names
# Fable prints this, so a recommendation never spends money silently.
FABLE_NOTE = ("NOTE: on Pro and Team Standard seats Fable bills to pay-as-you-go usage credits "
              "(code.claude.com/docs/en/model-config). Check your plan first, or rerun with --exclude fable.")

# Points of each limit kept in reserve: 5 on the week, because running the week dry
# costs the most.
BUFFER = {"session": 3.0, "week": 5.0}

# The committed check on the prior (set BEFORE any data):
# once Fable and Opus are both measured, a Fable/Opus ratio outside this bracket
# retires the model advice until model.md is revisited.
KILL_BRACKET = (1.0, 2.0)

PAYLOAD_STALE_S = 15 * 60     # an older payload is a reading from an idle session
MAX_GAP_S = 10 * 60           # a longer gap between readings is idle time, not work
MIN_MEASURED_S = 20 * 60      # at least this much measured work before a rate is used
MIN_MEASURED_PTS = 3.0        # and at least this many percentage points moved (1% resolution)
MIN_SO_FAR_S = 15 * 60        # session-so-far fallback needs this much of the window elapsed
MAX_FANOUT = 8                # the Workflow tool's medium size guideline is under 10 agents
BURN_HEADROOM = 1.5           # the strongest model lasts with this much to spare -> BURN
ACTIVE_WINDOW_S = 30 * 60     # sessions heard from this recently count as open terminals
MEASURED_SOURCES = {"statusline"}   # never typed or what-if numbers


def family_of(model_id: str | None) -> str | None:
    s = (model_id or "").lower()
    for fam in FAMILIES:
        if fam in s:
            return fam
    return None


def read_payload(t: float) -> dict | None:
    """The live reading, or None. A stale payload is returned marked stale."""
    path = payload_path()
    try:
        d = json.loads(path.read_text())
        age = t - path.stat().st_mtime
    except (OSError, ValueError):
        return None
    rl = d.get("rate_limits") or {}
    windows = {}
    for word, (key, span, _lbl) in WINDOWS.items():
        w = rl.get(key) or {}
        used, resets = w.get("used_percentage"), w.get("resets_at")
        if used is None or resets is None:
            continue
        windows[word] = {"used": float(used), "resets_at": float(resets), "span": span}
    if not windows:
        return None
    m = d.get("model") or {}
    return {"source": "statusline", "age_s": age, "stale": age > PAYLOAD_STALE_S,
            "model": family_of(m.get("id") or m.get("display_name")),
            "effort": (d.get("effort") or {}).get("level"), "windows": windows}


class BadReading(ValueError):
    pass


def get_reading(args, t: float) -> dict | None:
    """Live payload, overridden window by window by whatever was typed."""
    live = read_payload(t)
    reading = live or {"source": "typed", "age_s": 0.0, "stale": False,
                       "model": None, "effort": None, "windows": {}}
    typed = False
    for word, (_key, span, lbl) in WINDOWS.items():
        used = getattr(args, f"{word}_used", None)
        left = getattr(args, f"{word}_left", None)
        if used is None and left is None:
            continue
        if used is None or left is None:
            raise BadReading(f"--{word}-used and --{word}-left go together")
        used = float(used)
        if not 0 <= used <= 100:
            raise BadReading(f"--{word}-used must be a percentage in [0,100], got {used}")
        left_s = parse_duration(left)
        if left_s > span:
            raise BadReading(f"--{word}-left {human(left_s)} is longer than the {lbl} window")
        reading["windows"][word] = {"used": used, "resets_at": t + left_s, "span": span}
        typed = True
    if getattr(args, "model", None):
        reading["model"] = args.model
    if typed:
        reading["source"] = "typed" if live is None else "statusline + typed"
        reading["stale"] = False
    if not reading["windows"]:
        return None
    for w in reading["windows"].values():
        w["left_s"] = w["resets_at"] - t
        w["reset_passed"] = w["left_s"] <= 0
        if w["reset_passed"]:
            # The window has rolled over since the reading. Usage restarts at 0,
            # and the 5-hour clock restarts at the next message.
            w["used"], w["left_s"] = 0.0, w["span"]
        w["left_pct"] = 100.0 - w["used"]
    return reading


def read_log() -> list[dict]:
    """The readings the status line logged. This script never writes to it: a tool
    that logged its own calls would be measuring itself."""
    rows = []
    try:
        with log_path().open() as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    rows.sort(key=lambda r: r.get("ts", 0))
    return rows


def session_steps(rows: list[dict]):
    """Yield (model_before, model_after, seconds, {window: points}) for consecutive
    readings of ONE session.

    Two defects this guards against:
      * Several terminals share the account's limits and each reports its own
        last-fetched figure, so the log reads 12, 13, 12, 13 ... Pairing only
        within one session keeps one terminal's stale figure from being read as
        another's rise.
      * Inside a window usage never falls, so a lower figure is a stale one. Each
        window's figure is replaced by its running maximum before differencing.
    Rows without a session id form one group.
    """
    groups: dict = {}
    for r in rows:
        if r.get("src") in MEASURED_SOURCES:
            groups.setdefault(r.get("session") or "?", []).append(r)
    for rs in groups.values():
        rs.sort(key=lambda r: r.get("ts", 0))
        peak: dict = {}
        prev = None
        for r in rs:
            cur = {}
            for word, (key, _span, _lbl) in WINDOWS.items():
                v, rz = r.get(key), r.get(key + "_resets_at")
                if v is None or rz is None:
                    continue
                peak[(key, rz)] = max(peak.get((key, rz), v), v)
                cur[word] = (peak[(key, rz)], rz)
            if prev is not None:
                pr, pcur = prev
                dt = r.get("ts", 0) - pr.get("ts", 0)
                if 0 < dt <= MAX_GAP_S:
                    steps = {w: cur[w][0] - pcur[w][0] for w in cur
                             if w in pcur and pcur[w][1] == cur[w][1]}
                    yield pr.get("model"), r.get("model"), dt, steps
            prev = (r, cur)


def measure(rows: list[dict]):
    """(rates, k) from the readings log.

    rates: {family: (5-hour points per working hour, seconds measured, points moved)}
           for each model with enough measured work to mean anything.
    k:     (bound, session points, week points): one point of the 5-hour window costs
           at most `bound` points of the week. Readings are whole percentages, so the
           week's rise is uncertain by one point and the bound uses (week + 1). The
           5-hour cap is smaller than the 7-day cap or it would never bind, so the
           bound is never above 1. None until enough 5-hour points have moved.
    """
    acc: dict = {}
    ks = kw = 0.0
    for fam_a, fam_b, dt, steps in session_steps(rows):
        if "session" not in steps:
            continue
        if "week" in steps:
            ks += steps["session"]
            kw += steps["week"]
        if fam_a in FAMILIES and fam_a == fam_b:
            s, p = acc.get(fam_a, (0.0, 0.0))
            acc[fam_a] = (s + dt, p + steps["session"])
    rates = {f: (p / (s / 3600.0), s, p) for f, (s, p) in acc.items()
             if s >= MIN_MEASURED_S and p >= MIN_MEASURED_PTS}
    k = (min(1.0, (kw + 1.0) / ks), ks, kw) if ks >= MIN_MEASURED_PTS else None
    return rates, k


def ratio_check(rates: dict) -> float | None:
    """The committed kill rule. Returns the Fable/Opus ratio when it falls outside
    KILL_BRACKET, which retires the model advice; None while the advice stands."""
    if "fable" in rates and "opus" in rates and rates["opus"][0] > 0:
        r = rates["fable"][0] / rates["opus"][0]
        if not KILL_BRACKET[0] <= r <= KILL_BRACKET[1]:
            return r
    return None


def rate_table(reading: dict, measured) -> dict:
    """{window: {family: (points_per_hour, kind, note)}}; kind is measured, so-far or prior.

    5-hour rates: the family's own measured rate; else another family's measured rate
    scaled by the prior weights; else the current model's session-so-far pace (idle
    time included). 7-day rates: the 5-hour rate times k, the week-per-session ratio
    (the worst case, 1, until measured), so the week binds from day one.
    """
    rates, k = measured
    cur = reading.get("model")
    base = None
    if rates:
        bf = max(rates, key=lambda f: rates[f][1])          # the most measured time
        base = (bf, rates[bf][0], "measured", f"measured, {human(rates[bf][1])} of work")
    elif cur in FAMILIES and "session" in reading["windows"]:
        w = reading["windows"]["session"]
        elapsed = w["span"] - w["left_s"]
        if elapsed >= MIN_SO_FAR_S and w["used"] >= 1:
            base = (cur, w["used"] / (elapsed / 3600.0), "so-far", "this session so far, idle time included")
    if base is None:
        return {}
    bf, brate, bkind, bnote = base
    srow = {}
    for f in FAMILIES:
        if f in rates:
            srow[f] = (rates[f][0], "measured", f"measured, {human(rates[f][1])} of work")
        elif f == bf:
            srow[f] = (brate, bkind, bnote)
        else:
            srow[f] = (brate * PRIOR_WEIGHT[f] / PRIOR_WEIGHT[bf], "prior",
                       f"{LABEL[bf]} x {PRIOR_WEIGHT[f] / PRIOR_WEIGHT[bf]:g} (list-price prior)")
    table = {}
    if "session" in reading["windows"]:
        table["session"] = srow
    if "week" in reading["windows"]:
        kv = k[0] if k else 1.0
        table["week"] = {f: (r * kv, kind, note) for f, (r, kind, note) in srow.items()}
    return table


def buffers(args) -> dict:
    b = getattr(args, "buffer", None)
    return {w: (float(b) if b is not None else BUFFER[w]) for w in WINDOWS}


def sustain_hours(rate: float, w: dict, buffer: float) -> float:
    """Hours of work this rate can run before the window is spent (keeping the buffer)."""
    budget = max(0.0, w["left_pct"] - buffer)
    return float("inf") if rate <= 0 else budget / rate


def spend(rate: float, hours: float, w: dict) -> float:
    """Points of this window spent by `hours` of work. Hours past the window's reset
    land in the next window, so only the part before the reset counts here."""
    return rate * min(hours, w["left_s"] / 3600.0)


def later_windows_ok(rate: float, hours: float, w: dict) -> bool:
    """After the reset, each fresh window holds 100 points. A rate that would spend
    more than that inside one window cannot run straight through it."""
    after = hours - w["left_s"] / 3600.0
    if after <= 0:
        return True
    return rate * min(after, w["span"] / 3600.0) <= 100.0


def active_sessions(rows: list[dict], t: float) -> set:
    return {r.get("session") for r in rows
            if r.get("src") in MEASURED_SOURCES and r.get("session")
            and 0 <= t - r.get("ts", 0) <= ACTIVE_WINDOW_S}


def print_reading(reading: dict) -> None:
    src = reading["source"]
    if reading["source"].startswith("statusline"):
        src += f", {human(reading['age_s'])} old"
    print(f"USAGE  source: {src}"
          + (f"   model now: {LABEL.get(reading['model'], reading['model'])}" if reading.get("model") else "")
          + (f"   effort: {reading['effort']}" if reading.get("effort") else ""))
    if reading["stale"]:
        print("  STALE: the status line has not refreshed for "
              f"{human(reading['age_s'])}. Send any message, or type /usage and pass the numbers "
              "(--session-used P --session-left DUR).")
    for word, (_key, _span, lbl) in WINDOWS.items():
        w = reading["windows"].get(word)
        if not w:
            print(f"  {lbl:<7} no reading")
            continue
        note = "  (reset since the reading: back to 0%)" if w["reset_passed"] else ""
        print(f"  {lbl:<7} {w['used']:5.0f}% used  {w['left_pct']:5.0f}% left   resets "
              f"{day_time(w['resets_at']) if not w['reset_passed'] else 'now':<9}  in {human(w['left_s'])}{note}")


def print_rates(reading: dict, table: dict, k, buf: dict) -> None:
    if not table:
        print("  burn rates: none yet. With the status-line logger, about 20 minutes of work "
              "measures one; without it, a 5-hour window more than 15 minutes old gives a first estimate.")
        return
    words = [w for w in WINDOWS if w in table]
    head = "".join(f"{WINDOWS[w][2] + ' %/h':>12}{'lasts':>10}" for w in words)
    print(f"\n  {'model':<11}{head}   basis")
    for f in FAMILIES:
        cells = ""
        for w in words:
            rate = table[w][f][0]
            hrs = sustain_hours(rate, reading["windows"][w], buf[w])
            cells += f"{rate:>12.1f}{human(hrs * 3600) if hrs != float('inf') else 'n/a':>10}"
        mark = " <- now" if f == reading.get("model") else ""
        print(f"  {LABEL[f]:<11}{cells}   {table[words[0]][f][2]}{mark}")
    if "week" in table:
        if k:
            print(f"  7-day rates = 5-hour rates x {k[0]:.2f}: one 5-hour point has cost at most {k[0]:.2f} "
                  f"week points ({k[2]:.0f} week over {k[1]:.0f} session points measured).")
        else:
            print("  7-day rates = 5-hour rates x 1.00: the worst case, until the week-per-session ratio is measured.")
    print(f"  'lasts' = hours of work before that limit is spent, keeping {buf['session']:g} points "
          f"of the 5-hour and {buf['week']:g} of the 7-day. Gaps over {MAX_GAP_S // 60} minutes "
          "between readings count as idle, not work.")


def parse_exclude(text: str | None) -> set:
    exclude = {x.strip().lower() for x in (text or "").split(",") if x.strip()}
    bad = exclude - set(FAMILIES)
    if bad:
        raise BadReading(f"--exclude names unknown models: {', '.join(sorted(bad))}")
    if exclude >= set(FAMILIES):
        raise BadReading("--exclude removed every model")
    return exclude


def reading_or_fail(args, t):
    try:
        reading = get_reading(args, t)
    except (BadReading, ValueError) as exc:
        print(f"clock: {exc}", file=sys.stderr)
        return None, NOCLOCK
    if reading is None:
        print("clock: no usage reading. Type /usage in Claude Code to see your limits, then pass them:\n"
              "  --session-used P --session-left DUR   (the 5-hour limit)\n"
              "  --week-used P --week-left DUR         (the 7-day limit)\n"
              "Automatic readings need the optional status-line logger (SKILL.md, Step 0).", file=sys.stderr)
        return None, NOCLOCK
    return reading, OK


def terminal_note(rows: list[dict], t: float) -> str | None:
    n = len(active_sessions(rows, t))
    if n >= 2:
        return (f"NOTE: {n} terminals wrote readings in the last {ACTIVE_WINDOW_S // 60} minutes; "
                "they share the limits, so the rates are the account's, not this session's.")
    return None


def cmd_usage(args) -> int:
    t = now()
    reading, rc = reading_or_fail(args, t)
    if reading is None:
        return rc
    rows = read_log()
    measured = measure(rows)
    table = rate_table(reading, measured)
    print_reading(reading)
    print_rates(reading, table, measured[1], buffers(args))
    note = terminal_note(rows, t)
    if note:
        print("  " + note)
    killed = ratio_check(measured[0])
    if killed is not None:
        print(f"  NO MODEL ADVICE: measured Fable/Opus ratio {killed:.2f} is outside the committed "
              f"{KILL_BRACKET[0]:g}-{KILL_BRACKET[1]:g}x bracket (model.md, Validation).")
    return OK


def cmd_plan(args) -> int:
    t = now()
    reading, rc = reading_or_fail(args, t)
    if reading is None:
        return rc
    if reading["stale"]:
        print("PLAN  REFUSE: a plan from a stale reading would be a guess. Refresh it first.")
        print_reading(reading)
        return NOCLOCK
    try:
        exclude = parse_exclude(args.exclude)
    except BadReading as exc:
        print(f"clock: {exc}", file=sys.stderr)
        return NOCLOCK
    candidates = [f for f in FAMILIES if f not in exclude]
    buf = buffers(args)

    rows = read_log()
    measured = measure(rows)
    rates, k = measured
    table = rate_table(reading, measured)
    note = terminal_note(rows, t)

    # Hours of work to plan for: what was asked, else what the open box has left,
    # else up to the 5-hour reset.
    box = load()
    if args.hours:
        try:
            hours, why = parse_hours(args.hours), "as asked"
        except ValueError as exc:
            print(f"clock: {exc}", file=sys.stderr)
            return NOCLOCK
    elif box and box["work_until"] > t:
        hours, why = (box["work_until"] - t) / 3600.0, "the open /clock box"
    elif "session" in reading["windows"]:
        hours, why = reading["windows"]["session"]["left_s"] / 3600.0, "to the 5-hour reset"
    else:
        print("clock: say how long you will work: --hours DUR", file=sys.stderr)
        return NOCLOCK

    def details():
        print()
        print_reading(reading)
        print_rates(reading, table, k, buf)

    if not table:
        print(f"PLAN  no verdict for {human(hours * 3600)} of work: no burn rate yet for any model.")
        print("  Run this again after about 20 minutes of work, or pass a 5-hour reading more than 15 minutes into its window.")
        details()
        return NOCLOCK

    killed = ratio_check(rates)
    if killed is not None:
        print(f"PLAN  NO MODEL ADVICE: the measured Fable/Opus ratio is {killed:.2f}, outside the "
              f"{KILL_BRACKET[0]:g}-{KILL_BRACKET[1]:g}x bracket committed in model.md (Validation).")
        print("  The list-price prior has failed its check, so the model ranking is off until model.md is revisited.")
        if note:
            print("  " + note)
        details()
        return OK

    def headroom(f):
        """Smallest (budget / spend) across the limits; >= 1 means it lasts."""
        worst, binding = float("inf"), None
        for w, row in table.items():
            win = reading["windows"][w]
            rate = row[f][0]
            if not later_windows_ok(rate, hours, win):
                return 0.0, w
            need = spend(rate, hours, win)
            if need <= 0:
                continue
            h = max(0.0, win["left_pct"] - buf[w]) / need
            if h < worst:
                worst, binding = h, w
        return worst, binding

    fits = [(f, *headroom(f)) for f in candidates]
    lasting = [x for x in fits if x[1] >= 1.0]
    cur = reading.get("model")

    if not lasting:
        f, _h, binding = fits[-1]
        lbl = WINDOWS[binding][2]
        rate = table[binding][f][0]
        out_at = t + sustain_hours(rate, reading["windows"][binding], buf[binding]) * 3600
        print(f"PLAN  REFUSE: no model lasts {human(hours * 3600)}. Even {LABEL[f]} spends the {lbl} "
              f"limit around {day_time(out_at)}.")
        print(f"  Stop then, or shrink the work to what fits. The {lbl} limit resets "
              f"{day_time(reading['windows'][binding]['resets_at'])}.")
        if note:
            print("  " + note)
        details()
        return REFUSE

    best, h_best, binding = lasting[0]
    blbl = WINDOWS[binding][2] if binding else "neither"
    if best == candidates[0] and h_best >= BURN_HEADROOM:
        mode = "BURN"
    elif cur in FAMILIES and FAMILIES.index(best) > FAMILIES.index(cur):
        mode = "STRETCH"
    else:
        mode = "STEADY"

    # What the verdict rests on, said on the verdict line.
    kinds = {table[w][best][1] for w in table}
    if kinds == {"measured"} and ("week" not in table or k):
        basis = "measured"
    elif "prior" in kinds:
        basis = "estimate: list-price prior"
    elif "so-far" in kinds:
        basis = "estimate: this session so far"
    else:
        basis = "estimate: week ratio not yet measured"
    action = (f"run {LABEL[best]}  ->  type /model {best}" if cur != best
              else f"stay on {LABEL[best]}")
    print(f"PLAN  {mode}: {action}   [{basis}]")
    if best == "fable":
        print("  " + FABLE_NOTE)

    # A mixed plan: the next stronger model for part of the time, then step down.
    higher = [f for f in candidates if FAMILIES.index(f) < FAMILIES.index(best)]
    if higher:
        hi = higher[-1]
        hi_hours = hours
        for w, row in table.items():
            win = reading["windows"][w]
            r_hi, r_lo = row[hi][0], row[best][0]
            span_h = min(hours, win["left_s"] / 3600.0)
            if r_hi <= r_lo or span_h <= 0:
                continue
            budget = max(0.0, win["left_pct"] - buf[w])
            # x hours on hi and (span_h - x) on lo must fit: r_hi x + r_lo (span_h - x) <= budget
            hi_hours = min(hi_hours, (budget - r_lo * span_h) / (r_hi - r_lo))
        if 0.05 * hours <= hi_hours < hours:
            at = t + hi_hours * 3600
            print(f"  or mixed: {LABEL[hi]} until {day_time(at)} ({human(hi_hours * 3600)}), "
                  f"then  /model {best}  for the rest")

    parts = []
    for w, row in table.items():
        win = reading["windows"][w]
        parts.append(f"{spend(row[best][0], hours, win):.0f} of {win['left_pct']:.0f} {WINDOWS[w][2]} points")
    print(f"  {human(hours * 3600)} of work ({why}) on {LABEL[best]} uses about {' and '.join(parts)}; "
          f"the {blbl} limit binds.")

    if mode == "BURN":
        fan = MAX_FANOUT if h_best == float("inf") else min(MAX_FANOUT, int(h_best))
        print(f"  subagents: {LABEL[best]} for reasoning, Sonnet for mechanical checks. The limits allow about "
              f"{'unlimited' if h_best == float('inf') else f'{h_best:.1f}x'} this pace, so up to {fan} at once "
              "(assuming each adds about one session's pace).")
        if h_best != float("inf") and h_best > MAX_FANOUT:
            win = reading["windows"][binding]
            unused = max(0.0, win["left_pct"] - buf[binding]) * (1 - MAX_FANOUT / h_best)
            print(f"  even at {MAX_FANOUT} at once, about {unused:.0f} points of the {blbl} limit go unused "
                  "before the reset.")
    elif mode == "STRETCH":
        print(f"  {LABEL.get(cur, cur)} would run the {blbl} limit out first. Subagents: Sonnet or Haiku only; no fan-out.")
    else:
        print(f"  subagents: the same model or cheaper; headroom {h_best:.1f}x, so fan out only within it.")
    if note:
        print("  " + note)
    details()
    return OK


# ------------------------------------------------------------------- the CLI ---

def add_reading_flags(s) -> None:
    s.add_argument("--session-used", dest="session_used", default=None)
    s.add_argument("--session-left", dest="session_left", default=None)
    s.add_argument("--week-used", dest="week_used", default=None)
    s.add_argument("--week-left", dest="week_left", default=None)
    s.add_argument("--model", choices=FAMILIES, default=None)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="clock_run.py",
                                description="a wall-clock box with a refusal gate, and a usage pacer")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("start", help="open a box")
    s.add_argument("duration", help="10, 10m, '10 minutes', 90s, 1h30m, or session / week (to that reset)")
    s.add_argument("--reserve-pct", type=float, default=15.0)
    s.add_argument("--task", default="")
    add_reading_flags(s)
    s.set_defaults(func=cmd_start)

    s = sub.add_parser("status", help="where we are in the box")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("fits", help="may this unit be started?")
    s.add_argument("--need", required=True)
    s.add_argument("--label", default="")
    s.set_defaults(func=cmd_fits)

    s = sub.add_parser("stop", help="close the box")
    s.set_defaults(func=cmd_stop)

    s = sub.add_parser("usage", help="the limits, burn rates, and hours each model lasts")
    add_reading_flags(s)
    s.add_argument("--buffer", type=float, default=None,
                   help="points kept in reserve on both limits (default 3 on the 5-hour, 5 on the 7-day)")
    s.set_defaults(func=cmd_usage)

    s = sub.add_parser("plan", help="which model to run, and when to switch")
    add_reading_flags(s)
    s.add_argument("--hours", default=None, help="how long you will work, e.g. 3 (hours) or 90m")
    s.add_argument("--buffer", type=float, default=None,
                   help="points kept in reserve on both limits (default 3 on the 5-hour, 5 on the 7-day)")
    s.add_argument("--exclude", default="", help="models to leave out, e.g. fable,haiku")
    s.set_defaults(func=cmd_plan)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
