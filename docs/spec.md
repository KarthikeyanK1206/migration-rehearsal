# Migration declaration

A declaration describes one table and writer pair. YAML accepts a bounded mapping with unique keys, strict types, and reserved field names. Structural errors return invalid_spec. Well-formed changes outside the supported catalog return unsupported during shared preflight.

~~~yaml
change: add_derived_required_column
table: orders
column: normalized_reference
source: reference
transform: lower_trim
invariants: [not_null, derived_equals, row_count_preserved]
conditions: [baseline]
writers:
  v1: {insert: reference_only, update: touch_status}
  v2: {insert: derive, update: derive}
notes: "Some checkout pods still use v1."
~~~

Notes are untrusted context. The spec hash covers migration fields, invariants, and required conditions. Each writer contract has its own hash. Editing notes preserves probe identities while creating a fresh approval request for the new declaration revision.

## Catalog

| Transform | Behavior |
|---|---|
| lower_trim | Trim ASCII spaces and lowercase using PostgreSQL |
| nfkc_lower_trim | Fold compatible Unicode forms, trim, then lowercase |
| null_if_blank | Trim and lowercase, mapping an empty result to NULL |
| reject_non_ascii | Return NULL when UTF-8 byte count differs from character count |
| nfkc_null_if_blank | Fold compatible Unicode forms before trimming and mapping blank results to NULL |

Required invariants are not_null, derived_equals, and row_count_preserved. The optional unique invariant checks normalized reference collisions through measurement. This version adds only the requested NOT NULL constraint.

v1 inserts use reference_only. v1 updates either write reference_only or touch_status. v2 normally uses derive. The declared v2 wrong_derived and reference_only behaviors serve as evaluation cases. v2 may use a status-only update. Conditions are baseline, null_source, whitespace, ascii_collision, and long. baseline is mandatory. The deterministic reference explores all five conditions and shows exploratory results separately from required proof.

| Phase | SQL effect |
|---|---|
| P0 | Initial fixture |
| P1 | Add a nullable text column |
| P2 | Backfill NULLs in ordered primary key windows |
| P2b | Re-sweep NULLs |
| P2c | Repair missing or stale values after retirement |
| P3 | Add CHECK NOT VALID |
| P4 | Validate CHECK |
| P5 | Set NOT NULL and remove the validated CHECK in one transaction |

The writer schedule keeps v1 active in phases previously applied while it was live. The v2 writer starts at P1. Interim measurements preserve evidence of late NULLs and stale legacy values. Finalize requires zero remaining NULLs and drift after repair, plus all other applicable proof.

## Typed gateway

| Tool | Arguments |
|---|---|
| read_spec | {} |
| read_catalog | {} |
| sample_rows | limit between 1 and 20 |
| run_probe | plan_version, phase_prefix, and data_condition |
| propose_plan | ordered ops and citations |
| write_note | text up to 1000 characters |
| finish | verdict_claim and citations |

The data_condition value is exactly one of {"catalog":"baseline"} or {"from_sample":[101]} with actual sample IDs from the same attempt. The measurement receipt binds the canonical operation prefix, spec, writer contract, scenario fixture, PostgreSQL and tool versions, operation, and exact condition. Sampled inputs bind their values and attempt. The engine always uses typed SQL templates with parameter values.

A typical instrumented interaction proposes an initial full phase list. The verifier returns the real P3 v1 insert receipt when PostgreSQL reports 23514. The next proposal retains P1, P2, and P2b, citing that receipt for the removed enforcement phases. finish submits a claim and the controller assigns the verified verdict. No model tool admits target execution or creates a writer attestation.

## Offline schema

~~~bash
python -m app.spec validate evals/scenarios/demo.yaml
python -m app.spec schema
~~~

Run these in the app container with docker compose exec -T app when using the standard local setup. The generated [JSON Schema](spec.schema.json) describes input shape. The catalog additionally enforces supported combinations.


### Required writer inputs

`writer_inputs` is an optional YAML list of at most 20 strings (each at most 160 characters) or nulls. For example:

```yaml
writer_inputs: [" CUSTOMER-X ", "customer-x", null]
```

These values are registered before planning in both browser and evaluation entry points. They are checked at every retained prefix without requiring the model to request samples. Committed insert and update sequences also check interactions between supplied inputs. Include `unique` in the invariants to check normalization collisions. The input list participates in the declaration hash, so edits invalidate evidence and approval bindings. Omitting the list preserves catalog-only coverage; it is not a guarantee about arbitrary future inputs.
