# Completed correctness improvements

Declarations accept optional `writer_inputs`, register them before planning, and bind them to approval identity. Committed insert/insert, update/update and mixed-write interactions extend sampled checks. Current replay requires complete, uniquely identified events; reports distinguish incomplete evidence from witnessed failures. Compact `proof_id` references reduce finish-call citation overload. Tool semantics version 2 and readiness proof version 3 invalidate older evidence and approval bindings.

The development pilot exposed a recovery dead end: a structurally rejected plan had no evidence receipt to cite for a correction. The gateway now allows a structural correction without an impossible citation only when the previous rejection is `invalid_plan` and has no safety evidence. Other revisions retain their citation requirements. Live evaluation disables automatic paid retries. Regression tests cover both changes.

## Verification and live evaluation

- On December 7, **47 tests passed** against PostgreSQL and the source at that time. [Full output](../evals/evidence/completion/tests.log) After the December 10 UI redesign, the full suite passes **146 tests**.
- **36/36 scored live sessions completed**: A one-shot without samples 6/12 correct; B one-shot with samples 5/12; C adaptive with the same initial samples 12/12. C completed 6/6 safe cases and deferred 6/6 unsafe cases. No ready replay was incomplete. [Report](../evals/evidence/completion/report.md)
- The scored study had **zero changed operation sequences**. A separate development-pilot trace corrected a structurally invalid repair sequence. Four known synthetic families and correlated repeats do not establish independent generalization. C also received additional inference budget.
- The December 7 **6:26 live browser demo**, now `submission/demo-previous.mp4`, exercised declaration, persistence across Compose restart, scoped reuse, stale approval refusal (HTTP 409), interim execution, writer retirement and final execution. Both runs finished successfully. Read-only verification found **50,000 rows, zero NULLs and zero derived-value drift**. [Completion receipt](../evals/evidence/completion/completion-receipt.json)
- Recorded incremental model spend was **$0.011961305**, including pilots, scored study and demo. The ledger has no outstanding reservations or bound breaches. The approved incremental ceiling was $2.
- The December 10 **8:18 live demo** (`submission/demo.mp4`) was recorded on the redesigned interface; the edit adds part cards, highlights and cut-in zooms without changing the footage. In its first rehearsal the verifier rejected two live proposals for `not_null`, the controller refused an `interim_only` claim, and the agent changed its verdict to `defer`, citing its probe. The demo also shows approval persistence across a Compose restart, reuse of 8 probes after a contract change, stale approval refusal (HTTP 409), and both stages approved by a person. Read-only verification found 50,000 rows, zero NULLs and zero drift. Recording spend was **$0.0029831**. [Workflow](../evals/evidence/completion/current-demo.json) · [Receipt](../evals/evidence/completion/demo-2026-12-10-receipt.json)
- All **63 protected historical files** and the original replay remain unchanged. The original report is preserved above appended analysis.

The app was rebuilt and restarted with this implementation and is available at `http://localhost:8000`. Its disposable target is finalized through P5. Tests use a separate test target.

## Reproduce checks and regenerate deliverables

Run the key-free suite from the repository root with Compose PostgreSQL running:

```sh
docker compose exec -T db bash /mr/deploy/admin.sh test-init
docker compose run --rm --no-deps -e OPENAI_API_KEY= -v "$PWD:/workspace" --entrypoint python app -m pytest -q
python3 -m evals.audit_integrity
python3 scripts/completion_evidence.py
python3 scripts/package_submission.py
```

The v2 and v3 offline freezes and their receipts are historical checkpoints tied to their recorded runtime hashes; they intentionally reject later source changes. The completed live study uses the original v2 protocol packet and pins its actual runtime, requests, schedule and settings in [study-manifest.json](../evals/evidence/completion/study-manifest.json). All 43 pinned files match the final runtime. Both development pilots retain their own manifests and outcomes.

Use `submission/migration-rehearsal-improved-source.zip`. Its embedded `SOURCE_MANIFEST.json` hashes every packaged file and records the base commit plus working-source snapshot. It excludes secrets and local runtime result directories. The older ZIP, video and 12-slide deck remain preserved; the current presentation has 15 slides. Your individual process log is intentionally unchanged and awaits your own account of the work. After adding it, rerun the packaging command.
