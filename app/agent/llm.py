"""Metered text and custom function calls through the OpenAI Python SDK."""

from dataclasses import dataclass, field
from decimal import Decimal
from email.utils import parsedate_to_datetime
import time

import openai

from ..errors import Problem
from ..guards import Ledger, load_price
from ..identity import canonical, utcnow

STOP_HARNESS = {"model_auth_failed", "model_not_found", "model_quota_exhausted", "config_missing",
                "cap_reached", "bound_breached", "ledger_corrupt", "ledger_unavailable"}


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Turn:
    text: str = ""
    calls: tuple[Call, ...] = ()
    request_id: str | None = None


@dataclass
class LiveModel:
    settings: object
    budget: object
    account: str = "workflow"
    subcap: Decimal | None = None
    max_attempts: int = 3
    ledger: Ledger = field(init=False)
    price: object = field(init=False)
    client: object = field(init=False)
    usage: dict = field(default_factory=lambda: {"input": 0, "output": 0, "unknown_calls": 0})
    attempts: list = field(default_factory=list)
    seconds: float = 0.0

    def __post_init__(self):
        self.settings.require_live()
        self.price = load_price(self.settings.model)
        self.ledger = Ledger(self.settings.ledger_path, self.settings.dollar_cap)
        self.client = openai.OpenAI(
            api_key=self.settings.api_key.get_secret_value(), base_url="https://api.openai.com/v1",
            max_retries=0, timeout=25, http_client=openai.DefaultHttpxClient(trust_env=False),
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()

    def provider_error(self, exc, retry):
        status = getattr(exc, "status_code", None)
        code = getattr(exc, "code", None)
        context = self.settings.redactor({
            "model": self.settings.model, "http_status": status,
            "provider_code": str(code)[:100] if code else None,
            "request_id": str(getattr(exc, "request_id", "") or "")[:128], "retry": retry,
        })
        kind = "model_error"
        fix = "Check the model version and start a new run."
        if status in {401, 403}:
            kind, fix = "model_auth_failed", "Set the funded OPENAI_API_KEY in .env and run make up."
        elif status == 404:
            kind, fix = "model_not_found", "Run make models, then set the priced MR_MODEL."
        elif code == "insufficient_quota":
            kind, fix = "model_quota_exhausted", "Check the OpenAI Platform project's quota and funding."
        elif code in {"context_length_exceeded", "context_too_long"}:
            kind = "model_context_too_long"
        elif (isinstance(exc, openai.APIConnectionError) or status in {408, 409, 429}
              or (status and status >= 500)):
            kind, fix = "model_unavailable", "Try a new rehearsal when the provider is reachable."
        return Problem(kind, "The provider did not return a usable model response.", fix,
                       status=503, retryable=kind == "model_unavailable", context=context)

    @staticmethod
    def retry_delay(exc, retry):
        headers = getattr(getattr(exc, "response", None), "headers", {})
        value = headers.get("retry-after")
        if value:
            try:
                return max(0.0, float(value))
            except ValueError:
                try:
                    return max(0.0, (parsedate_to_datetime(value) - utcnow()).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    pass
        return 2 ** retry

    def model_info(self, list_models=False):
        try:
            if list_models:
                return sorted(item.id for item in self.client.models.list().data)
            return self.client.models.retrieve(self.settings.model).id
        except openai.OpenAIError as exc:
            raise self.provider_error(exc, 0) from None

    def generate(self, messages, tools, *, force=None):
        cap = min(self.settings.max_output_tokens, self.price.max_output_tokens)
        request = {
            "model": self.settings.model, "messages": self.settings.redactor(messages),
            "tools": tools, "max_completion_tokens": cap, "store": False, "n": 1,
            "service_tier": "default", "parallel_tool_calls": False,
            "tool_choice": {"type": "function", "function": {"name": force}} if force else "auto",
        }
        if self.settings.model == "gpt-6-luna":
            request["reasoning_effort"] = "none"
            request["prompt_cache_options"] = {"ttl": "30m"}
        if len(canonical(request).encode()) > 180_000:
            raise Problem("model_context_too_long", "The request exceeded the local text size limit.")
        bound = self.price.dollars(self.price.input_ceiling, cap)
        for retry in range(self.max_attempts):
            self.budget.dispatch()
            reservation = self.ledger.reserve(bound, self.account, self.subcap)
            started = time.monotonic()
            try:
                response = self.client.chat.completions.create(
                    **request, timeout=max(0.5, min(25, self.budget.end - self.budget.clock())),
                )
            except openai.OpenAIError as exc:
                error = self.provider_error(exc, retry)
                code = error.context["http_status"]
                observed_response = code and 400 <= code < 500 and code not in {408, 409}
                outcome = "rejected" if observed_response else "unknown"
                self.budget.spent += self.ledger.settle(reservation, outcome, Decimal(0) if observed_response else None)
                self.usage["unknown_calls"] += outcome == "unknown"
                self.attempts.append({"code": error.code, **error.context})
                wait = self.retry_delay(exc, retry)
                if not error.retryable or retry == self.max_attempts - 1 or wait > 60:
                    raise error from None
                self.budget.delay(wait, "waiting for provider retry")
                continue
            finally:
                self.seconds += time.monotonic() - started

            request_id = self.settings.redactor(getattr(response, "_request_id", None))
            usage = response.usage
            if usage and type(usage.prompt_tokens) is int and type(usage.completion_tokens) is int \
                    and min(usage.prompt_tokens, usage.completion_tokens) >= 0 \
                    and usage.total_tokens == usage.prompt_tokens + usage.completion_tokens:
                input_tokens, output_tokens = usage.prompt_tokens, usage.completion_tokens
                details = getattr(usage, "prompt_tokens_details", None)
                charge = self.price.dollars(
                    input_tokens, output_tokens, cached=getattr(details, "cached_tokens", None),
                    cache_writes=getattr(details, "cache_write_tokens", None),
                )
                self.budget.spent += self.ledger.settle(
                    reservation, "billed", charge,
                    invalid_count=input_tokens > self.price.input_ceiling or output_tokens > cap,
                )
                self.usage["input"] += input_tokens
                self.usage["output"] += output_tokens
            else:
                self.budget.spent += self.ledger.settle(reservation, "unknown")
                self.usage["unknown_calls"] += 1
            context = {"model": self.settings.model, "provider_model": self.settings.redactor(response.model),
                       "http_status": 200, "retry": retry, "request_id": request_id}
            self.attempts.append({"code": "response", **context})
            if not response.choices:
                raise Problem("model_refused", "The model returned an empty assessment.", context=context)
            message = response.choices[0].message
            if getattr(message, "refusal", None) or not (message.content or message.tool_calls):
                raise Problem("model_refused", "The model declined the assessment.", context=context)
            raw_calls = message.tool_calls or []
            if (len(raw_calls) > 4 or any(item.type != "function" or len(item.function.arguments) > 12000
                                         or len(item.function.name) > 64 or len(item.id) > 100 for item in raw_calls)):
                raise Problem("model_error", "The model exceeded the function-call shape limit.", context=context)
            return Turn(self.settings.redactor((message.content or "")[:2000]),
                        tuple(Call(item.id, item.function.name, self.settings.redactor(item.function.arguments))
                              for item in raw_calls), request_id)

    def metrics(self):
        return {"usage": self.usage, "attempts": self.attempts, "model_seconds": self.seconds,
                "ledger_lock_seconds": self.ledger.lock_wait,
                "throttle_seconds": self.budget.throttle_seconds, "committed_dollars": str(self.budget.spent)}

