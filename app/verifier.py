"""Readiness derived from a fixed proof profile and real PostgreSQL observations."""

from psycopg import Error

from . import catalog
from .consequences import consequence
from .errors import Problem
from .identity import digest
from .spec import OPERATIONS


class Verifier:
    def __init__(self, rehearsal):
        self.engine = rehearsal

    # CAP:verification
    def verify(self, ops, *, version, citations=()):
        engine = self.engine
        samples = [list(ids) for ids in engine.probed_samples]
        plan = {"version": version, "ops": list(ops), "citations": list(citations),
                "ready": False, "verdict": None, "failures": [], "safety_evidence": [],
                "retired": engine.retired, "historic_prefix": list(engine.historic_prefix),
                "sample_conditions": samples}
        if not catalog.valid_order(ops):
            plan["failures"] = [{"code": "invalid_plan", "message": "Use an ordered phase prefix starting with P1."}]
            return plan

        evidence = []
        failures = plan["failures"]
        for length in range(len(ops) + 1):
            prefix = ops[:length]
            for condition in engine.spec.conditions:
                evidence.extend(engine.probe(prefix, {"catalog": condition}))
            for ids in samples:
                evidence.extend(engine.probe(prefix, {"from_sample": ids}))

        for item in evidence:
            if item["outcome"] != "pass":
                failures.append({"phase": item["phase"], "code": item["code"], "evidence_id": item["id"],
                                 "unknown": item["outcome"] == "unknown", "condition": item["condition"],
                                 "writer": item["writer"], "operation": item["operation"]})

        try:
            proof = engine.history(ops)
        except Error as exc:
            proof = {"fingerprints": {}, "stats": {}, "events": [],
                     "failures": [{"code": exc.sqlstate or "unknown", "unknown": True}]}
        failures.extend(proof["failures"])
        plan["history"] = proof
        plan["safety_evidence"] = list(dict.fromkeys(x["id"] for x in evidence))
        if "P2" not in ops:
            failures.append({"code": "backfill_required", "phase": "P2"})
        if engine.retired:
            if not {"P2c", *catalog.ENFORCEMENT} <= set(ops):
                failures.append({"code": "repair_required", "phase": "P2c"})
            verdict = "finalize_ready"
        else:
            if any(phase in ops for phase in ("P2c", *catalog.ENFORCEMENT)):
                failures.append({"code": "writer_active", "phase": "P3"})
            else:
                # A live v1 writer's behavior at the proposed enforcement boundary
                # supplies the reason for an interim decision.
                blockers = engine.probe((*ops, "P3"), {"catalog": "baseline"})
                reason = next((x for x in blockers if x["writer"] == "v1" and x["operation"] == "insert"
                               and x["outcome"] == "rejected" and x["code"] == "23514"), None)
                if not reason:
                    failures.append({"code": "missing_proof", "phase": "P3", "unknown": True})
                else:
                    plan["enforcement_reason"] = reason["id"]
                    plan["safety_evidence"].append(reason["id"])
            verdict = "interim_only"
        expected_phases = {"P0", *ops}
        if not expected_phases <= set(proof["fingerprints"]):
            if not any(not x.get("unknown") for x in failures):
                failures.append({"code": "missing_proof", "unknown": True})
        if not failures:
            plan["ready"] = True
            plan["verdict"] = verdict
        for item in failures:
            item.setdefault("message", consequence(item["code"], item.get("writer"), item.get("operation")))
        return plan

    # CAP:current_readiness
    def require_current_readiness(self, assessment):
        """Check that an eligible result still covers every sampled condition before publishing it."""
        verdict = assessment["verdict"]
        if verdict not in {"interim_only", "finalize_ready"}:
            return
        engine = self.engine
        plans = assessment.get("plans", [])
        plan = plans[-1] if plans else {}
        if (not plan.get("ready") or plan.get("verdict") != verdict or plan.get("failures")
                or plan.get("sample_conditions") != [list(ids) for ids in engine.probed_samples]):
            raise Problem("approval_ineligible", "The final plan lacks current readiness proof.", status=409)

        passed = {
            digest(item["dependencies"]) for evidence_id in plan["safety_evidence"]
            if (item := engine.current.get(evidence_id)) and item["condition"] == "sample"
            and item["outcome"] == "pass" and item["validity"] == "valid"
        }
        for length in range(len(plan["ops"]) + 1):
            prefix = tuple(plan["ops"][:length])
            schedule = engine.retire_schedule(prefix[-1] if prefix else "P0")
            for condition in engine.probed_samples.values():
                for writer, active in schedule.items():
                    if active and any(digest(engine.dependencies(prefix, writer, op, condition)) not in passed
                                      for op in OPERATIONS):
                        raise Problem("approval_ineligible", "A sampled condition lacks a passing receipt.", status=409)

    def checked_deferral(self, check, citations):
        if check["ready"] or any(failure.get("unknown") for failure in check["failures"]):
            return False
        qualifying = {"source_null", "not_null", "derived_equals", "unique", "23514", "23502", "23505"}
        probe_citations = {
            failure.get("evidence_id") for failure in check["failures"]
            if failure["code"] in qualifying
        }
        if probe_citations & set(citations):
            return True
        # Longitudinal receipts bind the plan, writer schedule and fixture.
        return any(
            c == check.get("history_id") and any(f["code"] in qualifying for f in check["failures"])
            for c in citations
        )


def plan_diff(first, final):
    if not first or not final or first["version"] == final["version"]:
        return []
    previous, current = set(first["ops"]), set(final["ops"])
    return [{"phase": phase, "action": "Add" if phase in current else "Remove",
             "citations": final["citations"]}
            for phase in catalog.PHASES if (phase in previous) != (phase in current)]


def matrix(plan, alternative, evidence, conditions):
    if not plan:
        return []
    rows = []
    phases = set(plan["ops"]) | set(alternative["ops"] if alternative else ())
    tested = {}
    for item in evidence:
        if item["validity"] == "valid" and item.get("phase"):
            tested.setdefault((item["phase"], item["writer"], item["operation"]), []).append(item)
    phases |= {phase for phase, _, _ in tested}
    rank = {"pass": 0, "unknown": 1, "invariant_failed": 2, "rejected": 3}
    by_prefix = {}
    for item in evidence:
        if item["validity"] == "valid":
            dep = item["dependencies"]
            by_prefix.setdefault((dep["prefix"], item["writer"], item["operation"]), []).append(item)
    for phase in ("P0", *(p for p in catalog.PHASES if p in phases)):
        cells = []
        present = phase == "P0" or phase in plan["ops"]
        outside = not present and any(key[0] == phase for key in tested)
        prefix = [] if phase == "P0" or not present else plan["ops"][:plan["ops"].index(phase) + 1]
        for writer in ("v1", "v2"):
            active = ((phase != "P0" if writer == "v2" else
                       phase == "P0" or not plan["retired"] or phase in plan["historic_prefix"]))
            for operation in ("insert", "update"):
                if not (present or outside) or not active:
                    label = "N/A" if present or outside else "Not in this plan"
                    cells.append({"outcome": "structural", "label": label})
                    continue
                items = (tested.get((phase, writer, operation), []) if outside
                         else by_prefix.get((digest(prefix), writer, operation), []))
                worst = max(items, key=lambda item: (rank[item["outcome"]], bool(item["code"]))) if items else None
                measured = {item["condition"] for item in items if item["condition"] in conditions}
                missing = len(measured) != len(conditions)
                outcome = worst["outcome"] if worst else "untested"
                if missing and outcome == "pass":
                    outcome = "untested"
                cells.append({"outcome": outcome, "item": worst, "tested": len(measured),
                              "exploratory": bool(worst and worst["condition"] not in [*conditions, "sample"]),
                              "required": len(conditions), "items": items,
                              "fails": sum(x["outcome"] in ("invariant_failed", "rejected") for x in items)})
        rows.append({"phase": phase, "title": catalog.PHASE_TITLES[phase], "cells": cells,
                     "historic": phase in plan["historic_prefix"], "outside": outside})
    return rows

