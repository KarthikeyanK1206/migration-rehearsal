"""Canonical hashes and append-only JSONL output."""

import hashlib
import json
import os
from datetime import datetime, timezone
from uuid import uuid4


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def new_id(prefix):
    return f"{prefix}_{uuid4().hex}"


def utcnow():
    return datetime.now(timezone.utc)


def append_jsonl(path, value):
    with path.open("ab") as out:
        out.write((canonical(value) + "\n").encode())
        out.flush()
        os.fsync(out.fileno())

