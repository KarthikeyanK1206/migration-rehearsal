"""Trusted synthetic seed identities shared with the bootstrap script."""

import hashlib
import os
import sys
import tempfile
from pathlib import Path

from .config import ROOT, get_settings
from .errors import Problem

SEEDS = ROOT / "deploy/fixtures"
GENERATOR_VERSION = "1"
TEMPLATES = {"main": "fixture_template", "defense": "fixture_defense"}


def sha(data: bytes):
    return hashlib.sha256(data).hexdigest()


def seed_meta(raw, generated, rows):
    return f"{GENERATOR_VERSION}:{rows}:{sha(raw)}:{sha(generated)}"


def fixture_hash(rows, profile="main"):
    try:
        version = (SEEDS / "VERSION").read_text().strip()
        raw = (SEEDS / "seed.sql").read_bytes()
        generated = SEEDS / "generated.sql"
        meta = SEEDS / "generated.sql.sha256"
        if version != GENERATOR_VERSION:
            raise ValueError("version")
        if generated.exists() or meta.exists():
            active = generated.read_bytes()
            if meta.read_text().strip() != seed_meta(raw, active, rows):
                raise ValueError("metadata")
        else:
            active = raw
    except (OSError, ValueError):
        raise Problem(
            "fixture_template_stale", "The trusted synthetic seed is unreadable or stale.",
            "Run make generate-fixture, then make fixture CONFIRM=1.", status=503,
        ) from None
    value = sha(f"mr-fixture:{version}:{rows}\n".encode() + active)
    return sha(f"{value}:defense-v1".encode()) if profile == "defense" else value


def write_seed(out, rows):
    source = (out / "seed.sql").read_bytes()
    if (out / "VERSION").read_text().strip() != GENERATOR_VERSION:
        raise ValueError("Unexpected generator version")
    rendered = source.replace(b":fixture_rows::int", str(rows).encode())
    for name, data in [
        ("generated.sql", rendered),
        ("generated.sql.sha256", (seed_meta(source, rendered, rows) + "\n").encode()),
    ]:
        with tempfile.NamedTemporaryFile(dir=out, prefix=".seed-", delete=False) as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            temporary = file.name
        os.chmod(temporary, 0o644)
        os.replace(temporary, out / name)


if __name__ == "__main__":
    write_seed(Path(sys.argv[1]), get_settings().fixture_rows)
    print("Published the synthetic seed and its digest. Run make fixture CONFIRM=1 to rebuild.")

