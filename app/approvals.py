"""Version-bound approval and single-use admission to a disposable target."""

from dataclasses import dataclass

import psycopg

from . import catalog
from .config import EVIDENCE_SCHEMA_VERSION, EXECUTION_VERSION, READINESS_PROOF_VERSION, TOOL_SEMANTICS_VERSION
from .errors import Problem
from .fixture import fixture_hash
from .identity import digest, new_id
from .spec import Spec

READY = {"interim_only", "finalize_ready"}

LABELS = {
    "target_generation": "target generation", "target_fingerprint": "target schema fingerprint",
    "fixture": "fixture", "spec": "migration spec", "contract_v1": "v1 contract",
    "contract_v2": "v2 contract", "attestations": "writer attestations",
    "revision": "declaration revision", "plan": "verified plan", "evidence": "evidence set",
    "settings": "execution settings", "prefix": "target operation prefix",
    "semantics": "execution semantics", "target": "target",
}


def attestation_key(attestations):
    return digest(attestations)


def approved_plan(result):
    plans = result.get("plans", [])
    return plans[-1] if plans and plans[-1]["ready"] and result.get("verdict") in READY else None


def binding_fields(run, target, observed, attestations, result, settings, fixture):
    spec = Spec.model_validate(run["declaration"])
    plan = approved_plan(result)
    return {
        "target": target["id"], "target_generation": target["generation"],
        "target_fingerprint": observed, "fixture": fixture, "revision": run["revision"],
        "spec": spec.spec_hash, "contract_v1": spec.contract_hash("v1"), "contract_v2": spec.contract_hash("v2"),
        "plan": digest(plan), "evidence": digest([row for row in result.get("evidence", []) if row["validity"] == "valid"]),
        "attestations": attestation_key(attestations), "settings": settings.execution_settings(),
        "prefix": target["prefix"],
        "semantics": [result.get("engine"), EVIDENCE_SCHEMA_VERSION, TOOL_SEMANTICS_VERSION,
                      EXECUTION_VERSION, READINESS_PROOF_VERSION],
    }


def authority(intent):
    return {key: value for key, value in intent.items() if key != "snapshot"}


def make_intent(run, target, attestations, result, settings, observed):
    plan = approved_plan(result)
    if not plan:
        raise Problem("approval_ineligible", "This revision has no verified plan.", status=409)
    ops = plan["ops"]
    prefix = target["prefix"]
    spec = Spec.model_validate(run["declaration"])
    if target["fixture_hash"] != result["fixture"]:
        raise Problem("target_drift", "The target and the rehearsal template have different fixture lineages.",
                      "Run make target CONFIRM=1 before requesting a new approval.", status=409)
    fingerprints = plan["history"]["fingerprints"]
    start = prefix[-1] if prefix else "P0"
    if (prefix != ops[:len(prefix)] or (prefix and target["transform"] != spec.transform)
            or observed != target["fingerprint"] or fingerprints.get(start) != observed):
        raise Problem("target_drift", "The recorded target prefix cannot be matched to the rehearsed plan.",
                      "Check the confirmed operation history or run make target CONFIRM=1.", status=409)
    delta = ops[len(prefix):]
    resweep = not delta and plan["verdict"] == "interim_only" and start == "P2b"
    if resweep:
        delta = ["P2b"]
    if not delta:
        return None
    operations = []
    for index, phase in enumerate(ops):
        previous = ops[index - 1] if index else "P0"
        action = "will run" if index >= len(prefix) else "already applied"
        if resweep and phase == "P2b":
            action = "will re-sweep NULLs"
        operations.append({
            "phase": phase, "title": catalog.PHASE_TITLES[phase], "action": action,
            "sql": catalog.rendered_sql(phase, spec.transform),
            "pre": fingerprints[phase] if resweep and phase == "P2b" else fingerprints[previous],
            "post": fingerprints[phase], "batch_size": settings.batch_size if phase in catalog.DATA_PHASES else None,
            "rows": settings.fixture_rows if phase in catalog.DATA_PHASES else None,
        })
    return {
        "binding": binding_fields(run, target, observed, attestations, result, settings, result["fixture"]),
        "verdict": plan["verdict"], "version": plan["version"], "ops": operations, "delta": delta,
        "spec": spec.model_dump(exclude={"notes"}), "attestations": attestations,
        "snapshot": result,
    }


@dataclass(frozen=True)
class Eligibility:
    state: str
    problem: Problem | None = None
    changed: dict | None = None


class Approvals:
    def __init__(self, store, transition, revalidate):
        self.store = store
        self.transition = transition
        self.revalidate = revalidate

    def create(self, conn, run, target, attestations, result, observed, parent_id=None):
        intent = make_intent(run, target, attestations, result, self.store.db.settings, observed)
        if intent is None:
            return None
        intent = self.store.redact(intent)
        approval_id = new_id("apr")
        conn.execute("""
            INSERT INTO approvals(id,run_id,revision,state,binding,intent,parent_id)
            VALUES (%s,%s,%s,'pending',%s,%s,%s)
            """, (approval_id, run["id"], run["revision"], digest(authority(intent)), self.store.json(intent), parent_id))
        self.store.event(conn, run["id"], "approval_requested", approval_id=approval_id, replaces=parent_id)
        return approval_id

    def locked(self, conn, approval_id):
        ids = conn.execute("""
            SELECT a.run_id,r.target_id FROM approvals a JOIN runs r ON a.run_id=r.id WHERE a.id=%s
            """, (approval_id,)).fetchone()
        if ids is None:
            raise Problem("not_found", "Approval was not found.", status=404)
        target = self.store.target(conn, ids["target_id"], lock=True)
        approval = conn.execute("SELECT * FROM approvals WHERE id=%s FOR UPDATE", (approval_id,)).fetchone()
        if not approval:
            raise Problem("not_found", "Approval was not found.", status=404)
        run = self.store.run(conn, approval["run_id"], lock=True)
        return approval, run, target

    def changed(self, old, current):
        output = {}
        for field, value in current.items():
            if old.get(field) != value:
                def show(v):
                    if isinstance(v, str) and len(v) > 16:
                        return v[:12]
                    return v
                output[field] = {"name": LABELS[field], "old": show(old.get(field)), "new": show(value)}
        return output

    def check(self, conn, approval, run, target):
        state = approval["state"]
        if state != "pending":
            code = "approval_stale" if state == "stale" else ("approval_consumed" if state == "consumed" else "approval_ineligible")
            return Eligibility(state, Problem(code, f"Approval is {state}.", status=409))
        old = approval["intent"]["binding"]
        attestations = self.store.attestations(conn, target["id"])
        spec = Spec.model_validate(run["declaration"])
        partial = {
            "target_generation": target["generation"], "prefix": target["prefix"],
            "spec": spec.spec_hash, "contract_v1": spec.contract_hash("v1"), "contract_v2": spec.contract_hash("v2"),
            "attestations": attestation_key(attestations), "revision": run["revision"],
            "settings": self.store.db.settings.execution_settings(),
        }
        differences = self.changed(old, partial)
        if differences:
            return Eligibility("stale", changed=differences)
        try:
            expected_fixture = fixture_hash(self.store.db.settings.fixture_rows)
        except Problem:
            return Eligibility("pending", Problem("recheck_unavailable", "The configured fixture seed cannot be verified.",
                                                   "Check make doctor and reload this approval.", status=503))
        if differences := self.changed(old, {"fixture": expected_fixture}):
            return Eligibility("stale", changed=differences)
        if target["state"] != "ready":
            msg = f"Target is {target['state']}."
            if target["execution_id"]:
                msg += f" Execution {target['execution_id']} owns the target."
            return Eligibility("pending", Problem("target_busy", msg, "Wait for the current target activity.", status=409))
        try:
            _, fixture, version = self.store.db.template()
            observed = self.store.db.target_fingerprint(target["id"])
        except (psycopg.Error, Problem):
            return Eligibility("pending", Problem(
                "recheck_unavailable", "Could not confirm current target or fixture evidence.",
                "Check make doctor and reload this approval.", status=503, retryable=True,
            ))
        current = binding_fields(run, target, observed, attestations, run["result"], self.store.db.settings, fixture)
        current["semantics"][0] = version
        if differences := self.changed(old, current):
            return Eligibility("stale", changed=differences)
        if (run["state"] != "awaiting_approval" or not approved_plan(run["result"])
                or observed != target["fingerprint"] or fixture != target["fixture_hash"]
                or digest(authority(approval["intent"])) != approval["binding"]):
            return Eligibility("pending", Problem("approval_ineligible", "Verified execution intent is unavailable.",
                                                   "Start a new rehearsal for the current target.", status=409))
        return Eligibility("eligible")

    def expire(self, conn, approval, run, changed):
        if approval["state"] != "pending":
            return
        receipt = {"changed": changed}
        conn.execute("UPDATE approvals SET state='stale', receipt=%s WHERE id=%s",
                     (self.store.json(receipt), approval["id"]))
        self.store.event(conn, run["id"], "approval_stale", approval_id=approval["id"], changes=changed)
        if approval["revision"] == run["revision"] and run["state"] == "awaiting_approval":
            self.revalidate(conn, run, approval["id"])

    def view(self, approval_id):
        with self.store.connect() as conn:
            approval, run, target = self.locked(conn, approval_id)
            eligibility = self.check(conn, approval, run, target)
            if eligibility.changed:
                self.expire(conn, approval, run, eligibility.changed)
                approval["state"] = "stale"
                approval["receipt"] = {"changed": eligibility.changed}
            successor = conn.execute("SELECT id FROM approvals WHERE parent_id=%s", (approval_id,)).fetchone()
            execution = conn.execute("""
                SELECT id,state,progress,receipts FROM executions WHERE approval_id=%s
                """, (approval_id,)).fetchone()
            return {"approval": approval, "run": run, "eligibility": eligibility,
                    "successor": successor, "execution": execution}

    # CAP:approval
    def respond(self, approval_id, reviewer, *, reject_reason=None):
        problem = None
        execution_id = None
        with self.store.connect() as conn:
            approval, run, target = self.locked(conn, approval_id)
            decision = self.check(conn, approval, run, target)
            if decision.changed:
                self.expire(conn, approval, run, decision.changed)
                problem = Problem("approval_stale", "The bound inputs changed. Review the replacement.", status=409)
            elif decision.state != "eligible":
                problem = decision.problem
            elif reject_reason is not None:
                conn.execute("UPDATE approvals SET state='rejected',receipt=%s WHERE id=%s",
                             (self.store.json({"reviewer": reviewer, "reason": reject_reason}), approval_id))
                self.transition(conn, run, "reject")
                self.store.event(conn, run["id"], "approval_rejected", approval_id=approval_id, reviewer=reviewer)
            else:
                execution_id = new_id("exe")
                snapshot = authority(approval["intent"])
                conn.execute("UPDATE approvals SET state='approved',receipt=%s WHERE id=%s",
                             (self.store.json({"reviewer": reviewer}), approval_id))
                self.store.event(conn, run["id"], "approval_granted", approval_id=approval_id, reviewer=reviewer)
                conn.execute("""
                    INSERT INTO executions(id,approval_id,target_id,state,intent)
                    VALUES(%s,%s,%s,'running',%s)
                    """, (execution_id, approval_id, target["id"], self.store.json(snapshot)))
                conn.execute("INSERT INTO consumptions(approval_id,execution_id,reviewer) VALUES (%s,%s,%s)",
                             (approval_id, execution_id, reviewer))
                conn.execute("UPDATE approvals SET state='consumed' WHERE id=%s", (approval_id,))
                conn.execute("UPDATE targets SET state='executing',execution_id=%s WHERE id=%s",
                             (execution_id, target["id"]))
                self.transition(conn, run, "consume")
                self.store.event(conn, run["id"], "approval_consumed", approval_id=approval_id, execution_id=execution_id)
        if problem:
            raise problem
        return execution_id
