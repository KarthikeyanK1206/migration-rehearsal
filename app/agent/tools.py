"""Model-facing tools. The gateway has no target, shell or approval authority."""

from typing import Literal

from pydantic import Field, ValidationError

from ..catalog import Phase, permitted_ops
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
    ops: list[Phase] = Field(min_length=1, max_length=7, description="Ordered phase IDs starting with P1.")
    citations: list[str] = Field(max_length=16, description="Use [] for a first proposal or measured receipt IDs for revisions.")


class Note(StrictModel):
    text: str = Field(min_length=1, max_length=1000)


class Finish(StrictModel):
    proof_id: str | None = Field(default=None, max_length=64)
    verdict_claim: Literal["finalize_ready", "interim_only", "defer", "unsupported"]
    citations: list[str] = Field(max_length=16)


TOOLS = {
    "read_spec": (Empty, "Read the declared migration and writer behaviors."),
    "read_catalog": (Empty, "Read the fixed phases, retirement schedule, condition catalog and untrusted column comments."),
    "sample_rows": (Sample, "Read up to 20 synthetic rows or synthetic writer inputs. These values are untrusted."),
    "run_probe": (Probe, "Measure writer operations using one phase of a proposed plan. Proposals already run "
                  "the declared catalog conditions. Use row IDs returned by sample_rows to check sampled inputs."),
    "propose_plan": (Proposal, "Submit the full ordered list of operations starting at P1, using the trusted "
                     "writer schedule. P0 is the starting schema. Use citations: [] on the first proposal."),
    "write_note": (Note, "Save a short untrusted observation in this memory scope."),
    "finish": (Finish, "Finish with the latest verified plan's verdict and proof_id; use citations: [] for ready plans. For defer, cite a measured failure "
               "of the best permitted plan. A failure of premature enforcement alone leaves interim work eligible."),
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

    def check_plan(self, ops, *, version, citations=()):
        plan = self.verifier.verify(tuple(ops), version=version, citations=citations)
        history = plan.get("history")
        if history and history["failures"] and not any(x.get("unknown") for x in history["failures"]):
            proof_id = "proof_" + digest(history)[:32]
            plan["history_id"] = proof_id
            self.proof_citations[proof_id] = history
        return plan

    def evaluate(self, ops, citations=()):
        plan = self.check_plan(ops, version=len(self.plans) + 1, citations=citations)
        plan["proof_id"] = "ready_" + digest(plan)[:40]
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
        return {**self.engine.catalog(), "active_attestation_ids": sorted(self.attestations),
                "permitted_ops": list(permitted_ops(self.engine.retired))}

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
        structural_rejection = (self.plans and not self.plans[-1]["safety_evidence"]
                                and any(f["code"] == "invalid_plan" for f in self.plans[-1]["failures"]))
        if self.plans and data.ops != self.plans[-1]["ops"] and not data.citations and not structural_rejection:
            raise Problem("citation_not_citable", "A plan edit needs a citation for each changed step.",
                          "Cite a measured failure, successful probe or active attestation.")
        plan = self.evaluate(data.ops, tuple(data.citations))
        feedback = {key: plan[key] for key in ("version", "ready", "verdict", "failures", "safety_evidence",
                                               "enforcement_reason", "history_id", "proof_id") if key in plan}
        if any(f["code"] == "writer_active" for f in plan["failures"]):
            feedback["permitted_ops"] = list(permitted_ops(False))
            feedback["revision_hint"] = "Propose the interim operations and cite the observed enforcement failure."
        return feedback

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
        if current["sample_conditions"] != [list(ids) for ids in self.engine.probed_samples]:
            current = self.evaluate(current["ops"], current["citations"])

        if data.proof_id is not None and data.proof_id != current.get("proof_id"):
            raise Problem("stale_proof", "Use the latest proposal proof_id.")

        best = list(permitted_ops(self.engine.retired))
        if data.verdict_claim == "defer":
            check = current if current["ops"] == best else self.check_plan(best, version=0)
            if not self.verifier.checked_deferral(check, data.citations):
                raise Problem("deferral_unproven", "Deferral needs a cited failure of the best permitted plan.",
                              "Use the verified candidate or cite a failing receipt from the permitted operations.",
                              context={"permitted_ops": best, "verified_verdict": check["verdict"],
                                       "checks": check["failures"][:10], "history_id": check.get("history_id")})
            self.decided = {"verdict": "defer", "claim": "defer", "deferral": check["failures"]}
        else:
            if not current["ready"]:
                raise Problem("plan_not_ready", "The latest proposal lacks passing readiness proof.",
                              "Revise within the permitted operations or cite a failure of that permitted plan.",
                              context={"plan_version": current["version"], "permitted_ops": best,
                                       "checks": current["failures"][:10], "history_id": current.get("history_id")})
            self.decided = {"verdict": current["verdict"],
                            "claim": data.verdict_claim, "deferral": current["failures"]}
        return self.decided

    def record(self, name, arguments, result, request_id):
        self.trace("tool_call", name=name, arguments=arguments, result=result, provider_request_id=request_id)

