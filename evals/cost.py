"""Inspect, preserve and repair the durable spend ledger from the app container."""

import argparse
import json
import os
from pathlib import Path
import sys

from app.config import get_settings
from app.errors import Problem, Redactor
from app.guards import Ledger
from app.identity import utcnow


def preserve(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        output.write(contents)
        output.flush()
        os.fsync(output.fileno())


def repair(ledger):
    with ledger.locked():
        contents = ledger.path.read_bytes()
        if not contents or contents.endswith(b"\n"):
            ledger.read_unlocked()
            return None
        boundary = contents.rfind(b"\n") + 1
        backup = ledger.path.with_name(f"{ledger.path.name}.damaged-{utcnow():%Y%m%dT%H%M%S%f}")
        preserve(backup, contents)
        with ledger.path.open("r+b") as out:
            out.truncate(boundary)
            out.flush()
            os.fsync(out.fileno())
        ledger.read_unlocked()
        return backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["reconcile", "repair", "archive"])
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    try:
        settings = get_settings()
        ledger = Ledger(settings.ledger_path, settings.dollar_cap)
        if args.action == "repair":
            if not args.confirm:
                raise Problem("confirmation_required", "Ledger repair needs --confirm after reviewing the damaged tail.")
            backup = repair(ledger)
            print(f"Original preserved at {backup}" if backup else "Ledger is valid.")
        elif args.action == "archive":
            with ledger.locked():
                ledger.read_unlocked()
                name = ledger.path.parent / "archive" / f"ledger-{utcnow():%Y%m%dT%H%M%S%f}.jsonl"
                preserve(name, ledger.path.read_bytes())
            print(f"Preserved a read-only accounting snapshot at {name}. The original remains active.")
        else:
            records = ledger.audit()
            incomplete = {key: row for key, row in records.items()
                          if row["outcome"] in {"outstanding", "unknown"} or row["breach"]}
            print(json.dumps({"committed": str(sum(x["amount"] for x in records.values())),
                              "needs_reconciliation": incomplete}, default=str))
        return 0
    except (Problem, OSError) as exc:
        data = exc.envelope() if isinstance(exc, Problem) else {"code": "ledger_unavailable"}
        print(json.dumps(Redactor()(data)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

