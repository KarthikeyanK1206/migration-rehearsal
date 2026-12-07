"""Fixed database routing and PostgreSQL capability checks."""

from functools import lru_cache
import re

import psycopg
from psycopg.rows import dict_row

from .config import ROOT, ROLES, SCHEMA_VERSION
from .errors import Problem
from .fixture import TEMPLATES, fixture_hash

# CAP:db_roles
ROLE_DATABASES = {
    "mr_admin": frozenset({"postgres"}),
    "mr_rehearsal": frozenset(),
    "mr_executor": frozenset({"target_app", "target_test"}),
    "mr_reader": frozenset({"target_app", "target_test"}),
    "mr_control": frozenset({"control"}),
}


@lru_cache(maxsize=1)
def fingerprint_sql():
    return (ROOT / "deploy/fingerprint.sql").read_text()


def fingerprint(connection):
    return connection.execute(fingerprint_sql()).fetchone()["fingerprint"]


class Database:
    def __init__(self, settings):
        self.settings = settings

    def connect(self, role, database, *, autocommit=False, timeouts=None):
        allowed = database in ROLE_DATABASES[role]
        if role == "mr_rehearsal":
            allowed = re.fullmatch(r"mr_run_[a-f0-9]{32}", database) is not None
        if not allowed:
            raise ValueError("Database route is outside this role's allowlist")
        config = timeouts or self.settings.execution_settings()
        return psycopg.connect(
            host=self.settings.db_host, port=self.settings.db_port, dbname=database,
            user=role, password=getattr(self.settings, ROLES[role]).get_secret_value(),
            autocommit=autocommit, connect_timeout=3, row_factory=dict_row,
            application_name=f"migration-rehearsal/{role}",
            options=(f"-c lock_timeout={config['lock_timeout_ms']} "
                     f"-c statement_timeout={config['statement_timeout_ms']} "
                     "-c idle_in_transaction_session_timeout=15000 -c search_path=pg_catalog,public"),
        )

    def target_fingerprint(self, target):
        with self.connect("mr_reader", target) as conn:
            return fingerprint(conn)

    def template(self, profile="main"):
        name = TEMPLATES[profile]
        expected = fixture_hash(self.settings.fixture_rows, profile)
        with self.connect("mr_admin", "postgres", autocommit=True) as conn:
            row = conn.execute("""
                SELECT shobj_description(oid,'pg_database') AS fixture,
                    datistemplate, datallowconn, current_setting('server_version_num') AS version
                FROM pg_database WHERE datname=%s
                """, (name,)).fetchone()
        if not row or row["fixture"] != expected or not row["datistemplate"] or row["datallowconn"]:
            actual = row["fixture"] if row else "missing"
            raise Problem(
                "fixture_template_stale", f"Template {str(actual)[:12]} differs from seed {expected[:12]}.",
                "Run make fixture CONFIRM=1.", status=503,
            )
        if row["version"][:2] != "18":
            raise Problem("schema_mismatch", "This application requires PostgreSQL 18.", status=503)
        return name, expected, row["version"]

    def checks(self, target="target_app"):
        if target not in ROLE_DATABASES["mr_reader"]:
            raise ValueError("Unknown local target database")
        def test(name, check):
            try:
                results[name] = bool(check())
            except (psycopg.Error, Problem, OSError, TypeError):
                results[name] = False

        def one(role, database, sql):
            with self.connect(role, database) as conn:
                return next(iter(conn.execute(sql).fetchone().values()))

        results = {}
        test("control_schema", lambda: one("mr_control", "control", "SELECT version FROM schema_version")
             == SCHEMA_VERSION)
        test("role_grants", lambda: one("mr_admin", "postgres", f"""
            SELECT
              (SELECT count(*) FROM pg_roles WHERE rolname LIKE 'mr_%' AND rolname IN
                ('mr_admin','mr_rehearsal','mr_executor','mr_reader','mr_control')
                AND rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolbypassrls)
                AND rolcreatedb = (rolname='mr_admin')) = 5
              AND pg_has_role('mr_admin','pg_signal_backend','MEMBER')
              AND EXISTS (SELECT 1 FROM pg_database WHERE datname='control'
                AND pg_get_userbyid(datdba)='postgres'
                AND has_database_privilege('mr_control',oid,'CONNECT')
                AND NOT has_database_privilege('mr_admin',oid,'CONNECT')
                AND NOT has_database_privilege('mr_rehearsal',oid,'CONNECT')
                AND NOT has_database_privilege('mr_reader',oid,'CONNECT')
                AND NOT has_database_privilege('mr_executor',oid,'CONNECT'))
              AND EXISTS (SELECT 1 FROM pg_database WHERE datname='{target}'
                AND pg_get_userbyid(datdba)='postgres'
                AND has_database_privilege('mr_reader',oid,'CONNECT')
                AND has_database_privilege('mr_executor',oid,'CONNECT')
                AND NOT has_database_privilege('mr_admin',oid,'CONNECT')
                AND NOT has_database_privilege('mr_control',oid,'CONNECT')
                AND NOT has_database_privilege('mr_rehearsal',oid,'CONNECT'))
            """))
        test("target_reader", lambda: one("mr_reader", target, """
            SELECT has_table_privilege(current_user,'public.orders','SELECT')
               AND NOT has_table_privilege(current_user,'public.orders','INSERT,UPDATE,DELETE,TRUNCATE')
            """))
        test("target_executor", lambda: one("mr_executor", target, """
            SELECT pg_get_userbyid(relowner)=current_user FROM pg_class WHERE oid='public.orders'::regclass
            """))
        test("fixture", lambda: self.template())
        return results

