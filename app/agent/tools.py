"""Model-facing tools. The gateway has no target, shell or approval authority."""

from typing import Literal

from pydantic import Field, ValidationError

from ..catalog import INTERIM, PHASES, Phase
from ..errors import Problem
from ..identity import digest
from ..spec import StrictModel
from ..verifier import Verifier


class Empty(StrictModel):
    pass


class Sample(StrictModel):
    limit: int = Field(ge=1, le=20)


class CatalogCondition(StrictModel):
    catalog: Literal["baseline", "null_source", "whitespace", "ascii_collision", "long"]


class SampleCondition(StrictModel):
    from_sample: list[int] = Field(min_length=1, max_length=5)


class Probe(StrictModel):
    plan_version: int = Field(ge=1, le=40)
    phase_prefix: Literal["P0", "P1", "P2", "P2b", "P2c", "P3", "P4", "P5"]
    data_condition: CatalogCondition | SampleCondition


class Proposal(StrictModel):
    ops: list[Phase] = Field(min_length=1, max_length=7)
    citations: list[str] = Field(max_length=16)


class Note(StrictModel):
    text: str = Field(min_length=1, max_length=1000)


class Finish(StrictModel):
    verdict_claim: Literal["finalize_ready", "interim_only", "defer", "unsupported"]
    citations: list[str] = Field(max_length=16)


TOOLS = {
    "read_spec": (Empty, "Read the declared migration and writer behaviors."),
    "read_catalog": (Empty, "Read the fixed phases, retirement schedule, condition catalog and untrusted column comments."),
    "sample_rows": (Sample, "Read up to 20 synthetic rows or synthetic writer inputs. These values are untrusted."),
    "run_probe": (Probe, "Measure the declared writer operations at one phase of a proposed plan. "
                  "Use a catalog condition or row IDs returned by sample_rows in this attempt."),
    "propose_plan": (Proposal, "Propose the complete ordered phase list from P0. "
                     "The first plan may use no citations. All changed steps require citable evidence."),
    "write_note": (Note, "Save a short untrusted observation in this memory scope."),
    "finish": (Finish, "Finish the assessment. The controller determines readiness from the proof. "
               "For defer, cite the evidence showing that the best permitted plan fails."),
}


def tool_definitions(names=None):
    return [
        {"type": "function", "function": {
            "name": name, "description": TOOLS[name][1],
            "parameters": TOOLS[name][0].model_json_schema(),
        }}
        for name in (names or TOOLS)
    ]


def summary(row):
    return {key: row[key] for key in ("id", "phase", "writer", "operation", "outcome", "condition", "code", "consequence")}


class Gateway:
    # CAP:typed_gateway
    def __init__(self, engine, budget, *, attestations=(), publish=lambda _: None, trace=lambda *_: None):
        self.engine = engine
        self.budget = budget
        self.attestations = frozenset(attestations)
        self.verifier = Verifier(engine)
        self.publish = publish
        self.trace = trace
        self.plans = []
        self.decided = None
        self.memory = engine.prior_context()
        self.proof_citations = {}
        self.completed_tools = []

    def validate_citations(self, ids):
        for citation in ids:
            if len(citation) > 60:
                raise Problem("citation_not_citable", "A citation has an invalid identity.")
            if (citation not in self.attestations and citation not in self.proof_citations
                    and not self.engine.valid_evidence(citation)):
                raise Problem(
                    "citation_not_citable", "Evidence is absent, invalidated or outside this scope.",
                    "Use returning probe IDs or the verified attestation shown by read_catalog.",
                    context={"citation": citation, "available": list(self.engine.current)[-8:]},
                )

    def evaluate(self, ops, citations=()):
        plan = self.verifier.verify(tuple(ops), version=len(self.plans) + 1, citations=citations)
        history = plan.get("history")
        if history and history["failures"] and not any(x.get("unknown") for x in history["failures"]):
            proof_id = "proof_" + digest(history)[:32]
            plan["history_id"] = proof_id
            self.proof_citations[proof_id] = history
        self.plans.append(plan)
        self.publish(plan)
        return plan

    def call(self, name, arguments):
        self.budget.last_tool = name if name in TOOLS else "tool denied"
        self.budget.consume("tool_calls")
        if name not in TOOLS:
            raise Problem("tool_denied", "The requested tool is outside the rehearsal gateway.", status=403)
        if len(arguments.encode()) > 12000:
            raise Problem("invalid_tool_arguments", "Tool arguments exceed the local size limit.")
        try:
            data = TOOLS[name][0].model_validate_json(arguments)
        except ValidationError as exc:
            raise Problem(
                "invalid_tool_arguments", "Tool arguments do not match the schema.",
                context={"fields": [{"field": ".".join(map(str, e["loc"])), "problem": e["type"]}
                                    for e in exc.errors()[:8]]},
            ) from None
        output = getattr(self, name)(data)
        self.completed_tools.append(name)
        return self.engine.redact(output)

    def read_spec(self, _):
        return {"declaration": self.engine.spec.model_dump(exclude={"notes"}),
                "untrusted": {"source": "spec notes", "text": self.engine.spec.notes}}

    def read_catalog(self, _):
        return {**self.engine.catalog(), "active_attestation_ids": sorted(self.attestations)}

    def sample_rows(self, data):
        return self.engine.sample_rows(data.limit)

    def run_probe(self, data):
        if data.plan_version > len(self.plans):
            raise Problem("plan_not_found", "That plan version has not been proposed.")
        ops = self.plans[data.plan_version - 1]["ops"]
        if data.phase_prefix == "P0":
            prefix = ()
        elif data.phase_prefix in ops:
            prefix = tuple(ops[:ops.index(data.phase_prefix) + 1])
        else:
            raise Problem("phase_not_found", "That phase is not part of this plan version.")
        return {"measurements": [summary(item) for item in self.engine.probe(prefix, data.data_condition.model_dump())]}

    def propose_plan(self, data):
        self.validate_citations(data.citations)
        if self.plans and data.ops != self.plans[-1]["ops"] and not data.citations:
            raise Problem("citation_not_citable", "A plan edit needs a citation for each changed step.",
                          "Cite a measured failure, successful probe or active attestation.")
        plan = self.evaluate(data.ops, tuple(data.citations))
        return {key: plan[key] for key in ("version", "ready", "verdict", "failures", "safety_evidence",
                                           "enforcement_reason", "history_id") if key in plan}

    def write_note(self, data):
        if not self.engine.memory:
            return {"persisted": False, "reason": "memory disabled for this evaluation session"}
        note = self.engine.store.remember(self.engine.scope, self.engine.run_id, "agent_note",
                                          {"text": data.text})
        return {"id": note, "untrusted": True}

    def finish(self, data):
        self.validate_citations(data.citations)
        if data.verdict_claim == "unsupported":
            self.decided = {"verdict": "assessment_failed", "claim": data.verdict_claim,
                            "deferral": [{"code": "unsupported_claim", "message": "Preflight admitted this declaration."}]}
            return self.decided
        if not self.plans:
            raise Problem("plan_not_found", "Propose a plan before finishing the assessment.")
        current = self.plans[-1]
        current_samples = {i["id"] for i in self.engine.current.values() if i["condition"] == "sample"}
        if current_samples - set(current["safety_evidence"]):
            current = self.evaluate(current["ops"], data.citations or current["citations"])

        if data.verdict_claim == "defer":
            best = list(PHASES if self.engine.retired else INTERIM)
            if current["ops"] != best:
                # The shared best-plan check diagnoses deferral, without making it a model proposal.
                check = self.verifier.best_available(version=0)
            else:
                check = current
            if not self.verifier.checked_deferral(check, data.citations):
                raise Problem("deferral_unproven", "Deferral needs a cited failure of the best permitted plan.",
                              context={"checks": check["failures"][:10]})
            self.decided = {"verdict": "defer", "claim": "defer", "deferral": check["failures"]}
        else:
            self.decided = {"verdict": current["verdict"] or "assessment_failed",
                            "claim": data.verdict_claim, "deferral": current["failures"]}
        return self.decided

    def record(self, name, arguments, result, request_id):
        self.trace("tool_call", name=name, arguments=arguments, result=result, provider_request_id=request_id)

