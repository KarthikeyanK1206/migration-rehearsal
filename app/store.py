"""Durable workflow, evidence and activity leases in the control database."""

from contextlib import contextmanager
import json

from psycopg.types.json import Jsonb

from .errors import Problem, log_event
from .identity import new_id

ACTIVE = ("queued", "running", "revalidating")


def conflict(code, what, fix="Reload the run and try again."):
    return Problem(code, what, fix, status=409)


class Store:
    def __init__(self, database):
        self.db = database
        self.redact = database.settings.redactor

    def connect(self, *, autocommit=False):
        return self.db.connect("mr_control", "control", autocommit=autocommit)

    def json(self, value):
        safe = self.redact(value)
        return Jsonb(safe, dumps=lambda obj: json.dumps(obj, default=str))

    def event(self, conn, run_id, event, **data):
        conn.execute("INSERT INTO events(run_id,event,data) VALUES(%s,%s,%s)",
                     (run_id, event, self.json(data)))
        log_event(self.redact, event, run_id=run_id, **data)

    def target(self, conn, target_id, *, lock=False):
        query = "SELECT * FROM targets WHERE id=%s" + (" FOR UPDATE" if lock else "")
        row = conn.execute(query, (target_id,)).fetchone()
        if row is None:
            raise Problem("schema_mismatch", "The local target is not registered.", "Run make up.", status=503)
        return row

    def writable_target(self, conn, target_id):
        row = self.target(conn, target_id, lock=True)
        if row["state"] in {"executing", "resetting"}:
            raise conflict("target_busy", f"Target is {row['state']}.",
                           f"Check execution {row['execution_id']}." if row["execution_id"]
                           else "Wait for maintenance to finish.")
        return row

    def run(self, conn, run_id, *, lock=False):
        query = """
            SELECT r.*, v.declaration, v.specification FROM runs r JOIN run_revisions v
              ON (v.run_id, v.revision)=(r.id, r.revision) WHERE r.id=%s
            """ + (" FOR UPDATE OF r" if lock else "")
        row = conn.execute(query, (run_id,)).fetchone()
        if not row:
            raise Problem("not_found", "Run was not found.", status=404)
        return row

    def revision(self, conn, run_id, version, spec, source):
        conn.execute("""
            INSERT INTO run_revisions(run_id,revision,declaration,specification)
            VALUES (%s,%s,%s,%s)
            """, (run_id, version, self.json(spec.model_dump()), self.redact(source)))

    def save_plan(self, run_id, version, plan):
        if run_id is None:
            return
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO plans(id,run_id,revision,ordinal,snapshot) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT (run_id,revision,ordinal) DO NOTHING
                """, (new_id("plan"), run_id, version, plan["version"], self.json(plan)))
            self.event(conn, run_id, "plan_verified" if plan["ready"] else "proposal_rejected",
                       revision=version, plan_version=plan["version"], failures=plan["failures"][:8])

    def progress(self, run_id, revision, progress):
        if run_id:
            with self.connect() as conn:
                conn.execute("""
                    UPDATE runs SET progress=progress || %s,updated_at=now()
                    WHERE id=%s AND revision=%s AND state=ANY(%s)
                    """, (self.json(progress), run_id, revision, list(ACTIVE)))

    def approvals(self, conn, run_id):
        return conn.execute("""
            SELECT id,state,receipt,revision,created_at FROM approvals
            WHERE run_id=%s ORDER BY created_at DESC LIMIT 100
            """, (run_id,)).fetchall()

    def run_snapshot(self, run_id):
        with self.connect() as conn:
            run = self.run(conn, run_id)
            approvals = self.approvals(conn, run_id)
            events = conn.execute("""
                SELECT seq,event,data,created_at FROM events
                WHERE run_id=%s ORDER BY seq DESC LIMIT 120
                """, (run_id,)).fetchall()
            execution = conn.execute("""
                SELECT e.id,e.state,e.progress,e.receipts FROM executions e
                JOIN approvals a ON a.id=e.approval_id WHERE a.run_id=%s
                ORDER BY e.created_at DESC LIMIT 1
                """, (run_id,)).fetchone()
            result = run["result"]
            if run["state"] in ACTIVE:
                ongoing = conn.execute("""
                    SELECT snapshot FROM plans WHERE run_id=%s AND revision=%s
                    ORDER BY ordinal DESC LIMIT 2
                    """, (run_id, run["revision"])).fetchall()
                if ongoing:
                    result = {**result, "plans": [x["snapshot"] for x in reversed(ongoing)]}
            return self.redact({**run, "result": result, "approvals": approvals,
                                "events": list(reversed(events)), "execution": execution})

    def latest_attestation(self, conn, target_id):
        return conn.execute("""
            SELECT id,writer,action,writer_since,reviewer,previous_id,prefix,created_at
            FROM attestations WHERE target_id=%s ORDER BY created_at DESC,id DESC LIMIT 1
            """, (target_id,)).fetchone()

    def attestations(self, conn, target_id):
        return conn.execute("""
            SELECT id,writer,action,writer_since,reviewer,previous_id,prefix,created_at FROM attestations
            WHERE target_id=%s ORDER BY created_at,id
            """, (target_id,)).fetchall()

    # CAP:memory
    def evidence(self, scope, key):
        with self.connect() as conn:
            return conn.execute("""
                SELECT * FROM evidence WHERE scope=%s AND key=%s AND result->>'outcome'<>'unknown'
                ORDER BY created_at DESC LIMIT 1
                """, (scope, key)).fetchone()

    def remember_evidence(self, scope, attempt, key, dependencies, result, run_id=None):
        evidence_id = new_id("ev")
        with self.connect() as conn:
            return conn.execute("""
                INSERT INTO evidence(id,scope,attempt,key,dependencies,result,source_run)
                VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *
                """, (evidence_id, scope, attempt, key, self.json(dependencies),
                      self.json(result), run_id)).fetchone()

    def scope_evidence(self, scope, attempt):
        with self.connect() as conn:
            return conn.execute("""
                SELECT * FROM evidence WHERE scope=%s AND attempt<>%s
                ORDER BY created_at DESC LIMIT 800
                """, (scope, attempt)).fetchall()

    def remember(self, scope, run_id, kind, body):
        memory_id = new_id("mem")
        with self.connect() as conn:
            conn.execute("INSERT INTO memory(id,scope,run_id,kind,body) VALUES(%s,%s,%s,%s,%s)",
                         (memory_id, scope, run_id, kind, self.json(body)))
        return memory_id

    def notes(self, scope):
        with self.connect() as conn:
            return conn.execute("""
                SELECT id, run_id, kind, body, created_at FROM memory
                WHERE scope=%s ORDER BY created_at DESC LIMIT 8
                """, (scope,)).fetchall()

    def clear_scope(self, scope):
        with self.connect() as conn:
            conn.execute("DELETE FROM evidence WHERE scope=%s", (scope,))
            conn.execute("DELETE FROM memory WHERE scope=%s", (scope,))

    @contextmanager
    def job_lease(self, *, interactive=False):
        with self.connect(autocommit=True) as conn:
            with conn.transaction():
                resetting = conn.execute("""
                    SELECT state FROM targets WHERE id='target_app' FOR SHARE
                    """).fetchone()
                if not resetting or resetting["state"] == "resetting":
                    raise conflict("target_busy", "Fixture and target maintenance is in progress.")
                if interactive:
                    permitted = conn.execute(
                        "SELECT pg_try_advisory_lock_shared(31049,2) AS ok"
                    ).fetchone()["ok"]
                    if not permitted:
                        raise conflict("work_busy", "An isolated evaluation or defense check is active.")
                conn.execute("SELECT pg_advisory_lock_shared(31049,1)")
                lease = conn.execute("""
                    SELECT pid,backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()
                    """).fetchone()
            yield lease

    @contextmanager
    def exclusive(self, key, *, required=True):
        with self.connect(autocommit=True) as conn:
            ok = conn.execute("SELECT pg_try_advisory_lock(31049,%s) AS ok", (key,)).fetchone()["ok"]
            if required and not ok:
                raise conflict("work_busy", "Another worker holds the local execution lease.")
            yield conn if ok else None

