"""Loopback-only review and attestation forms for the disposable target."""

from contextlib import asynccontextmanager, suppress
from datetime import datetime
import hashlib
import hmac
import re
import secrets
import threading
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import psycopg
from starlette.concurrency import run_in_threadpool

from .config import ROOT
from .consequences import STATE_NAMES
from .controller import Controller
from .db import Database
from .errors import Problem, unavailable
from .guards import Ledger
from .identity import canonical
from .presentation import (STAGE_NAMES, TRANSFORM_WORDS, clock, describe_stage, example, findings, focus_run, journey,
                           journey_step, latest_by_stage, moment, never_rehearsed, reference_page, signing_sheet, split, stage_of,
                           stage_rows, standing, status_view, step_sql, summary, target_progress, tested_scope,
                           waiting_for_old_checkout, where)
from .spec import MAX_SPEC_BYTES, parse_spec
from .store import ACTIVE, Store
from .verifier import matrix, plan_diff

PRESETS = {
    "demo": ("Checkout rollout", "demo.yaml"),
    "dual_update": ("v1 updates references", "dual_update.yaml"),
}
# Short words for tables, the activity log and error titles. Page status comes from status_view().
LABELS = {
    "queued": "Queued", "running": "Rehearsing on copies", "revalidating": "Re-checking",
    "awaiting_approval": "Ready for review", "executing": "Applying to the target", "completed": "Finished",
    "done": "Applied", "rejected": "Rejected", "pending": "Waiting for your approval",
    "approved": "Approved, starting", "consumed": "Approved and used", "stale": "Expired",
    "blocked": "Locked for safety", "failed": "Failed", "verification_failed": "Applied, check failed",
    "interrupted": "Interrupted", "cap_reached": "Spending cap reached", "budget_exhausted": "Step limit reached",
    "deadline_exceeded": "Time limit reached", "ready": "Ready", "resetting": "Maintenance in progress",
    "csrf_failed": "Form verification failed", "approver_denied": "Review authorization failed",
}
VERDICT_WORDS = {
    "interim_only": "Stage 1 can proceed", "finalize_ready": "Stage 2 can proceed", "defer": "Can't proceed yet",
    "unsupported": "Not supported", "assessment_failed": "Rehearsal failed",
}
COOKIE = "mr_review"
MAX_FORM = 45_000


def label(state):
    return LABELS.get(state, state.replace("_", " ").capitalize())


def preset_content(key):
    return (ROOT / "evals/scenarios" / PRESETS[key][1]).read_text()


def decorate(result, declaration):
    plans = result.get("plans", [])
    first = plans[0] if plans else None
    final = plans[-1] if plans else None
    conditions = declaration.get("conditions", ["baseline"])
    evidence = result.get("evidence", [])
    lookup = {item["id"]: item for item in evidence}
    changed = plan_diff(first, final)
    for row in changed:
        row["references"] = [(ref, lookup.get(ref)) for ref in row["citations"]]
    return {
        "first": first, "final": final, "final_matrix": matrix(final, first, evidence, conditions),
        "first_matrix": matrix(first, final, evidence, conditions) if first != final else [],
        "changed": changed, "evidence": evidence, "lookup": lookup,
        "writer_inputs": declaration.get("writer_inputs", []),
    }


def create_app(settings, *, controller=None, worker=True):
    store = controller.store if controller else Store(Database(settings))
    controller = controller or Controller(store)
    templates = Jinja2Templates(directory=ROOT / "app/templates")
    templates.env.filters.update(state_label=label, safe_json=canonical,
                                 number=lambda value: f"{value:,}",
                                 verdict_words=lambda verdict: VERDICT_WORDS.get(verdict, "—"))
    templates.env.globals.update(sqlstates=STATE_NAMES, active_states=(*ACTIVE, "executing"))

    @asynccontextmanager
    async def lifespan(_app):
        stop = threading.Event()
        if worker:
            thread = threading.Thread(target=controller.work, args=(stop,), name="migration-workflow", daemon=True)
            thread.start()
        try:
            yield
        finally:
            if worker:
                stop.set()
                controller.pending.set()
                await run_in_threadpool(thread.join, 5)

    app = FastAPI(title="Migration Rehearsal", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=ROOT / "app/static"), name="static")
    key = settings.csrf_secret.get_secret_value().encode()
    expected_origin = urlsplit(settings.origin)

    def token(nonce):
        return hmac.new(key, nonce.encode(), hashlib.sha256).hexdigest()

    def render(request, name, status=200, **context):
        nonce = request.cookies.get(COOKIE)
        created = not nonce or len(nonce) != 43 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in nonce)
        if created:
            nonce = secrets.token_urlsafe(32)
        # Hash-bound snapshot values and user input are redacted before Jinja autoescaping.
        clean = store.redact(context)
        response = templates.TemplateResponse(
            request, name + ".html", {"csrf": token(nonce), **clean}, status_code=status,
        )
        if created:
            response.set_cookie(COOKIE, nonce, httponly=True, samesite="strict", path="/")
        return response

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; "
            "img-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def error_view(request, exc):
        return render(request, "error", exc.status, title=label(exc.code), error=exc.envelope())

    @app.exception_handler(Problem)
    async def problem_view(request, exc):
        return error_view(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_view(request, _exc):
        return error_view(request, Problem("invalid_form", "The request fields are invalid.", status=422))

    @app.exception_handler(psycopg.Error)
    async def db_error_view(request, _exc):
        return error_view(request, unavailable())

    def audit_refusal(code):
        with suppress(psycopg.Error), store.connect() as conn:
            store.event(conn, None, "form_refused", code=code)

    async def form(request):
        origin = request.headers.get("origin", "")
        try:
            observed = urlsplit(origin)
            host = urlsplit("http://" + request.headers.get("host", ""))
            accepted = (
                observed.scheme == "http" and observed.hostname in {"localhost", "127.0.0.1"}
                and not observed.path and not observed.query and not observed.fragment
                and observed.username is None and observed.port == expected_origin.port
                and host.hostname == observed.hostname and host.port == observed.port
            )
        except ValueError:
            accepted = False
        if not accepted:
            await run_in_threadpool(audit_refusal, "csrf_failed")
            raise Problem("csrf_failed", "The form must come from the local browser page.",
                          "Open this service locally and reload the form.", status=403)
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
            raise Problem("invalid_form", "Use the browser form encoding.", status=422)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > MAX_FORM:
                raise Problem("invalid_form", "The request exceeded the form size limit.", status=422)
        try:
            data = parse_qs(raw.decode(), keep_blank_values=True, max_num_fields=12, strict_parsing=True,
                            errors="strict")
            if any(len(values) != 1 for values in data.values()):
                raise ValueError("Duplicate fields")
        except (UnicodeError, ValueError):
            raise Problem("invalid_form", "The form contains invalid or duplicate fields.", status=422) from None
        values = {name: item[0] for name, item in data.items()}
        submitted = values.pop("csrf", "")
        nonce = request.cookies.get(COOKIE, "")
        if len(nonce) != 43 or not hmac.compare_digest(submitted.encode(), token(nonce).encode()):
            await run_in_threadpool(audit_refusal, "csrf_failed")
            raise Problem("csrf_failed", "Form expired. Reload the page and submit again.",
                          "The review action was not recorded.", status=403)
        return values

    async def reviewer(values):
        submitted_token = values.pop("approver_token", "")
        if not hmac.compare_digest(submitted_token.encode(), settings.approver_token.get_secret_value().encode()):
            await run_in_threadpool(audit_refusal, "approver_denied")
            raise Problem("approver_denied", "The approver token did not match.",
                          "Use the approver token in the local .env.", status=403)
        name = values.get("reviewer", "").strip()
        if not name or len(name) > 80 or any(not char.isprintable() for char in name):
            raise Problem("invalid_form", "Enter a reviewer name up to 80 characters.", status=422)
        return store.redact(name)

    def facts(run, approval_id=None):
        """Read what the status words need. Nothing here changes state."""
        with store.connect() as conn:
            target = store.target(conn, controller.target_id)
            retirement = store.latest_attestation(conn, controller.target_id)
            execution = conn.execute("""
                SELECT e.id,e.state,e.progress,e.receipts,e.intent->'delta' AS delta,c.consumed_at,
                  (SELECT max(v.created_at) FROM events v WHERE v.run_id=a.run_id
                     AND v.data->>'execution_id'=e.id AND v.event<>'approval_consumed') AS finished_at
                FROM executions e JOIN approvals a ON a.id=e.approval_id
                LEFT JOIN consumptions c ON c.execution_id=e.id
                WHERE a.run_id=%s AND (%s::text IS NULL OR a.id=%s) ORDER BY e.created_at DESC LIMIT 1
                """, (run["id"], approval_id, approval_id)).fetchone()
            tested = conn.execute("""
                SELECT result->>'phase' AS phase,result->>'writer' AS writer FROM evidence
                WHERE source_run=%s AND created_at >= COALESCE((SELECT max(created_at) FROM events
                  WHERE run_id=%s AND event='rehearsal_started'), '-infinity')
                ORDER BY created_at DESC LIMIT 1
                """, (run["id"], run["id"])).fetchone() if run["state"] == "running" else None
        return {"target": target, "retirement": retirement, "execution": execution, "tested": tested,
                "cap": settings.dollar_cap, "deadline": settings.deadline_seconds}

    def history():
        """Every rehearsal of this target, without its evidence, plus the retirement records."""
        with store.connect() as conn:
            runs = conn.execute("""
                SELECT r.id,r.state,r.verdict,r.mode,r.created_at,r.updated_at,
                  (SELECT a.id FROM approvals a WHERE a.run_id=r.id ORDER BY a.created_at DESC LIMIT 1) AS approval_id
                FROM runs r WHERE r.target_id=%s ORDER BY r.updated_at DESC LIMIT 100
                """, (controller.target_id,)).fetchall()
            return runs, store.attestations(conn, controller.target_id)

    def waited(run):
        """Seconds in the current state, by the database clock, so every poll can show it."""
        with store.connect() as conn:
            return conn.execute("""
                SELECT greatest(0, floor(extract(epoch FROM now() - COALESCE(
                  CASE WHEN %s THEN (SELECT max(created_at) FROM events
                                     WHERE run_id=%s AND event='rehearsal_started') END,
                  %s))))::int AS seconds
                """, (run["state"] == "running", run["id"], run["updated_at"])).fetchone()["seconds"]

    def run_view(run, known=None):
        known = known or facts(run)
        runs, attestations = history()
        row = next((item for item in runs if item["id"] == run["id"]), None)
        place = standing(row, runs, attestations, known["target"]) if row else {}
        view = status_view(run, **known, **place)
        if run["state"] in ACTIVE:
            view |= {"elapsed": waited(run), "cap": str(settings.dollar_cap)}
        return view, place.get("stage", 1)

    def summarize(source):
        """None when the declaration cannot be read or is outside the supported change."""
        try:
            spec = parse_spec(source)
        except Problem:
            return None
        return None if spec.unsupported() else summary(spec)

    def earlier_declaration(run_id):
        """The declaration of a rehearsal on this target, or None."""
        if not re.fullmatch(r"run_[0-9a-f]{32}", run_id):
            return None
        with store.connect() as conn:
            try:
                run = store.run(conn, run_id)
            except Problem:
                return None
        return run["specification"] if run["target_id"] == controller.target_id else None

    def new_page(request, source=None, problem=None, selected="demo", missing=False):
        prepared = [{"id": key, "label": value[0], "yaml": preset_content(key),
                     "summary": summarize(preset_content(key))} for key, value in PRESETS.items()]
        source = preset_content(selected) if source is None else source[:MAX_SPEC_BYTES]
        with store.connect() as conn:
            stage = describe_stage(store.target(conn, controller.target_id),
                                   store.latest_attestation(conn, controller.target_id))
        return render(request, "run_new", problem.status if problem else 200, title="Describe the change",
                      journey=journey(stage, "Describe" if stage == 1 else "Rehearse"),
                      source=source, summary=summarize(source), missing=missing,
                      selected=selected, prepared=prepared, error=problem.envelope() if problem else None,
                      model_ready=bool(settings.model and settings.api_key))

    def change_example(declaration):
        """One read-only query. None means the page explains that the example is unavailable."""
        try:
            with store.db.connect("mr_reader", controller.target_id) as conn:
                return example(conn, declaration)
        except psycopg.Error:
            return None

    def run_page(request, run_id, problem=None, edited=None):
        run = store.run_snapshot(run_id)
        known = facts(run)
        view, stage = run_view(run, known)
        shown = decorate(run["result"], run["declaration"])
        verdict = None if run["state"] in ACTIVE else run.get("verdict")
        plans = run["result"].get("plans") or [{}]
        # An active run still holds the previous revision's receipts, so none are summarised yet.
        report = None if run["state"] in ACTIVE or not shown["evidence"] else findings(
            shown["evidence"], run["declaration"].get("conditions"), plans[-1].get("enforcement_reason"))
        done = bool(known["execution"]) and known["execution"]["state"] == "done"
        unlinked = [item for item in run["result"].get("deferral", []) if not item.get("evidence_id")]
        title = "Rehearsal" if run.get("verdict") == "unsupported" else STAGE_NAMES[stage]
        return render(request, "run", problem.status if problem else 200, title=title,
                      run=run, view=view,
                      journey=journey(stage, journey_step(run, known["execution"]),
                                      view["label"] if never_rehearsed(run) else None),
                      example=None if run.get("verdict") == "unsupported" else change_example(run["declaration"]),
                      derivation=TRANSFORM_WORDS.get(run["declaration"].get("transform"), "derived from reference"),
                      error=problem.envelope() if problem else None, edited=edited, stage=stage,
                      report=report, ready=verdict in ("interim_only", "finalize_ready"), unlinked=unlinked[:8],
                      active=run["state"] in ACTIVE, unrehearsed=never_rehearsed(run),
                      split=split(shown["final"], verdict, settings.fixture_rows, done,
                                  retired=(known["retirement"] or {}).get("action") == "retire",
                                  complete="P5" in known["target"]["prefix"]),
                      sql_steps=step_sql(shown["final"], run["declaration"].get("transform")),
                      execution_where=where(known["execution"], run["target_id"]) if known["execution"] else None,
                      freshness=run["result"].get("freshness"),
                      coverage=tested_scope(run["declaration"], shown["evidence"], settings.fixture_rows),
                      variant=preset_content("dual_update"), **shown)

    def approval_page(request, approval_id, problem=None, rejecting=False):
        view = controller.approvals.view(approval_id)
        eligibility = view.pop("eligibility")
        approval = view["approval"]
        intent = approval["intent"]
        status = problem.status if problem else 200
        issue = problem or (eligibility.problem if approval["state"] == "pending" else None)
        run = view["run"]
        known = facts(run, approval_id)
        with store.connect() as conn:
            decided = conn.execute("""
                SELECT max(created_at) AS at FROM events WHERE run_id=%s AND event='approval_rejected'
                  AND data->>'approval_id'=%s
                """, (run["id"], approval_id)).fetchone()["at"]
        details = {**approval, "decided_at": decided,
                   "consumed_at": (known["execution"] or {}).get("consumed_at")}
        # A stale request whose run is re-checking also shows the run's own live status.
        recheck = run_view(run)[0] if approval["state"] == "stale" and run["state"] in ACTIVE else None
        execution_where = where(known["execution"], run["target_id"]) if known["execution"] else None
        sheet = signing_sheet(intent, settings.fixture_rows)
        step = {"pending": "Approve", "approved": "Verify", "consumed": "Verify"}.get(
            approval["state"]) or journey_step(run, known["execution"])
        return render(request, "approval", status, title="Approval", execution_where=execution_where, **view,
                      journey=journey(sheet["stage"], step),
                      approval_enabled=eligibility.state == "eligible" and approval["state"] == "pending",
                      decision_error=issue.envelope() if issue else None, recheck=recheck,
                      view=status_view(run, details, successor=view["successor"], **known),
                      sheet=sheet, rejecting=rejecting,
                      **decorate(intent["snapshot"], intent["spec"]))

    def attestation_page(request, problem=None):
        with store.connect() as conn:
            records = store.attestations(conn, controller.target_id)
            target = store.target(conn, controller.target_id)
            pending = conn.execute("""
                SELECT a.id,a.created_at FROM approvals a JOIN runs r ON r.id=a.run_id
                WHERE r.target_id=%s AND a.state='pending' ORDER BY a.created_at LIMIT 50
                """, (controller.target_id,)).fetchall()
        pending = [{**item, "opened": moment(item["created_at"])} for item in pending]
        return render(request, "attestation_new", problem.status if problem else 200, title="Old writer retirement",
                      records=records, target=target, pending=pending, error=problem.envelope() if problem else None)

    @app.get("/")
    def home(request: Request):
        runs, attestations = history()
        with store.connect() as conn:
            target = store.target(conn, controller.target_id)
            focus = focus_run(runs, attestations, target)
            run = declared = None
            if focus:
                run = {**store.run(conn, focus["id"]), "approvals": store.approvals(conn, focus["id"])}
            if runs:
                declared = store.run(conn, (focus or runs[0])["id"])["declaration"]
        retirement = attestations[-1] if attestations else None
        latest = latest_by_stage(runs, attestations)
        applied_at, labels = {}, {}
        for stage, item in latest.items():
            with store.connect() as conn:
                full = {**store.run(conn, item["id"]), "approvals": store.approvals(conn, item["id"])}
            known = facts(full)
            shown = status_view(full, **known, **standing(item, runs, attestations, target))
            labels[stage] = (shown["tone"], shown["label"])
            if known["execution"] and known["execution"]["state"] == "done":
                applied_at[stage] = clock(known["execution"]["finished_at"])
        if run:
            view, _ = run_view(run)
        elif "P5" in target["prefix"]:
            view = status_view(target=target) | {
                "tone": "completed", "glyph": "✓", "label": "Change complete",
                "sentence": f"normalized_reference is now required on {target['id']}.",
                "action_label": None, "action_href": None}
        else:
            view = status_view(target=target)
        if retirement and retirement["action"] == "revoke" and target["prefix"] and "P5" not in target["prefix"] \
                and (not run or run["state"] not in (*ACTIVE, "executing")) and target["state"] == "ready":
            view = waiting_for_old_checkout(retirement)
        shown = {item["id"] for item in latest.values()}
        earlier = [{**item, "stage": stage_of(item, attestations), "started": moment(item["created_at"])}
                   for item in runs if item["id"] not in shown]
        transform = target["transform"] or (declared or {}).get("transform") or "lower_trim"
        return render(request, "home", title="Change", target=target, view=view,
                      run=run or {"id": "", "state": "", "progress": {}},
                      derivation=TRANSFORM_WORDS.get(transform, transform),
                      rows=stage_rows(latest, target, retirement, labels, applied_at),
                      progress=target_progress(target["prefix"]), earlier=earlier)

    @app.get("/healthz")
    def health():
        checks = store.db.checks(controller.target_id)
        try:
            Ledger(settings.ledger_path, settings.dollar_cap).audit()
            checks["ledger"] = True
        except Problem:
            checks["ledger"] = False
        checks["dollar_cap"] = settings.dollar_cap > 0
        ok = all(checks.values())
        body = {"status": "ready" if ok else "unavailable", "checks": checks,
                "model": "configured" if settings.model and settings.api_key else "not configured"}
        if not ok:
            body["error"] = unavailable().envelope()
        return JSONResponse(body, status_code=200 if ok else 503)

    @app.get("/help/errors")
    def help_errors(request: Request):
        return render(request, "help_errors", title="Errors and recovery",
                      **reference_page((ROOT / "docs/errors.md").read_text()))

    @app.get("/runs/new")
    def new(request: Request, preset: str = "demo", earlier: str | None = Query(None, alias="from")):
        selected = preset if preset in PRESETS else "demo"
        if earlier is None:
            return new_page(request, selected=selected)
        source = earlier_declaration(earlier)
        if source is None:
            return new_page(request, missing=True)
        return new_page(request, source, selected="loaded")

    @app.post("/runs/new")
    async def start(request: Request):
        fields = await form(request)
        source = fields.get("specification", "")
        mode = fields.get("mode", "live")
        try:
            if mode not in {"live", "local"}:
                raise Problem("invalid_form", "Select a rehearsal mode.", status=422)
            run_id = await run_in_threadpool(controller.start, source, mode=mode)
        except Problem as exc:
            return new_page(request, source, exc)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/runs/{run_id}")
    def run_detail(request: Request, run_id: str):
        return run_page(request, run_id)

    @app.get("/runs/{run_id}/status")
    def status(request: Request, run_id: str):
        with store.connect() as conn:
            run = {**store.run(conn, run_id), "approvals": store.approvals(conn, run_id)}
        return render(request, "partials/status", run=run, view=run_view(run)[0])

    @app.post("/runs/{run_id}/declarations")
    async def declarations(request: Request, run_id: str):
        fields = await form(request)
        source = fields.get("specification", "")
        try:
            await run_in_threadpool(controller.edit, run_id, source)
        except Problem as exc:
            return await run_in_threadpool(run_page, request, run_id, exc, source[:MAX_SPEC_BYTES])
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/approvals/{approval_id}")
    def approval(request: Request, approval_id: str):
        return approval_page(request, approval_id)

    @app.post("/approvals/{approval_id}/{action}")
    async def respond(request: Request, approval_id: str, action: str):
        if action not in {"approve", "reject"}:
            raise Problem("not_found", "Approval action was not found.", status=404)
        fields = await form(request)
        try:
            name = await reviewer(fields)
            reason = fields.get("reason", "").strip() if action == "reject" else None
            if reason is not None and not 1 <= len(reason) <= 500:
                raise Problem("invalid_form", "Enter a rejection reason up to 500 characters.", status=422)
            await run_in_threadpool(controller.approvals.respond, approval_id, name, reject_reason=reason)
        except Problem as exc:
            # Auth failures must not refresh or expire a pending approval.
            if exc.status == 403:
                return error_view(request, exc)
            return await run_in_threadpool(approval_page, request, approval_id, exc, action == "reject")
        controller.pending.set()
        return RedirectResponse(f"/approvals/{approval_id}", status_code=303)

    @app.get("/attestations/new")
    def attestation(request: Request):
        return attestation_page(request)

    @app.post("/attestations/new")
    async def retire(request: Request):
        values = await form(request)
        try:
            name = await reviewer(values)
            if values.get("writer") != "v1" or values.get("confirm") != "yes":
                raise Problem("invalid_attestation", "Select v1 and affirm the retirement statement.", status=422)
            try:
                since = datetime.fromisoformat(values.get("since", ""))
            except ValueError:
                raise Problem("invalid_attestation", "Enter an ISO date and time with a UTC offset.", status=422) from None
            await run_in_threadpool(controller.attest, name, since)
        except Problem as exc:
            return await run_in_threadpool(attestation_page, request, exc)
        return RedirectResponse("/", status_code=303)

    @app.post("/attestations/{attestation_id}/revoke")
    async def revoke(request: Request, attestation_id: str):
        values = await form(request)
        try:
            name = await reviewer(values)
            await run_in_threadpool(controller.attest, name, None, revoke=attestation_id)
        except Problem as exc:
            return await run_in_threadpool(attestation_page, request, exc)
        return RedirectResponse("/", status_code=303)

    return app

