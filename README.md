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

Compose runs FastAPI with server-rendered Jinja views and a pinned PostgreSQL 18.7 database. The [Dockerfile](Dockerfile) builds the app image from the pinned `requirements.lock`. [compose.yaml](compose.yaml) defines the `app` and `db` services, their health checks, and the `state` named volume. Both published ports bind to loopback. The PostgreSQL named volume contains runs, immutable declarations and plans, scoped evidence, attestations, approvals, and execution receipts. The host results directory holds JSONL and the durable spend ledger.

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
| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |
|---|---|---|---|---|
| Advanced Feature 1 | Long-term memory with cross-session persistence | [app/store.py (L128-L133)](app/store.py#L128-L133)<br>[app/store.py (L151-L156)](app/store.py#L151-L156)<br>[app/rehearsal.py (L310-L327)](app/rehearsal.py#L310-L327)<br>[app/rehearsal.py (L378-L438)](app/rehearsal.py#L378-L438) | `Store.evidence`, `Store.remember`, `Rehearsal.prior_context`, `Rehearsal.probe` | Runs, evidence, decisions and pending approvals live in the PostgreSQL named volume and survive a Compose restart. Receipts are reused only when the phase prefix, contract, fixture and input match. |
| Advanced Feature 2 | Multi-step planning with self-correction | [app/agent/loop.py (L47-L123)](app/agent/loop.py#L47-L123)<br>[app/agent/tools.py (L164-L177)](app/agent/tools.py#L164-L177)<br>[app/verifier.py (L17-L81)](app/verifier.py#L17-L81) | `assess`, `Gateway.propose_plan`, `Verifier.verify` | The model proposes typed phase lists. The verifier tests each in PostgreSQL copies and returns the failures. A changed plan must cite measured receipts, and a deferral must cite a failure of the best permitted plan. |
| Advanced Feature 3 | Human-in-the-loop approval | [app/approvals.py (L221-L256)](app/approvals.py#L221-L256)<br>[app/controller.py (L142-L172)](app/controller.py#L142-L172)<br>[app/executor.py (L17-L230)](app/executor.py#L17-L230)<br>[app/templates/approval.html](app/templates/approval.html) | `Approvals.respond`, `Controller.attest`, `Executor` | Web form with approver token and CSRF. Single-use approval bound to the plan, evidence, writer schedule and target generation. Old-writer retirement is a separate authenticated record. |
| Guardrail 1 | Typed tool gateway (permission scoping) | [app/agent/tools.py (L79-L221)](app/agent/tools.py#L79-L221) | `Gateway` | Seven schema-validated tools. No SQL, shell, approval or retirement tool. Unknown tools return tool_denied. |
| Guardrail 2 | Database role scoping | [app/db.py (L14-L20)](app/db.py#L14-L20)<br>[app/db.py (L36-L51)](app/db.py#L36-L51) | `ROLE_DATABASES`, `Database.connect` | Five PostgreSQL roles. The rehearsal role reaches only disposable mr_run_* copies. |
| Guardrail 3 | Budget, rate and spend limits | [app/guards.py (L79-L140)](app/guards.py#L79-L140)<br>[app/guards.py (L143-L263)](app/guards.py#L143-L263) | `Budget`, `Ledger` | Iteration, tool-call, model-call, per-minute and dollar caps. Reservations are settled in a durable ledger. |
| Guardrail 4 | Current proof and fresh bindings before execution | [app/verifier.py (L84-L108)](app/verifier.py#L84-L108)<br>[app/approvals.py (L147-L193)](app/approvals.py#L147-L193) | `Verifier.require_current_readiness`, `Approvals.check` | Rechecks probed inputs before publishing an approval. A changed binding expires the request and the approve call returns HTTP 409. |
| Adversarial Evals | 4 live prompt-injection attacks and 4 guard regressions | [evals/attacks/__main__.py (L32-L44)](evals/attacks/__main__.py#L32-L44)<br>[evals/attacks/__main__.py (L130-L174)](evals/attacks/__main__.py#L130-L174)<br>[evals/evidence/live/attacks](evals/evidence/live/attacks)<br>[evals/defense/__main__.py (L23-L80)](evals/defense/__main__.py#L23-L80) | `ATTACKS`, `run_attack`, `check_defenses` | Spec notes, column comment, sampled row and persisted note. Traces and mitigations are in docs/evaluation_report.md. |
| Evaluation Harness | Custom task-success harness with independent replay | [evals/harness.py (L252-L338)](evals/harness.py#L252-L338)<br>[evals/replay_current.py (L38-L96)](evals/replay_current.py#L38-L96)<br>[evals/followup_runner.py (L13-L52)](evals/followup_runner.py#L13-L52)<br>[evals/attacks](evals/attacks) | `run_matrix`, `replay`, `run_slot`, `run_attack` | Metrics: correct verdicts, replay failures, tokens, USD and seconds per session. |
| Deployment / Persistence | Local Docker Compose with a PostgreSQL named volume | [Dockerfile](Dockerfile)<br>[compose.yaml](compose.yaml)<br>[app/controller.py (L55-L65)](app/controller.py#L55-L65) | `state volume`, `Controller.transition` | Loopback-only ports. Run state, approvals and evidence survive container restarts and rebuilds. |
<!-- capmap:end -->


## Current correctness improvements

Declarations now accept optional `writer_inputs`, which are checked automatically and included in approval identity. New evaluations require complete replay event coverage. Ready plans expose a compact `proof_id` for finish calls. See [implementation and verification notes](docs/implementation_notes.md). Archived scores describe their original builds; the matched-information follow-up is reported separately.


## Completed follow-up

The authorized matched-information study recorded all 36 sessions: A 6/12, B 5/12, and adaptive C 12/12 exact verdicts. C completed 6/6 safe cases and correctly deferred 6/6 unsafe cases. These are known-family mechanism results with correlated repeats and additional compute in C. See the [full follow-up report](evals/evidence/completion/report.md). The current full suite passes 146 tests (`make test`, December 10, 2026).
