from datetime import datetime, timezone
import re

from fastapi.testclient import TestClient
import pytest

from app.config import ROOT
from app.controller import Controller
from app.errors import Problem
from app.web import create_app

pytestmark = pytest.mark.postgres
DEMO = (ROOT / "evals/scenarios/demo.yaml").read_text()


def token(page):
    return re.search(r'name="csrf" value="([0-9a-f]{64})"', page.text)[1]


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
        run = client.get(run_url)
        assert "23514 check violation" in run.text and "Deterministic reference" in run.text
        approval = re.search(r'href="(/approvals/apr_[0-9a-f]+)">Review approval', run.text)[1]
        page = client.get(approval)
        assert page.status_code == 200 and "What will run" in page.text
        assert "Approve and apply 3 ops to target_test" in page.text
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
        assert "Verified on target" in duplicate.text
        assert "50000 rows" in duplicate.text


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
        assert "unsupported" in page.text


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
