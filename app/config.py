"""The public settings fingerprint excludes credentials and host-specific paths."""

from decimal import Decimal
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, StringConstraints, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .errors import Problem, Redactor
from .identity import digest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 1
TOOL_SEMANTICS_VERSION = 1
EVIDENCE_SCHEMA_VERSION = 1
READINESS_PROOF_VERSION = 2
EXECUTION_VERSION = 1
RESULT_SCHEMA_VERSION = 1
Secret = Annotated[SecretStr, Field(min_length=32, max_length=512)]
ModelId = Annotated[str, StringConstraints(max_length=100, pattern=r"^[a-zA-Z0-9._-]*$")]
ROLES = {
    "mr_admin": "admin_password",
    "mr_rehearsal": "rehearsal_password",
    "mr_executor": "executor_password",
    "mr_reader": "reader_password",
    "mr_control": "control_password",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MR_", extra="ignore", env_ignore_empty=True)

    dollar_cap: Annotated[Decimal, Field(gt=0, le=1000, max_digits=8, decimal_places=2)]
    approver_token: Secret
    csrf_secret: Secret
    admin_password: Secret
    rehearsal_password: Secret
    executor_password: Secret
    reader_password: Secret
    control_password: Secret
    api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    model: ModelId = ""
    db_host: str = "127.0.0.1"
    db_port: int = Field(54329, ge=1, le=65535)
    origin: str = "http://localhost:8000"
    fixture_rows: int = Field(50000, ge=100, le=500000)
    lock_timeout_ms: int = Field(400, ge=100, le=10000)
    statement_timeout_ms: int = Field(10000, ge=1000, le=60000)
    batch_size: int = Field(2500, ge=25, le=10000)
    max_output_tokens: int = Field(1200, ge=128, le=4096)
    deadline_seconds: int = Field(360, ge=10, le=1200)
    iterations: int = Field(12, ge=1, le=12)
    tool_calls: int = Field(40, ge=1, le=40)
    model_calls: int = Field(20, ge=1, le=20)
    rate_per_minute: int = Field(6, ge=1, le=6)
    workers: int = Field(3, ge=1, le=3)
    memory: bool = True
    ledger_path: Path = ROOT / "evals/results/ledger.jsonl"

    @model_validator(mode="after")
    def validate_topology(self):
        u = urlsplit(self.origin)
        if (u.scheme != "http" or u.hostname not in {"localhost", "127.0.0.1"}
                or u.username or u.password or u.path or u.query or u.fragment):
            raise ValueError("MR_ORIGIN must identify the loopback web service")
        if self.lock_timeout_ms >= self.statement_timeout_ms:
            raise ValueError("MR_LOCK_TIMEOUT_MS must be smaller than MR_STATEMENT_TIMEOUT_MS")
        return self

    @property
    def redactor(self):
        values = [self.approver_token, self.csrf_secret, *(getattr(self, x) for x in ROLES.values())]
        if self.api_key:
            values.append(self.api_key)
        return Redactor(v.get_secret_value() for v in values)

    def public(self):
        return self.model_dump(mode="json", exclude={
            "api_key", "approver_token", "csrf_secret", *ROLES.values(),
            "db_host", "db_port", "origin", "ledger_path",
        })

    @property
    def fingerprint(self):
        return digest(self.public())

    def execution_settings(self):
        return {
            "lock_timeout_ms": self.lock_timeout_ms,
            "statement_timeout_ms": self.statement_timeout_ms,
            "batch_size": self.batch_size,
        }

    def require_live(self):
        missing = [name for name, value in [("OPENAI_API_KEY", self.api_key), ("MR_MODEL", self.model)]
                   if not value]
        if missing:
            raise Problem("config_missing", f"Set {', '.join(missing)} for a live rehearsal.",
                          "Update the local .env, then run make up and make doctor.",
                          status=503, context={"settings": missing})


def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        locations = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
        names = [name if name == "OPENAI_API_KEY" else f"MR_{name.upper()}" for name in locations]
        which = ", ".join(names) or "local configuration"
        raise Problem("config_missing", f"Missing or invalid settings: {which}.",
                      "Check .env.example, then run make up.", status=503) from None

