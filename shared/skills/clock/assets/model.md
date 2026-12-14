# /clock usage pacer: the model

**Concept.** Given how much time is left in the 5-hour and 7-day usage windows, finish the work and spend usage
that would otherwise be lost at a reset; switch between models as the time and usage left change; and when
time is long but usage is short, say which model to run.

**Status of the assumptions.** The objective (use the strongest model the usage allows), the decision (which
model, with switching allowed) and the two limits are the design requirements. The assumptions below are
labelled as assumptions; (b) is a prior, and every verdict that rests on it says so on its first line. The
5-point week buffer is a chosen default (`BUFFER` in `clock_run.py`). Implementation: `clock_run.py`,
`cmd_plan()`, beside this file.

## Model 1: which model to run (concept)

```
maximize: the capability of the model the session runs
solve for:
  (a) the model, one of Fable, Opus, Sonnet, Haiku
subject to:
  (a) session limit: work planned before the 5-hour reset spends at most the 5-hour usage left, less a 3-point buffer
  (b) week limit: work planned before the 7-day reset spends at most the 7-day usage left, less a 5-point buffer
return: the model to run now
assumptions:
  (a) each model spends usage at a steady rate per hour of work
  (b) a model with no measured rate spends in proportion to its API list output price
  (c) the hours planned are hours of work, not wall-clock hours, and a gap over 10 minutes between readings is idle
  (d) a status-line reading less than 15 minutes old is the current usage
  (e) one point of the 5-hour limit costs at most k points of the 7-day limit, k measured, and 1 until measured
```

## Model 1 (formulation)

```
maximize: c_m
solve for:
  (a) m in M = {fable, opus, sonnet, haiku}
subject to:
  (a) session limit: r_m * min(H, T_s) <= U_s - b_s
  (b) week limit: k * r_m * min(H, T_w) <= U_w - b_w
return: m
assumptions:
  (a) r_m is constant over the H hours
  (b) r_m = r_n * p_m / p_n when only model n has a measured rate
  (c) H counts hours of work
  (d) U_s and U_w are the usage left now
  (e) k bounds the week points per 5-hour point
where:
  c_m: capability rank, fable 4 > opus 3 > sonnet 2 > haiku 1
  r_m: points of the 5-hour limit spent per working hour on model m (measured from the readings log)
  p_m: list output price per MTok, fable 40, opus 20, sonnet 10, haiku 2.50 (clock_prices.json, retrieved 2026-12-13)
  k: min(1, (week points + 1) / 5-hour points) over the measured readings; 1 until 3 five-hour points have moved
  H: hours of work planned
  T_s, T_w: hours until the 5-hour and 7-day limits reset
  U_s, U_w: points of each limit left (100 - % used)
  b_s, b_w: buffers, 3 and 5 points
```

**Reporting rules (labels on Model 1's answer, not part of the model).** BURN when the answer is the
strongest model allowed and every limit has at least 1.5x the room it needs; STRETCH when the answer is
weaker than the model running now; STEADY otherwise. A BURN suggests up to min(8, headroom) subagents at
once, assuming each adds about one session's pace (8: the Workflow tool's medium guideline of under 10
agents).

## Model 2: when to switch down (concept)

When Model 1's answer is below the model above it, part of the hours can still run on the stronger one.

```
maximize: the hours run on the stronger model
solve for:
  (a) the hours on the stronger model before switching to the model from Model 1
subject to:
  (a) session limit: the mixed hours before the 5-hour reset spend at most the 5-hour usage left, less a buffer
  (b) week limit: the mixed hours before the 7-day reset spend at most the 7-day usage left, less a buffer
  (c) horizon: the hours on the stronger model are no more than the hours planned
return: the time to switch
assumptions:
  (a) the same four assumptions as Model 1
```

## Model 2 (formulation)

```
maximize: x
solve for:
  (a) x in [0, H]
subject to:
  (a) session limit: r_h * x + r_m * (min(H, T_s) - x) <= U_s - b_s
  (b) week limit: k * (r_h * x + r_m * (min(H, T_w) - x)) <= U_w - b_w
  (c) horizon: x <= H
return: now + x
assumptions:
  (a) as in Model 1
where:
  h: the model one capability rank above m
  m: Model 1's answer
  other symbols: as in Model 1
```

## Validation: the Prior committed before the data

Assumption (b) is the one most likely to be false, because Anthropic does not publish how the limits
meter each model. So its check was set before any cross-model data existed (a Prior in the validation
sense: an estimate written before the run, which cannot be added afterwards):

**Bracket: once Fable and Opus each have a measured rate, Fable / Opus lies in [1, 2].** List price puts
it at 2; Fable and Opus share a cache-hit price ($0.20 per MTok each, https://platform.claude.com/docs/en/about-claude/pricing,
retrieved 2026-12-13), so a cache-heavy session should land below 2, and a
ratio under 1 would invert the capability-cost ordering the model relies on. A measured ratio outside the
bracket rejects (b): `cmd_plan()` stops ranking models (`ratio_check()`, `KILL_BRACKET`) until this file
is revisited. Pinned by the self-test case "a ratio outside 1-2x retires the advice" and the mutation
"kill bracket widened to 0-5x".
