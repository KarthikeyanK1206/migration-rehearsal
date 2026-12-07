"""Local operator entry point. Only explicitly named live commands call the model."""

import argparse
import json
import sys

import psycopg
import uvicorn
import yaml

from .agent.llm import LiveModel
from .config import ROOT, get_settings
from .consequences import STATE_NAMES
from .db import Database
from .errors import Problem, Redactor, log_event, unavailable
from .guards import Budget, Ledger, load_price
from .identity import append_jsonl, new_id, utcnow
from .rehearsal import CopyRegistry, Rehearsal
from .spec import parse_spec
from .store import Store
from .verifier import matrix

from evals.baselines import complete_result, reference


def check_local(settings, db):
    result = db.checks()
    failures = [name for name, ok in result.items() if not ok]
    if failures:
        code = "schema_mismatch" if "control_schema" in failures else "dependency_unavailable"
        raise Problem(code, f"Local checks failed: {', '.join(failures)}.",
                      "Run make up and check docs/errors.md.", status=503, context={"checks": result})
    Ledger(settings.ledger_path, settings.dollar_cap).audit()
    return result


def rehearse(settings, store, path):
    spec = parse_spec(path.read_text())
    reasons = spec.unsupported()
    if reasons:
        print(json.dumps({"verdict": "unsupported", "fields": reasons}))
        return 0
    CopyRegistry.sweep(store)
    budget = Budget(settings)
    with store.job_lease() as lease, Rehearsal(
            store, lease, "key-free", spec, memory=settings.memory, check_deadline=budget.deadline) as engine:
        assessment = reference(engine)
        result = complete_result(engine, assessment)
    case = result["plans"][-1]
    first = result["plans"][0]
    labels = ["Phase", "v1 insert", "v1 update", "v2 insert", "v2 update"]
    print("Deterministic reference · initial proposal")
    print(" | ".join(labels))
    declared = [item for item in result["evidence"] if item["condition"] in spec.conditions]
    for row in matrix(first, case, declared, spec.conditions):
        values = []
        for cell in row["cells"]:
            item = cell.get("item")
            values.append(cell.get("label") or (item["code"] if item and item["code"] else cell["outcome"]))
        print(" | ".join([row["phase"], *values]))
    print(f"Verified verdict {result['verdict']}")
    out = ROOT / "evals/results" / f"{new_id('rehearse')}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    append_jsonl(out, store.redact({**result, "at": utcnow(), "config": settings.fingerprint,
                                   "mode": "deterministic-reference"}))
    if case.get("enforcement_reason"):
        reason = next(x for x in result["evidence"] if x["id"] == case["enforcement_reason"])
        print(f"{reason['phase']} · v1 insert → {reason['code']} {STATE_NAMES[reason['code']]}: {reason['consequence']}")
    print(f"Trace {out.relative_to(ROOT)}")
    return int(result["verdict"] == "assessment_failed")


def main(argv=None):
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "url", "doctor", "models"):
        commands.add_parser(name)
    local = commands.add_parser("rehearse")
    local.add_argument("spec", type=Path, nargs="?", default=ROOT / "evals/scenarios/demo.yaml")
    args = parser.parse_args(argv)
    redact = Redactor()
    try:
        settings = get_settings()
        redact = settings.redactor
        if settings.model:
            load_price(settings.model)
        if args.command == "url":
            print(f"Migration Rehearsal ready at {settings.origin}")
            return 0
        if args.command == "models":
            catalog = yaml.safe_load((ROOT / "evals/prices.yaml").read_text())
            adapter_config = settings.model_copy(update={"model": settings.model or next(iter(catalog["models"]))})
            with LiveModel(adapter_config, Budget(settings)) as llm:
                for model in llm.model_info(list_models=True):
                    print(redact(model))
            return 0
        db = Database(settings)
        local_result = check_local(settings, db)
        if args.command == "doctor":
            for name in local_result:
                print(f"{name}: OK")
            settings.require_live()
            with LiveModel(settings, Budget(settings)) as llm:
                print(f"Model metadata reachable for {llm.model_info()}")
            return 0
        if args.command == "rehearse":
            return rehearse(settings, Store(db), args.spec)
        from .web import create_app

        log_event(redact, "effective_config", config=settings.public(), hash=settings.fingerprint)
        uvicorn.run(create_app(settings), host="0.0.0.0", port=8000, access_log=False,
                    timeout_graceful_shutdown=6, log_level="warning")
        return 0
    except (Problem, psycopg.Error, OSError) as exc:
        problem = exc if isinstance(exc, Problem) else unavailable()
        print(json.dumps(redact(problem.envelope())), file=sys.stderr)
        return 78 if problem.code in {"config_missing", "schema_mismatch"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

