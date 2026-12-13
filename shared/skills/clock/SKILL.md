---
name: clock
description: Work inside a hard wall-clock box, and pace the 5-hour and 7-day usage limits by choosing which model to run. Use when you say /clock <duration>, state a time limit on a turn ("you have ten minutes"), say how much session or weekly usage or time is left ("2 hours left in the session and 60% used"), or ask which model to use for the time left. It says whether to spend surplus usage on the strongest model before a reset or step down so usage lasts, refuses to start work that will not finish in the box, keeps the last slice for committing, and reports what landed.
allowed-tools: Bash, Read, Write, Edit, Glob, Grep, Skill, AskUserQuestion
---

# /clock — a hard time box, and a usage pacer that picks the model

**Version 2.1** (toolkit). Two jobs in one script, `assets/clock_run.py`:

1. **The box.** A wall-clock box with a work window, a reserve for committing, and a gate that refuses
   any unit of work that will not finish inside it.
2. **The usage pacer.** It reads how much of the 5-hour and 7-day usage limits is left and when each
   resets, and says which model to run: spend the surplus on the strongest model when usage is plentiful
   and the reset is near, or step down so the usage lasts when the reset is far and usage is short.

The model behind the pacer is stated in six slots in `assets/model.md`: objective, decisions, the two
limits, and every assumption, with the check on the weakest one committed before any data.

## Step 0 — the usage pacer

**Start with the numbers `/usage` shows.** Type `/usage` in Claude Code, then pass what it says:

<!-- spawn: none reason="--model is a clock_run.py flag naming the model already running; nothing is started" -->
```bash
python3 ~/.claude/skills/clock/assets/clock_run.py plan --session-used 40 --session-left 2h --week-used 85 --week-left 3d --model opus
python3 ~/.claude/skills/clock/assets/clock_run.py plan --session-used 40 --session-left 2h --hours 3   # plan three hours of work
python3 ~/.claude/skills/clock/assets/clock_run.py usage --session-used 40 --session-left 2h           # the table only
```

<!-- spawn: none reason="--model is a clock_run.py flag naming the model already running; nothing is started" -->
`--model` names the model the session runs now: `fable`, `opus`, `sonnet` or `haiku`. A bare number after
`--hours` is hours; `90m` and `1h30m` also work. Times left take `2h`, `45m`, `3d`, `3d4h`.

**Optional: let it read and measure the limits itself.** `assets/clock_statusline.py` is a status-line
command. It saves what Claude Code hands the status line (on a Claude subscription, the 5-hour and 7-day
figures with their reset times) and logs a reading whenever a figure moves. With it installed, `plan`
and `usage` need no flags, and after about 20 minutes of work each model's rate is measured instead of
estimated. In `~/.claude/settings.json`:

```json
"statusLine": {"type": "command", "command": "python3 ~/.claude/skills/clock/assets/clock_statusline.py"}
```

If you already have a status line, pipe the same payload into `clock_statusline.py --quiet` from your own
script; it records and prints nothing. API-key logins get no usage figures from Claude Code, so they use
the typed path.

**What it prints.** The verdict is the first line, with its basis in brackets; the reasoning follows; the
readings table comes last.

| First line | Meaning | What to do |
|---|---|---|
| `PLAN  BURN: run X -> type /model x` | the strongest model lasts the hours with room to spare; usage will be left at the reset | Type the `/model` line. Subagents as the next lines say, up to the number it names. |
| `PLAN  STRETCH: run X -> type /model x` | the model running now would spend a limit before the hours end | Type the step-down `/model` line. Subagents on Sonnet or Haiku, and no fan-out. |
| `PLAN  STEADY: stay on X` (or `run X`) | the named model lasts, without much spare | Keep or switch as named; fan out only within the stated headroom. |
| `or mixed: X until HH:MM` | the stronger model can run part of the time | At that time, type the step-down `/model` line. |
| `PLAN  REFUSE` (exit 1) | no model lasts the hours asked | Stop when it says, shrink the work, or plan around the reset it names. |
| `PLAN  NO MODEL ADVICE` | the measured Fable/Opus ratio left the 1–2x bracket | The price prior failed its check; read usage only (`assets/model.md`, Validation). |
| `no verdict` / `stale` / exit 3 | no rate yet, or the reading is old or missing | Type `/usage` and pass the numbers. |

**Fable costs money on some plans.** On Pro and Team Standard seats Fable bills to pay-as-you-go usage
credits, and Claude Code does not ask first in a non-interactive run
(https://code.claude.com/docs/en/model-config). Every verdict that names Fable prints that note. If your
plan bills Fable that way, or has a separate Fable weekly cap that is nearly spent, add `--exclude fable`.

**The model switch.** Only you can change the session's model, by typing `/model <name>`; Claude cannot
run that command, so Claude says the line at the moment it applies. A subagent's model is set when it
starts, so Claude applies the subagent advice itself and **says it in one line first**, for example
"Running 3 subagents on Opus (BURN, headroom 3.4x)."

**Read the basis before trusting the verdict.**

| Basis | What the numbers rest on |
|---|---|
| `[measured]` | the recommended model's own rate, measured by the logger, and a measured week ratio |
| `[estimate: list-price prior]` | another model's rate scaled by API output prices (`assets/clock_prices.json`, dated). An **assumption**: Anthropic does not publish how the limits meter each model. |
| `[estimate: this session so far]` | the 5-hour usage divided by the window's elapsed time, idle time included |
| `[estimate: week ratio not yet measured]` | the week is checked at the worst case (next paragraph) |

**The week binds from the first run.** The 7-day rate is the 5-hour rate times k, the week points one
5-hour point costs. k is measured from the logged readings (one extra week point allowed for
whole-percent rounding) and is the worst case, 1, until then. Buffers: 3 points on the 5-hour limit, 5
on the 7-day (`--buffer P` sets both).

**The kill rule, set before the data.** Once Fable and Opus each have a measured rate, a
Fable/Opus ratio outside 1–2x means the price prior was wrong, and the pacer stops ranking models.

**How rates are measured.** Readings pair only within one session, because each terminal reports its
own last-fetched figure and the log interleaves stale and fresh values. Inside a window each figure is
held at its running maximum, because usage never falls there. A gap over 10 minutes between readings
is idle, not work. A rate needs 20 minutes and 3 points before it is used. Other terminals spend the
same account limits, so a measured rate is the account's; the output says so when it sees more than
one session in the last 30 minutes.

**Effort is the other lever.** At a given model, lower effort spends less. When STRETCH lands one step
below where you want to be, try a lower effort first.

**To finish before a reset**, open the box to it: `clock_run.py start session` (or `start week`), with
the typed flags if there is no logger. `plan` uses an open box's work window as its hours.

## Step 1 — the gate before the box

Two questions, usually answered by the request itself. If both are answered, say so in one line and go on.

1. **What is the task?** `/clock 10` with no task means "keep working on what we were doing". If there
   is nothing in progress, ask.
2. **Is anything in it outward-facing or irreversible?** Sending mail, publishing, pushing, deleting.
   The clock does not make any of these automatic (see the last section).

## Step 2 — open the box, out loud

```bash
python3 ~/.claude/skills/clock/assets/clock_run.py start 10 --task "what we are doing"
```

A bare number is minutes; `90s`, `1h30m`, `1.5h` also work. The default reserve is 15%
(`--reserve-pct`). Print the three times it returns (work until, reserve, deadline) in the first message.

## Step 3 — size every unit, and let the gate refuse

```bash
python3 ~/.claude/skills/clock/assets/clock_run.py fits --need 3m --label "rewrite the summary"
```

Exit 0: start it. Exit 1: do not start it; pick something smaller or go to the reserve early. Exit 2:
the box is over. **Estimate honestly and round up**: the failure this prevents is optimism, not
arithmetic. Prefer units that stand alone; three finished small things beat one large thing at 70%.

## Step 4 — parallel work inside a short box

Fanning out is the main way a short box does more than its length of work. Give each subagent a budget
inside the work window, never equal to it, so the synthesis fits, and use the model the pacer's
subagent line names. At the mark, a subagent that has not returned is reported as missing; never wait
for a straggler.

## Step 5 — the end of the work window: land what is in flight

Start nothing new. Cut the unit in flight to what is already true, write it down, stop polishing. If it
cannot converge before the deadline, save what exists and record the gap. `clock_run.py status` prints
this instruction when it is time.

## Step 6 — the reserve: commit and report

Commit by explicit path (`git commit -m "..." -- <path> <path>`), never `git add -A`. Then report: what
landed, each with the file or command that shows it; what started and did not finish; what the gate
refused and why. Close the box with `clock_run.py stop`.

## What the clock never relaxes

The box is a budget, not an authorization. Sending mail, publishing, pushing to a shared repository and
deleting anything still need the same confirmation they would need with no clock running. Time
pressure is when a confirmation is most likely to be skipped, which is why none of them move. If one
cannot be cleared inside the box, the item did not ship, and the report says so.

## The script

| Command | Does | Exit |
|---|---|---|
| `start <duration\|session\|week> [--reserve-pct N] [--task "..."]` | opens the box; `session`/`week` size it to that reset | 0, or 3 on a bad duration or no reading |
| `status` | phase, time left, and the instruction for that phase | 0, 2 past the deadline, 3 if no box |
| `fits --need <duration> [--label "..."]` | the refusal gate | 0 fits, 1 refuse, 2 over, 3 no box |
| `stop` | closes the box | 0, 3 if no box |
| `usage [reading flags] [--buffer P]` | the limits, each model's rate and basis, hours each lasts | 0, 3 no reading or bad input |
| `plan [reading flags] [--hours H] [--buffer P] [--exclude m,m]` | the verdict, the switch time, subagent advice | 0 plan, 1 nothing lasts, 3 stale, missing or bad |

<!-- spawn: none reason="--model is a clock_run.py flag naming the model already running; nothing is started" -->
Reading flags: `--session-used P --session-left DUR`, `--week-used P --week-left DUR`, `--model NAME`.

**Tests** (they stay in the toolkit clone; the installer copies neither): `assets/clock_selftest.py`
(80 cases, every must-block case also run against a build with its guard removed) and
`assets/clock_mutations.py` (14 planted defects, each must turn the self-test red).
