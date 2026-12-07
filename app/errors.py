"""Safe, shared errors for the CLI, browser and tool gateway."""

import json
import re
from uuid import uuid4


class Problem(Exception):
    def __init__(self, code, what, fix="", *, status=400, retryable=False,
                 recovery="none", context=None, trace_id=None):
        super().__init__(code)
        self.code = code
        self.what = what
        self.fix = fix
        self.status = status
        self.retryable = retryable
        self.recovery = recovery
        self.context = context or {}
        self.trace_id = trace_id

    def envelope(self):
        return {
            "code": self.code, "what": self.what, "fix": self.fix,
            "retryable": self.retryable, "recovery": self.recovery,
            "context": self.context, "trace_id": self.trace_id,
        }


def unavailable() -> Problem:
    return Problem(
        "dependency_unavailable", "A local dependency did not complete the check.",
        "Check make doctor and the service status.",
        status=503, retryable=True, trace_id=uuid4().hex,
    )


SECRET_PATTERNS = [
    re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql)://[^\s\"'<>]+"),
    re.compile(r"(?i)\b(?:authorization\s*[:=]\s*|bearer\s+)[^\r\n\"'}]+"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\b(?:password|approver_token|csrf_secret|api_key)\s*=\s*[^\s\"']+"),
]


class Redactor:
    def __init__(self, secrets=()):
        self.secrets = tuple(sorted({secret for secret in secrets if secret}, key=len, reverse=True))

    def __call__(self, value):
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, "[redacted]")
            for pattern in SECRET_PATTERNS:
                value = pattern.sub("[redacted]", value)
            return value
        if isinstance(value, dict):
            return {self(str(key)): self(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self(item) for item in value]
        return value


def log_event(redact, event, **fields):
    print(json.dumps(redact({"event": event, **fields}), default=str), flush=True)

