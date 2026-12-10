import os

import pytest

from app.config import Settings
from app.db import Database, fingerprint
from app.store import Store


@pytest.fixture
def settings(tmp_path):
    local = "test-secret-" + "z" * 40
    return Settings(
        dollar_cap="5", approver_token=local, csrf_secret="csrf-" + local,
        admin_password=local, rehearsal_password=local, executor_password=local,
        reader_password=local, control_password=local,
        ledger_path=tmp_path / "ledger.jsonl", model="", _env_file=None,
    ).model_copy(update={"api_key": None})


@pytest.fixture(scope="session")
def pg_store():
    if not os.environ.get("MR_CONTROL_PASSWORD"):
        pytest.skip("Run make test for PostgreSQL integration")
    return Store(Database(Settings()))


@pytest.fixture
def test_store(pg_store):
    """Reset only the dedicated operational target."""
    with pg_store.exclusive(11), pg_store.connect() as control:
        pg_store.target(control, "target_test", lock=True)
        control.execute("DELETE FROM runs WHERE target_id='target_test'")
        control.execute("DELETE FROM attestations WHERE target_id='target_test'")
        with pg_store.db.connect("mr_executor", "target_test") as target:
            # Autovacuum after an earlier backfill is only cancelled once deadlock_timeout (1 s) passes.
            target.execute("SET LOCAL lock_timeout = '5s'")
            target.execute("ALTER TABLE public.orders DROP COLUMN IF EXISTS normalized_reference")
            target.execute("DELETE FROM public.orders WHERE id < 1 OR id > %s", (pg_store.db.settings.fixture_rows,))
            schema = fingerprint(target)
        control.execute("""
            UPDATE targets SET state='ready',generation=generation+1,prefix='[]',transform=NULL,
              execution_id=NULL,maintenance=NULL,fingerprint=%s WHERE id='target_test'
            """, (schema,))
    return pg_store
