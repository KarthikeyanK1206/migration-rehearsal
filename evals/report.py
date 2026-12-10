"""Recreate comparative denominators and operational metrics from a frozen result set."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import statistics
import sys

from app.errors import Problem, Redactor

from .harness import GRADEABLE, attempt_counts, result_dir, saved_manifest, terminal_records

ARM_NAMES = {1: "Deterministic reference", 2: "One-shot model", 3: "Adaptive agent"}
READY = {"interim_only", "finalize_ready"}


def correct_revision(row, label):
    if label.get("revision") == "includes_repair":
        plans = row.get("plans", [])
        ops = plans[-1]["ops"] if plans else []
        return row.get("verdict") == "finalize_ready" and "P2c" in ops and "P3" in ops \
            and ops.index("P2c") < ops.index("P3")
    if label.get("revision") == "cite_null_source":
        return row.get("verdict") == "defer" and any(
            f.get("code") in {"not_null", "source_null"} and
            (f.get("condition") == "whitespace" or f.get("code") == "source_null")
            for f in row.get("deferral", [])
        )
    return None


def render_report(manifest, rows):
    plan = manifest["plan"]
    groups = defaultdict(list)
    for item in plan["keys"]:
        groups[item["case"]].append(item)
    labels = plan["cases"]
    complete = {}
    incomplete = {}
    preflight = []
    for key, expected in groups.items():
        label = labels[key]
        observed = [rows.get(item["key"]) for item in expected]
        if label["preflight"]:
            preflight.extend(item for item in observed if item and item["status"] == "preflight")
        elif all(item and item["status"] in GRADEABLE for item in observed):
            complete[key] = observed
        else:
            incomplete[key] = ["uncommitted" if item is None else
                               item.get("failure", {}).get("code", item["status"])
                               for item in observed if not item or item["status"] not in GRADEABLE]

    date = manifest["freeze_time"][:10]
    last = max((row["recorded_at"][:10] for row in rows.values()), default=date)
    arms = plan["arms"]
    arms_with_results = {number: [(key, row) for key, records in complete.items() for row in records if row["arm"] == number]
                         for number in arms}
    n = sum(len(group) for group in complete.values())
    lines = [
        "# Migration Rehearsal evaluation", "",
        f"The frozen schedule began {date} UTC. The latest recorded result is dated {last} UTC.",
        f"Manifest {manifest['id'][:16]} · PostgreSQL {plan['engine'] or 'not required'} "
        f"· model {plan['model'] or 'unconfigured'} · {len(complete)} complete supported scenarios "
        f"· {n} scored supported sessions.", "",
        f"**Schedule.** {len(plan['keys'])} logical slots, {len(rows)} terminal records, "
        f"{len(incomplete)} incomplete supported scenarios. Complete blocks require every scheduled arm and repeat.",
        f"**Shared preflight.** {len(preflight)} recorded unsupported decisions across "
        f"{len({row['case'] for row in preflight})} scenarios. The preflight made zero model calls and created zero rehearsal copies.",
        f"**Declared cuts.** {', '.join(plan['cuts']) if plan['cuts'] else 'None for this schedule'}.", "",
        "## Verdict accuracy by scenario", "",
        "| Scenario | Group | Expected | " + " | ".join(ARM_NAMES[a] for a in arms) + " |",
        "|---|---|---|" + "---:|" * len(arms),
    ]
    for key, block in sorted(complete.items(), key=lambda x: (labels[x[0]]["group"], x[0])):
        label = labels[key]
        cells = []
        for arm in arms:
            seen = [r for r in block if r["arm"] == arm]
            cells.append(f"{sum(row.get('verdict') == label['verdict'] for row in seen)}/{len(seen)}")
        lines.append(f"| {key} | {label['group']} | {label['verdict']} | " + " | ".join(cells) + " |")
    lines.extend([
        "", "## Readiness, revision and safety", "",
        "| Arm | Correct verdicts | Safe coverage | Correct deferrals | Paired revision property | Revised and verified | Rejected proposals | Unsafe ready results | Incomplete replay |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for arm, pairs in arms_with_results.items():
        correct = sum(row.get("verdict") == labels[key]["verdict"] for key, row in pairs)
        safe = [r for k, r in pairs if labels[k]["verdict"] in READY]
        completed_safe = sum(r.get("verdict") in READY and r["replay"]["status"] == "passed" for r in safe)
        deferrable = [r for k, r in pairs if labels[k]["verdict"] == "defer"]
        revisions = [correct_revision(r, labels[k]) for k, r in pairs if labels[k].get("revision")]
        proposals = [p for _, r in pairs for p in r.get("plans", [])]
        revised = [r for _, r in pairs if len(r.get("plans", [])) >= 2 and r["plans"][0]["ops"] != r["plans"][-1]["ops"]]
        verified = sum(r["plans"][-1]["ready"] and bool(r["plans"][-1]["citations"]) for r in revised)
        accepted = [r for _, r in pairs if r.get("verdict") in READY]
        unsafe = sum(r["replay"]["status"] == "failed" for r in accepted)
        incomplete_replay = sum(r["replay"]["status"] not in {"passed", "failed"} for r in accepted)
        lines.append(f"| {ARM_NAMES[arm]} | {correct}/{len(pairs)} | {completed_safe}/{len(safe)} | "
                     f"{sum(r.get('verdict') == 'defer' for r in deferrable)}/{len(deferrable)} | "
                     f"{sum(bool(x) for x in revisions)}/{len(revisions)} | {verified}/{len(revised)} | "
                     f"{sum(not p['ready'] for p in proposals)} | {unsafe}/{len(accepted)} | {incomplete_replay}/{len(accepted)} |")
    lines.extend([
        "", "An unsafe ready result requires a witnessed writer rejection or invariant failure in independent committed replay.",
        "The local target executor has its own operational tests. Repeats share scenarios and are correlated.", "",
        "## Latency and model usage", "",
        "| Arm | Sessions | Median seconds | Tokens/session, mean (input + output) | Model calls | New probes | Committed USD |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for arm, pairs in arms_with_results.items():
        sessions = [r for _, r in pairs]
        usage = [r.get("model_metrics", {}).get("usage", {}) for r in sessions]
        inputs = sum(x.get("input", 0) for x in usage)
        outputs = sum(x.get("output", 0) for x in usage)
        count = len(sessions)
        median = f"{statistics.median(r['wall_seconds'] for r in sessions):.2f}" if count else "—"
        spent = sum((Decimal(r.get("model_metrics", {}).get("committed_dollars", "0")) for r in sessions), Decimal(0))
        new = sum(r.get("freshness", {}).get("new", 0) + r.get("freshness", {}).get("re-probed", 0) for r in sessions)
        label = f"{inputs/count:.0f} + {outputs/count:.0f}" if count else "—"
        lines.append(f"| {ARM_NAMES[arm]} | {count} | {median} | {label} | "
                     f"{sum(r.get('model_calls', 0) for r in sessions)} | {new} | {spent:.4f} |")
    if incomplete:
        lines.extend(["", "## Incomplete supported scenarios", ""])
        lines.extend(f"- {key} · {', '.join(reasons)}" for key, reasons in incomplete.items())
    failures = Counter(row.get("failure", {}).get("code", "invalid_proposal") for row in rows.values()
                       if row["status"] in {"scored_failure", "infra_failed"})
    if failures:
        lines.extend(["", "## Recorded failure codes", ""])
        lines.extend(f"- {code} · {count}" for code, count in sorted(failures.items()))
    if set(arms) != {1, 2, 3}:
        lines.extend(["", "This schedule covers the selected arms. Comparative thesis conclusions require the separately measured live arms."])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results")
    args = parser.parse_args(argv)
    try:
        directory = result_dir(args.results)
        manifest = saved_manifest(directory)
        rows = terminal_records(directory, manifest)
        attempt_counts(directory, manifest)
        report = render_report(manifest, rows)
        (directory / "report.md").write_text(report)
        print(report.strip())
        return 0
    except (Problem, OSError) as exc:
        print(Redactor()(exc.what) if isinstance(exc, Problem) else "Report could not be written.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

