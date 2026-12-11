"""Words for backend states. Read-only: nothing here decides what may run."""

import re

from psycopg import sql

from .catalog import DATA_PHASES, PHASES, TABLE, TRANSFORM_SQL, rendered_sql, transform
from .consequences import STATE_NAMES, consequence
from .spec import CONDITIONS
from .store import ACTIVE

GLYPHS = {"progress": "⋯", "pending": "→", "blocked": "‖", "failed": "✕", "expired": "↺", "completed": "✓"}
JOURNEY = ("Describe", "Rehearse", "Review", "Approve", "Verify")
STEP_TITLES = {
    "P0": "Initial schema", "P1": "Add the field as optional", "P2": "Fill existing orders",
    "P2b": "Refill orders created meanwhile", "P2c": "Repair empty and outdated values",
    "P3": "Add the required check", "P4": "Check existing rows", "P5": "Make the field required",
}
WRITER_WORDS = {"v1": "old checkout", "v2": "new checkout"}
STAGES = {"interim_only": 1, "finalize_ready": 2}
STAGE_NAMES = {1: "Stage 1 · Add and fill the field", 2: "Stage 2 · Make the field required"}
EXECUTION_FAILURES = ("failed", "verification_failed", "blocked")
GUARD = ("Do this only after the last old checkout instance has stopped. "
         "Recording it expires pending approvals.")
ANCHOR = re.compile(r'<a id="([a-z0-9_]+)"></a>')
# Ordered: the first changed field explains an expired request.
CHANGE_WORDS = {
    "revision": "the declaration changed", "spec": "the declaration changed",
    "contract_v1": "how old checkout writes changed", "contract_v2": "how new checkout writes changed",
    "attestations": "the retirement record changed",
    "target_generation": "{target} changed since the rehearsal",
    "prefix": "{target} changed since the rehearsal",
    "target_fingerprint": "{target} changed since the rehearsal", "target": "{target} changed since the rehearsal",
    "fixture": "the test data changed", "evidence": "the test results changed", "plan": "the plan changed",
    "settings": "the execution limits changed", "semantics": "the rehearsal tooling changed",
}


STAGE_2_STEPS = ("P2c", "P3", "P4", "P5")
CHECK_NAMES = {
    "not_null": "missing value", "derived_equals": "value differs from the transform",
    "unique": "duplicate value", "row_count_preserved": "row count changed",
}
PASSED = {
    "v1": "Old checkout (v1) writes were accepted at every tested step.",
    "v2": "New checkout (v2) wrote the field correctly at every step.",
}


# Approved copy for the cleanup findings. The stored receipt keeps the consequence the rehearsal wrote.
CLEANUP_SENTENCES = {
    ("legacy_null", "v1", "insert"):
        "Old checkout leaves the new field empty on orders it creates. Stage 2 repairs these rows first.",
    ("legacy_drift", "v1", "update"):
        "When old checkout changes an order's reference, the new field keeps the old value. "
        "Stage 2 repairs these rows first.",
}


def finding_sentence(item):
    return (CLEANUP_SENTENCES.get((item["code"], item["writer"], item["operation"]))
            or consequence(item["code"] or "unknown", item["writer"], item["operation"]))


def in_scope(evidence, conditions, cited=None):
    """The receipts a verdict rests on: valid, and declared, sampled or cited as the reason."""
    scope = {*(conditions or ["baseline"]), "sample"}
    return [item for item in evidence if item.get("validity") == "valid"
            and (item["condition"] in scope or item["id"] == cited)]


def findings(evidence, conditions=None, cited=None):
    """Group receipts from every phase into what blocks, what needs cleanup and what passed.

    Blocks keep one item per step. Cleanup merges steps, so one repair reads as one finding.
    """
    valid = in_scope(evidence, conditions, cited)
    order = {phase: index for index, phase in enumerate(("P0", *PHASES))}
    grouped = {}
    for item in sorted(valid, key=lambda row: order.get(row["phase"], 0)):
        blocks = item["outcome"] in ("rejected", "invariant_failed") or item["id"] == cited
        if not blocks and not (item["outcome"] == "pass" and item["code"] in ("legacy_null", "legacy_drift")):
            continue
        group = "blocks" if blocks else "cleanup"
        key = (group, item["phase"] if blocks else None, item["writer"], item["operation"], item["code"])
        found = grouped.setdefault(key, {
            "group": group, "writer": item["writer"], "stage": 2 if item["phase"] in STAGE_2_STEPS else 1,
            "sentence": finding_sentence(item),
            "steps": [], "conditions": set(), "id": item["id"],
            "who": f"{WRITER_WORDS[item['writer']]} {item['operation']}",
            "error": STATE_NAMES.get(item["code"]) or CHECK_NAMES.get(item["code"]),
        })
        if item["id"] == cited:
            found["id"] = cited
        if STEP_TITLES[item["phase"]] not in found["steps"]:
            found["steps"].append(STEP_TITLES[item["phase"]])
        found["conditions"].add(item["condition"])
    items = [{**found, "conditions": len(found["conditions"])} for found in grouped.values()]
    passed = [PASSED[writer] for writer in ("v1", "v2")
              if (own := [row for row in valid if row["writer"] == writer])
              and all(row["outcome"] == "pass" and not row["code"] and row["id"] != cited for row in own)]
    return {"blocks": [x for x in items if x["group"] == "blocks"],
            "cleanup": [x for x in items if x["group"] == "cleanup"], "passed": passed}


def tested_scope(spec, evidence, rows):
    """What the rehearsal covered, and what it did not."""
    conditions = spec.get("conditions") or ["baseline"]
    inputs = len(spec.get("writer_inputs") or [])
    tested = [f"{', '.join(c.replace('_', ' ') for c in conditions)} inputs"]
    if inputs:
        tested.append(f"{inputs} declared writer {'input' if inputs == 1 else 'inputs'}")
    probed = {item["condition"] for item in evidence if item.get("validity") == "valid"}
    outside = [c for c in CONDITIONS if c not in conditions]
    explored = [c.replace("_", " ") for c in outside if c in probed]
    skipped = [c.replace("_", " ") for c in outside if c not in probed]
    gaps = [f"Also explored, but not part of the verdict: {', '.join(explored)}." if explored else "",
            f"Input conditions not tested: {', '.join(skipped)}." if skipped else ""]
    return {
        "scope": (f"Rehearsed on copies with v1 and v2 as declared, {', '.join(tested)}, {rows:,} synthetic rows. "
                  "Writers not declared here were not tested."),
        "untested": " ".join(filter(None, gaps)),
    }


def step_sentence(phase, rows, batch):
    pace = f", {batch:,} at a time" if phase in DATA_PHASES and batch else ""
    return {
        "P1": "Add normalized_reference as an optional field",
        "P2": f"Fill {rows:,} existing orders{pace}",
        "P2b": f"Refill any orders still empty{pace}",
        "P2c": f"Repair empty and outdated values{pace}",
        "P3": "Add a check that rejects an empty normalized_reference on new writes",
        "P4": "Check that existing orders pass it",
        "P5": "Make normalized_reference required",
    }[phase]


def duration(milliseconds):
    seconds, rest = divmod(milliseconds, 1000)
    return f"{seconds} s" if seconds and not rest else f"{milliseconds:,} ms"


def signing_sheet(intent, rows):
    """The plain-language parts of an approval, derived from the bound intent."""
    stage = STAGES.get(intent["verdict"], 1)
    limits = intent["binding"]["settings"]
    evidence = intent["snapshot"].get("evidence", [])
    spec = intent["spec"]
    conditions = spec.get("conditions") or ["baseline"]
    found = findings(evidence, conditions,
                     (intent["snapshot"].get("plans") or [{}])[-1].get("enforcement_reason"))
    if stage == 1:
        risks = [item["sentence"] for item in (*found["cleanup"], *found["blocks"])]
    else:
        # Stage 2 repairs the earlier debt itself, so only the reliance on retirement remains.
        risks = [item["sentence"] for item in found["blocks"]]
        risks.append("This relies on the record that old checkout has stopped. If it is still running, "
                     "its new orders will be rejected.")
    statements = sum(len(step["sql"]) for step in intent["ops"] if step["phase"] in intent["delta"])
    return {
        "stage": stage,
        "steps": [step_sentence(phase, rows, limits["batch_size"]) for phase in intent["delta"]],
        "ops": [step for step in intent["ops"] if step["phase"] in intent["delta"]],
        "applied": [STEP_TITLES[step["phase"]] for step in intent["ops"] if step["phase"] not in intent["delta"]],
        "statements": statements,
        "limits": (f"Each lock wait stops after {duration(limits['lock_timeout_ms'])} and each statement "
                   f"after {duration(limits['statement_timeout_ms'])}."),
        "not_done": ("It does not make the field required. That is Stage 2, after old checkout is retired."
                     if stage == 1 else "It completes the change. Nothing is left for a later step."),
        "risks": list(dict.fromkeys(risks)),
        **tested_scope(spec, evidence, rows),
    }


def stage_of(run, attestations=()):
    """A verdict names its stage. Without one, the retirement record at the start of the run does."""
    if run.get("verdict") in STAGES:
        return STAGES[run["verdict"]]
    before = [row for row in attestations if row["created_at"] <= run["created_at"]]
    return 2 if before and before[-1]["action"] == "retire" else 1


def never_rehearsed(run):
    """The request finished without a rehearsal: unsupported, or the assessment failed."""
    return run["state"] == "completed" and run.get("verdict") in ("unsupported", "assessment_failed")


def journey_step(run, execution=None):
    """The journey step a rehearsal is on."""
    state = run["state"]
    if never_rehearsed(run):
        return "Rehearse"
    if state in ("awaiting_approval", "completed", "rejected"):
        return "Review"
    broke = (state in EXECUTION_FAILURES and bool(execution) and execution["state"] == state
             and not (run.get("result") or {}).get("failure"))
    return "Verify" if state in ("executing", "done") or broke else "Rehearse"


def journey(stage, current, note=None):
    """The five-step strip. Stage 2 reuses the Stage 1 description. A note labels the current step."""
    at = JOURNEY.index(current)
    return {"stage": stage, "title": STAGE_NAMES[stage].split(" · ")[1], "steps": [
        {"name": name + (" (from Stage 1)" if stage == 2 and name == "Describe" else ""),
         "state": "done" if index < at else "current" if index == at else "todo",
         **({"note": note} if note and index == at else {})}
        for index, name in enumerate(JOURNEY)]}


def describe_stage(target, retirement):
    """A new description is for Stage 2 only once Stage 1 is applied and old checkout is retired."""
    prefix = set(target["prefix"])
    return 2 if retired(retirement) and INTERIM_STEPS <= prefix and "P5" not in prefix else 1


def split(plan, verdict, rows, done, *, retired=False, complete=False):
    """What this rehearsal lets proceed, and what stays behind the retirement gate."""
    if not plan or verdict not in STAGES:
        return None
    stage = STAGES[verdict]

    def name(phase):
        return f"{STEP_TITLES[phase]} ({rows:,})" if phase == "P2" else STEP_TITLES[phase]

    already = plan.get("historic_prefix") or []
    waiting = stage == 1 and not complete
    return {
        "now_title": f"{'Applied' if done else 'Can proceed now'} · Stage {stage}",
        "now": [name(phase) for phase in plan["ops"] if phase not in already],
        "wait_title": "Must wait · Stage 2" if waiting else "",
        "wait": [name(phase) for phase in STAGE_2_STEPS] if waiting else [],
        "wait_reason": ("Old checkout retirement is recorded. Stage 2 needs its own rehearsal and approval."
                        if retired else "Waiting for: old checkout retirement"),
    }


def step_sql(plan, transform):
    if not plan or transform not in TRANSFORM_SQL:
        return []
    return [{"phase": phase, "title": STEP_TITLES[phase], "sql": rendered_sql(phase, transform)}
            for phase in plan["ops"]]


def example(conn, declaration):
    """Before and after, computed by PostgreSQL with the migration's own transform."""
    name = declaration.get("transform", "lower_trim")
    if name not in TRANSFORM_SQL:
        return None
    inputs = (declaration.get("writer_inputs") or [])[:3]
    if inputs:
        source = sql.SQL("(VALUES {}) AS source(reference)").format(
            sql.SQL(",").join([sql.SQL("(%s::text)")] * len(inputs)))
    else:
        source = sql.SQL("(SELECT reference FROM {} ORDER BY id LIMIT 2) AS source").format(TABLE)
    query = sql.SQL("SELECT reference, {} AS derived FROM {}").format(transform(name), source)
    found = conn.execute(query, inputs or None).fetchall()
    if not found:
        return None

    def row(how, source_row, value, words=None):
        return {"how": how, "reference": source_row["reference"], "value": value, "words": words}

    first = next((item for item in found if item["reference"] is not None), found[0])
    v2 = (declaration.get("writers") or {}).get("v2", {}).get("insert", "derive")
    written = {"derive": first["derived"], "wrong_derived": "incorrect-derived-value", "reference_only": None}
    return [
        *(row("Fill existing orders", item, item["derived"]) for item in found),
        row("New checkout (v2) creates an order", first, written.get(v2)),
        row("Old checkout (v1) creates an order during Stage 1", first, None, "(empty, repaired in Stage 2)"),
        row("Old checkout (v1) creates an order once the field is required", first, None, "Rejected"),
    ]


def clock(value):
    return value.strftime("%H:%M UTC") if hasattr(value, "strftime") else ""


def moment(value):
    return value.strftime("%Y-%m-%d %H:%M UTC") if hasattr(value, "strftime") else "an unrecorded time"


def sentence(text):
    text = (text or "").strip()
    return text if not text or text[-1] in ".!?\"”" else text + "."


def reference_page(text):
    """docs/errors.md as headings, paragraphs and tables. Row anchors become row ids."""
    heading, blocks = "", []
    for chunk in re.split(r"\n\s*\n", text.strip()):
        lines = chunk.strip().splitlines()
        if lines[0].startswith("# "):
            heading = lines[0][2:]
        elif lines[0].startswith("#"):
            blocks.append({"kind": "heading", "text": lines[0].lstrip("# ")})
        elif lines[0].startswith("|"):
            head, _, *body = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
            rows = []
            for cells in body:
                anchor = ANCHOR.match(cells[0])
                rows.append({"id": anchor[1] if anchor else None, "cells": [ANCHOR.sub("", cell) for cell in cells]})
            blocks.append({"kind": "table", "head": head, "rows": rows})
        else:
            blocks.append({"kind": "text", "text": " ".join(lines)})
    return {"heading": heading, "blocks": blocks}


def view(tone, label, text, action_label=None, action_href=None, location=None, **extra):
    return {"tone": tone, "glyph": GLYPHS[tone], "label": label, "sentence": text,
            "action_label": action_label, "action_href": action_href, "location": location, **extra}


def expiry_words(changed, target):
    for field, words in CHANGE_WORDS.items():
        if field in changed:
            if field == "revision":
                return f"{words} (revision {changed[field]['old']} → {changed[field]['new']})"
            return words.format(target=target)
    return "something it depends on changed"


def steps(execution):
    progress = execution.get("progress") or {}
    done = progress.get("done") or []
    return progress, done, execution.get("delta") or done


def position(phase, delta):
    return delta.index(phase) + 1 if phase in delta else 1


def applied(execution, target):
    if not execution:
        return None
    _, done, delta = steps(execution)
    parts = [f"Applied to {target}", clock(execution.get("finished_at")), f"{len(done)} of {len(delta)} steps confirmed"]
    return " · ".join(part for part in parts if part)


def where(execution, target):
    """The location line for anything that touched the target."""
    if execution.get("state") == "done":
        return applied(execution, target)
    _, done, delta = steps(execution)
    parts = [target, clock(execution.get("finished_at")), f"{len(done)} of {len(delta)} steps confirmed"]
    return " · ".join(part for part in parts if part)


def execution_failure(execution, target, again):
    progress, done, delta = steps(execution)
    issue = progress.get("issue") or {}
    phase = progress.get("current_phase") or progress.get("uncertain_operation")
    number, title = position(phase, delta), STEP_TITLES.get(phase, "before the first step")
    if execution["state"] == "blocked":
        return view("failed", "Locked for safety",
                    f"Step {number} may or may not have committed. No further changes can run until the target "
                    "is checked and reset.", location=where(execution, target), reset_help="target_drift")
    if execution["state"] == "verification_failed":
        found = progress.get("verification") or {}
        return view("failed", "Applied, check failed",
                    f"The steps ran, but the final check found {found.get('nulls', 0):,} empty, "
                    f"{found.get('drift', 0):,} outdated and {found.get('duplicates', 0):,} duplicate values on "
                    f"{target}. It is locked until reset.", location=where(execution, target), reset_help="verification")
    what = issue.get("what", "")
    if issue.get("code") in STATE_NAMES:
        what = STATE_NAMES[issue["code"]]
    return view("failed", f"Stopped on {target}",
                f"Step {number} ({title}) failed: {sentence(what)} {len(done)} of {len(delta)} steps are "
                "confirmed applied.", "Rehearse again", again, where(execution, target))


def status_view(run=None, approval=None, execution=None, target=None, retirement=None, *,
                successor=None, newer=None, stage=None, stage2_started=False, tested=None,
                cap=None, deadline=None):
    """Return tone, label, sentence and the one next action for what this page is about."""
    name = target["id"] if target else "target_app"
    target_state = target["state"] if target else "ready"
    retired = bool(retirement and retirement["action"] == "retire")
    rehearsed = f"Rehearsed on copies · nothing changed on {name}"
    unchanged = f"Nothing changed on {name}."

    if run is None and approval is None:
        if target_state == "resetting":
            return maintenance(name)
        if target_state == "blocked":
            return view("failed", "Locked for safety",
                        "No further changes can run until the target is checked and reset.",
                        reset_help="target_drift")
        return view("pending", "Not started",
                    "Describe the column you want to make required. The rehearsal runs on throwaway copies; "
                    f"{name} changes only after you approve.", "Describe the change", "/runs/new")

    state = run["state"]
    result = run.get("result") or {}
    again = f"/runs/new?from={run['id']}"
    running = state in (*ACTIVE, "executing")
    broken = bool(execution) and execution["state"] in EXECUTION_FAILURES

    if approval:
        intent = approval.get("intent") or {}
        number = STAGES.get(intent.get("verdict"), 1)
        receipt = approval.get("receipt") or {}
        decision = approval["state"]
        if decision == "stale":
            why = expiry_words(receipt.get("changed") or {}, name)
            if successor:
                return view("expired", "Expired", f"This request expired because {why}. Nothing ran.",
                            "Review the replacement request", f"/approvals/{successor['id']}", rehearsed)
            if running:
                return view("expired", "Expired",
                            f"This request expired because {why}. A new rehearsal is re-checking.",
                            "See re-check progress", f"/runs/{run['id']}", rehearsed)
            return view("expired", "Expired", f"This request expired because {why}. Nothing ran.",
                        "View the rehearsal", f"/runs/{run['id']}", rehearsed)
        if decision == "rejected":
            return rejected(receipt, approval.get("decided_at"), again, rehearsed)
        if decision == "approved":
            return view("progress", "Approved, starting",
                        f"Approved by {receipt.get('reviewer', 'a reviewer')}. Starting on {name}.")
        if decision == "pending":
            suffix = " (makes the field required)" if number == 2 else ""
            return view("pending", "Waiting for your approval",
                        f"Opened {moment(approval.get('created_at'))}. Expires if the description, the target or "
                        "the retirement record changes.", f"Approve and run Stage {number} on {name}{suffix}",
                        "#sign-off", rehearsed, in_form=True)
        if broken:
            return execution_failure(execution, name, again)
        if execution and execution["state"] == "running":
            return applying(execution, name)
        return view("completed", "Approved and used",
                    f"Approved by {receipt.get('reviewer', 'a reviewer')} at "
                    f"{moment(approval.get('consumed_at'))}.", f"See what changed on {name}",
                    f"/runs/{run['id']}", applied(execution, name))

    number = stage or STAGES.get(run.get("verdict"), 1)
    if state == "queued":
        if target_state == "resetting":
            return maintenance(name)
        return view("progress", "Queued", f"Waiting for the rehearsal worker. Nothing changes on {name}.")
    if state == "running":
        # The recorded activity is never cleared, so a saved probe result is the better account.
        wait = (run.get("progress") or {}).get("activity")
        if tested and tested.get("phase") in STEP_TITLES:
            writer = WRITER_WORDS.get(tested.get("writer"), "the writers")
            doing = f"Testing \"{STEP_TITLES[tested['phase']]}\" with {writer}."
        else:
            doing = sentence(wait.capitalize()) if wait else "Running checks on disposable copies."
        return view("progress", "Rehearsing on copies", f"{doing} Nothing changes on {name}.")
    if state == "revalidating":
        return view("progress", "Re-checking",
                    "Something this request depends on changed. Re-testing on copies before anyone can approve.")
    if state == "executing":
        return applying(execution or {}, name)
    if newer:
        return view("expired", "Earlier rehearsal",
                    f"A newer rehearsal for Stage {number} exists ({moment(newer.get('created_at'))}). "
                    "This page is a record; nothing here can be approved.",
                    "Go to the current rehearsal", f"/runs/{newer['id']}", applied(execution, name) or rehearsed)
    failure = result.get("failure") or {}
    if state in EXECUTION_FAILURES and broken and execution["state"] == state and not failure:
        return execution_failure(execution, name, again)

    if state == "done":
        checked = ((execution or {}).get("progress") or {}).get("verification")
        if number == 2:
            proof = (f" Verified: {checked['rows']:,} rows, {checked['nulls']:,} empty, {checked['drift']:,} outdated, "
                     f"{checked['duplicates']:,} duplicates." if checked else "")
            return view("completed", "Change complete",
                        f"normalized_reference is now required on {name}.{proof}",
                        location=applied(execution, name), secondary_label="Rehearse another change",
                        secondary_href="/runs/new")
        if retired and not stage2_started:
            return ready_for_stage_2(retirement, run["id"], applied(execution, name))
        proof = (f": {checked['rows']:,} rows, {checked['nulls']:,} empty, {checked['drift']:,} outdated"
                 if checked else "")
        text = f"Applied and verified on {name}{proof}."
        if retired:
            return view("completed", "Stage 1 applied", text, location=applied(execution, name))
        return view("completed", "Stage 1 applied",
                    f"{text} Old checkout can still create orders without a normalized reference until it is retired.",
                    "Record old checkout retirement", "/attestations/new", applied(execution, name), guard=GUARD)

    if state == "rejected":
        past = next((a for a in run.get("approvals", []) if a["state"] == "rejected"), {})
        return rejected(past.get("receipt") or {}, run.get("updated_at"), again, rehearsed)

    if state == "awaiting_approval":
        if number == 2 and not retired:
            return waiting_for_old_checkout(retirement, rehearsed)
        pending = next((a for a in run.get("approvals", [])
                        if a["state"] == "pending" and a["revision"] == run["revision"]), None)
        text = ("Old checkout is recorded as retired, and every tested write succeeded with the field required."
                if number == 2 else
                "Stage 1 can start now. Making the field required must wait until old checkout stops.")
        return view("pending", "Ready for review", text,
                    f"Review Stage {number} for approval" if pending else None,
                    f"/approvals/{pending['id']}" if pending else None, rehearsed,
                    secondary_label="Change the description", secondary_href=again)

    verdict = run.get("verdict")
    if state == "completed":
        if verdict == "unsupported":
            reason = sentence("; ".join(str(item) for item in result.get("unsupported", [])))
            return view("blocked", "Not supported",
                        f"This tool rehearses one change type: a required column derived from another. {reason}",
                        "Change the description", again, f"Not rehearsed · nothing changed on {name}")
        if verdict == "defer":
            first = (result.get("deferral") or [{}])[0]
            why = first.get("message") or consequence(first.get("code"), first.get("writer"), first.get("operation"))
            return view("blocked", "Can't proceed yet",
                        f"PostgreSQL rejected every allowed plan: {sentence(why)} {unchanged}",
                        "Change the description", again, rehearsed)
        if result.get("already_applied"):
            return view("completed", "Already applied", f"{name} already has this stage. Nothing ran.",
                        "Back to the change", "/", rehearsed)

    if state == "cap_reached":
        limit = f"${cap}" if cap is not None else "configured"
        return view("blocked", "Spending cap reached", f"Stopped at the {limit} spending cap. {unchanged}",
                    "Rehearse with the fixed reference plan", again, rehearsed)
    if state == "budget_exhausted":
        used = (run.get("progress") or {}).get("limits", {}).get("iterations", "allowed")
        return view("failed", "Step limit reached",
                    f"The planner used its {used} iterations without a verified plan. {unchanged}",
                    "Rehearse again", again, rehearsed)
    if state == "deadline_exceeded":
        limit = f"{deadline}-second" if deadline else "time"
        return view("failed", "Time limit reached", f"The rehearsal passed its {limit} limit. {unchanged}",
                    "Rehearse again", again, rehearsed)
    if state == "interrupted":
        what, fix = "The service restarted before the rehearsal finished.", ""
    else:
        what = failure.get("what") or "The checks could not prove a plan."
        fix = failure.get("fix", "")
    return view("failed", "Rehearsal failed", " ".join(filter(None, (sentence(what), unchanged, sentence(fix)))),
                "Rehearse again", again, rehearsed)


def maintenance(name):
    return view("progress", "Maintenance in progress",
                f"{name} is being reset. New rehearsals wait until it finishes.")


def applying(execution, name):
    progress, done, delta = steps(execution)
    phase = progress.get("current_phase")
    total = len(delta)
    number = position(phase, delta) if phase else min(len(done) + 1, total or 1)
    if phase is None and delta:
        phase = delta[number - 1]
    step = f"Step {number} of {total}: {STEP_TITLES.get(phase, 'Starting')}." if total else None
    text = f"{step} {progress.get('rows', 0):,} rows changed so far." if step else "Starting the approved steps."
    # The announcer reads the step only: a row count would be re-announced on every poll.
    return view("progress", f"Applying to {name}", text, announce=step,
                location=f"Applying to {name} · {len(done)} of {total} steps confirmed" if total else None)


def rejected(receipt, when, again, location):
    return view("expired", "Rejected",
                f"Rejected by {receipt.get('reviewer', 'a reviewer')} at {moment(when)}: "
                f"\"{receipt.get('reason', '')}\". Nothing ran.", "Change the description", again, location)


def ready_for_stage_2(retirement, run_id, location=None):
    return view("pending", "Ready for Stage 2",
                f"Old checkout is recorded as retired since {moment(retirement['writer_since'])}. "
                "Rehearse Stage 2 to test making the field required.",
                "Rehearse Stage 2", f"/runs/new?from={run_id}", location)


def waiting_for_old_checkout(retirement, location=None):
    if retirement and retirement["action"] == "revoke":
        return view("blocked", "Retirement revoked",
                    f"Old checkout may be running again (revoked {moment(retirement.get('created_at'))}). "
                    "Stage 2 can't be approved.", "Record retirement again", "/attestations/new", location,
                    guard=GUARD)
    return view("blocked", "Waiting for old checkout", "Stage 2 needs a record that old checkout has stopped.",
                "Record old checkout retirement", "/attestations/new", location, guard=GUARD)


# The Change page is derived: one migration family on one target, so no table of its own.
INTERIM_STEPS = {"P1", "P2", "P2b"}
TRANSFORM_WORDS = {
    "lower_trim": "lowercased and trimmed",
    "nfkc_lower_trim": "Unicode-normalized, lowercased and trimmed",
    "null_if_blank": "lowercased and trimmed, empty when blank",
    "nfkc_null_if_blank": "Unicode-normalized, lowercased and trimmed, empty when blank",
    "reject_non_ascii": "lowercased and trimmed, with non-ASCII values rejected",
}


INSERT_WORDS = {
    "derive": "creates orders with both columns", "reference_only": "creates orders with `reference` only",
    "wrong_derived": "creates orders with a wrong normalized value",
}
UPDATE_WORDS = {
    "derive": "updates both columns", "reference_only": "updates `reference` only",
    "wrong_derived": "updates orders with a wrong normalized value", "touch_status": "updates only the status",
}


def summary(spec):
    """A supported declaration in plain sentences. Backticks mark identifiers."""
    def writer(who, behavior):
        if behavior.insert == behavior.update == "derive":
            return f"{who} writes both columns."
        return f"{who} {INSERT_WORDS[behavior.insert]} and {UPDATE_WORDS[behavior.update]}."

    return ["Make `orders.normalized_reference` required. It is derived from `reference`, "
            f"{TRANSFORM_WORDS[spec.transform]}.",
            writer("Old checkout (v1)", spec.writers.v1), writer("New checkout (v2)", spec.writers.v2)]


def retired(retirement):
    return bool(retirement and retirement["action"] == "retire")


def latest_by_stage(runs, attestations):
    """The most recently active rehearsal for each stage. Unsupported requests never rehearsed."""
    latest = {}
    for run in sorted(runs, key=lambda row: row["updated_at"]):
        if run["verdict"] != "unsupported":
            latest[stage_of(run, attestations)] = run
    return latest


def standing(run, runs, attestations, target):
    """Where one rehearsal sits among the others."""
    stage = stage_of(run, attestations)
    latest = latest_by_stage(runs, attestations)
    current = latest.get(stage)
    earlier = (current and current["id"] != run["id"] and run["verdict"] != "unsupported"
               and run["state"] not in (*ACTIVE, "executing"))
    retirement = attestations[-1] if attestations else None
    second = latest.get(2)
    started = bool({"P2c", "P5"} & set(target["prefix"])) or bool(
        retired(retirement) and second and second["updated_at"] >= retirement["created_at"])
    return {"stage": stage, "newer": current if earlier else None, "stage2_started": started}


def focus_run(runs, attestations, target):
    """The rehearsal that explains where the change stands now, if one does."""
    newest = sorted(runs, key=lambda row: row["updated_at"], reverse=True)
    active = next((run for run in newest if run["state"] in (*ACTIVE, "executing")), None)
    if active:
        return active
    if target["state"] == "blocked":
        return next((run for run in newest if run["state"] in EXECUTION_FAILURES), None)
    prefix = set(target["prefix"])
    done = [run for run in newest if run["state"] == "done"]
    if "P5" in prefix:
        return next((run for run in done if stage_of(run, attestations) == 2), None)
    if INTERIM_STEPS <= prefix:
        retirement = attestations[-1] if attestations else None
        second = latest_by_stage(runs, attestations).get(2)
        if second and retired(retirement) and second["updated_at"] >= retirement["created_at"]:
            return second
        first = next((run for run in done if stage_of(run, attestations) == 1), None)
        if first:
            return first
    # A "done" rehearsal with nothing on the target means the target was reset since.
    return next((run for run in newest if run["state"] != "done"), None)


def row(name, tone, state, links=()):
    return {"name": name, "tone": tone, "glyph": GLYPHS[tone], "state": state,
            "links": [{"label": label, "href": href} for label, href in links]}


def stage_rows(latest, target, retirement, labels, applied_at):
    """Stage 1, the retirement gate, Stage 2: the journey on the Change page."""
    prefix = set(target["prefix"])
    rows = []
    for stage, steps_needed, final in ((1, INTERIM_STEPS, "P2b"), (2, set(PHASES), "P5")):
        run = latest.get(stage)
        links = []
        if run:
            links.append(("View rehearsal ›", f"/runs/{run['id']}"))
            if run.get("approval_id"):
                links.append(("View approval ›", f"/approvals/{run['approval_id']}"))
        if final in prefix and steps_needed <= prefix:
            when = applied_at.get(stage)
            tone, state = "completed", f"Applied {when}" if when else "Applied"
        elif stage == 2 and INTERIM_STEPS <= prefix and not retired(retirement):
            tone, state = "blocked", "Waiting for old checkout"
        elif run and run["state"] != "done" and (stage == 1 or retired(retirement)):
            tone, state = labels[stage]
        else:
            tone, state = "pending", "Not started yet"
        rows.append(row(STAGE_NAMES[stage], tone, state, links))
    if retired(retirement):
        gate = row("Gate · Old checkout retired", "completed",
                   f"Recorded since {moment(retirement['writer_since'])}")
    elif retirement:
        gate = row("Gate · Old checkout retired", "blocked", "Retirement revoked",
                   [("Record retirement ›", "/attestations/new")])
    elif INTERIM_STEPS <= prefix:
        gate = row("Gate · Old checkout retired", "blocked", "Waiting",
                   [("Record retirement ›", "/attestations/new")])
    else:
        gate = row("Gate · Old checkout retired", "pending", "Not needed yet")
    return [rows[0], gate, rows[1]]


def target_progress(prefix):
    done = set(prefix)
    if "P5" in done:
        return "Stage 2 applied, field required"
    if done - INTERIM_STEPS:
        return "Stage 2 partly applied, field optional"
    if INTERIM_STEPS <= done:
        return "Stage 1 applied, field optional"
    return "Stage 1 partly applied, field optional" if done else "No changes applied"
