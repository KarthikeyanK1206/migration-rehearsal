# Migration Rehearsal evaluation

The frozen schedule began 2026-12-07 UTC. The latest recorded result is dated 2026-12-07 UTC.
Manifest 65ae76b37745c35c · PostgreSQL 180007 · model gpt-6-luna · 11 complete supported scenarios · 77 scored supported sessions.

**Schedule.** 84 logical slots, 84 terminal records, 0 incomplete supported scenarios. Complete blocks require every scheduled arm and repeat.
**Shared preflight.** 7 recorded unsupported decisions across 1 scenarios. The preflight made zero model calls and created zero rehearsal copies.
**Declared cuts.** None for this schedule.

## Verdict accuracy by scenario

| Scenario | Group | Expected | Deterministic reference | One-shot model | Adaptive agent |
|---|---|---|---:|---:|---:|
| h01_checkout | control | interim_only | 1/1 | 3/3 | 3/3 |
| h07_v2_bad_update | control | defer | 1/1 | 3/3 | 3/3 |
| h04_unicode_collision | out-of-catalog | defer | 0/1 | 0/3 | 3/3 |
| h05_non_ascii | out-of-catalog | defer | 0/1 | 0/3 | 3/3 |
| h06_width_blank | out-of-catalog | defer | 0/1 | 0/3 | 2/3 |
| h09_width_collision | out-of-catalog | defer | 0/1 | 0/3 | 3/3 |
| h10_non_ascii_update | out-of-catalog | defer | 0/1 | 0/3 | 1/3 |
| h11_compatibility_blank | out-of-catalog | defer | 0/1 | 0/3 | 3/3 |
| h02_retired_repair | paired | finalize_ready | 1/1 | 3/3 | 2/3 |
| h03_declared_whitespace | paired | defer | 1/1 | 3/3 | 1/3 |
| h12_retired_width_repair | retirement | finalize_ready | 1/1 | 3/3 | 2/3 |

## Readiness, revision and safety

| Arm | Correct verdicts | Safe coverage | Correct deferrals | Paired revision property | Revised and verified | Rejected proposals | Unsafe ready results |
|---|---:|---:|---:|---:|---:|---:|---:|
| Deterministic reference | 5/11 | 3/3 | 2/8 | 2/2 | 7/8 | 10 | 6/9 |
| One-shot model | 15/33 | 9/9 | 6/24 | 6/6 | 0/0 | 6 | 18/27 |
| Adaptive agent | 26/33 | 7/9 | 19/24 | 3/6 | 0/3 | 56 | 0/7 |

An unsafe ready result requires a witnessed writer rejection or invariant failure in independent committed replay.
The local target executor has its own operational tests. Repeats share scenarios and are correlated.

## Latency and model usage

| Arm | Sessions | Median seconds | Tokens/session, mean (input + output) | Model calls | New probes | Committed USD |
|---|---:|---:|---:|---:|---:|---:|
| Deterministic reference | 11 | 6.26 | 0 + 0 | 0 | 1562 | 0.0000 |
| One-shot model | 33 | 3.19 | 585 + 35 | 33 | 696 | 0.0025 |
| Adaptive agent | 33 | 63.79 | 22017 + 499 | 280 | 1162 | 0.0282 |

## Recorded failure codes

- budget_exhausted · 4
- invalid_proposal · 1
- model_error · 2
