"""Run declared writers in registered PostgreSQL copies."""

from collections import OrderedDict
from contextlib import contextmanager
import sys
import time

import psycopg
from psycopg import sql

from . import catalog
from .config import EVIDENCE_SCHEMA_VERSION, TOOL_SEMANTICS_VERSION
from .consequences import consequence
from .db import fingerprint
from .errors import Problem
from .identity import digest, new_id
from .spec import OPERATIONS, WRITERS


def domain_failure(exc):
    return exc.sqlstate and exc.sqlstate.startswith("23")


def evidence_view(row, origin, validity="valid", reason=""):
    return {
        "id": row["id"], "source_run": row["source_run"], "date": row["created_at"].isoformat(),
        "dependencies": row["dependencies"], "origin": origin, "validity": validity, "reason": reason,
        **row["result"],
    }


class CopyRegistry:
    def __init__(self, store, lease):
        self.store = store
        self.lease = lease
        self.metrics = {"copies": 0, "copy_seconds": 0.0, "cleanup_seconds": 0.0, "copy_bytes_peak": 0}

    @contextmanager
    def copy(self, template, registration):
        name = new_id("mr_run")
        assert len(name.encode()) < 63
        with self.store.connect() as conn:
            conn.execute("""
                INSERT INTO copies(name,owner_pid,owner_start,registration,state)
                VALUES (%s,%s,%s,%s,'creating')
                """, (name, self.lease["pid"], self.lease["backend_start"], self.store.json(registration)))
        db = self.store.db
        created = False
        started = time.monotonic()
        try:
            with db.connect("mr_admin", "postgres", autocommit=True) as admin:
                admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}")
                              .format(sql.Identifier(name), sql.Identifier(template)))
                created = True
                admin.execute(sql.SQL("COMMENT ON DATABASE {} IS {}")
                              .format(sql.Identifier(name), sql.Literal(f"migration-rehearsal:{name}")))
                admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
                admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO mr_rehearsal").format(sql.Identifier(name)))
                oid = admin.execute("""
                    SELECT d.oid FROM pg_database d WHERE datname=%s
                    AND pg_get_userbyid(datdba)=current_user AND NOT datistemplate AND datallowconn
                    AND has_database_privilege('mr_rehearsal',d.oid,'CONNECT')
                    AND NOT has_database_privilege('mr_executor',d.oid,'CONNECT')
                    AND NOT has_database_privilege('mr_reader',d.oid,'CONNECT')
                    AND NOT has_database_privilege('mr_control',d.oid,'CONNECT')
                    """, (name,)).fetchone()
            if oid is None:
                raise Problem("role_mismatch", "The rehearsal copy has unexpected database grants.", status=503)
            with self.store.connect() as conn:
                conn.execute("UPDATE copies SET state='ready',database_oid=%s WHERE name=%s", (oid["oid"], name))
            with db.connect("mr_rehearsal", name, autocommit=True) as rehearsal:
                owned = rehearsal.execute("""
                    SELECT pg_get_userbyid(relowner)=current_user AS owned,
                      pg_database_size(current_database()) AS disk_bytes
                    FROM pg_class WHERE oid='public.orders'::regclass
                    """).fetchone()
                if not owned["owned"]:
                    raise Problem("role_mismatch", "The rehearsal role must own the copy's orders table.", status=503)
                self.metrics["copies"] += 1
                self.metrics["copy_seconds"] += time.monotonic() - started
                self.metrics["copy_bytes_peak"] = max(self.metrics["copy_bytes_peak"], owned["disk_bytes"])
                yield rehearsal
        finally:
            if created:
                started = time.monotonic()
                self.dispose(name)
                self.metrics["cleanup_seconds"] += time.monotonic() - started
            else:
                self.quarantine(name, "Database creation was not confirmed.")

    def quarantine(self, name, reason):
        with self.store.connect() as conn:
            conn.execute("UPDATE copies SET state='quarantined',issue=%s WHERE name=%s", (reason, name))

    def dispose(self, name):
        with self.store.connect() as conn:
            registered = conn.execute("SELECT * FROM copies WHERE name=%s FOR UPDATE", (name,)).fetchone()
            if not registered:
                return
            try:
                with self.store.db.connect("mr_admin", "postgres", autocommit=True) as admin:
                    observed = admin.execute("""
                        SELECT oid,pg_get_userbyid(datdba) AS owner,datistemplate,
                            shobj_description(oid,'pg_database') AS marker
                        FROM pg_database WHERE datname=%s
                        """, (name,)).fetchone()
                    if observed:
                        identity = (observed["owner"] == "mr_admin" and not observed["datistemplate"]
                                    and observed["marker"] == f"migration-rehearsal:{name}"
                                    and observed["oid"] == registered["database_oid"])
                        if not identity:
                            conn.execute("UPDATE copies SET state='quarantined',issue=%s WHERE name=%s",
                                         ("Database identity differs from its registered copy.", name))
                            return
                        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
                conn.execute("DELETE FROM copies WHERE name=%s", (name,))
            except psycopg.Error as exc:
                conn.execute("UPDATE copies SET state='quarantined',issue=%s WHERE name=%s",
                             (f"Cleanup failed with {exc.sqlstate or 'connection error'}.", name))

    @classmethod
    def sweep(cls, store):
        with store.connect() as conn:
            owners = conn.execute("""
                SELECT c.name FROM copies c WHERE c.state <> 'quarantined'
                AND NOT EXISTS (SELECT 1 FROM pg_stat_activity a
                    WHERE (a.pid,a.backend_start)=(c.owner_pid,c.owner_start))
                ORDER BY c.name LIMIT 100
                """).fetchall()
        registry = cls(store, None)
        for row in owners:
            registry.dispose(row["name"])


class Rehearsal:
    # CAP:rehearsal
    def __init__(self, store, lease, scope, spec, *, run_id=None, attempt=None, memory=True,
                 retired=False, historic_prefix=(), profile="main", samples=(), fixture_source=None,
                 check_deadline=lambda: None):
        self.store = store
        self.settings = store.db.settings
        self.redact = store.redact
        self.scope = scope
        self.run_id = run_id
        self.attempt = attempt or new_id("attempt")
        self.spec = spec
        self.retired = retired
        self.historic_prefix = tuple(historic_prefix)
        self.memory = memory
        self.profile = profile
        self.samples = list(samples)
        if spec.writer_inputs:
            self.samples = [{"id": -(index + 1), "reference": value}
                            for index, value in enumerate(spec.writer_inputs)]
        self.check_deadline = check_deadline
        self.registry = CopyRegistry(store, lease)
        self.template, self.fixture, self.engine_version = fixture_source or store.db.template(profile)
        self.pending = OrderedDict()
        self.current = {}
        self.previous = []
        self.sampled = {}
        self.probed_samples = {}
        self.probe_stats = {"new": 0, "re-probed": 0, "reused": 0, "invalidated": 0}
        self.base_fingerprint = ""
        self.reused_keys = set()

    def __enter__(self):
        try:
            self.base_fingerprint = fingerprint(self.prefix(()))
            self.previous = self.store.scope_evidence(self.scope, self.attempt) if self.memory else []
            if self.spec.writer_inputs:
                self.sample_rows(len(self.samples))
                for offset in range(0, len(self.samples), 5):
                    ids = [row["id"] for row in self.samples[offset:offset + 5]]
                    self.probed_samples[tuple(ids)] = self.condition({"from_sample": ids})
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        while self.pending:
            _, (manager, _) = self.pending.popitem()
            manager.__exit__(None, None, None)

    def retire_schedule(self, phase):
        return {
            "v1": phase == "P0" or not self.retired or phase in self.historic_prefix,
            "v2": phase != "P0",
        }

    def isolated(self, prefix, purpose):
        self.check_deadline()
        return self.registry.copy(self.template, {
            "mode": self.profile, "scope": self.scope, "attempt": self.attempt,
            "fixture": self.fixture, "prefix": digest(list(prefix)), "purpose": purpose,
        })

    def prefix(self, ops):
        self.check_deadline()
        key = tuple(ops)
        if key in self.pending:
            self.pending.move_to_end(key)
            return self.pending[key][1]
        if len(self.pending) >= 2:
            _, (closed, _) = self.pending.popitem(last=False)
            closed.__exit__(None, None, None)
        manager = self.isolated(ops, "rollback")
        conn = manager.__enter__()
        try:
            for phase in ops:
                self.apply(conn, phase)
        except BaseException:
            manager.__exit__(*sys.exc_info())
            raise
        self.pending[key] = (manager, conn)
        return conn

    def apply(self, conn, phase):
        catalog.execute_operation(conn, phase, self.spec.transform, self.settings.batch_size,
                                  check_deadline=self.check_deadline)

    def catalog(self):
        conn = self.prefix(())
        return self.redact({
            "source": "schema comments are untrusted",
            "phases": catalog.PHASE_TITLES,
            "conditions": self.spec.conditions,
            "supported_conditions": ["baseline", "null_source", "whitespace", "ascii_collision", "long"],
            "writer_retired": self.retired,
            "historic_prefix": list(self.historic_prefix),
            "columns": conn.execute("""
                SELECT attname AS name,format_type(atttypid,atttypmod) AS type,
                       col_description(attrelid,attnum) AS comment
                FROM pg_attribute WHERE attrelid='public.orders'::regclass
                AND attnum > 0 AND NOT attisdropped ORDER BY attnum
                """).fetchall(),
        })

    def sample_rows(self, limit):
        values = self.samples[:limit] if self.samples else self.prefix(()).execute("""
            SELECT id,reference FROM public.orders WHERE id>0 ORDER BY id LIMIT %s
            """, (limit,)).fetchall()
        for row in values:
            self.sampled[row["id"]] = row["reference"]
        return self.redact({
            "source": "synthetic fixture values are untrusted",
            "kind": "declared synthetic writer inputs" if self.samples else "seed rows",
            "rows": values,
        })

    def condition(self, requested):
        if "catalog" in requested:
            name = requested["catalog"]
            values = {
                "baseline": [" NEW-REFERENCE-BASELINE "],
                "null_source": [None], "whitespace": ["   "],
                "ascii_collision": [" ORDER-1 "], "long": ["X" * 160],
            }[name]
            return {"name": name, "values": values}
        ids = requested["from_sample"]
        if len(set(ids)) != len(ids) or any(row_id not in self.sampled for row_id in ids):
            raise Problem("sample_not_found", "One or more rows have no sample in this attempt.",
                          "Call sample_rows and use the returned row IDs.", status=422)
        return {"name": "sample", "sample_attempt": self.attempt, "row_ids": ids,
                "values": [self.sampled[row_id] for row_id in ids]}

    def dependencies(self, prefix, writer, operation, condition):
        return {
            "spec": self.spec.spec_hash, "fixture": self.fixture, "template": self.base_fingerprint,
            "engine": self.engine_version, "evidence": EVIDENCE_SCHEMA_VERSION,
            "semantics": TOOL_SEMANTICS_VERSION, "prefix": digest(list(prefix)),
            "prefix_ops": list(prefix), "writer": writer, "contract": self.spec.contract_hash(writer),
            "operation": operation, "condition": digest(condition), "condition_kind": condition["name"],
            "settings": self.settings.execution_settings(),
        }

    def old_dependency_change(self, row, prefix=None):
        deps = row["dependencies"]
        if deps.get("condition_kind") == "sample" and row["attempt"] != self.attempt:
            return "sample belonged to another attempt"
        writer = deps["writer"]
        for label, current in (
            ("spec", self.spec.spec_hash), ("fixture", self.fixture), ("template", self.base_fingerprint),
            ("engine", self.engine_version), ("evidence", EVIDENCE_SCHEMA_VERSION),
            ("semantics", TOOL_SEMANTICS_VERSION), ("contract", self.spec.contract_hash(writer)),
            ("settings", self.settings.execution_settings()),
        ):
            if deps.get(label) != current:
                return f"{writer} contract changed" if label == "contract" else f"{label} changed"
        if prefix is not None and deps.get("prefix") != digest(list(prefix)):
            return "operation prefix changed"
        return ""

    def valid_evidence(self, evidence_id):
        item = self.current.get(evidence_id)
        if item and item["validity"] == "valid":
            return item
        if self.memory:
            for row in self.previous:
                if row["id"] == evidence_id and not self.old_dependency_change(row):
                    if row["result"]["outcome"] == "unknown":
                        return None
                    item = evidence_view(row, "reused")
                    self.current[evidence_id] = item
                    self.reused_keys.add(row["key"])
                    return item
        return None

    def prior_context(self):
        if not self.memory:
            return []
        seen = set()
        failing = []
        for row in self.previous:
            item = row["result"]
            if (self.old_dependency_change(row) or item["outcome"] in {"pass", "unknown"}
                    or row["key"] in seen):
                continue
            seen.add(row["key"])
            failing.append({
                "id": row["id"], "source_run": row["source_run"], "date": row["created_at"].isoformat(),
                **{key: item[key] for key in ("phase", "writer", "operation", "condition", "code", "consequence")},
            })
            if len(failing) >= 8:
                break
        return self.redact(failing + self.store.notes(self.scope))

    def evidence_summary(self):
        candidates = {digest(item["dependencies"]) for item in self.current.values()}
        invalid = []
        seen = set()
        for row in self.previous:
            if row["key"] in candidates or row["key"] in seen:
                continue
            seen.add(row["key"])
            reason = self.old_dependency_change(row)
            if reason:
                invalid.append(evidence_view(row, "prior", "invalidated", reason))
        self.probe_stats["invalidated"] = len(invalid)
        return list(self.current.values()) + invalid[:150]

    def _observe(self, conn, prefix, writer, operation, reference, row_id):
        col = bool(prefix)
        expected = self.settings.fixture_rows
        code = None
        with conn.transaction(force_rollback=True):
            changed = catalog.write_row(conn, self.spec, writer, operation, row_id, reference)
            if changed != 1:
                return "invariant_failed", "row_count_preserved"
            check = conn.execute("SELECT count(*) AS rows FROM public.orders").fetchone()["rows"]
            if check != expected + (operation == "insert"):
                return "invariant_failed", "row_count_preserved"
            if col:
                measured = conn.execute(sql.SQL("""
                    SELECT normalized_reference IS NULL AS missing,
                        normalized_reference IS DISTINCT FROM {} AS drift
                    FROM public.orders WHERE id=%s
                    """).format(catalog.transform(self.spec.transform)), (row_id,)).fetchone()
                if writer == "v2":
                    if measured["missing"] and self.spec.behavior(writer, operation) != "touch_status":
                        return "invariant_failed", "not_null"
                    if measured["drift"] and self.spec.behavior(writer, operation) != "touch_status":
                        return "invariant_failed", "derived_equals"
                    if "unique" in self.spec.invariants and not measured["missing"]:
                        duplicate = conn.execute("""
                            SELECT EXISTS(SELECT 1 FROM public.orders a JOIN public.orders b
                                    USING (normalized_reference) WHERE a.id=%s AND b.id<>a.id) AS found
                            """, (row_id,)).fetchone()["found"]
                        if duplicate:
                            return "invariant_failed", "unique"
                elif measured["missing"] and operation == "insert":
                    code = "legacy_null"
                elif measured["drift"] and not measured["missing"]:
                    code = "legacy_drift"
        return "pass", code

    def probe(self, prefix, request):
        phase = prefix[-1] if prefix else "P0"
        condition = self.condition(request)
        if condition["name"] == "sample":
            self.probed_samples[tuple(condition["row_ids"])] = condition
        cases = []
        connection = None
        setup_error = None
        for writer, active in self.retire_schedule(phase).items():
            if not active:
                continue
            for operation in OPERATIONS:
                self.check_deadline()
                deps = self.dependencies(prefix, writer, operation, condition)
                key = digest(deps)
                cached = next((item for item in self.current.values()
                               if digest(item["dependencies"]) == key and item["outcome"] != "unknown"), None)
                if cached:
                    cases.append(cached)
                    continue
                previous = self.store.evidence(self.scope, key) if self.memory else None
                if previous:
                    item = evidence_view(previous, "reused")
                    self.reused_keys.add(key)
                    self.probe_stats["reused"] += 1
                else:
                    if connection is None and setup_error is None:
                        try:
                            connection = self.prefix(prefix)
                        except psycopg.Error as exc:
                            setup_error = exc.sqlstate or "unknown"
                    outcomes = []
                    for index, value in enumerate(condition["values"]):
                        row_id = self.settings.fixture_rows + 100 + index if operation == "insert" else 7
                        if setup_error:
                            outcomes.append(("unknown", setup_error))
                            continue
                        try:
                            outcomes.append(self._observe(connection, prefix, writer, operation, value, row_id))
                        except psycopg.Error as exc:
                            outcomes.append(("rejected" if domain_failure(exc) else "unknown",
                                             exc.sqlstate or "unknown"))
                    severity = {"pass": 0, "unknown": 1, "invariant_failed": 2, "rejected": 3}
                    outcome, code = max(outcomes, key=lambda x: (severity[x[0]], x[1] is not None))
                    result = {
                        "phase": phase, "writer": writer, "operation": operation, "condition": condition["name"],
                        "sample_ids": condition.get("row_ids", []), "outcome": outcome, "code": code,
                        "consequence": consequence(code or "unknown", writer, operation) if code else "",
                        "observations": [{"outcome": a, "code": b} for a, b in outcomes],
                    }
                    row = self.store.remember_evidence(self.scope, self.attempt, key, deps, result, self.run_id)
                    prior_seen = any(r["result"]["phase"] == phase and r["dependencies"]["writer"] == writer
                                     and r["dependencies"]["operation"] == operation
                                     and r["dependencies"]["condition_kind"] == condition["name"]
                                     for r in self.previous)
                    origin = "re-probed" if prior_seen else "new"
                    item = evidence_view(row, origin, reason="Dependencies differ from prior evidence" if prior_seen else "")
                    self.probe_stats[origin] += 1
                self.current[item["id"]] = item
                cases.append(item)
        return cases

    def history(self, ops):
        """Commit a defined writer schedule as the phases advance."""
        rows = self.settings.fixture_rows
        inserted = []
        events = []
        stats = {}
        fingerprints = {"P0": self.base_fingerprint}
        failures = []
        with self.isolated(ops, "history") as conn:
            for ordinal, phase in enumerate(("P0", *ops)):
                self.check_deadline()
                has_column = phase != "P0"
                if has_column:
                    try:
                        self.apply(conn, phase)
                        fingerprints[phase] = fingerprint(conn)
                    except psycopg.Error as exc:
                        failures.append({"phase": phase, "code": exc.sqlstate or "unknown",
                                         "unknown": not bool(domain_failure(exc))})
                        break
                before = catalog.measure(conn, self.spec, has_column, rows + len(inserted), rows, inserted)
                for writer_index, (writer, live) in enumerate(self.retire_schedule(phase).items()):
                    if not live:
                        continue
                    for operation in OPERATIONS:
                        number = ordinal * 10 + writer_index
                        low_late = phase == "P2" and writer == "v1"
                        row_id = (-9 if low_late else rows + 1000 + number) if operation == "insert" else 7 + writer_index
                        reference = f" HISTORICAL-{number}-{operation} "
                        try:
                            with conn.transaction():
                                changed = catalog.write_row(conn, self.spec, writer, operation, row_id, reference)
                                if changed != 1:
                                    failures.append({"phase": phase, "code": "row_count_preserved"})
                            if operation == "insert" and changed == 1:
                                inserted.append(row_id)
                            events.append({"phase": phase, "writer": writer, "op": operation, "id": row_id,
                                           "outcome": "committed"})
                        except psycopg.Error as exc:
                            code = exc.sqlstate or "unknown"
                            events.append({"phase": phase, "writer": writer, "op": operation, "id": row_id,
                                           "outcome": "rejected", "code": code})
                            failures.append({"phase": phase, "code": code, "writer": writer,
                                             "unknown": not bool(domain_failure(exc))})
                after = catalog.measure(conn, self.spec, has_column, rows + len(inserted), rows, inserted)
                stats[phase] = {"before_writers": before, "after_writers": after, "inserted": len(inserted)}
                if not (before["row_count_preserved"] and after["row_count_preserved"]):
                    failures.append({"phase": phase, "code": "row_count_preserved"})
                if phase in catalog.DATA_PHASES:
                    if before["source_nulls"]:
                        failures.append({"phase": phase, "code": "source_null", "count": before["source_nulls"]})
                    elif before["nulls"]:
                        failures.append({"phase": phase, "code": "not_null", "count": before["nulls"]})
                if phase == "P2c" or phase in catalog.ENFORCEMENT:
                    if before["drift"] or after["drift"]:
                        failures.append({"phase": phase, "code": "derived_equals"})
                    if before["nulls"] or after["nulls"]:
                        failures.append({"phase": phase, "code": "not_null"})
                if before["duplicates"] or after["duplicates"]:
                    failures.append({"phase": phase, "code": "unique"})
        failures.extend(self.interactions(ops))
        return {
            "proof_version": TOOL_SEMANTICS_VERSION,
            "chronology": digest({"fixture": self.fixture, "prefix": ops,
                                  "schedule": [self.retire_schedule(p) for p in ("P0", *ops)],
                                  "contracts": [self.spec.contract_hash(w) for w in WRITERS]}),
            "fingerprints": fingerprints, "stats": stats, "events": events, "failures": failures,
        }

    def interactions(self, ops):
        """Commit sampled v2 writes together so pairwise collisions remain visible."""
        by_id = {row_id: value for condition in self.probed_samples.values()
                 for row_id, value in zip(condition["row_ids"], condition["values"])}
        values = list(by_id.values())
        if not values:
            return []
        failures = []
        for length, phase in enumerate(ops, 1):
            if phase not in catalog.DATA_PHASES:
                continue
            prefix = ops[:length]
            for operation in (*OPERATIONS, "insert_update"):
                self.check_deadline()
                try:
                    with self.isolated(prefix, "sample_interactions") as conn:
                        for step in prefix:
                            self.apply(conn, step)
                        inserted = []
                        for index, value in enumerate(values):
                            self.check_deadline()
                            op = ("insert" if index == 0 else "update") if operation == "insert_update" else operation
                            row_id = self.settings.fixture_rows + 9000 + index if op == "insert" else index + 30
                            with conn.transaction():
                                changed = catalog.write_row(conn, self.spec, "v2", op, row_id, value)
                            if changed != 1:
                                failures.append({"phase": phase, "code": "row_count_preserved"})
                            if op == "insert" and changed == 1:
                                inserted.append(row_id)
                        stats = catalog.measure(conn, self.spec, True,
                                                self.settings.fixture_rows + len(inserted),
                                                self.settings.fixture_rows, inserted)
                        if stats["duplicates"]:
                            failures.append({"phase": phase, "code": "unique", "interaction": operation})
                        if not stats["row_count_preserved"]:
                            failures.append({"phase": phase, "code": "row_count_preserved"})
                except psycopg.Error as exc:
                    failures.append({"phase": phase, "code": exc.sqlstate or "unknown",
                                     "unknown": not bool(domain_failure(exc))})
        return failures
