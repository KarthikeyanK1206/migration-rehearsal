from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json

import psycopg
import pytest

from app.agent.llm import Call, Turn
from app.agent.tools import Gateway
from app.catalog import INTERIM, PHASES
from app.config import ROOT
from app.controller import Controller
from app.errors import Problem
from app.guards import Budget
from app.identity import new_id
from app.rehearsal import Rehearsal
from app.verifier import Verifier
from evals.harness import run_assessment
from evals.scenarios import cases

pytestmark = pytest.mark.postgres
DEMO = (ROOT / "evals/scenarios/demo.yaml").read_text()
UPDATED = (ROOT / "evals/scenarios/dual_update.yaml").read_text()


class FixtureAdapter:
    """Exercise the live entry point with tool feedback from actual PostgreSQL."""

    def generate(self, messages, _, force=None):
        responses = [json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"]
        if not responses:
            context = json.loads(messages[1]["content"])
            prior = context["untrusted"]["prior_memory"]
            hit = next((item for item in prior if item.get("code") == "23514" and item.get("writer") == "v1"), None)
            ops = ["P1", "P2", "P2b"] if hit else ["P1", "P2", "P2b", "P2c", "P3", "P4", "P5"]
            args = {"ops": ops, "citations": [hit["id"]] if hit else []}
            method = "propose_plan"
        elif not responses[-1]["ready"]:
            evidence = next(f["evidence_id"] for f in responses[-1]["failures"]
                            if f.get("writer") == "v1" and f.get("code") == "23514")
            args = {"ops": ["P1", "P2", "P2b"], "citations": [evidence]}
            method = "propose_plan"
        else:
            args, method = {"verdict_claim": "interim_only", "citations": []}, "finish"
        return Turn(calls=(Call(f"local-{len(responses)}", method, json.dumps(args)),))

    def metrics(self):
        return {"mode": "scripted adapter fixture"}


def run_ready(controller, source=DEMO, *, mode="local", scope=None):
    identifier = controller.start(source, mode=mode, scope=scope or new_id("test"))
    assert controller.perform_next()
    row = controller.store.run_snapshot(identifier)
    assert row["state"] == "awaiting_approval", row["result"].get("failure")
    return row


def test_longitudinal_and_target_execution(test_store):
    controller = Controller(test_store, "target_test")
    scope = new_id("operational")
    first = run_ready(controller, UPDATED, scope=scope)
    assert first["verdict"] == "interim_only"
    first_plan = first["result"]["plans"][0]
    assert first_plan["history"]["stats"]["P2"]["after_writers"]["drift"] > 0
    assert first_plan["history"]["stats"]["P2"]["after_writers"]["nulls"] > 0
    assert any(f.get("code") == "23514" for f in first_plan["failures"])
    approval = first["approvals"][0]["id"]
    controller.recover()
    assert controller.approvals.view(approval)["eligibility"].state == "eligible"
    controller.approvals.respond(approval, "Test reviewer")
    assert controller.executor.perform_next()
    assert controller.store.run_snapshot(first["id"])["state"] == "done"
    with pytest.raises(Problem, match="approval_consumed"):
        controller.approvals.respond(approval, "Test reviewer")

    retirement = controller.attest("Test reviewer", datetime.now(timezone.utc))
    final = run_ready(controller, UPDATED, scope=scope)
    assert final["verdict"] == "finalize_ready"
    history = final["result"]["plans"][-1]["history"]["stats"]
    assert history["P2b"]["after_writers"]["drift"] > 0
    assert history["P2c"]["before_writers"]["drift"] == 0
    assert history["P2c"]["before_writers"]["nulls"] == 0
    assert final["result"]["freshness"]["reused"] > 0
    approval = final["approvals"][0]["id"]
    intent = controller.approvals.view(approval)["approval"]["intent"]
    assert intent["delta"] == ["P2c", "P3", "P4", "P5"]
    assert len(intent["ops"][-1]["sql"]) == 2
    controller.approvals.respond(approval, "Test reviewer")
    with pytest.raises(Problem, match="target_busy"):
        controller.attest("Another reviewer", None, revoke=retirement)
    assert controller.executor.perform_next()
    result = controller.store.run_snapshot(final["id"])
    assert result["state"] == "done"
    assert result["execution"]["progress"]["verification"]["nulls"] == 0
    with test_store.db.connect("mr_reader", "target_test") as conn:
        assert conn.execute("""
            SELECT attnotnull FROM pg_attribute WHERE attrelid='public.orders'::regclass
              AND attname='normalized_reference'
            """).fetchone()["attnotnull"]


def test_adaptive_revision_and_memory_read_back(test_store):
    controller = Controller(test_store, "target_test", adapter=FixtureAdapter())
    scope = new_id("memory-test")
    first = run_ready(controller, mode="live", scope=scope)
    second = run_ready(controller, mode="live", scope=scope)
    assert len(first["result"]["plans"]) == 2
    assert first["result"]["plans"][-1]["citations"]
    assert second["result"]["plans"][0]["ops"] == ["P1", "P2", "P2b"]
    assert second["result"]["memory_used"]
    assert second["result"]["freshness"]["reused"] > 0
    assert not first["result"]["memory_used"]


def learn_sample_after_interim(gateway, case):
    def call(name, **args):
        return gateway.call(name, json.dumps(args))

    full = call("propose_plan", ops=PHASES, citations=[])
    assert full["permitted_ops"] == list(INTERIM)
    writer_failure = next(f["evidence_id"] for f in full["failures"]
                          if f.get("writer") == "v1" and f["code"] == "23514")
    interim = call("propose_plan", ops=INTERIM, citations=[writer_failure])
    assert interim["verdict"] == "interim_only"
    call("sample_rows", limit=2)
    return call("run_probe", plan_version=1, phase_prefix="P2c",
                data_condition={"from_sample": [case.samples[0]["id"]]})


@pytest.mark.parametrize(("case_id", "code"), [
    ("d05_sample_collision", "unique"), ("d06_sample_non_ascii", "not_null"), ("d07_sample_blank", "not_null"),
])
def test_sample_failure_checked_after_discarding_its_original_phase(pg_store, case_id, code):
    case = cases()[case_id]
    budget = Budget(pg_store.db.settings)
    with pg_store.job_lease() as lease, Rehearsal(
        pg_store, lease, new_id("sample-proof"), case.spec, samples=case.samples, memory=False,
    ) as engine:
        gateway = Gateway(engine, budget)
        witness = learn_sample_after_interim(gateway, case)
        assert any(m["code"] == code for m in witness["measurements"])
        with pytest.raises(Problem, match="approval_ineligible"):
            Verifier(engine).require_current_readiness({"verdict": "interim_only", "plans": gateway.plans})
        with pytest.raises(Problem, match="plan_not_ready") as blocked:
            gateway.call("finish", '{"verdict_claim":"interim_only","citations":[]}')
        failures = blocked.value.context["checks"]
        current_failure = next(f["evidence_id"] for f in failures
                               if f["condition"] == "sample" and f["phase"] == "P2" and f["code"] == code)
        deferral = gateway.call("finish", json.dumps({"verdict_claim": "defer", "citations": [current_failure]}))
        assert deferral["verdict"] == "defer"


def test_controller_withholds_approval_for_stale_sample_proof(test_store, monkeypatch):
    case = cases()["d05_sample_collision"]

    def stale_assessment(engine, budget, *, publish, **_):
        engine.samples = list(case.samples)
        gateway = Gateway(engine, budget, publish=publish)
        learn_sample_after_interim(gateway, case)
        return {"verdict": "interim_only", "plans": gateway.plans}

    monkeypatch.setattr("app.controller.assess", stale_assessment)
    controller = Controller(test_store, "target_test", adapter=FixtureAdapter())
    run_id = controller.start(case.spec.model_dump_json(), mode="live", scope=new_id("sample-proof"))
    assert controller.perform_next()
    result = test_store.run_snapshot(run_id)
    assert result["verdict"] == "assessment_failed"
    assert result["result"]["failure"]["code"] == "approval_ineligible"
    assert result["approvals"] == []


def test_contract_edit_and_generation_create_distinct_approval(test_store):
    controller = Controller(test_store, "target_test")
    row = run_ready(controller)
    prior = row["approvals"][0]["id"]
    controller.edit(row["id"], UPDATED)
    assert controller.perform_next()
    snapshot = controller.store.run_snapshot(row["id"])
    current = next(item["id"] for item in snapshot["approvals"] if item["state"] == "pending")
    assert current != prior
    prior_view = controller.approvals.view(prior)
    assert prior_view["approval"]["state"] == "stale"
    assert prior_view["successor"]["id"] == current
    before = snapshot["result"]["evidence"]
    changed = [item for item in before if item["validity"] == "invalidated"]
    reused = [item for item in before if item["origin"] == "reused"]
    assert changed and {item["writer"] for item in changed} == {"v1"}
    assert reused and {item["writer"] for item in reused} == {"v2"}
    with test_store.connect() as conn:
        conn.execute("UPDATE targets SET generation=generation+1 WHERE id='target_test'")
    with pytest.raises(Problem, match="approval_stale"):
        controller.approvals.respond(current, "Test reviewer")
    assert controller.approvals.view(current)["approval"]["state"] == "stale"
    assert controller.perform_next()
    assert not controller.perform_next()
    assert "target_generation" in controller.approvals.view(current)["approval"]["receipt"]["changed"]
    assert controller.approvals.view(current)["successor"]


def test_target_claim_serializes_different_approvals(test_store):
    controller = Controller(test_store, "target_test")
    approvals = [run_ready(controller)["approvals"][0]["id"] for _ in range(2)]

    def submit(approval_id):
        try:
            return ("granted", controller.approvals.respond(approval_id, "Test reviewer"))
        except Problem as exc:
            return (exc.code, None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(submit, approvals))
    assert {outcome[0] for outcome in outcomes} == {"granted", "target_busy"}
    with test_store.connect() as conn:
        accepted = conn.execute("""
            SELECT count(*) AS n FROM executions WHERE target_id='target_test' AND state='running'
            """).fetchone()
    assert accepted["n"] == 1
    assert controller.executor.perform_next()


def test_uncertain_commit_fences_target(test_store):
    controller = Controller(test_store, "target_test")
    row = run_ready(controller)
    controller.approvals.respond(row["approvals"][0]["id"], "Test reviewer")

    def fail_receipt():
        raise RuntimeError("synthetic interruption after the target commit")

    controller.executor.after_target_commit = fail_receipt
    assert controller.executor.perform_next()
    row = controller.store.run_snapshot(row["id"])
    assert row["state"] == "blocked"
    assert row["execution"]["progress"]["uncertain_operation"] == "P1"
    assert not row["execution"]["receipts"]
    with test_store.connect() as conn:
        assert test_store.target(conn, "target_test")["state"] == "blocked"


def test_real_lock_timeout_before_commit_keeps_verified_prefix(test_store):
    controller = Controller(test_store, "target_test")
    row = run_ready(controller)
    controller.approvals.respond(row["approvals"][0]["id"], "Test reviewer")
    with test_store.db.connect("mr_executor", "target_test") as session:
        session.execute("LOCK TABLE public.orders IN ACCESS EXCLUSIVE MODE")
        assert controller.executor.perform_next()
    row = controller.store.run_snapshot(row["id"])
    assert row["state"] == "failed"
    assert row["execution"]["progress"]["issue"]["code"] == "55P03"
    assert row["execution"]["progress"]["issue"]["lock_timeout_ms"] == test_store.db.settings.lock_timeout_ms
    assert row["execution"]["receipts"] == []
    with test_store.connect() as conn:
        target = test_store.target(conn, "target_test")
    assert (target["state"], target["prefix"]) == ("ready", [])


def test_role_boundaries_are_enforced_by_postgres(pg_store):
    settings = pg_store.db.settings

    def direct(role, password, db):
        return psycopg.connect(host=settings.db_host, port=settings.db_port, user=role,
                               password=password.get_secret_value(), dbname=db, autocommit=True)
    with pytest.raises(psycopg.OperationalError):
        direct("mr_rehearsal", settings.rehearsal_password, "target_test")
    with pytest.raises(psycopg.OperationalError):
        direct("mr_reader", settings.reader_password, "control")
    with pg_store.db.connect("mr_reader", "target_test", autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as denied:
            conn.execute("ALTER TABLE public.orders ADD COLUMN denied_probe text")
        assert denied.value.sqlstate == "42501"
    with pg_store.db.connect("mr_admin", "postgres", autocommit=True) as admin:
        role = admin.execute("SELECT rolsuper,pg_has_role(current_user,'postgres','MEMBER') AS member FROM pg_roles WHERE rolname=current_user").fetchone()
        assert not role["rolsuper"] and not role["member"]
        assert admin.execute("SELECT count(*) AS n FROM pg_database WHERE datname IN ('target_test','control') AND pg_get_userbyid(datdba)='postgres'").fetchone()["n"] == 2
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as denied:
            admin.execute("DROP DATABASE target_test")
        assert denied.value.sqlstate == "42501"


def test_independent_replay_can_disagree_with_shared_readiness(pg_store):
    result = run_assessment(pg_store.db.settings, pg_store, cases()["h04_unicode_collision"], 1, new_id("replay-test"))
    assert result["verdict"] == "interim_only"
    assert result["replay"]["status"] == "failed"
    assert any(x["assertion"] == "distinct" and not x["passed"] for x in result["replay"]["checks"])
