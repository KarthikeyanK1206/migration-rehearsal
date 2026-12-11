from datetime import datetime, timezone
import re

from fastapi.testclient import TestClient
import psycopg
from pydantic import SecretStr
import pytest

from app.config import ROOT
from app.controller import Controller, HALTS, TRANSITIONS
from app.errors import Problem
from app.spec import parse_spec
from app.presentation import (GLYPHS, GUARD, JOURNEY, describe_stage, findings, focus_run, journey, journey_step,
                              signing_sheet, stage_rows, standing, status_view, summary, target_progress)
from app.web import create_app

pytestmark = pytest.mark.postgres
DEMO = (ROOT / "evals/scenarios/demo.yaml").read_text()


def token(page):
    return re.search(r'name="csrf" value="([0-9a-f]{64})"', page.text)[1]


RAW_CODES = ("awaiting_approval", "interim_only", "finalize_ready", "assessment_failed", "verification_failed",
             "cap_reached", "budget_exhausted", "deadline_exceeded")
STATE_CODES = ("queued", "running", "revalidating", "executing", "completed", "done", "failed", "interrupted",
               "pending", "approved", "consumed", "stale", "rejected", "blocked", "ready", "resetting", *RAW_CODES)


def visible(page):
    """The text a reader sees without opening any disclosure."""
    closed = re.sub(r"<details\b.*?</details>", " ", page.text, flags=re.S)
    while "<details" in closed:
        closed = re.sub(r"<details\b(?:(?!<details).)*?</details>", " ", closed, flags=re.S)
    return closed


def assert_no_raw_codes(page):
    shown = visible(page)
    for code in STATE_CODES:
        assert f"<code>{code}</code>" not in shown, code
    text = re.sub(r"<[^>]+>", " ", shown)
    for code in RAW_CODES:
        assert code not in text, code


NOW = datetime(2026, 12, 8, 3, 37, tzinfo=timezone.utc)
TARGET = {"id": "target_app", "state": "ready"}
RETIRED = {"action": "retire", "writer_since": NOW, "created_at": NOW}
REVOKED = {**RETIRED, "action": "revoke"}
DELTA = ["P1", "P2", "P2b"]
CHECKED = {"rows": 50000, "nulls": 0, "drift": 0, "duplicates": 0}


def a_run(state, verdict="interim_only", **extra):
    return {"id": "run_1", "state": state, "verdict": verdict, "revision": 1, "result": {}, "progress": {},
            "approvals": [{"id": "apr_1", "state": "pending", "revision": 1}], "updated_at": NOW, **extra}


def an_execution(state, **progress):
    return {"state": state, "delta": DELTA, "finished_at": NOW,
            "progress": {"done": DELTA if state == "done" else [], "rows": 5000, "verification": CHECKED,
                         "current_phase": None if state == "done" else "P1", **progress}}


def an_approval(state, **receipt):
    return {"state": state, "intent": {"verdict": "interim_only"}, "receipt": receipt, "created_at": NOW}


RUN_STATES = sorted({value for value in TRANSITIONS.values()} | {state for state, _ in TRANSITIONS} | set(HALTS))
CASES = {
    **{f"run-{state}": {"run": a_run(state)} for state in RUN_STATES},
    **{f"execution-{state}": {"run": a_run("executing" if state == "running" else state),
                              "execution": an_execution(state)}
       for state in ("running", "done", "failed", "verification_failed", "blocked")},
    "review-stage-2": {"run": a_run("awaiting_approval", "finalize_ready"), "retirement": RETIRED},
    "stage-2-unretired": {"run": a_run("awaiting_approval", "finalize_ready")},
    "stage-2-revoked": {"run": a_run("awaiting_approval", "finalize_ready"), "retirement": REVOKED},
    "done-stage-1-retired": {"run": a_run("done"), "execution": an_execution("done"), "retirement": RETIRED},
    "done-stage-2": {"run": a_run("done", "finalize_ready"), "execution": an_execution("done")},
    "defer": {"run": a_run("completed", "defer", result={"deferral": [{"message": "A row is missing."}]})},
    "unsupported": {"run": a_run("completed", "unsupported", result={"unsupported": ["table allows orders"]})},
    "already-applied": {"run": a_run("completed", result={"already_applied": True})},
    "assessment-failed": {"run": a_run("completed", "assessment_failed")},
    "earlier": {"run": a_run("awaiting_approval"), "newer": {"id": "run_2", "created_at": NOW}},
    **{f"approval-{state}": {"run": a_run("awaiting_approval"), "approval": an_approval(state)}
       for state in ("pending", "approved", "rejected")},
    "approval-consumed": {"run": a_run("done"), "approval": an_approval("consumed"),
                          "execution": an_execution("done")},
    "approval-consumed-failed": {"run": a_run("queued"), "approval": an_approval("consumed"),
                                 "execution": an_execution("failed")},
    "stale-replaced": {"run": a_run("awaiting_approval"), "successor": {"id": "apr_2"},
                       "approval": an_approval("stale", changed={"revision": {"old": 1, "new": 2}})},
    "stale-rechecking": {"run": a_run("revalidating"),
                         "approval": an_approval("stale", changed={"attestations": {}})},
    "stale-settled": {"run": a_run("completed"), "approval": an_approval("stale", changed={"fixture": {}})},
    "nothing-yet": {},
    "target-resetting": {"target": {"id": "target_app", "state": "resetting"}},
    "target-blocked": {"target": {"id": "target_app", "state": "blocked"}},
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_every_state_has_a_tone_label_sentence_and_action(case):
    shown = status_view(**{"target": TARGET, **case})
    assert shown["tone"] in GLYPHS and shown["glyph"] == GLYPHS[shown["tone"]]
    assert shown["label"] and shown["sentence"].strip()
    assert {"action_label", "action_href"} <= set(shown)
    assert bool(shown["action_label"]) == bool(shown["action_href"])
    words = f"{shown['label']} {shown['sentence']} {shown['action_label']} {shown['location']}"
    assert not [code for code in RAW_CODES if code in words]
    if shown["tone"] in {"failed", "blocked"} and "run" in case and not case.get("execution"):
        assert any(words in f"{shown['sentence']} {shown['location']}" for words in ("target_app", "Stage 2"))
    if shown["action_href"] == "/attestations/new":
        assert shown["guard"] == GUARD


def test_state_words_follow_the_approved_table():
    def label(name):
        return status_view(**{"target": TARGET, **CASES[name]})["label"]

    assert label("run-running") == "Rehearsing on copies"
    assert label("review-stage-2") == "Ready for review"
    assert label("done-stage-1-retired") == "Ready for Stage 2"
    assert label("stage-2-revoked") == "Retirement revoked"
    assert label("execution-failed") == "Stopped on target_app"
    assert label("run-failed") == "Rehearsal failed"
    assert label("earlier") == "Earlier rehearsal"
    stale = status_view(target=TARGET, **CASES["stale-replaced"])
    assert "the declaration changed (revision 1 → 2)" in stale["sentence"]
    done = status_view(target=TARGET, **CASES["execution-done"])
    assert "50,000 rows, 0 empty, 0 outdated" in done["sentence"]
    assert done["location"] == "Applied to target_app · 03:37 UTC · 3 of 3 steps confirmed"


def start(client, source=DEMO, mode="local"):
    page = client.get("/runs/new")
    assert page.status_code == 200
    return client.post("/runs/new", headers={"Origin": str(client.base_url).rstrip("/")},
                       data={"csrf": token(page), "specification": source, "mode": mode},
                       follow_redirects=False)


def test_browser_persists_approval_across_process_creation(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        response = start(client)
        assert response.status_code == 303
        run_url = response.headers["location"]
        assert controller.perform_next()
        assert current_step(client.get("/runs/new")) == "Describe"
        run = client.get(run_url)
        assert current_step(run) == "Review"
        assert "check violation" in run.text and "Deterministic reference" in run.text
        order = [run.text.index(words) for words in (
            "Ready for review", "What the rehearsal found", "Blocks Stage 2", "Cleanup later",
            "New checkout (v2) wrote the field correctly", "What can proceed and what must wait",
            "Must wait · Stage 2", "The change, by example", "Coverage by step and writer", "SQL for each step", "All probe receipts",
            "Model notes (untrusted)", "Activity log", "Tested scope:")]
        assert order == sorted(order)
        assert "Fill existing orders (50,000)" in run.text and "Blocks Stage 1" not in run.text
        assert "Ready for review" in run.text and "nothing changed on target_test" in run.text
        approval = re.search(r'href="(/approvals/apr_[0-9a-f]+)">Review Stage 1 for approval', run.text)[1]
        page = client.get(approval)
        for shown in (run, page, client.get("/"), client.get("/attestations/new")):
            assert_no_raw_codes(shown)
        assert page.status_code == 200 and "What you are approving" in page.text
        assert current_step(page) == "Approve" and '<span class="wide">Add and fill the field</span>' in page.text
        assert "Approve and run Stage 1 on target_test" in page.text
        order = [page.text.index(heading) for heading in (
            "What you are approving", "What this does not do", "Risk you accept", "Tested scope",
            "Exact SQL (5 statements)", "Coverage by step and writer", "Approval fingerprint (7 inputs)",
            "Model notes (untrusted)", ">Sign off<", "Reject this request…")]
        assert order == sorted(order)
        assert "Fill 50,000 existing orders, 2,500 at a time" in page.text
        forms = re.findall(r"<form.*?</form>", page.text, flags=re.S)
        assert [re.search(r'action="([^"#]+)', form)[1] for form in forms] == [
            f"{approval}/approve", f"{approval}/reject"]
        assert all('name="csrf"' in form and 'name="approver_token"' in form for form in forms)
        assert 'name="reason"' not in forms[0] and re.search(r'name="reason"[^>]*required', forms[1])
        unreasoned = client.post(approval + "/reject", headers={"Origin": settings.origin}, data={
            "csrf": token(page), "reviewer": "Local reviewer", "reason": "",
            "approver_token": settings.approver_token.get_secret_value()})
        assert unreasoned.status_code == 422
        assert re.search(r'<details id="reject" open>.*?id="form-errors".*?rejection reason', unreasoned.text, re.S)
        preserved_csrf = token(page)
        cookie = client.cookies.get("mr_review")

    renewed = Controller(test_store, "target_test")
    renewed.recover()
    with TestClient(create_app(settings, controller=renewed, worker=False), base_url=settings.origin) as client:
        client.cookies.set("mr_review", cookie)
        fields = {"csrf": preserved_csrf, "reviewer": "Local reviewer",
                  "approver_token": settings.approver_token.get_secret_value()}
        response = client.post(approval + "/approve", data=fields, headers={"Origin": settings.origin},
                               follow_redirects=False)
        assert response.status_code == 303
        assert renewed.executor.perform_next()
        duplicate = client.post(approval + "/approve", data=fields, headers={"Origin": settings.origin})
        assert duplicate.status_code == 409
        assert "Approved and used" in duplicate.text and current_step(duplicate) == "Verify"
        assert "50,000 rows" in duplicate.text
        finished = client.get(run_url)
        assert "Stage 1 applied" in finished.text and "Record old checkout retirement" in finished.text
        assert "Changes made to target_test" in finished.text and "Applied · Stage 1" in finished.text
        assert_no_raw_codes(finished)
        assert_no_raw_codes(client.get(approval))


def test_missing_model_invalid_or_unsupported_orders_preflight(test_store):
    settings = test_store.db.settings.model_copy(update={"model": "", "api_key": None})
    controller = Controller(test_store, "target_test")
    controller.settings = settings
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        missing = start(client, mode="live")
        assert missing.status_code == 503
        assert "config_missing" in missing.text and "OPENAI_API_KEY" in missing.text
        malformed = start(client, source="table: [", mode="live")
        assert malformed.status_code == 422
        assert "line 1, column" in malformed.text
        with test_store.connect() as conn:
            assert conn.execute("SELECT count(*) AS n FROM runs WHERE target_id='target_test'").fetchone()["n"] == 0
        unsupported = start(client, source=DEMO.replace("add_derived_required_column", "rename_column"), mode="live")
        assert unsupported.status_code == 303
        page = client.get(unsupported.headers["location"])
        assert "Not supported" in page.text and "change allows add_derived_required_column" in page.text
        assert "Not rehearsed · nothing changed on target_test" in page.text
        assert current_step(page) == "Rehearse · Not supported"
        assert "Tested scope:" not in page.text


def test_origin_csrf_token_and_escaping_with_redaction(test_store, capsys):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    actual = settings.approver_token.get_secret_value()
    rejected = "sentinel-value-that-is-never-echoed"
    using = DEMO.split("notes:", 1)[0] + f'notes: "Literal <em>markup</em> {actual}"\n'
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        initialized = start(client, using)
        assert initialized.status_code == 303
        assert controller.perform_next()
        run_id = initialized.headers["location"].rsplit("/", 1)[1]
        row = controller.store.run_snapshot(run_id)
        approval = "/approvals/" + row["approvals"][0]["id"]
        page = client.get(approval)
        assert "&lt;em&gt;markup&lt;/em&gt;" in page.text
        assert actual not in page.text and actual not in str(row)
        fields = {"csrf": token(page), "reviewer": "Test reviewer", "approver_token": rejected}
        bad_origin = client.post(approval + "/approve", data=fields, headers={"Origin": "http://unrelated.invalid"})
        bad_csrf = client.post(approval + "/approve", data={**fields, "csrf": rejected},
                               headers={"Origin": settings.origin})
        bad_token = client.post(approval + "/approve", data=fields, headers={"Origin": settings.origin})
        for response in (bad_origin, bad_csrf, bad_token):
            assert response.status_code == 403
            assert rejected not in response.text and actual not in response.text
        attest = client.get("/attestations/new")
        denied = client.post("/attestations/new", headers={"Origin": settings.origin}, data={
            "csrf": token(attest), "reviewer": "Test reviewer", "approver_token": rejected,
            "writer": "v1", "confirm": "yes", "since": datetime.now(timezone.utc).isoformat(),
        })
        assert denied.status_code == 403 and rejected not in denied.text
        assert controller.approvals.view(approval.rsplit("/", 1)[1])["approval"]["state"] == "pending"
    logs = capsys.readouterr()
    assert actual not in logs.out and rejected not in logs.out


def test_unavailable_recheck_keeps_pending_form_disabled(test_store, monkeypatch):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        response = start(client)
        assert controller.perform_next()
        run = controller.store.run_snapshot(response.headers["location"].rsplit("/", 1)[-1])
        approval = "/approvals/" + run["approvals"][0]["id"]

        def fail(_):
            raise Problem("dependency_unavailable", "Local check deliberately unavailable.", status=503)

        monkeypatch.setattr(test_store.db, "target_fingerprint", fail)
        view = client.get(approval)
        assert view.status_code == 200
        assert 'disabled aria-describedby="form-errors"' in view.text
        assert "recheck_unavailable" in view.text
        denied = client.post(approval + "/approve", headers={"Origin": settings.origin}, data={
            "csrf": token(view), "reviewer": "Reviewer", "approver_token": settings.approver_token.get_secret_value(),
        })
        assert denied.status_code == 503 and "recheck_unavailable" in denied.text
        assert controller.approvals.view(approval.rsplit("/", 1)[1])["approval"]["state"] == "pending"



def test_stylesheet_follows_the_component_spec():
    tokens = (ROOT / "app/static/tokens.css").read_text()
    css = (ROOT / "app/static/app.css").read_text()
    assert "--control: #7a8c8d" in tokens
    assert css.count("1px solid var(--control)") == 2  # form fields and secondary buttons
    assert "border-left: 3px" not in css and ".decision" not in css
    assert ".notice" not in css
    assert "table, .metrics, .status-band { font-variant-numeric: tabular-nums; }" in css
    assert "main p, main li, .status-band p { max-width: 68ch; }" in css
    for rule in (".findings li + li", ".split > div + div", ".example .value"):
        assert rule in css


def test_stylesheet_has_the_narrow_layouts():
    css = (ROOT / "app/static/app.css").read_text()
    narrow = css[css.index("@media (max-width: 600px)"):]
    for rule in (".journey ol { position: absolute", ".journey .narrow { display: inline; }", ".primary { width: 100%",
                 ".split { grid-template-columns: 1fr;", ".example tr { display: flex", ".fields { flex-direction: column"):
        assert rule in narrow, rule
    strip = (ROOT / "app/templates/partials/journey.html").read_text()
    assert "Step {{ at.index('current') + 1 }} of {{ at|length }}" in strip


def current_step(page):
    """The one step marked current in the journey strip."""
    marked = re.findall(r'<li class="current" aria-current="step">(.*?)</li>', page.text, flags=re.S)
    assert len(marked) == 1 and page.text.count('aria-current="step"') == 1
    return marked[0].strip()


@pytest.mark.parametrize("case, step", [
    ("run-queued", "Rehearse"), ("run-running", "Rehearse"), ("run-revalidating", "Rehearse"),
    ("run-awaiting_approval", "Review"), ("run-completed", "Review"), ("run-rejected", "Review"),
    ("run-executing", "Verify"), ("run-done", "Verify"), ("execution-failed", "Verify"),
    ("execution-verification_failed", "Verify"), ("execution-blocked", "Verify"), ("run-failed", "Rehearse"),
    ("run-interrupted", "Rehearse"), ("run-cap_reached", "Rehearse"),
])
def test_each_state_sits_on_one_journey_step(case, step):
    assert journey_step(CASES[case]["run"], CASES[case].get("execution")) == step


@pytest.mark.parametrize("name, words", [("unsupported", "Not supported"), ("assessment-failed", "Rehearsal failed")])
def test_a_request_that_was_never_rehearsed_does_not_tick_rehearse(name, words):
    run = CASES[name]["run"]
    label = status_view(target=TARGET, run=run)["label"]
    strip = journey(1, journey_step(run), label)
    assert strip["steps"][1] == {"name": "Rehearse", "state": "current", "note": words}
    assert [step["state"] for step in strip["steps"]] == ["done", "current", "todo", "todo", "todo"]


def test_applying_announces_the_step_without_the_row_count():
    shown = status_view(target=TARGET, **CASES["execution-running"])
    assert shown["sentence"] == "Step 1 of 3: Add the field as optional. 5,000 rows changed so far."
    assert shown["announce"] == "Step 1 of 3: Add the field as optional."
    assert 'data-announce="{{ view.announce }}"' in (ROOT / "app/templates/partials/status.html").read_text()


def test_stage_2_strip_reuses_the_stage_1_description():
    strip = journey(2, "Review")
    assert (strip["stage"], strip["title"]) == (2, "Make the field required")
    assert strip["steps"][0] == {"name": "Describe (from Stage 1)", "state": "done"}
    assert [step["state"] for step in strip["steps"]] == ["done", "done", "current", "todo", "todo"]
    assert [step["name"] for step in journey(1, "Describe")["steps"]] == list(JOURNEY)
    applied = {**TARGET, "prefix": ["P1", "P2", "P2b"]}
    assert describe_stage(applied, RETIRED) == 2
    assert [describe_stage(applied, record) for record in (None, REVOKED)] == [1, 1]
    assert describe_stage({**TARGET, "prefix": []}, RETIRED) == 1


def history_row(identifier, state, verdict, minute):
    when = NOW.replace(minute=minute)
    return {"id": identifier, "state": state, "verdict": verdict, "created_at": when, "updated_at": when}


def test_change_page_picks_the_rehearsal_that_explains_the_state():
    first = history_row("run_old", "completed", "defer", 1)
    second = history_row("run_new", "done", "interim_only", 2)
    runs = [first, second]
    stage_1 = {**TARGET, "prefix": ["P1", "P2", "P2b"]}
    assert focus_run(runs, [], stage_1) == second
    assert standing(first, runs, [], stage_1)["newer"] == second
    assert not standing(second, runs, [], stage_1)["newer"]
    # After a reset the history stays, but nothing is applied.
    assert focus_run([second], [], {**TARGET, "prefix": []}) is None
    final = history_row("run_final", "awaiting_approval", "finalize_ready", 50)
    records = [{**RETIRED, "created_at": NOW.replace(minute=40)}]
    assert focus_run([*runs, final], records, stage_1) == final
    assert standing(second, [*runs, final], records, stage_1)["stage2_started"]
    gate = stage_rows({1: second}, stage_1, None, {1: ("completed", "Stage 1 applied")}, {1: "03:37 UTC"})
    assert [item["state"] for item in gate] == ["Applied 03:37 UTC", "Waiting", "Waiting for old checkout"]
    assert gate[1]["links"][0]["href"] == "/attestations/new"
    assert target_progress(stage_1["prefix"]) == "Stage 1 applied, field optional"


def test_change_page_walks_from_not_started_to_ready_for_stage_2(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    secret = settings.approver_token.get_secret_value()
    headers = {"Origin": settings.origin}
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        empty = client.get("/")
        assert "Not started" in empty.text and "Describe the change" in empty.text
        assert "Earlier rehearsals" not in empty.text and ">New rehearsal<" not in empty.text
        assert "No retirement recorded" in client.get("/attestations/new").text

        response = start(client)
        assert controller.perform_next()
        run = controller.store.run_snapshot(response.headers["location"].rsplit("/", 1)[-1])
        approval = "/approvals/" + run["approvals"][0]["id"]
        ready = client.get("/")
        assert "Ready for review" in ready.text and f'href="{approval}"' in ready.text

        assert client.post(approval + "/approve", headers=headers, data={
            "csrf": token(client.get(approval)), "reviewer": "Reviewer", "approver_token": secret}).status_code == 200
        assert controller.executor.perform_next()
        applied = client.get("/")
        assert "Stage 1 applied" in applied.text and "Record old checkout retirement" in applied.text
        assert GUARD in applied.text and "Stage 1 applied, field optional" in applied.text

        recorded = client.post("/attestations/new", headers=headers, follow_redirects=False, data={
            "csrf": token(client.get("/attestations/new")), "reviewer": "Reviewer", "approver_token": secret,
            "writer": "v1", "confirm": "yes", "since": datetime.now(timezone.utc).isoformat()})
        assert recorded.status_code == 303 and recorded.headers["location"] == "/"
        gate = client.get("/")
        assert "Ready for Stage 2" in gate.text and f"/runs/new?from={run['id']}" in gate.text
        describe = client.get("/runs/new")
        assert current_step(describe) == "Rehearse" and "Describe (from Stage 1)" in describe.text
        assert_no_raw_codes(gate)
        assert_no_raw_codes(client.get("/attestations/new"))

        # A newer Stage 1 rehearsal turns the first page into a record.
        later = start(client).headers["location"]
        assert controller.perform_next()
        later_row = controller.store.run_snapshot(later.rsplit("/", 1)[-1])
        assert later_row["verdict"] == "finalize_ready"
        assert "Review Stage 2 for approval" in client.get("/").text
        again = start(client).headers["location"]
        assert controller.perform_next()
        earlier = client.get(later)
        assert "Earlier rehearsal" in earlier.text and f'href="{again}"' in earlier.text
        assert "Earlier rehearsals (1)" in client.get("/").text


def test_example_is_shown_and_explains_when_it_cannot_be_computed(test_store, monkeypatch):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        url = start(client, DEMO + '\nwriter_inputs: ["  DEMO-INPUT-20 "]\n').headers["location"]
        page = client.get(url)
        assert "The change, by example" in page.text
        assert '<span class="value">"  DEMO-INPUT-20 "</span>' in page.text
        assert '<span class="value">"demo-input-20"</span>' in page.text

        def unavailable_example(*_):
            raise psycopg.OperationalError("deliberately unavailable")

        monkeypatch.setattr("app.web.example", unavailable_example)
        fallback = client.get(url)
        assert "Values are lowercased and trimmed. Example unavailable: test data not loaded." in fallback.text


def test_summary_says_what_each_writer_does():
    assert summary(parse_spec(DEMO)) == [
        "Make `orders.normalized_reference` required. It is derived from `reference`, lowercased and trimmed.",
        "Old checkout (v1) creates orders with `reference` only and updates only the status.",
        "New checkout (v2) writes both columns."]
    dual = parse_spec((ROOT / "evals/scenarios/dual_update.yaml").read_text())
    assert summary(dual)[1] == "Old checkout (v1) creates orders with `reference` only and updates `reference` only."


def test_every_rehearse_again_action_loads_the_same_declaration():
    cases = ("run-failed", "run-interrupted", "run-budget_exhausted", "run-deadline_exceeded", "run-cap_reached",
             "execution-failed", "approval-consumed-failed", "defer", "unsupported", "approval-rejected")
    for name in cases:
        assert status_view(target=TARGET, **CASES[name])["action_href"] == "/runs/new?from=run_1", name
    review = status_view(target=TARGET, **CASES["run-awaiting_approval"])
    assert review["secondary_href"] == "/runs/new?from=run_1"


def test_describe_prefills_only_a_rehearsal_of_this_target(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    mine = DEMO.replace("Checkout pods are rolling out", "My own wording: pods are rolling out")
    fallback = "Couldn&#39;t load that rehearsal; showing the default scenario."
    fallback_text = "Couldn't load that rehearsal; showing the default scenario."
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        run_id = start(client, mine).headers["location"].rsplit("/", 1)[1]
        fresh = client.get("/runs/new")
        assert "<h1>Describe the change</h1>" in fresh.text and "My own wording" not in fresh.text
        assert "What you are about to rehearse" in fresh.text and 'href="/static/spec.txt"' in fresh.text
        assert client.get("/static/spec.txt").text.startswith("# Migration declaration")
        loaded = client.get(f"/runs/new?from={run_id}")
        assert "My own wording" in loaded.text and "From your earlier rehearsal" in loaded.text
        assert fallback_text not in loaded.text and fallback not in loaded.text
        for unknown in ("run_" + "0" * 32, "nonsense", ""):
            page = client.get("/runs/new", params={"from": unknown})
            assert page.status_code == 200 and fallback_text in page.text and "My own wording" not in page.text
        invalid = start(client, source="table: [")
        assert re.search(r'<section id="declaration-summary"[^>]* hidden>', invalid.text)

    foreign = Controller(test_store, "target_app")
    with TestClient(create_app(settings, controller=foreign, worker=False), base_url=settings.origin) as client:
        page = client.get(f"/runs/new?from={run_id}")
        assert fallback_text in page.text and "My own wording" not in page.text


def test_the_configured_planner_is_the_primary_choice(test_store):
    controller = Controller(test_store, "target_test")
    base = test_store.db.settings
    for model, key, primary in (("some-model", SecretStr("unused"), "live"), ("", None, "local")):
        settings = base.model_copy(update={"model": model, "api_key": key})
        with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
            buttons = re.findall(r"<button([^>]*)>", client.get("/runs/new").text)
            assert [re.search(r'value="(\w+)"', b)[1] for b in buttons if 'class="primary"' in b] == [primary]


def test_a_saved_probe_names_the_step_even_after_a_rate_limit_wait():
    run = a_run("running", progress={"activity": "waiting for rate limit"})
    before = status_view(target=TARGET, run=run)
    assert before["sentence"] == "Waiting for rate limit. Nothing changes on target_app."
    probed = status_view(target=TARGET, run=run, tested={"phase": "P3", "writer": "v1"})
    assert probed["sentence"] == "Testing \"Add the required check\" with old checkout. Nothing changes on target_app."


def assert_disclosures_have_stable_ids(page):
    opened = re.findall(r"<details\b([^>]*)>", page.text)
    ids = [re.search(r'id="([^"]+)"', attributes) for attributes in opened]
    assert all(ids), opened
    assert len({match[1] for match in ids}) == len(ids)


def test_waiting_display_separates_the_clock_from_what_is_announced(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        url = start(client).headers["location"]
        queued = client.get(url)
        band = re.search(r'<section id="run-status".*?</section>', queued.text, re.S)[0]
        assert 'tabindex="-1"' in band and "aria-live" not in band
        assert queued.text.count('id="status-announce" aria-live="polite"') == 1
        assert re.search(r"Elapsed \d+ s</p>", band)
        assert "Spent" not in band and "Planner limits" not in band

        progress = {"iterations": 2, "tool_calls": 5, "model_calls": 3, "spent": "0.0125", "last_tool": "run_probe",
                    "limits": {"iterations": 12, "tool_calls": 40, "model_calls": 20}}
        with test_store.connect() as conn:
            conn.execute("UPDATE runs SET mode='live',progress=%s WHERE id=%s",
                         (test_store.json(progress), url.rsplit("/", 1)[1]))
        fragment = client.get(url + "/status").text
        assert re.search(r"Elapsed \d+ s · Spent \$0\.0125 of the \$\S+ cap</p>", fragment)
        assert "Iterations" not in visible_text(fragment) and "run_probe" not in visible_text(fragment)
        assert '<details id="planner-limits"><summary>Planner limits</summary>' in fragment
        assert_disclosures_have_stable_ids(client.get(url))
    css = (ROOT / "app/static/app.css").read_text()
    assert "@keyframes" not in css and "animation: activity" not in css


def visible_text(html):
    return re.sub(r"<details\b.*?</details>", " ", html, flags=re.S)


def test_decision_forms_hand_focus_to_the_next_page(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    secret = settings.approver_token.get_secret_value()
    headers = {"Origin": settings.origin}

    def forms(page):
        return {re.search(r'action="([^"#]+)', form)[1]: "data-focus-status" in form.split(">")[0]
                for form in re.findall(r"<form.*?</form>", page.text, flags=re.S)}

    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        url = start(client).headers["location"]
        assert controller.perform_next()
        approval = "/approvals/" + controller.store.run_snapshot(url.rsplit("/", 1)[1])["approvals"][0]["id"]
        page = client.get(approval)
        assert forms(page) == {approval + "/approve": True, approval + "/reject": True}
        for shown in (page, client.get(url), client.get("/")):
            assert_disclosures_have_stable_ids(shown)

        retirement = client.get("/attestations/new")
        assert forms(retirement) == {"/attestations/new": True}
        client.post("/attestations/new", headers=headers, data={
            "csrf": token(retirement), "reviewer": "Reviewer", "approver_token": secret, "writer": "v1",
            "confirm": "yes", "since": datetime.now(timezone.utc).isoformat()})
        recorded = client.get("/attestations/new")
        (revoke, focused), = forms(recorded).items()
        assert revoke.endswith("/revoke") and focused
        assert_disclosures_have_stable_ids(recorded)
        done = client.post(revoke, headers=headers, follow_redirects=False,
                           data={"csrf": token(recorded), "reviewer": "Reviewer", "approver_token": secret})
        assert done.status_code == 303 and done.headers["location"] == "/"


def test_rejection_posts_from_its_own_form(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        response = start(client)
        assert controller.perform_next()
        run = controller.store.run_snapshot(response.headers["location"].rsplit("/", 1)[-1])
        approval = "/approvals/" + run["approvals"][0]["id"]
        rejected = client.post(approval + "/reject", headers={"Origin": settings.origin}, data={
            "csrf": token(client.get(approval)), "reviewer": "Local reviewer", "reason": "Wait for the rollout",
            "approver_token": settings.approver_token.get_secret_value()})
        assert rejected.status_code == 200
        assert "Rejected by Local reviewer" in rejected.text and "Wait for the rollout" in rejected.text
        assert "Sign off" not in rejected.text
        assert_no_raw_codes(rejected)


def receipt(phase, writer, operation, outcome="pass", code=None, condition="baseline", validity="valid"):
    return {"id": f"ev_{phase}_{writer}_{operation}_{condition}", "phase": phase, "writer": writer,
            "operation": operation, "outcome": outcome, "code": code, "condition": condition,
            "validity": validity}


def test_findings_use_the_declared_scope_and_merge_cleanup_steps():
    evidence = [
        receipt("P1", "v1", "insert", code="legacy_null"), receipt("P2", "v1", "insert", code="legacy_null"),
        receipt("P2", "v1", "insert", code="legacy_null", condition="sample"),
        receipt("P2", "v2", "insert"), receipt("P2", "v2", "update"),
        receipt("P2", "v2", "insert", "invariant_failed", "not_null", condition="null_source"),
        receipt("P4", "v2", "insert", "rejected", "23514", validity="invalidated"),
        receipt("P3", "v1", "insert", "rejected", "23514"),
        receipt("P3", "v1", "insert", "rejected", "23514", condition="sample"),
    ]
    found = findings(evidence, ["baseline"])
    cleanup, = found["cleanup"]
    assert cleanup["sentence"] == ("Old checkout leaves the new field empty on orders it creates. "
                                   "Stage 2 repairs these rows first.")
    assert cleanup["steps"] == ["Add the field as optional", "Fill existing orders"]
    blocked, = found["blocks"]
    assert (blocked["stage"], blocked["who"], blocked["error"]) == (2, "old checkout insert", "check violation")
    assert blocked["conditions"] == 2 and blocked["steps"] == ["Add the required check"]
    assert found["passed"] == ["New checkout (v2) wrote the field correctly at every step."]
    explored = findings(evidence, ["baseline", "null_source"])
    assert [item["writer"] for item in explored["blocks"]] == ["v2", "v1"] and not explored["passed"]
    sheet = signing_sheet({
        "verdict": "interim_only", "delta": [], "ops": [], "spec": {"conditions": ["baseline"]},
        "binding": {"settings": {"batch_size": 2500, "lock_timeout_ms": 400, "statement_timeout_ms": 10000}},
        "snapshot": {"evidence": evidence},
    }, 50000)
    assert "Also explored, but not part of the verdict: null source." in sheet["untested"]
    assert "Input conditions not tested: whitespace, ascii collision, long." in sheet["untested"]


def test_an_outdated_value_is_described_without_internal_codes():
    found = findings([receipt("P2", "v1", "update", code="legacy_drift")], ["baseline"])
    assert found["cleanup"][0]["sentence"] == (
        "When old checkout changes an order's reference, the new field keeps the old value. "
        "Stage 2 repairs these rows first.")


def test_stage_2_button_names_what_becomes_required():
    shown = status_view(target=TARGET, run=a_run("awaiting_approval", "finalize_ready"),
                        approval={**an_approval("pending"), "intent": {"verdict": "finalize_ready"}})
    assert shown["action_label"] == "Approve and run Stage 2 on target_app (makes the field required)"


def test_browser_declared_inputs_are_mandatory(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    source = DEMO.replace("lower_trim", "null_if_blank") + '\nwriter_inputs: ["   "]\n'
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        response = start(client, source)
        assert response.status_code == 303
        assert controller.perform_next()
        run_id = response.headers["location"].rsplit("/", 1)[-1]
        row = controller.store.run_snapshot(run_id)
        assert row["verdict"] == "defer"
        assert not row["approvals"]
        assert row["result"]["plans"][-1]["sample_conditions"]
        page = client.get(response.headers["location"])
        assert "Required writer inputs" in page.text


def test_errors_lead_with_the_plain_sentence_and_link_to_help(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        page = start(client, source="table: [")
        band = re.search(r'<div class="status-band problem" id="form-errors" role="alert">.*?</div>', page.text, re.S)[0]
        what = re.search(r'<p class="state-label failed"><span aria-hidden="true">✕</span> <strong>(.+?)</strong>', band)[1]
        assert what and "invalid_spec" not in what
        assert band.index(what) < band.index("Error code <code>invalid_spec</code>")
        assert 'href="/help/errors#invalid_spec">What this means ›</a>' in band
        assert 'aria-describedby="form-errors"' in page.text


def test_help_errors_renders_the_recovery_document_with_its_anchors(test_store):
    controller = Controller(test_store, "target_test")
    settings = test_store.db.settings
    source = (ROOT / "docs/errors.md").read_text()
    anchors = re.findall(r'<a id="([^"]+)"></a>', source)
    with TestClient(create_app(settings, controller=controller, worker=False), base_url=settings.origin) as client:
        page = client.get("/help/errors")
        assert page.status_code == 200 and "<h1>Errors and recovery</h1>" in page.text
        assert "target_drift" in anchors
        assert re.findall(r'<tr id="([^"]+)"', page.text) == anchors
        assert "Durable states</h2>" in page.text and "&lt;a id" not in page.text and "|---" not in page.text
        assert "script-src 'self'; font-src 'self'" in page.headers["content-security-policy"]
        assert "style=" not in page.text and "<style" not in page.text
        assert client.post("/help/errors").status_code == 405


def test_reset_help_links_to_the_matching_anchor():
    template = (ROOT / "app/templates/partials/status.html").read_text()
    assert 'href="/help/errors#target_drift"' in template
