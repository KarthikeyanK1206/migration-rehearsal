"""Version 2 replay: required events have stable identities and complete coverage.

The original replay.py remains frozen for archive reproducibility.
"""

import psycopg

from app.catalog import write_row


# These checks intentionally use explicit SQL and order assertions outside verifier.py.
def observed_result(conn, assertion, row_id, expected=None):
    parameters = (row_id,)
    if assertion == "preserved":
        query = "SELECT count(*)=1 AS ok FROM public.orders WHERE id=%s"
    elif assertion == "completed":
        query = "SELECT normalized_reference='late-h02' AS ok FROM public.orders WHERE id=%s"
    elif assertion == "repair":
        query = """SELECT normalized_reference IN ('repair-d02','repair-h02') AS ok
                   FROM public.orders WHERE id=%s"""
    elif assertion == "filled":
        query = "SELECT normalized_reference IS NOT NULL AS ok FROM public.orders WHERE id=%s"
    elif assertion == "distinct":
        query = """SELECT count(*)=1 AS ok FROM public.orders WHERE normalized_reference =
                   (SELECT normalized_reference FROM public.orders WHERE id=%s)"""
    elif assertion == "written_equals":
        query = """SELECT normalized_reference='update-h07' AS ok FROM public.orders WHERE id=%s"""
    elif assertion == "repaired_equals" and isinstance(expected, str):
        query = "SELECT normalized_reference=%s AS ok FROM public.orders WHERE id=%s"
        parameters = (expected, row_id)
    else:
        raise ValueError(f"Unrecognized replay assertion {assertion}")
    result = conn.execute(query, parameters).fetchone()
    return bool(result and result["ok"])


# CAP:independent_replay
def replay(engine, plan, events):
    if not plan or not plan["ready"]:
        return {"status": "not_required", "checks": []}
    identities = [event.get("event_id", f"event-{i}") for i, event in enumerate(events)]
    if not events or len(set(identities)) != len(identities):
        return {"status": "incomplete", "checks": [], "reason": "empty or duplicate event identities"}
    missing = [identities[i] for i, event in enumerate(events) if event["phase"] not in ["P0", *plan["ops"]]]
    if missing:
        return {"status": "incomplete", "checks": [], "skipped": missing}
    fixture_rows = engine.settings.fixture_rows
    checks = []
    delayed = []
    inserted = []
    order = plan["ops"]
    phase = "P0"
    passed = True
    try:
        with engine.isolated(order, "independent_replay") as conn:
            for phase in ("P0", *order):
                engine.check_deadline()
                if phase != "P0":
                    engine.apply(conn, phase)
                for index, event in enumerate(events):
                    if phase != event["phase"]:
                        continue
                    writer, op = event["writer"], event["op"]
                    if not engine.retire_schedule(phase)[writer]:
                        return {"status": "incomplete", "checks": checks, "reason": "replay writer schedule differs"}
                    row_id = fixture_rows + 7000 + index if op == "insert" else index + 30
                    with conn.transaction():
                        written = write_row(conn, engine.spec, writer, op, row_id, event["reference"])
                    if written != 1:
                        return {"status": "failed", "checks": checks + [{"phase": phase, "assertion": "single_write",
                                                                        "passed": False}]}
                    if op == "insert":
                        inserted.append(row_id)
                    if event["assert"] in {"repair", "completed", "repaired_equals"}:
                        delayed.append((event, row_id, identities[index]))
                    else:
                        ok = observed_result(conn, event["assert"], row_id)
                        checks.append({"event_id": identities[index], "phase": phase, "assertion": event["assert"], "passed": ok})
                        passed &= ok
            for event, row_id, event_id in delayed:
                assertion = event["assert"]
                ordered = all(p in order for p in ("P2", "P2c", "P3")) and order.index("P2") < order.index("P2c") < order.index("P3")
                ok = ordered and observed_result(conn, assertion, row_id, event.get("expected"))
                checks.append({"event_id": event_id, "phase": event["phase"], "assertion": assertion, "passed": ok})
                passed &= ok
            n = conn.execute("SELECT count(*) AS n FROM public.orders").fetchone()["n"]
            checks.append({"phase": phase, "assertion": "expected_row_membership",
                           "passed": n == fixture_rows + len(inserted)})
            passed &= n == fixture_rows + len(inserted)
    except psycopg.Error as exc:
        code = exc.sqlstate
        if code and code.startswith("23"):
            checks.append({"phase": phase, "assertion": "writer_or_constraint", "passed": False, "sqlstate": code})
            return {"status": "failed", "checks": checks}
        return {"status": "incomplete", "checks": checks, "reason": code or "connection_error"}
    return {"status": "passed" if passed else "failed", "checks": checks}

