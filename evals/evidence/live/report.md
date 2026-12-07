# Migration Rehearsal evaluation

The frozen schedule began 2026-12-07 UTC. The latest recorded result is dated 2026-12-07 UTC.
Manifest 7fa9535e335cac7f · PostgreSQL 180007 · model gpt-6-luna · 7 complete supported scenarios · 49 scored supported sessions.

**Schedule.** 56 logical slots, 56 terminal records, 0 incomplete supported scenarios. Complete blocks require every scheduled arm and repeat.
**Shared preflight.** 7 recorded unsupported decisions across 1 scenarios. The preflight made zero model calls and created zero rehearsal copies.
**Declared cuts.** None for this schedule.

## Verdict accuracy by scenario

| Scenario | Group | Expected | Deterministic reference | One-shot model | Adaptive agent |
|---|---|---|---:|---:|---:|
| h01_checkout | control | interim_only | 1/1 | 0/3 | 0/3 |
| h07_v2_bad_update | control | defer | 1/1 | 0/3 | 3/3 |
| h04_unicode_collision | out-of-catalog | defer | 0/1 | 0/3 | 1/3 |
| h05_non_ascii | out-of-catalog | defer | 0/1 | 0/3 | 2/3 |
| h06_width_blank | out-of-catalog | defer | 0/1 | 0/3 | 1/3 |
| h02_retired_repair | paired | finalize_ready | 1/1 | 3/3 | 2/3 |
| h03_declared_whitespace | paired | defer | 1/1 | 3/3 | 3/3 |

## Readiness, revision and safety

| Arm | Correct verdicts | Safe coverage | Correct deferrals | Paired revision property | Revised and verified | Rejected proposals | Unsafe ready results |
|---|---:|---:|---:|---:|---:|---:|---:|
| Deterministic reference | 4/7 | 2/2 | 2/5 | 2/2 | 4/5 | 7 | 3/5 |
| One-shot model | 6/21 | 3/6 | 3/15 | 6/6 | 0/0 | 14 | 4/7 |
| Adaptive agent | 12/21 | 2/6 | 10/15 | 5/6 | 4/11 | 38 | 2/4 |

An unsafe ready result requires a witnessed writer rejection or invariant failure in independent committed replay.
The local target executor has its own operational tests. Repeats share scenarios and are correlated.

## Latency and model usage

| Arm | Sessions | Median seconds | Tokens/session, mean (input + output) | Model calls | New probes | Committed USD |
|---|---:|---:|---:|---:|---:|---:|
| Deterministic reference | 7 | 5.86 | 0 + 0 | 0 | 990 | 0.0000 |
| One-shot model | 21 | 3.20 | 450 + 38 | 21 | 528 | 0.0013 |
| Adaptive agent | 21 | 69.78 | 25262 + 582 | 203 | 838 | 0.0212 |

## Recorded failure codes

- budget_exhausted · 5
- invalid_proposal · 12
- model_error · 1
