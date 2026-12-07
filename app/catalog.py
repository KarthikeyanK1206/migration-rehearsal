"""The only SQL statements available to rehearsal and the approved executor."""

from collections.abc import Callable
from typing import Literal

from psycopg import sql

Phase = Literal["P1", "P2", "P2b", "P2c", "P3", "P4", "P5"]
PHASES = ("P1", "P2", "P2b", "P2c", "P3", "P4", "P5")
INTERIM = ("P1", "P2", "P2b")
ENFORCEMENT = ("P3", "P4", "P5")
DATA_PHASES = ("P2", "P2b", "P2c")
PHASE_TITLES = {
    "P0": "Initial schema", "P1": "Add nullable column", "P2": "Backfill",
    "P2b": "Re-sweep NULLs", "P2c": "Repair NULLs and drift", "P3": "Add CHECK NOT VALID",
    "P4": "Validate CHECK", "P5": "Set NOT NULL and remove CHECK",
}
TABLE = sql.Identifier("public", "orders")
COLUMN = sql.Identifier("normalized_reference")
CHECK = sql.Identifier("orders_normalized_reference_nn")

TRANSFORM_SQL = {
    "lower_trim": "lower(btrim({}))",
    "nfkc_lower_trim": "lower(btrim(normalize({}, NFKC)))",
    "null_if_blank": "nullif(lower(btrim({})), '')",
    "nfkc_null_if_blank": "nullif(lower(btrim(normalize({}, NFKC))), '')",
    "reject_non_ascii": "CASE WHEN octet_length({0}) = char_length({0}) THEN lower(btrim({0})) END",
}


def transform(name, source=sql.Identifier("reference")):
    return sql.SQL(TRANSFORM_SQL[name]).format(source)


def ddl(phase):
    return {
        "P1": (sql.SQL("ALTER TABLE {} ADD COLUMN {} text").format(TABLE, COLUMN),),
        "P3": (sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} CHECK ({} IS NOT NULL) NOT VALID")
               .format(TABLE, CHECK, COLUMN),),
        "P4": (sql.SQL("ALTER TABLE {} VALIDATE CONSTRAINT {}").format(TABLE, CHECK),),
        "P5": (
            sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET NOT NULL").format(TABLE, COLUMN),
            sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(TABLE, CHECK),
        ),
    }[phase]


def batch_statement(phase, transform_name):
    expression = transform(transform_name, sql.Identifier("o", "reference"))
    predicate = sql.SQL("o.normalized_reference IS NULL")
    if phase == "P2c":
        predicate += sql.SQL(" OR o.normalized_reference IS DISTINCT FROM ") + expression
    return sql.SQL("""
        WITH batch AS MATERIALIZED (
            SELECT id FROM {table}
            WHERE (%(after)s::bigint IS NULL OR id > %(after)s::bigint) AND id <= %(high)s
            ORDER BY id LIMIT %(size)s
        ), changed AS (
            UPDATE {table} o SET normalized_reference = {expression}
            FROM batch WHERE o.id = batch.id AND ({predicate})
            RETURNING o.id
        )
        SELECT max(id) AS checkpoint, count(*) AS scanned,
            (SELECT count(*) FROM changed) AS changed FROM batch
        """).format(table=TABLE, expression=expression, predicate=predicate)


def rendered_sql(phase, transform_name):
    if phase in DATA_PHASES:
        return [
            "SELECT max(id) AS high FROM " + TABLE.as_string(),
            batch_statement(phase, transform_name).as_string().strip(),
        ]
    return [statement.as_string() for statement in ddl(phase)]


def valid_order(ops):
    return (bool(ops) and ops[0] == "P1"
            and list(ops) == [phase for phase in PHASES if phase in ops]
            and ("P4" not in ops or "P3" in ops)
            and ("P5" not in ops or "P4" in ops))


def permitted_ops(retired):
    return PHASES if retired else INTERIM


def execute_operation(conn, phase, transform_name, batch_size, *,
                      before_commit: Callable = lambda *_: None,
                      after_commit: Callable = lambda *_: None,
                      check_deadline: Callable = lambda: None, timeouts=None):
    def configure():
        if timeouts:
            conn.execute("SELECT set_config('lock_timeout',%s,true),set_config('statement_timeout',%s,true)",
                         (str(timeouts["lock_timeout_ms"]), str(timeouts["statement_timeout_ms"])))

    if phase not in DATA_PHASES:
        check_deadline()
        with conn.transaction():
            configure()
            for statement in ddl(phase):
                conn.execute(statement)
            before_commit(None)
        after_commit(None)
        return
    with conn.transaction():
        configure()
        bound = conn.execute(sql.SQL("SELECT max(id) AS high FROM {}").format(TABLE)).fetchone()["high"]
    if bound is None:
        return
    statement = batch_statement(phase, transform_name)
    checkpoint = None
    while True:
        check_deadline()
        with conn.transaction():
            configure()
            batch = conn.execute(statement, {"after": checkpoint, "high": bound, "size": batch_size}).fetchone()
            if batch["scanned"]:
                before_commit(batch)
        if not batch["scanned"]:
            return
        after_commit(batch)
        checkpoint = batch["checkpoint"]
        if checkpoint >= bound:
            return


def write_row(conn, spec, writer, operation, row_id, reference):
    behavior = spec.behavior(writer, operation)
    if behavior == "touch_status":
        return conn.execute(
            "UPDATE public.orders SET status='updated' WHERE id=%s", (row_id,)
        ).rowcount
    if behavior == "reference_only":
        stmt = ("INSERT INTO public.orders(id, reference) VALUES (%(id)s,%(ref)s)" if operation == "insert"
                else "UPDATE public.orders SET reference=%(ref)s WHERE id=%(id)s")
    else:
        value = (sql.SQL("'incorrect-derived-value'") if behavior == "wrong_derived"
                 else transform(spec.transform, sql.SQL("%(ref)s::text")))
        stmt = (sql.SQL("INSERT INTO public.orders(id,reference,normalized_reference) VALUES (%(id)s,%(ref)s,{})")
                if operation == "insert" else
                sql.SQL("UPDATE public.orders SET reference=%(ref)s, normalized_reference={} WHERE id=%(id)s"))
        stmt = stmt.format(value)
    return conn.execute(stmt, {"id": row_id, "ref": reference}).rowcount


def measure(conn, spec, has_column, expected_rows, baseline_rows, inserted_ids=()):
    if not has_column:
        fields = sql.SQL("0::bigint AS nulls, 0::bigint AS drift, 0::bigint AS source_nulls, 0::bigint AS duplicates")
    else:
        duplicates = sql.SQL("0::bigint")
        if "unique" in spec.invariants:
            duplicates = sql.SQL("""
                (SELECT count(normalized_reference)-count(DISTINCT normalized_reference) FROM public.orders)
            """)
        fields = sql.SQL("""
            count(*) FILTER (WHERE normalized_reference IS NULL) AS nulls,
            count(*) FILTER (WHERE normalized_reference IS NOT NULL
                AND normalized_reference IS DISTINCT FROM {expression}) AS drift,
            count(*) FILTER (WHERE ({expression}) IS NULL) AS source_nulls,
            {duplicates} AS duplicates
            """).format(expression=transform(spec.transform), duplicates=duplicates)
    row = conn.execute(
        sql.SQL("""SELECT count(*) AS rows, count(*) FILTER (WHERE id BETWEEN 1 AND %s) AS seed_rows,
                  count(*) FILTER (WHERE id=ANY(%s::bigint[])) AS inserted_rows, {} FROM {}""")
        .format(fields, TABLE), (baseline_rows, list(inserted_ids)),
    ).fetchone()
    row["row_count_preserved"] = (
        row["rows"] == expected_rows and row["seed_rows"] == baseline_rows
        and row["inserted_rows"] == len(set(inserted_ids))
    )
    return row

