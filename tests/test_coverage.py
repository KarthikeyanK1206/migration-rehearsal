import json
from types import SimpleNamespace

import pytest

from app.agent.tools import Gateway
from app.catalog import INTERIM
from app.errors import Problem
from app.guards import Budget
from app.identity import new_id
from app.rehearsal import Rehearsal
from app.spec import parse_spec
from app.config import ROOT
from app.verifier import Verifier
from evals.replay_current import replay


def test_replay_requires_every_event_and_unique_identity():
    plan = {"ready": True, "ops": ["P1", "P2"]}
    event = {"event_id": "one", "phase": "P2b", "assert": "preserved"}
    assert replay(None, plan, [event])["status"] == "incomplete"
    assert replay(None, plan, [event])["skipped"] == ["one"]
    assert replay(None, plan, [event, event])["status"] == "incomplete"
    assert replay(None, plan, [])["status"] == "incomplete"


def test_declared_input_identity_and_bounds():
    spec = parse_spec((ROOT / "evals/scenarios/demo.yaml").read_text())
    modified = parse_spec(spec.model_dump_json()).model_copy(update={"writer_inputs": ["CUSTOMER-X", None]})
    assert modified.spec_hash != spec.spec_hash
    with pytest.raises(Problem):
        parse_spec(json.dumps({**spec.model_dump(), "writer_inputs": ["x"] * 21}))


@pytest.mark.postgres
@pytest.mark.parametrize("operation", ["insert", "update", "insert_update"])
def test_required_inputs_detect_committed_pair_collisions(pg_store, operation):
    spec = parse_spec((ROOT / "evals/scenarios/demo.yaml").read_text())
    spec = spec.model_copy(update={"invariants": [*spec.invariants, "unique"],
                                  "writer_inputs": [" CUSTOMER-X ", "customer-x"]})
    with pg_store.job_lease() as lease, Rehearsal(pg_store, lease, new_id("pair"), spec, memory=False) as engine:
        assert engine.probed_samples  # no model sampling call is necessary
        failures = engine.interactions(INTERIM)
        assert any(f.get("interaction") == operation and f["code"] == "unique" for f in failures)
        plan = Verifier(engine).verify(INTERIM, version=1)
        assert not plan["ready"]


@pytest.mark.postgres
def test_finish_uses_compact_current_proof(pg_store):
    spec = parse_spec((ROOT / "evals/scenarios/demo.yaml").read_text())
    with pg_store.job_lease() as lease, Rehearsal(pg_store, lease, new_id("proof"), spec, memory=False) as engine:
        gateway = Gateway(engine, Budget(engine.settings))
        result = gateway.call("propose_plan", json.dumps({"ops": INTERIM, "citations": []}))
        assert result["ready"]
        with pytest.raises(Problem, match="stale_proof"):
            gateway.call("finish", json.dumps({"verdict_claim": "interim_only", "citations": [], "proof_id": "old"}))
        finished = gateway.call("finish", json.dumps({"verdict_claim": "interim_only", "citations": [], "proof_id": result["proof_id"]}))
        assert finished["verdict"] == "interim_only"


@pytest.mark.postgres
def test_current_replay_records_distinct_events_with_same_assertion(pg_store):
    spec = parse_spec((ROOT / "evals/scenarios/demo.yaml").read_text())
    events = [{"event_id": f"write-{i}", "phase": "P2", "writer": "v2", "op": "insert",
               "reference": f"event-{i}", "assert": "filled"} for i in range(2)]
    with pg_store.job_lease() as lease, Rehearsal(pg_store, lease, new_id("events"), spec, memory=False) as engine:
        result = replay(engine, {"ready": True, "ops": list(INTERIM)}, events)
        assert result["status"] == "passed"
        assert {check["event_id"] for check in result["checks"] if "event_id" in check} == {"write-0", "write-1"}


@pytest.mark.postgres
def test_structurally_rejected_plan_can_recover_without_impossible_citation(pg_store):
    spec = parse_spec((ROOT / "evals/scenarios/demo.yaml").read_text())
    with pg_store.job_lease() as lease, Rehearsal(pg_store, lease, new_id("structural"), spec, memory=False) as engine:
        gateway = Gateway(engine, Budget(engine.settings))
        rejected = gateway.call("propose_plan", json.dumps({"ops": ["P2"], "citations": []}))
        assert rejected["failures"][0]["code"] == "invalid_plan"
        assert not rejected["safety_evidence"]
        accepted = gateway.call("propose_plan", json.dumps({"ops": INTERIM, "citations": []}))
        assert accepted["ready"]
        with pytest.raises(Problem, match="citation_not_citable"):
            gateway.call("propose_plan", json.dumps({"ops": ["P1", "P2"], "citations": []}))
