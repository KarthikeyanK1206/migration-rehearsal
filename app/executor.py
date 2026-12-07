"""Apply one approved intent and fence an uncertain transaction outcome."""

from contextlib import contextmanager
import threading
import time

import psycopg

from . import catalog
from .approvals import authority
from .db import fingerprint
from .errors import Problem, unavailable
from .identity import digest
from .spec import Spec


class Executor:
    # CAP:executor
    def __init__(self, store, transition, target_id, after_target_commit=lambda: None):
        self.store = store
        self.db = store.db
        self.transition = transition
        self.target_id = target_id
        self.after_target_commit = after_target_commit
        self.lease = 3 if target_id == "target_app" else 4

    def stored_execution(self, conn, *, untouched=False):
        query = """
            SELECT e.*,a.run_id,a.state AS approval_state,a.binding, c.approval_id AS consumed
            FROM executions e JOIN approvals a ON a.id=e.approval_id
            LEFT JOIN consumptions c ON c.execution_id=e.id AND c.approval_id=a.id
            WHERE e.target_id=%s AND e.state='running'
            """
        if untouched:
            query += " AND e.started_at IS NULL"
        return conn.execute(query + " FOR UPDATE OF e", (self.target_id,)).fetchone()

    def recover(self):
        with self.store.exclusive(self.lease, required=False) as lease:
            if not lease:
                return
            with self.store.connect() as conn:
                self.store.target(conn, self.target_id, lock=True)
                row = self.stored_execution(conn)
                if not row:
                    return
                started = row["started_at"] is not None
                detail = {
                    **row["progress"], "confirmed_receipts": len(row["receipts"]),
                    "uncertain_operation": row["progress"].get("current_phase") if started else None,
                    "issue": {"code": "interrupted", "what": "The process stopped during an authorized execution.",
                              "fix": "Run make target CONFIRM=1 and request a new approval." if started
                              else "Start a new rehearsal at the verified target prefix."},
                }
                self.close(conn, row, "blocked" if started else "failed", detail, fence=started)

    def close(self, conn, row, state, detail, *, fence):
        conn.execute("UPDATE executions SET state=%s,progress=%s WHERE id=%s",
                     (state, self.store.json(detail), row["id"]))
        conn.execute("""
            UPDATE targets SET state=%s,execution_id=%s WHERE id=%s AND execution_id=%s
            """, ("blocked" if fence else "ready", row["id"] if fence else None, self.target_id, row["id"]))
        run = self.store.run(conn, row["run_id"], lock=True)
        self.transition(conn, run, f"execution_{state}")
        self.store.event(conn, row["run_id"], f"execution_{state}", approval_id=row["approval_id"],
                         execution_id=row["id"], detail=detail)

    @contextmanager
    def monitor(self, pid, observed, timeouts):
        stop = threading.Event()

        def watch():
            try:
                with self.db.connect("mr_executor", self.target_id, autocommit=True, timeouts=timeouts) as reader:
                    while not stop.wait(0.04):
                        value = reader.execute("SELECT pg_blocking_pids(%s) AS pids", (pid,)).fetchone()
                        observed.update(value["pids"])
            except psycopg.Error:
                return

        thread = threading.Thread(target=watch, daemon=True, name="target-lock-observer")
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=0.3)

    def advance(self, execution_id, progress, receipt=None, spec=None, *, batch_receipt=None):
        with self.store.connect() as conn:
            target = self.store.target(conn, self.target_id, lock=True)
            if target["state"] != "executing" or target["execution_id"] != execution_id:
                raise Problem("target_drift", "The execution lost its target claim.", recovery="unknown")
            if receipt:
                prefix = list(target["prefix"])
                if receipt["phase"] not in prefix:
                    prefix.append(receipt["phase"])
                generation = target["generation"] + 1
                receipt["generation"] = generation
                conn.execute("""
                    UPDATE targets SET generation=%s,prefix=%s,transform=%s,fingerprint=%s WHERE id=%s
                    """, (generation, self.store.json(prefix), spec.transform, receipt["fingerprint"], self.target_id))
            additional = [receipt or batch_receipt] if receipt or batch_receipt else []
            conn.execute("UPDATE executions SET progress=%s,receipts=receipts||%s WHERE id=%s",
                         (self.store.json(progress), self.store.json(additional), execution_id))

    def perform_next(self):
        with self.store.exclusive(self.lease, required=False) as worker:
            if worker is None:
                return False
            with self.store.connect() as conn:
                target = self.store.target(conn, self.target_id, lock=True)
                row = self.stored_execution(conn, untouched=True)
                if not row:
                    return False
                conn.execute("UPDATE executions SET started_at=clock_timestamp() WHERE id=%s", (row["id"],))
            self.execute(row, target)
            return True

    def execute(self, row, target):
        intent = row["intent"]
        bound = intent["binding"]
        spec = Spec.model_validate(intent["spec"])
        execution_id = row["id"]
        timeouts = bound["settings"]
        current_phase = None
        operation_receipts = 0
        batch_receipts = 0
        unrecorded = False
        observed = set()
        success_verification = None
        progress = {"done": [], "rows": 0, "checkpoint": None, "confirmed_batches": 0}
        deadline = time.monotonic() + self.db.settings.deadline_seconds

        def check_deadline():
            if time.monotonic() >= deadline:
                raise Problem("deadline_exceeded", "The execution reached its wall-clock deadline.", recovery="partial")

        def after_commit(batch):
            nonlocal unrecorded, batch_receipts
            unrecorded = True
            self.after_target_commit()
            if batch:
                progress["checkpoint"] = batch["checkpoint"]
                progress["rows"] += batch["changed"]
                progress["confirmed_batches"] += 1
                self.advance(execution_id, progress, batch_receipt={
                    "kind": "batch", "phase": current_phase, "checkpoint": batch["checkpoint"],
                    "rows": batch["changed"], "scanned": batch["scanned"],
                })
                batch_receipts += 1
                unrecorded = False

        try:
            approved = (
                row["approval_state"] == "consumed" and row["consumed"] == row["approval_id"]
                and row["binding"] == digest(authority(intent)) and bound["target"] == self.target_id
                and target["state"] == "executing" and target["execution_id"] == execution_id
                and bound["target_generation"] == target["generation"] and target["prefix"] == bound["prefix"]
                and bound["target_fingerprint"] == target["fingerprint"]
                and bound["settings"] == self.db.settings.execution_settings()
            )
            if not approved:
                raise Problem("approval_ineligible", "There is no matching consumed execution intent.")
            self.advance(execution_id, progress)
            with self.db.connect("mr_executor", self.target_id, autocommit=True, timeouts=timeouts) as target_conn:
                pid = target_conn.info.backend_pid
                for step in intent["ops"]:
                    current_phase = step["phase"]
                    if current_phase not in intent["delta"]:
                        continue
                    check_deadline()
                    if step["sql"] != catalog.rendered_sql(current_phase, spec.transform):
                        raise Problem("approval_ineligible", "The typed operation differs from the approved SQL.")
                    progress.update(current_phase=current_phase, rows=0, checkpoint=None)
                    self.advance(execution_id, progress)
                    observed.clear()
                    with self.monitor(pid, observed, timeouts):
                        if fingerprint(target_conn) != step["pre"]:
                            raise Problem("target_drift", "The pre-operation schema changed.", recovery="unknown")

                        def check_post(batch):
                            if batch is None and fingerprint(target_conn) != step["post"]:
                                raise Problem("target_drift", "The operation did not yield the approved schema.")

                        catalog.execute_operation(
                            target_conn, current_phase, spec.transform, batch_size=timeouts["batch_size"],
                            before_commit=check_post, after_commit=after_commit, check_deadline=check_deadline,
                            timeouts=timeouts,
                        )
                    progress["done"].append(current_phase)
                    progress["current_phase"] = None
                    receipt = {"kind": "operation", "phase": current_phase, "fingerprint": step["post"],
                               "rows": progress["rows"], "checkpoint": progress["checkpoint"]}
                    self.advance(execution_id, progress, receipt, spec)
                    unrecorded = False
                    operation_receipts += 1
            with self.db.connect("mr_reader", self.target_id, timeouts=timeouts) as reader:
                success_verification = catalog.measure(
                    reader, spec, True, self.db.settings.fixture_rows, self.db.settings.fixture_rows,
                )
                last = intent["ops"][-1]
                if (fingerprint(reader) != last["post"] or not success_verification["row_count_preserved"]
                        or any(success_verification[k] for k in ("source_nulls", "duplicates"))
                        or (intent["verdict"] == "finalize_ready"
                            and any(success_verification[k] for k in ("nulls", "drift")))):
                    raise Problem("verification_failed", "The target failed its final invariant checks.",
                                  "Run make target CONFIRM=1, then request a new approval.", recovery="partial")
            state, fence, detail = "done", False, {**progress, "verification": success_verification}
        except (Problem, psycopg.Error, RuntimeError, OSError) as exc:
            code = exc.sqlstate if isinstance(exc, psycopg.Error) else getattr(exc, "code", None)
            unknown = (unrecorded or code is None or (isinstance(exc, Problem) and exc.recovery == "unknown")
                       or (isinstance(exc, psycopg.Error) and code.startswith("08")))
            fence = bool(unknown or operation_receipts or batch_receipts or code == "verification_failed")
            state = "blocked" if unknown else ("verification_failed" if code == "verification_failed" else "failed")
            detail = {
                **progress, "verification": success_verification, "uncertain_operation": current_phase if unknown else None,
                "confirmed_ops": operation_receipts, "confirmed_batches": batch_receipts,
                "issue": {
                    "code": code or "dependency_unavailable",
                    "what": exc.what if isinstance(exc, Problem) else f"Phase {current_phase or 'preflight'} failed.",
                    "fix": ("Run make target CONFIRM=1, then request a new approval." if fence
                            else "Start a new run at the current verified prefix."),
                    "lock_timeout_ms": timeouts["lock_timeout_ms"] if code == "55P03" else None,
                    "observed_blockers": sorted(observed) if code == "55P03" else [],
                },
            }
        with self.store.connect() as conn:
            self.store.target(conn, self.target_id, lock=True)
            self.close(conn, row, state, detail, fence=fence)
