import json
from types import SimpleNamespace
from unittest.mock import Mock
from app.agent.llm import Call, Turn
from evals.followup_runner import run_slot
from evals.followup_dry_run_v2 import build_request


def test_matched_inputs_and_turn_limits(monkeypatch):
    protocol = json.load(open("evals/followup/protocol-v2.json"))
    case = protocol["cases"][0]
    assert build_request(protocol, case, "B") == build_request(protocol, case, "C")
    monkeypatch.setattr("evals.followup_runner.register_samples", lambda *_: None)
    count = []
    def check(*_):
        count.append(1)
        return ("assessment_failed" if len(count) == 1 else "interim_only", {})
    monkeypatch.setattr("evals.followup_runner.checked_decision", check)
    adapter = Mock()
    adapter.generate.return_value = Turn(calls=(Call("test", "submit_assessment", json.dumps({
        "ops": ["P1", "P2", "P2b"], "verdict_claim": "interim_only", "citations": []})),))
    gateway = SimpleNamespace(engine=None, budget=Mock())
    assert run_slot(protocol, case, "B", gateway, adapter)["calls"] == 1
    count.clear()
    result = run_slot(protocol, case, "C", gateway, adapter)
    assert result["calls"] == 2 and result["verdict"] == "interim_only"
