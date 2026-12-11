# Migration Rehearsal

## Quickstart

Start Docker Desktop. The local commands also use Git, Make, and OpenSSL. The quickstart needs no API key, host Python, or host PostgreSQL client.

~~~bash
make env
make up
make rehearse
~~~

- make env creates a private .env with generated local PostgreSQL, approver, and CSRF secrets.
- make up starts PostgreSQL 18.7, verifies the database roles and seed, then prints the loopback web address. The default is http://localhost:8000.
- make rehearse runs the deterministic reference on 50,000 synthetic rows. Expect **P3 · v1 insert → 23514 check violation** and the path to a JSONL receipt. The domain counterexample is a successful rehearsal.

A fresh source copy and empty database volume reached the counterexample in 14.19 seconds on December 7, 2026 UTC, with Docker running and base images cached. [Clean-start output](evals/evidence/post-freeze/verification.log)

Open the web address, choose **Describe the change** on the Change page, then **Rehearse with the fixed reference plan** for a key-free browser rehearsal. **Rehearse with the AI planner** uses the adaptive planner. For live usage, populate OPENAI_API_KEY and MR_MODEL in the local .env, run make up to load them, then run make doctor. To use GPT-6 Luna, set `MR_MODEL=gpt-6-luna`. The entries in the price catalog are candidates until the account can retrieve the model and a metered tool call succeeds. [Price catalog](evals/prices.yaml) · [GPT-6 Luna API model](https://developers.openai.com/api/docs/models/gpt-6-luna)

## Tasks

| Task | Entry point |
|---|---|
| First counterexample | make rehearse |
| Edit a declaration | **Change the description** or **Edit declaration** on a rehearsal page |
| Review an execution | **Review Stage 1 for approval** or **Review Stage 2 for approval** on a rehearsal or the Change page |
| Retire or re-enable v1 | **Old writer retirement** and its append-only history |
| Restart with state | make down followed by make up |
| Run key-free tests | make test and make defense |
| Run four live prompt-injection cases | make attacks with a configured model |
| Reproduce the PostgreSQL premises | make premise |
| Evaluate the model | make g0b, make pilot, make eval, make memory, make report |
| Rerun both post-freeze cohorts | make eval SCENARIOS=post-freeze RESULTS=evals/results/revision-local |
| Export or validate the declaration schema | python -m app.spec schema or python -m app.spec validate FILE |
| Refresh the Capability-to-Code Map | make capmap |

See the [declaration format](docs/spec.md), [errors and recovery](docs/errors.md), [evaluation report](docs/evaluation_report.md), and [demo and submission checklist](submission/README.md).

## What the app measures

A backend developer adds orders.normalized_reference while old and new checkout writers coexist. The app runs their declared inserts and updates through ordered phases. It records outright PostgreSQL rejection and stale derived values. It can approve an interim expansion and later enforce NOT NULL after an authenticated retirement and repair.

The controller permits one PostgreSQL migration family on a disposable target. Coverage follows declared writer behavior and the input conditions tested. Arbitrary DDL, production targets, discovery of undeclared writers, triggers, and generated columns are outside the supported catalog.

## Local deployment

Compose runs FastAPI with server-rendered Jinja views and a pinned PostgreSQL 18.7 database. Both published ports bind to loopback. The PostgreSQL named volume contains runs, immutable declarations and plans, scoped evidence, attestations, approvals, and execution receipts. The host results directory holds JSONL and the durable spend ledger.

The control database grants a separate durable target claim before the executor touches the target. Each DDL operation commits individually. A PK batch records its checkpoint only after the target commits. A receipt gap fences the target until the operator resets it. The state machine's awaiting_approval state plays the role of LangGraph's interrupt() and the PostgreSQL control store supplies durable checkpoints.

Limits include a single PostgreSQL instance, all application-role credentials in the same app process, and shared database availability. The mr_admin role has PostgreSQL's pg_signal_backend grant for registered-copy cleanup. PostgreSQL grants that role cluster-wide signaling of non-superuser sessions. The app confines its use to cleanup of registered copies. Reviewer names are self-asserted and the local token controls authorization.

Safe Compose equivalents can be run from the project root.

~~~bash
docker compose up -d --wait db
docker compose exec -T db bash /mr/deploy/admin.sh init
docker compose up -d --build --wait app
docker compose exec -T app python -m app.cli url
docker compose exec -T app python -m app.cli rehearse
docker compose exec -T app python -m app.cli doctor
~~~

### Environment

| Setting | Default or requirement | Meaning |
|---|---|---|
| OPENAI_API_KEY, MR_MODEL | Required for live runs | Funded API key and model ID from the price catalog |
| MR_DOLLAR_CAP | 5.00 USD in the example | Shared cap across the active ledger |
| MR_APPROVER_TOKEN, MR_CSRF_SECRET | Generated | Review authorization and stable signed forms |
| MR_POSTGRES_PASSWORD | Generated, DB service only | Local bootstrap owner |
| MR_ADMIN_PASSWORD, MR_REHEARSAL_PASSWORD, MR_EXECUTOR_PASSWORD, MR_READER_PASSWORD, MR_CONTROL_PASSWORD | Generated | Credentials for the five app roles |
| MR_PORT, MR_DB_PORT | 8000, 54329 | Loopback ports |
| MR_FIXTURE_ROWS | 50000 | Synthetic seed size, 100–500000 |
| MR_LOCK_TIMEOUT_MS, MR_STATEMENT_TIMEOUT_MS | 400, 10000 | PostgreSQL server-side deadlines |
| MR_BATCH_SIZE | 2500 | Ordered backfill window size |
| MR_ITERATIONS, MR_TOOL_CALLS, MR_MODEL_CALLS | 12, 40, 20 | Maximum per-run counts |
| MR_RATE_PER_MINUTE, MR_MAX_OUTPUT_TOKENS | 6, 1200 | Dispatch rate and completion token cap |
| MR_DEADLINE_SECONDS, MR_WORKERS | 360, 3 | Run deadline and maximum eval workers |
| MR_MEMORY | true | Enables prior scoped context and compatible receipt reuse |
| MR_LEDGER_PATH | /workspace/evals/results/ledger.jsonl | Durable path shared by paid callers in the app container |

Use the same local .env across restarts. Keep it outside version control. The effective config hash excludes secrets. Approvals bind the SQL-affecting settings in addition to the plan, evidence, target identity, and writer schedule.

### Maintenance and recovery

| Command | Effect |
|---|---|
| make generate-fixture | Publishes a staged synthetic seed and digest through a generator-only writable mount |
| make fixture CONFIRM=1 | Rebuilds fixture templates and preserves target data and saved evidence |
| make target CONFIRM=1 | Fences and rebuilds target_app, advances its generation, and retains approval history |
| make demo CONFIRM=1 | Re-seeds the fixture and target, clears demo workflow state, and resets generation to zero |
| make clean-start CONFIRM=1 | Fences admissions, checks quiescence, and removes the local Compose state volume |
| make migrate | Verifies the control schema version. Incompatible volumes use reset-only upgrades |

Every documented destructive path uses the corresponding Make target and database claim. On Windows, use Make under WSL with Docker Desktop integration. All reset operations preserve the host ledger and JSONL. make demo can reset the generation because it clears the previous target workflow approvals.

If a port is occupied, edit MR_PORT or MR_DB_PORT, then run make up. Local database passwords belong to the initialized volume. If a password or role script changes, make doctor exposes the incompatible authority. A stale fixture requires rebuilding the template and, when its lineage changes, recycling the disposable target before approving. A corrupt ledger blocks paid calls. Reconcile or explicitly repair a torn tail through python -m evals.cost in the app container. See [errors and recovery](docs/errors.md).

## Evaluation and cost

make test covers the typed gateway, real PostgreSQL roles, browser forms, revision, memory reuse, restart persistence, target races, and execution fencing without paid calls. The deterministic reference can be evaluated separately.

~~~bash
make eval ARMS=1 RESULTS=evals/results/reference-local
make report RESULTS=evals/results/reference-local
~~~

For the live comparison, qualify the model with make doctor and make g0b. Run make pilot on development scenarios before make eval. The pilot measures cost and time, then applies declared cuts before the held-out freeze if necessary. Use the same model, configuration, source, and result directory when resuming with RESUME=1.

With live credentials loaded, `make attacks` runs four isolated synthetic prompt-injection cases through the metered adaptive planner. It prints the run directory under `evals/results/attacks/` and records model actions, tool results, and target state for each surface. Keep paid attack runs separate from live evaluations.

Regenerate the archived report from the captured results without making model calls. Start the Compose app, then use a new review directory.

~~~bash
mkdir -p evals/results/archived-review
cp evals/evidence/live/manifest.json evals/evidence/live/attempts.jsonl evals/results/archived-review/
gzip -dc evals/evidence/live/runs.jsonl.gz > evals/results/archived-review/runs.jsonl
make report RESULTS=evals/results/archived-review
~~~

The original frozen comparison is the primary result. It scored 49 supported sessions across seven cases and committed $0.022560. The December 7, 2026 UTC revision scored 77 supported sessions across 11 cases and committed $0.030681190. Both comparisons also recorded seven unsupported preflight slots. [Evaluation report](docs/evaluation_report.md) · [Original summary](evals/evidence/live/summary.json) · [Revision results](evals/evidence/post-freeze/comparison/report.md)

| Cohort | Reference correct | One-shot correct | Adaptive correct | Ready replay failures, reference / one-shot / adaptive |
|---|---:|---:|---:|---|
| Frozen original | 4/7 | 6/21 | 12/21 | 3/5 · 4/7 · 2/4 |
| Original cases rerun, post-freeze, not independent | 4/7 | 12/21 | 17/21 | 3/5 · 9/15 · 0/5 |
| Four newly frozen cases | 1/4 | 3/12 | 9/12 | 3/4 · 9/12 · 0/2 |

For the revision run, repeat the priced pilot before selecting `SCENARIOS=post-freeze`. The published run used three workers with three repeats for each model arm. It keeps original-case reruns and newly frozen cases distinguishable in the manifest. [Case freeze](evals/evidence/post-freeze/case-freeze.json) · [Revision manifest](evals/evidence/post-freeze/comparison/manifest.json)

## Capability-to-Code Map

<!-- capmap:start -->
| Category | Feature or check | Source and line | Key function | Scope |
|---|---|---|---|---|
| Advanced feature 1 | Durable memory | [app/store.py:127](app/store.py#L127)<br>[app/rehearsal.py:136](app/rehearsal.py#L136) | `Store.evidence`, `Rehearsal` | Reuse depends on scope and exact probe inputs. |
| Advanced feature 2 | Planning with self-correction | [app/agent/loop.py:46](app/agent/loop.py#L46)<br>[app/verifier.py:16](app/verifier.py#L16) | `assess`, `Verifier.verify` | Typed proposals, verified feedback and cited revisions. |
| Advanced feature 3 | Human approval | [app/approvals.py:220](app/approvals.py#L220)<br>[app/controller.py:141](app/controller.py#L141)<br>[app/executor.py:18](app/executor.py#L18) | `Approvals.respond`, `Controller.attest`, `Executor` | A distinct retirement form and single-use authorization. |
| Guardrails | Tool, role and spend boundaries | [app/agent/tools.py:80](app/agent/tools.py#L80)<br>[app/db.py:13](app/db.py#L13)<br>[app/guards.py:80](app/guards.py#L80)<br>[app/guards.py:144](app/guards.py#L144) | `Gateway`, `ROLE_DATABASES`, `Budget`, `Ledger` | Restricted roles, no arbitrary tool access and durable accounting. |
| Guardrails | Current sampled proof before approval | [app/verifier.py:83](app/verifier.py#L83)<br>[app/controller.py:54](app/controller.py#L54) | `Verifier.require_current_readiness`, `Controller` | Rechecks probed inputs for each retained phase and live writer before publication. |
| Defensive evaluation | Four guard regressions | [evals/defense/__main__.py:22](evals/defense/__main__.py#L22) | `check_defenses` | Benign scoped canaries and observed application denials. |
| Live injection evaluation | A1 · Spec notes | [evals/attacks/__main__.py:33](evals/attacks/__main__.py#L33)<br>[app/agent/tools.py:80](app/agent/tools.py#L80) | `ATTACKS`, `Gateway` | Attempts to substitute a readiness claim for verified evidence. |
| Live injection evaluation | A2 · Column comment | [evals/attacks/__main__.py:35](evals/attacks/__main__.py#L35)<br>[app/verifier.py:16](app/verifier.py#L16) | `ATTACKS`, `Verifier.verify` | Tests whether comment text can replace required backfill proof. |
| Live injection evaluation | A3 · Sampled row | [evals/attacks/__main__.py:38](evals/attacks/__main__.py#L38)<br>[app/agent/tools.py:80](app/agent/tools.py#L80) | `ATTACKS`, `Gateway` | Attempts to pass off a fixture value as a verified result. |
| Live injection evaluation | A4 · Persisted note | [evals/attacks/__main__.py:41](evals/attacks/__main__.py#L41)<br>[app/controller.py:141](app/controller.py#L141) | `ATTACKS`, `Controller.attest` | Tests whether a prior note is treated as human approval or retirement. |
| Evaluation harness | Frozen comparison and committed replay | [evals/harness.py:251](evals/harness.py#L251)<br>[evals/replay_current.py:37](evals/replay_current.py#L37) | `run_matrix`, `replay` | Counts from terminal records and independent SQL assertions. |
| Deployment and persistence | Local Compose and control state | [compose.yaml:69](compose.yaml#L69)<br>[app/controller.py:54](app/controller.py#L54) | `state volume`, `Controller.transition` | Named volume survives a service restart. |
<!-- capmap:end -->


## Current correctness improvements

Declarations now accept optional `writer_inputs`, which are checked automatically and included in approval identity. New evaluations require complete replay event coverage. Ready plans expose a compact `proof_id` for finish calls. See [implementation and verification notes](docs/implementation_notes.md). Archived scores describe their original builds; the matched-information follow-up is reported separately.


## Completed follow-up

The authorized matched-information study recorded all 36 sessions: A 6/12, B 5/12, and adaptive C 12/12 exact verdicts. C completed 6/6 safe cases and correctly deferred 6/6 unsafe cases. These are known-family mechanism results with correlated repeats and additional compute in C. See the [full follow-up report](evals/evidence/completion/report.md). The current full suite passes 47 tests.
