"""Durable workflow transitions and the single interactive worker."""

from contextlib import suppress
import threading

import psycopg

from .agent.loop import assess
from .approvals import Approvals, READY, attestation_key
from .errors import Problem, log_event, unavailable
from .executor import Executor
from .guards import Budget
from .identity import new_id, utcnow
from .rehearsal import CopyRegistry, Rehearsal
from .spec import Spec, parse_spec
from .store import ACTIVE, conflict
from .verifier import Verifier
from evals.baselines import complete_result, reference

HALTS = (
    "config_missing", "budget_exhausted", "deadline_exceeded", "model_auth_failed",
    "model_not_found", "model_quota_exhausted", "model_context_too_long",
    "model_unavailable", "model_error", "model_refused", "cap_reached", "bound_breached",
    "ledger_corrupt", "ledger_unavailable", "dependency_unavailable", "fixture_template_stale",
    "role_mismatch", "target_busy", "target_drift", "approval_ineligible", "failed",
)
EXECUTION_STATES = ("done", "failed", "verification_failed", "blocked")
TRANSITIONS = {
    ("queued", "start"): "running",
    ("running", "approve_request"): "awaiting_approval",
    ("running", "finish"): "completed",
    ("awaiting_approval", "replace"): "revalidating",
    ("awaiting_approval", "consume"): "executing",
    ("awaiting_approval", "reject"): "rejected",
    ("revalidating", "start"): "running",
    **{(state, "restart"): "interrupted" for state in ACTIVE},
    **{("running", halt): halt for halt in HALTS},
    **{("executing", f"execution_{state}"): state for state in EXECUTION_STATES},
    **{(state, "edit"): "queued" for state in (
        "awaiting_approval", "completed", "rejected", "interrupted", *EXECUTION_STATES, *HALTS)},
}


class Controller:
    def __init__(self, store, target_id="target_app", *, adapter=None):
        self.store = store
        self.settings = store.db.settings
        self.target_id = target_id
        self.adapter = adapter
        self.approvals = Approvals(store, self.transition, self.revalidate)
        self.executor = Executor(store, self.transition, target_id)
        self.pending = threading.Event()

    # CAP:workflow
    def transition(self, conn, run, event):
        next_state = TRANSITIONS.get((run["state"], event))
        if next_state is None:
            raise conflict("invalid_transition", f"{event} is unavailable while the run is {run['state']}.")
        changed = conn.execute("""
            UPDATE runs SET state=%s,updated_at=now()
              WHERE id=%s AND state=%s AND revision=%s
            """, (next_state, run["id"], run["state"], run["revision"])).rowcount
        if changed != 1:
            raise conflict("invalid_transition", "A newer revision owns the run.")
        return next_state

    def start(self, source, *, mode="live", scope="interactive"):
        spec = parse_spec(source)
        unsupported = spec.unsupported()
        if mode == "live" and not unsupported and self.adapter is None:
            self.settings.require_live()
        with self.store.connect() as conn:
            if not unsupported:
                self.store.writable_target(conn, self.target_id)
                self.require_slot(conn)
            run_id = new_id("run")
            result = {"verdict": "unsupported", "unsupported": unsupported} if unsupported else {}
            conn.execute("""
                INSERT INTO runs(id,target_id,scope,mode,state,verdict,result,config_hash)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """, (run_id, self.target_id, scope, mode, "completed" if unsupported else "queued",
                      result.get("verdict"), self.store.json(result), self.settings.fingerprint))
            self.store.revision(conn, run_id, 1, spec, source)
            self.store.event(conn, run_id, "unsupported_preflight" if unsupported else "run_queued", mode=mode)
        self.pending.set()
        return run_id

    def require_slot(self, conn, skip=None):
        if self.target_id == "target_app":
            allowed = conn.execute("SELECT pg_try_advisory_xact_lock_shared(31049,2) AS ok").fetchone()["ok"]
            if not allowed:
                raise conflict("work_busy", "An isolated evaluation or defense check is active.")
        if conn.execute("""
            SELECT 1 FROM runs WHERE target_id=%s AND state=ANY(%s)
            AND id IS DISTINCT FROM %s LIMIT 1
            """, (self.target_id, list(ACTIVE), skip)).fetchone():
            raise conflict("work_busy", "Another rehearsal is active.")
 
    def revise(self, conn, run, spec, source, event, *, parent=None):
        self.transition(conn, run, event)
        version = run["revision"] + 1
        self.store.revision(conn, run["id"], version, spec, source)
        conn.execute("""
            UPDATE runs SET revision=%s,verdict=NULL,progress=%s,config_hash=%s WHERE id=%s
            """, (version, self.store.json({"replacement_of": parent}), self.settings.fingerprint, run["id"]))
        self.store.event(conn, run["id"], "revalidation_queued" if event == "replace" else "declaration_changed",
                         revision=version, approval_id=parent)
        self.pending.set()

    def revalidate(self, conn, run, parent_id):
        self.revise(conn, run, Spec.model_validate(run["declaration"]), run["specification"],
                    "replace", parent=parent_id)

    def edit(self, run_id, source):
        spec = parse_spec(source)
        reasons = spec.unsupported()
        if reasons:
            raise Problem("unsupported_spec", "The revised declaration is outside the catalog.", status=422,
                          context={"fields": reasons})
        with self.store.connect() as conn:
            target = self.store.writable_target(conn, self.target_id)
            run = self.store.run(conn, run_id, lock=True)
            if run["target_id"] != target["id"]:
                raise Problem("not_found", "Run was not found.", status=404)
            if run["mode"] == "live" and self.adapter is None:
                self.settings.require_live()
            self.require_slot(conn, skip=run["id"])
            parent = conn.execute("""
                SELECT * FROM approvals WHERE run_id=%s AND revision=%s AND state='pending'
                """, (run_id, run["revision"])).fetchone()
            changed = {}
            if parent:
                fields = {"spec": spec.spec_hash, "contract_v1": spec.contract_hash("v1"),
                          "contract_v2": spec.contract_hash("v2"), "revision": run["revision"] + 1}
                changed = self.approvals.changed(parent["intent"]["binding"], fields)
                conn.execute("UPDATE approvals SET state='stale',receipt=%s WHERE id=%s",
                             (self.store.json({"changed": changed}), parent["id"]))
                self.store.event(conn, run_id, "approval_stale", approval_id=parent["id"], changes=changed)
            self.revise(conn, run, spec, source, "edit", parent=parent["id"] if parent else None)

    # CAP:attestation
    def attest(self, reviewer, written_since, *, revoke=None):
        with self.store.connect() as conn:
            target = self.store.writable_target(conn, self.target_id)
            latest = self.store.latest_attestation(conn, self.target_id)
            if revoke:
                if not latest or latest["id"] != revoke or latest["action"] != "retire":
                    raise conflict("attestation_superseded", "This retirement is no longer active.")
                written_since = latest["writer_since"]
            elif latest and latest["action"] == "retire":
                raise conflict("attestation_exists", "An active retirement is already recorded.")
            if written_since is None or written_since.tzinfo is None or written_since > utcnow():
                raise Problem("invalid_attestation", "Enter a valid since-time with a time zone.", status=422)
            identifier = new_id("att")
            conn.execute("""
                INSERT INTO attestations(id,target_id,writer,action,writer_since,reviewer,previous_id,prefix)
                VALUES(%s,%s,'v1',%s,%s,%s,%s,%s)
                """, (identifier, self.target_id, "revoke" if revoke else "retire", written_since,
                      self.store.redact(reviewer), latest["id"] if latest else None, self.store.json(target["prefix"])))
            attestation_digest = attestation_key(self.store.attestations(conn, self.target_id))
            pending = conn.execute("""
                SELECT a.* FROM approvals a JOIN runs r ON a.run_id=r.id
                WHERE r.target_id=%s AND a.state='pending' ORDER BY a.created_at FOR UPDATE OF a
                """, (self.target_id,)).fetchall()
            for approval in pending:
                run = self.store.run(conn, approval["run_id"], lock=True)
                differences = self.approvals.changed(approval["intent"]["binding"], {"attestations": attestation_digest})
                if differences:
                    self.approvals.expire(conn, approval, run, differences)
            self.store.event(conn, None, "retirement_revoked" if revoke else "writer_retired",
                             attestation_id=identifier, target_id=self.target_id, reviewer=reviewer)
        return identifier

    def active_target(self, conn, run, target):
        latest = self.store.latest_attestation(conn, target["id"])
        retired = bool(latest and latest["action"] == "retire")
        return {
            "generation": target["generation"], "prefix": target["prefix"],
            "attestations": self.store.attestations(conn, target["id"]),
            "retired": retired, "historic_prefix": [p for p in target["prefix"] if retired and p in latest["prefix"]],
            "attestation_id": latest["id"] if retired else None,
        }

    def claim_next(self):
        with self.store.connect() as conn:
            target = self.store.target(conn, self.target_id, lock=True)
            if target["state"] in {"executing", "resetting"}:
                return None, None
            row = conn.execute("""
                SELECT id FROM runs WHERE target_id=%s AND state IN ('queued','revalidating')
                ORDER BY updated_at LIMIT 1
                """, (self.target_id,)).fetchone()
            if not row:
                return None, None
            run = self.store.run(conn, row["id"], lock=True)
            self.transition(conn, run, "start")
            self.store.event(conn, run["id"], "rehearsal_started", revision=run["revision"])
            return run, self.active_target(conn, run, target)

    def publish_result(self, run, context, result):
        with self.store.connect() as conn:
            target = self.store.target(conn, self.target_id, lock=True)
            current = self.store.run(conn, run["id"], lock=True)
            if current["revision"] != run["revision"] or current["state"] != "running":
                return
            active = self.active_target(conn, current, target)
            parent = run["progress"].get("replacement_of")
            if active != context and not result.get("failure"):
                # Reserve a fresh declaration/version and retry the rehearsal against current inputs.
                current = {**current, "state": self.transition(conn, current, "finish")}
                self.revise(conn, current, Spec.model_validate(current["declaration"]),
                            current["specification"], "edit", parent=parent)
                return

            verdict = result["verdict"]
            approval = None
            failure = result.get("failure")
            if verdict in READY and not failure:
                try:
                    if target["state"] != "ready":
                        raise conflict("target_busy", f"Target is {target['state']}.", "Check the target status.")
                    observed = self.store.db.target_fingerprint(target["id"])
                    approval = self.approvals.create(conn, current, target, active["attestations"], result, observed, parent)
                    if not approval:
                        result["already_applied"] = True
                except (psycopg.Error, Problem) as exc:
                    failure = (exc if isinstance(exc, Problem) else unavailable()).envelope()
                    result["failure"] = failure
            if failure:
                event = failure["code"] if failure["code"] in HALTS else "failed"
            else:
                event = "approve_request" if approval else "finish"
            self.transition(conn, current, event)
            conn.execute("UPDATE runs SET result=%s,verdict=%s WHERE id=%s",
                         (self.store.json(result), verdict, current["id"]))
            self.store.event(conn, current["id"], "rehearsal_finished", revision=current["revision"],
                             verdict=verdict, approval_id=approval, failure=failure)

    def perform_next(self):
        with self.store.job_lease(interactive=self.target_id == "target_app") as lease:
            run, context = self.claim_next()
            if not run:
                return False
            budget = Budget(self.settings, notify=lambda p: self.store.progress(run["id"], run["revision"], p))
            spec = Spec.model_validate(run["declaration"])

            def publish(plan):
                self.store.save_plan(run["id"], run["revision"], plan)

            def trace(event, **details):
                with self.store.connect() as conn:
                    self.store.event(conn, run["id"], event, **details)

            try:
                engine = Rehearsal(
                    self.store, lease, run["scope"], spec, run_id=run["id"],
                    memory=self.settings.memory, retired=context["retired"],
                    historic_prefix=context["historic_prefix"], check_deadline=budget.deadline,
                )
                with engine:
                    if run["mode"] == "local":
                        assessment = reference(engine, publish)
                    else:
                        attestations = (context["attestation_id"],) if context["attestation_id"] else ()
                        assessment = assess(engine, budget, adapter=self.adapter, attestations=attestations,
                                            publish=publish, trace=trace)
                    Verifier(engine).require_current_readiness(assessment)
                    result = complete_result(engine, assessment)
            except (Problem, psycopg.Error) as exc:
                result = {
                    "verdict": "assessment_failed",
                    "failure": (exc if isinstance(exc, Problem) else unavailable()).envelope(),
                }
            self.publish_result(run, context, result)
            return True

    def recover(self):
        self.executor.recover()
        with self.store.connect() as conn:
            self.store.target(conn, self.target_id, lock=True)
            unfinished = conn.execute("""
                SELECT id FROM runs WHERE target_id=%s AND state=ANY(%s)
                """, (self.target_id, list(ACTIVE))).fetchall()
            for row in unfinished:
                run = self.store.run(conn, row["id"], lock=True)
                self.transition(conn, run, "restart")
                self.store.event(conn, run["id"], "rehearsal_interrupted", revision=run["revision"])
            pending = conn.execute("""
                SELECT a.id FROM approvals a JOIN runs r ON a.run_id=r.id
                WHERE a.state='pending' AND r.target_id=%s ORDER BY a.created_at LIMIT 100
                """, (self.target_id,)).fetchall()
        CopyRegistry.sweep(self.store)
        for approval in pending:
            with suppress(Problem, psycopg.Error):
                self.approvals.view(approval["id"])

    def work(self, stop):
        try:
            with self.store.exclusive(10 if self.target_id == "target_app" else 11):
                self.recover()
                while not stop.is_set():
                    try:
                        if self.executor.perform_next() or self.perform_next():
                            continue
                    except Problem as exc:
                        if exc.code not in {"work_busy", "target_busy"}:
                            log_event(self.store.redact, "worker_failure", **exc.envelope())
                    except psycopg.Error:
                        log_event(self.store.redact, "worker_failure", **unavailable().envelope())
                    self.pending.wait(1.0)
                    self.pending.clear()
        except (psycopg.Error, Problem):
            log_event(self.store.redact, "worker_unavailable")

