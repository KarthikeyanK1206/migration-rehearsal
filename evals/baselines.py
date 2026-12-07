"""Frozen deterministic reference and native result formatting."""

import yaml

from app.config import ROOT
from app.verifier import Verifier


def reference(engine, publish=lambda _: None):
    policy = yaml.safe_load((ROOT / "evals/scenarios/policy.yaml").read_text())
    verifier = Verifier(engine)
    canonical = policy["canonical"]
    for length in range(len(canonical) + 1):
        for condition in policy["conditions"]:
            engine.probe(canonical[:length], {"catalog": condition})
    first = verifier.verify(canonical, version=1)
    publish(first)
    plans = [first]
    if first["ready"]:
        return {"verdict": first["verdict"], "plans": plans}
    if not engine.retired:
        citations = [f["evidence_id"] for f in first["failures"] if f.get("evidence_id")
                     and f.get("writer") == "v1" and f.get("phase") == "P3"]
        final = verifier.verify(policy["active"], version=2, citations=citations)
        publish(final)
        plans.append(final)
    else:
        final = first
    if final["ready"]:
        return {"verdict": final["verdict"], "plans": plans}
    reasons = [f for f in final["failures"] if f.get("evidence_id") and not f.get("unknown")]
    if reasons and not any(f.get("unknown") for f in final["failures"]):
        return {"verdict": "defer", "plans": plans, "deferral": reasons}
    return {"verdict": "assessment_failed", "plans": plans, "deferral": final["failures"]}


def complete_result(engine, assessment, **extras):
    evidence = engine.evidence_summary()
    return {
        **assessment, "evidence": evidence, "freshness": engine.probe_stats,
        "metrics": engine.registry.metrics, "fixture": engine.fixture,
        "engine": engine.engine_version, "template": engine.base_fingerprint, **extras,
    }

