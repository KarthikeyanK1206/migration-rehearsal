from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json

import httpx2
import pytest
from pydantic import SecretStr, ValidationError

from app.agent.llm import LiveModel
from app.agent.tools import TOOLS, tool_definitions
from app.catalog import valid_order
from app.config import ROOT
from app.consequences import consequence
from app.controller import TRANSITIONS
from app.errors import Problem
from app.guards import Budget, Ledger, load_price
from app.identity import digest
from app.presentation import example, findings, split
from app.spec import parse_spec
from app.verifier import matrix
from evals.cost import repair
from evals.harness import RESULT_SCHEMA_VERSION, schedule, terminal_records, write_frozen
from evals.scenarios import cases


def test_preflight_is_distinct_from_invalid_yaml():
    demo = (ROOT / "evals/scenarios/demo.yaml").read_text()
    assert parse_spec(demo.replace("orders", "invoices", 1)).unsupported()
    assert not parse_spec(demo).unsupported()
    for malformed in ("x: &value []\ny: *value", "table: orders\ntable: other", "foo: [", demo.replace("lower_trim", "123")):
        with pytest.raises(Problem, match="invalid_spec"):
            parse_spec(malformed)


def test_spec_and_contract_identity():
    demo = parse_spec((ROOT / "evals/scenarios/demo.yaml").read_text())
    changed = parse_spec((ROOT / "evals/scenarios/dual_update.yaml").read_text())
    assert demo.spec_hash == changed.spec_hash
    assert demo.contract_hash("v1") != changed.contract_hash("v1")
    assert demo.contract_hash("v2") == changed.contract_hash("v2")
    assert changed.spec_hash != changed.model_copy(update={"transform": "nfkc_lower_trim"}).spec_hash


def test_tool_schemas_are_closed():
    assert set(TOOLS) == {"read_spec", "read_catalog", "sample_rows", "run_probe", "propose_plan", "write_note", "finish"}
    for name, bad in {"run_probe": '{"phase_prefix":"P0","data_condition":{"catalog":"baseline"},"plan_version":"1"}',
                      "sample_rows": '{"limit":21}', "read_spec": '{"target":"target_app"}',
                      "propose_plan": '{"ops":["arbitrary"],"citations":[]}'}.items():
        with pytest.raises(ValidationError):
            TOOLS[name][0].model_validate_json(bad)
    assert valid_order(("P1", "P3", "P4", "P5"))
    assert not valid_order(("P1", "P4", "P5"))
    assert not valid_order(("P1", "P2", "P2"))


def test_count_and_rate_limits(settings):
    now = [0.0]
    budget = Budget(settings.model_copy(update={"rate_per_minute": 2,"model_calls": 3,"tool_calls": 1}),
                    clock=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay))
    for _ in range(3):
        budget.dispatch()
    assert budget.throttle_seconds == 60
    with pytest.raises(Problem, match="budget_exhausted"):
        budget.dispatch()
    budget.consume("tool_calls")
    with pytest.raises(Problem, match="budget_exhausted"):
        budget.consume("tool_calls")


def test_cap_serializes_reservations_and_retains_unknown(settings):
    ledger = Ledger(settings.ledger_path, Decimal("0.25"))

    def charge(_):
        try:
            return ledger.reserve(Decimal("0.10"), "test")
        except Problem as exc:
            assert exc.code == "cap_reached"
            return None

    with ThreadPoolExecutor(max_workers=5) as tasks:
        ids = [value for value in tasks.map(charge, range(10)) if value]
    assert len(ids) == 2
    ledger.settle(ids[0], "unknown")
    ledger.settle(ids[1], "billed", Decimal("0.02"))
    rows = ledger.audit()
    assert sum(x["amount"] for x in rows.values()) == Decimal("0.12")
    assert rows[ids[0]]["outcome"] == "unknown"
    with pytest.raises(Problem, match="ledger_corrupt"):
        ledger.settle(ids[0], "billed", Decimal("0.00"))


def test_ledger_bound_breach_and_torn_tail_fail_closed(settings):
    ledger = Ledger(settings.ledger_path, Decimal("5"))
    first = ledger.reserve(Decimal(".1"), "test")
    with pytest.raises(Problem, match="bound_breached"):
        ledger.settle(first, "billed", Decimal(".11"))
    with pytest.raises(Problem, match="bound_breached"):
        ledger.reserve(Decimal(".1"), "test")
    with ledger.path.open("ab") as out:
        out.write(b'{"interrupted":')
    with pytest.raises(Problem, match="ledger_corrupt"):
        ledger.audit()
    assert repair(ledger).read_bytes().endswith(b'{"interrupted":')
    assert ledger.audit()[first]["breach"]


def test_priced_model_uses_documented_context_ceiling():
    price = load_price("gpt-5.4-mini-2026-03-17")
    assert price.input_ceiling == 400000
    assert price.dollars(price.input_ceiling, 1200) == Decimal(".3054")
    with pytest.raises(Problem, match="config_missing"):
        load_price("some-unpriced-model")


def test_luna_tool_call_reserves_and_settles_standard_pricing(settings, monkeypatch):
    def complete(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions"
        assert body["model"] == "gpt-6-luna"
        assert body["reasoning_effort"] == "none"
        assert body["prompt_cache_options"] == {"ttl": "30m"}
        assert body["tool_choice"]["function"]["name"] == "read_spec"
        return httpx2.Response(200, json={
            "id": "test-completion", "object": "chat.completion", "created": 1, "model": "gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "tool_calls": [{
                    "id": "test-call", "type": "function", "function": {"name": "read_spec", "arguments": "{}"},
                }],
            }}],
            "usage": {"prompt_tokens": 2000, "completion_tokens": 100, "total_tokens": 2100,
                      "prompt_tokens_details": {"cached_tokens": 500, "cache_write_tokens": 1000}},
        })

    monkeypatch.setattr("app.agent.llm.openai.DefaultHttpxClient",
                        lambda **_: httpx2.Client(transport=httpx2.MockTransport(complete)))
    settings = settings.model_copy(update={"model": "gpt-6-luna", "api_key": SecretStr("fixture-key")})
    with LiveModel(settings, Budget(settings)) as model:
        turn = model.generate([{"role": "user", "content": "Read the declaration."}],
                              tool_definitions(["read_spec"]), force="read_spec")
        assert turn.calls[0].name == "read_spec"
        receipt, = model.ledger.audit().values()
        assert receipt["bound"] == Decimal(".2634")
        assert receipt["amount"] == Decimal(".00023")
        assert model.attempts[0]["provider_model"] == "gpt-6-luna"


def test_transitions_require_prior_approval():
    assert TRANSITIONS[("awaiting_approval", "consume")] == "executing"
    assert not any(event == "consume" for state, event in TRANSITIONS if state != "awaiting_approval")
    assert ("interrupted", "approve_request") not in TRANSITIONS


def test_matrix_retains_unknown_and_untested_cells():
    plan = {"ops": ["P1"], "retired": False, "historic_prefix": []}
    values = [
        {"validity": "valid", "writer": "v1", "operation": "insert", "condition": "baseline", "outcome": outcome,
         "id": f"e_{outcome}", "code": code, "dependencies": {"prefix": digest(["P1"])}}
        for outcome, code in [("pass", None), ("unknown", "57014"), ("rejected", "23514")]
    ]
    rows = matrix(plan, None, values, ["baseline"])
    assert rows[0]["cells"][2]["label"] == "N/A"
    assert rows[-1]["cells"][0]["outcome"] == "rejected"
    assert rows[-1]["cells"][1]["outcome"] == "untested"
    assert matrix(plan, None, values[:2], ["baseline"])[-1]["cells"][0]["outcome"] == "unknown"


def test_frozen_denominator_and_corrupt_resume(tmp_path):
    selected = [key for key, case in cases().items() if case.split == "held-out"]
    keys = schedule(selected, [1, 2, 3], 3)
    assert len(keys) == 56
    assert sum(k["case"] == "h08_rename" for k in keys) == 7
    plan = {"result_version": RESULT_SCHEMA_VERSION, "config": "frozen-config", "model": "test",
            "keys": keys, "cases": {key: {"preflight": key == "h08_rename"} for key in selected}}
    wrapper = write_frozen(tmp_path, plan)
    record = {**keys[0], "manifest": wrapper["id"], "result_version": RESULT_SCHEMA_VERSION,
              "model": plan["model"], "config": plan["config"], "status": "scored"}
    line = json.dumps(record) + "\n"
    path = tmp_path / "runs.jsonl"
    for corrupt in (line + line, line[:-1]):
        path.write_text(corrupt)
        with pytest.raises(Problem, match="eval_corrupt"):
            terminal_records(tmp_path, wrapper)


def test_live_model_can_disable_paid_retries(settings, monkeypatch):
    calls = []
    def unavailable(request):
        calls.append(request)
        return httpx2.Response(429, json={"error": {"message": "synthetic rate limit", "type": "rate_limit_error", "code": "rate_limit_exceeded"}})
    monkeypatch.setattr("app.agent.llm.openai.DefaultHttpxClient",
                        lambda **_: httpx2.Client(transport=httpx2.MockTransport(unavailable)))
    settings = settings.model_copy(update={"model": "gpt-6-luna", "api_key": SecretStr("fixture-key")})
    with LiveModel(settings, Budget(settings), max_attempts=1) as model:
        with pytest.raises(Problem, match="model_unavailable"):
            model.generate([{"role": "user", "content": "Read declaration."}], tool_definitions(["read_spec"]))
        assert len(calls) == 1
        assert model.budget.counts["model_calls"] == 1
        assert next(iter(model.ledger.audit().values()))["outcome"] == "rejected"


def test_findings_and_grid_keep_the_rejection_that_forced_the_wait():
    """The interim plan stops at P2b, but P3 is why the rest has to wait."""
    def receipt(prefix, writer, operation, outcome="pass", code=None):
        return {"id": f"ev_{len(prefix)}_{writer}_{operation}", "phase": prefix[-1], "writer": writer,
                "operation": operation, "condition": "baseline", "validity": "valid", "outcome": outcome,
                "code": code, "dependencies": {"prefix": digest(prefix)}}

    ops = ["P1", "P2", "P2b"]
    evidence = [receipt(ops[:n], writer, operation) for n in (1, 2, 3) for writer in ("v1", "v2")
                for operation in ("insert", "update")]
    blocker = receipt([*ops, "P3"], "v1", "insert", "rejected", "23514")
    evidence.append(blocker)
    blocked, = findings(evidence, ["baseline"], blocker["id"])["blocks"]
    assert (blocked["stage"], blocked["who"], blocked["id"]) == (2, "old checkout insert", blocker["id"])
    assert blocked["sentence"] == consequence("23514", "v1", "insert")
    assert blocked["sentence"] == "Older checkout instances would fail to create orders if this field became required now."
    plan = {"ops": ops, "retired": False, "historic_prefix": []}
    rows = matrix(plan, None, evidence, ["baseline"])
    assert [row["phase"] for row in rows] == ["P0", *ops, "P3"]
    assert rows[-1]["outside"] and rows[-1]["cells"][0]["outcome"] == "rejected"
    assert rows[-1]["cells"][1]["outcome"] == "untested"
    assert not any(row["outside"] for row in rows[:-1])


def test_split_stops_waiting_once_retirement_or_stage_2_is_recorded():
    plan = {"ops": ["P1", "P2", "P2b"], "historic_prefix": []}
    first = split(plan, "interim_only", 50000, False)
    assert first["now_title"] == "Can proceed now · Stage 1" and "Fill existing orders (50,000)" in first["now"]
    assert len(first["wait"]) == 4 and first["wait_reason"] == "Waiting for: old checkout retirement"
    assert "retirement is recorded" in split(plan, "interim_only", 50000, True, retired=True)["wait_reason"]
    assert not split(plan, "interim_only", 50000, True, retired=True, complete=True)["wait"]
    assert split(plan, "defer", 50000, False) is None


@pytest.mark.postgres
def test_example_values_come_from_the_migration_transform(pg_store):
    declared = {"transform": "lower_trim", "writer_inputs": ["  DEMO-INPUT-20 ", None],
                "writers": {"v2": {"insert": "derive"}}}
    with pg_store.db.connect("mr_reader", "target_test") as conn:
        rows = example(conn, declared)
        expected = conn.execute("SELECT lower(btrim(%s::text)) AS value", ("  DEMO-INPUT-20 ",)).fetchone()["value"]
        assert (rows[0]["reference"], rows[0]["value"]) == ("  DEMO-INPUT-20 ", expected)
        assert (rows[1]["reference"], rows[1]["value"]) == (None, None)
        assert [row["how"] for row in rows[2:]] == [
            "New checkout (v2) creates an order", "Old checkout (v1) creates an order during Stage 1",
            "Old checkout (v1) creates an order once the field is required"]
        assert rows[2]["value"] == expected
        assert [row["words"] for row in rows[3:]] == ["(empty, repaired in Stage 2)", "Rejected"]
        for behavior, written in (("reference_only", None), ("wrong_derived", "incorrect-derived-value")):
            assert example(conn, {**declared, "writers": {"v2": {"insert": behavior}}})[2]["value"] == written

        seeded = example(conn, {"transform": "lower_trim", "writer_inputs": []})
        assert [(row["reference"], row["value"]) for row in seeded[:2]] == [
            (" ORDER-1 ", "order-1"), (" ORDER-2 ", "order-2")]
        assert len(seeded) == 5
