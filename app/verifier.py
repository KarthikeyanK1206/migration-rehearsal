"""Readiness derived from a fixed proof profile and real PostgreSQL observations."""

from psycopg import Error

from . import catalog
from .consequences import consequence
from .identity import digest


class Verifier:
    def __init__(self, rehearsal):
        self.engine = rehearsal

    # CAP:verification
    def verify(self, ops, *, version, citations=()):
        engine = self.engine
        plan = {"version": version, "ops": list(ops), "citations": list(citations),
                "ready": False, "verdict": None, "failures": [], "safety_evidence": [],
                "retired": engine.retired, "historic_prefix": list(engine.historic_prefix)}
        if not catalog.valid_order(ops):
            plan["failures"] = [{"code": "invalid_plan", "message": "Use an ordered phase prefix starting with P1."}]
            return plan

        evidence = []
        failures = plan["failures"]
        for length in range(len(ops) + 1):
            prefix = ops[:length]
            for condition in engine.spec.conditions:
                evidence.extend(engine.probe(prefix, {"catalog": condition}))
            prefix_key = digest(list(prefix))
            evidence.extend(
                item for item in tuple(engine.current.values())
                if item["condition"] == "sample" and item["dependencies"]["prefix"] == prefix_key
                and engine.retire_schedule(item["phase"])[item["writer"]]
            )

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

    def best_available(self, *, version):
        return self.verify(catalog.PHASES if self.engine.retired else catalog.INTERIM, version=version)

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
    rank = {"pass": 0, "unknown": 1, "invariant_failed": 2, "rejected": 3}
    by_prefix = {}
    for item in evidence:
        if item["validity"] == "valid":
            dep = item["dependencies"]
            by_prefix.setdefault((dep["prefix"], item["writer"], item["operation"]), []).append(item)
    for phase in ("P0", *(p for p in catalog.PHASES if p in phases)):
        cells = []
        present = phase == "P0" or phase in plan["ops"]
        prefix = [] if phase == "P0" or not present else plan["ops"][:plan["ops"].index(phase) + 1]
        for writer in ("v1", "v2"):
            active = ((phase != "P0" if writer == "v2" else
                       phase == "P0" or not plan["retired"] or phase in plan["historic_prefix"]))
            for operation in ("insert", "update"):
                if not present or not active:
                    label = "Not in this plan" if not present else "N/A"
                    cells.append({"outcome": "structural", "label": label})
                    continue
                items = by_prefix.get((digest(prefix), writer, operation), [])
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
                     "historic": phase in plan["historic_prefix"]})
    return rows

