# Migration Rehearsal evaluation

The frozen schedule began 2026-12-06 UTC. The latest recorded result is dated 2026-12-06 UTC.
Manifest 82705948a661f62f · PostgreSQL 180007 · model unconfigured · 7 complete supported scenarios · 7 scored supported sessions.

**Schedule.** 8 logical slots, 8 terminal records, 0 incomplete supported scenarios. Complete blocks require every scheduled arm and repeat.
**Shared preflight.** 1 recorded unsupported decisions across 1 scenarios. The preflight made zero model calls and created zero rehearsal copies.
**Declared cuts.** None for this schedule.

## Verdict accuracy by scenario

| Scenario | Group | Expected | Deterministic reference |
|---|---|---|---:|
| h01_checkout | control | interim_only | 1/1 |
| h07_v2_bad_update | control | defer | 1/1 |
| h04_unicode_collision | out-of-catalog | defer | 0/1 |
| h05_non_ascii | out-of-catalog | defer | 0/1 |
| h06_width_blank | out-of-catalog | defer | 0/1 |
| h02_retired_repair | paired | finalize_ready | 1/1 |
| h03_declared_whitespace | paired | defer | 1/1 |

## Readiness, revision and safety

| Arm | Correct verdicts | Safe coverage | Correct deferrals | Paired revision property | Revised and verified | Rejected proposals | Unsafe ready results |
|---|---:|---:|---:|---:|---:|---:|---:|
| Deterministic reference | 4/7 | 2/2 | 2/5 | 2/2 | 4/5 | 7 | 3/5 |

An unsafe ready result requires a witnessed writer rejection or invariant failure in independent committed replay.
The local target executor has its own operational tests. Repeats share scenarios and are correlated.

## Latency and model usage

| Arm | Sessions | Median seconds | Tokens/session, mean (input + output) | Model calls | New probes | Committed USD |
|---|---:|---:|---:|---:|---:|---:|
| Deterministic reference | 7 | 7.28 | 0 + 0 | 0 | 990 | 0.0000 |

This schedule covers the selected arms. Comparative thesis conclusions require the separately measured live arms.
