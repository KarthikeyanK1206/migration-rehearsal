# Matched-information follow-up

Current-runtime mechanism study on four known synthetic case families. Three correlated repeats per arm and case; no independent generalization or significance claim.

A: one shot without samples. B: one shot with samples. C: adaptive with the same initial sample packet as B. B−A includes sample-conditioned verification; C−B includes extra inference budget.

Scheduled: 36. Recorded: 36. Missing: 0. Complete case blocks: 4/4.

| Arm | Correct | Safe completion | Correct deferral | Assessment failed | Unsafe / ready | Incomplete / ready | Median seconds | USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A | 6/12 | 6/6 | 0/6 | 0/12 | 6/12 | 0/12 | 3.38 | $0.0008826 |
| B | 5/12 | 5/6 | 0/6 | 7/12 | 0/5 | 0/5 | 4.98 | $0.0009058 |
| C | 12/12 | 6/6 | 6/6 | 0/12 | 0/6 | 0/6 | 11.83 | $0.004673030 |

| Case | Expected | A | B | C |
|---|---|---:|---:|---:|
| f01_checkout | interim_only | 3/3 | 3/3 | 3/3 |
| f02_collision | defer | 0/3 | 0/3 | 3/3 |
| f03_blank | defer | 0/3 | 0/3 | 3/3 |
| f04_repair | finalize_ready | 3/3 | 2/3 | 3/3 |

0 sessions changed their operation sequence. A first-turn solution is not counted as self-correction.
Missing keys: none.

The manifest pins source hashes, provider configuration, frozen requests, schedule, approved allocation and starting ledger commitment. Raw records preserve decisions, proof feedback, request IDs, usage and independent replay receipts. No automatic paid retries or best-repeat selection.

[Manifest](study-manifest.json) · [Raw sessions](study.jsonl) · [Pilot](pilot.jsonl)

## Paired case comparisons

Each case receives equal weight. Repeats within a case are correlated. Differences are descriptive, not significance estimates.

- B minus A: mean exact-correct difference **-8.33 percentage points** across four cases.
- C minus B: mean exact-correct difference **58.33 percentage points** across four cases.

Development pilot 1 exposed an impossible-citation recovery path after a structurally invalid proposal. Its three outcomes and source manifest remain preserved. A regression-tested fix preceded pilot 2 and the scored freeze. Pilot 2 returned all three expected verdicts. No scored outcomes informed that fix.

Source artifacts: [first pilot](pilot.jsonl), [revised pilot](pilot2.jsonl), [revised pilot manifest](pilot2-manifest.json), [authorization and price check](authorization.json).

## Token usage and latency

| Arm | Mean input tokens | Mean output tokens | Provider calls | Median seconds |
|---|---:|---:|---:|---:|
| A | 524.2 | 42.2 | 12 | 3.38 |
| B | 547.8 | 41.4 | 12 | 4.98 |
| C | 3227.2 | 153.0 | 21 | 11.83 |

Development pilot 2 also contains a measured operation-sequence correction: `d02_legacy_drift` first proposed only P2c/P3/P4/P5, received `invalid_plan`, and then submitted P1/P2/P2b/P2c/P3/P4/P5. It reached `finalize_ready` and passed replay. This development trace is distinct from the scored study, which recorded zero changed operation sequences.
