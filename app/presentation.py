"""Words for backend states. Read-only: nothing here decides what may run."""

from .consequences import STATE_NAMES, consequence
from .store import ACTIVE

GLYPHS = {"progress": "⋯", "pending": "→", "blocked": "‖", "failed": "✕", "expired": "↺", "completed": "✓"}
STEP_TITLES = {
    "P0": "Initial schema", "P1": "Add the field as optional", "P2": "Fill existing orders",
    "P2b": "Refill orders created meanwhile", "P2c": "Repair empty and outdated values",
    "P3": "Add the required check", "P4": "Check existing rows", "P5": "Make the field required",
}
WRITER_WORDS = {"v1": "old checkout", "v2": "new checkout"}
STAGES = {"interim_only": 1, "finalize_ready": 2}
EXECUTION_FAILURES = ("failed", "verification_failed", "blocked")
GUARD = ("Do this only after the last old checkout instance has stopped. "
         "Recording it expires pending approvals.")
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


def clock(value):
    return value.strftime("%H:%M UTC") if hasattr(value, "strftime") else ""


def moment(value):
    return value.strftime("%Y-%m-%d %H:%M UTC") if hasattr(value, "strftime") else "an unrecorded time"


def sentence(text):
    text = (text or "").strip()
    return text if not text or text[-1] in ".!?\"”" else text + "."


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


def execution_failure(execution, target):
    progress, done, delta = steps(execution)
    issue = progress.get("issue") or {}
    phase = progress.get("current_phase") or progress.get("uncertain_operation")
    number, title = position(phase, delta), STEP_TITLES.get(phase, "before the first step")
    where = " · ".join(part for part in (target, clock(execution.get("finished_at")),
                                         f"{len(done)} of {len(delta)} steps confirmed") if part)
    if execution["state"] == "blocked":
        return view("failed", "Locked for safety",
                    f"Step {number} may or may not have committed. No further changes can run until the target "
                    "is checked and reset.", location=where, reset_help="target_drift")
    if execution["state"] == "verification_failed":
        found = progress.get("verification") or {}
        return view("failed", "Applied, check failed",
                    f"The steps ran, but the final check found {found.get('nulls', 0):,} empty, "
                    f"{found.get('drift', 0):,} outdated and {found.get('duplicates', 0):,} duplicate values on "
                    f"{target}. It is locked until reset.", location=where, reset_help="verification")
    what = issue.get("what", "")
    if issue.get("code") in STATE_NAMES:
        what = STATE_NAMES[issue["code"]]
    return view("failed", f"Stopped on {target}",
                f"Step {number} ({title}) failed: {sentence(what)} {len(done)} of {len(delta)} steps are "
                "confirmed applied.", "Rehearse again", "/runs/new", where)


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
            return view("pending", "Waiting for your approval",
                        f"Opened {moment(approval.get('created_at'))}. Expires if the description, the target or "
                        "the retirement record changes.", f"Approve and run Stage {number} on {name}",
                        "#sign-off", rehearsed, in_form=True)
        if broken:
            return execution_failure(execution, name)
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
        wait = (run.get("progress") or {}).get("activity")
        if wait:
            doing = sentence(wait.capitalize())
        elif tested and tested.get("phase") in STEP_TITLES:
            writer = WRITER_WORDS.get(tested.get("writer"), "the writers")
            doing = f"Testing \"{STEP_TITLES[tested['phase']]}\" with {writer}."
        else:
            doing = "Running checks on disposable copies."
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
        return execution_failure(execution, name)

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
    text = (f"Step {number} of {total}: {STEP_TITLES.get(phase, 'Starting')}. "
            f"{progress.get('rows', 0):,} rows changed so far." if total else "Starting the approved steps.")
    return view("progress", f"Applying to {name}", text,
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
