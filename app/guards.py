"""Count, time, rate and spend guards at the model dispatch boundary."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import fcntl
import json
import time

import yaml

from .config import ROOT
from .errors import Problem
from .identity import append_jsonl, new_id, utcnow


@dataclass(frozen=True)
class Price:
    input_ceiling: int
    max_output_tokens: int
    input_rate: Decimal
    output_rate: Decimal
    cached_input_multiplier: Decimal = Decimal(1)
    cache_write_multiplier: Decimal = Decimal(1)
    long_context: tuple[int, Decimal, Decimal] | None = None

    def dollars(self, input_tokens, output_tokens, *, cached=None, cache_writes=None):
        input_rate, output_rate = self.input_rate, self.output_rate
        if self.long_context and input_tokens > self.long_context[0]:
            _, input_rate, output_rate = self.long_context
        complete = (type(cached) is int and type(cache_writes) is int
                    and cached >= 0 and cache_writes >= 0 and cached + cache_writes <= input_tokens)
        if complete:
            weighted_input = (input_tokens - cached - cache_writes
                              + cached * self.cached_input_multiplier
                              + cache_writes * self.cache_write_multiplier)
        else:
            weighted_input = input_tokens * self.cache_write_multiplier
        return (input_rate * weighted_input + output_rate * output_tokens) / Decimal(1_000_000)


def load_price(model, path=ROOT / "evals/prices.yaml"):
    try:
        document = yaml.safe_load(path.read_text())
        row = document["models"][model]
        if not isinstance(row, dict):
            raise ValueError("invalid pricing row")
        long_context = row.get("long_context")
        extended = None
        if long_context is not None:
            threshold = long_context["above_input_tokens"]
            if type(threshold) is not int or not 0 < threshold < row["input_ceiling"]:
                raise ValueError("invalid long-context threshold")
            extended = (threshold, Decimal(long_context["input_per_million"]),
                        Decimal(long_context["output_per_million"]))
        price = Price(row["input_ceiling"], row["max_output_tokens"],
                      Decimal(row["input_per_million"]), Decimal(row["output_per_million"]),
                      Decimal(row.get("cached_input_multiplier", "1")),
                      Decimal(row.get("cache_write_multiplier", "1")), extended)
        rates = (price.input_rate, price.output_rate, *extended[1:]) if extended else (
            price.input_rate, price.output_rate,
        )
        multipliers = (price.cached_input_multiplier, price.cache_write_multiplier)
        if (not document.get("checked_on") or not document.get("pricing_url")
                or not row.get("documentation") or " " in model or len(model) > 100
                or any(type(x) is not int or x <= 0 for x in (price.input_ceiling, price.max_output_tokens))
                or any(not x.is_finite() or x <= 0 for x in (*rates, *multipliers))
                or not price.cached_input_multiplier <= 1 <= price.cache_write_multiplier
                or (extended and (extended[1] < price.input_rate or extended[2] < price.output_rate))):
            raise ValueError("invalid pricing row")
        return price
    except (OSError, KeyError, TypeError, ValueError, InvalidOperation, yaml.YAMLError):
        raise Problem("config_missing", f"MR_MODEL={model} has no complete pricing entry.",
                      "Set a model listed in evals/prices.yaml with a documented token ceiling.",
                      status=503) from None


class Budget:
    # CAP:budgets
    def __init__(self, settings, notify=lambda _: None, clock=time.monotonic, sleep=time.sleep):
        self.limits = {"iterations": settings.iterations, "tool_calls": settings.tool_calls,
                       "model_calls": settings.model_calls}
        self.counts = dict.fromkeys(self.limits, 0)
        self.rate = settings.rate_per_minute
        self.clock = clock
        self.sleep = sleep
        self.started = clock()
        self.end = self.started + settings.deadline_seconds
        self.recent = deque()
        self.notify = notify
        self.last_tool = None
        self.spent = Decimal(0)
        self.throttle_seconds = 0.0

    def snapshot(self, **extra):
        return {
            **self.counts, "limits": self.limits, "elapsed_seconds": round(self.clock() - self.started, 1),
            "last_tool": self.last_tool, "spent": str(self.spent), **extra,
        }

    def deadline(self):
        if self.clock() >= self.end:
            raise Problem("deadline_exceeded", "This rehearsal reached its wall-clock limit.",
                          "Start a new run to reuse the saved evidence.")

    def consume(self, field):
        self.deadline()
        count = self.counts[field]
        limit = self.limits[field]
        if count >= limit:
            raise Problem("budget_exhausted", f"{field.replace('_', ' ')} reached {count}/{limit}.",
                          "Start a new run. Valid evidence can be reused.", context={"budget": field, "limit": limit})
        self.counts[field] += 1
        self.notify(self.snapshot())

    def _prune(self):
        while self.recent and self.clock() - self.recent[0] >= 60:
            self.recent.popleft()

    def delay(self, seconds, status):
        if seconds >= self.end - self.clock():
            raise Problem("deadline_exceeded", f"The run would time out while {status}.", retryable=True)
        if seconds > 0:
            self.notify(self.snapshot(activity=status, wait_seconds=round(seconds, 1)))
            self.sleep(seconds)
            self.deadline()

    def dispatch(self):
        self.deadline()
        if self.counts["model_calls"] >= self.limits["model_calls"]:
            self.consume("model_calls")
        self._prune()
        if len(self.recent) >= self.rate:
            wait = max(0, min(60, 60 - (self.clock() - self.recent[0])))
            self.delay(wait, "waiting for rate limit")
            self.throttle_seconds += wait
            self._prune()
        self.consume("model_calls")
        self.recent.append(self.clock())


class Ledger:
    # CAP:spend
    def __init__(self, path, cap):
        self.path = path
        self.cap = cap
        self.lock_path = path.with_name(path.name + ".lock")
        self.lock_wait = 0.0

    @contextmanager
    def locked(self):
        began = time.monotonic()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.lock_path.open("a+b") as guard:
                fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
                self.lock_wait += time.monotonic() - began
                yield
        except OSError:
            raise Problem("ledger_unavailable", "The spend ledger or its lock is unavailable.",
                          "Check the permissions and space for the results directory.", status=503) from None

    def corrupt(self, line):
        return Problem("ledger_corrupt", f"Spend ledger is invalid at line {line}.",
                       "Use python -m evals.cost reconcile or repair from the app container.",
                       status=503, context={"line": line})

    @staticmethod
    def amount(value):
        if not isinstance(value, str):
            raise ValueError
        amount = Decimal(value)
        if not amount.is_finite() or amount < 0:
            raise ValueError
        return amount

    def read_unlocked(self):
        records = {}
        try:
            source = self.path.open("rb")
        except FileNotFoundError:
            return records
        with source:
            for number, line in enumerate(source, 1):
                try:
                    if len(line) > 4096 or not line.endswith(b"\n"):
                        raise ValueError
                    row = json.loads(line)
                    entry_id = row["id"]
                    amount = self.amount(row["amount"])
                    required = (row["format"] == 1 and isinstance(entry_id, str)
                                and entry_id.startswith("res_"))
                    if not required:
                        raise ValueError
                    kind = row["type"]
                    if kind == "reserve" and entry_id not in records:
                        account = row["account"]
                        if not isinstance(account, str) or not 1 <= len(account) <= 64 or amount <= 0:
                            raise ValueError
                        records[entry_id] = {"account": account, "bound": amount, "amount": amount,
                                             "outcome": "outstanding", "breach": False}
                    elif kind == "settle" and entry_id in records and records[entry_id]["outcome"] == "outstanding":
                        record = records[entry_id]
                        outcome = row["outcome"]
                        if outcome not in {"billed", "unknown", "rejected"}:
                            raise ValueError
                        if outcome == "unknown" and amount != record["bound"]:
                            raise ValueError
                        if outcome == "rejected" and amount != 0:
                            raise ValueError
                        if type(row.get("breach")) is not bool:
                            raise ValueError
                        record.update(amount=amount, outcome=outcome,
                                      breach=row["breach"] or amount > record["bound"])
                    else:
                        raise ValueError
                except (KeyError, TypeError, ValueError, InvalidOperation, UnicodeDecodeError):
                    raise self.corrupt(number) from None
        return records

    def reserve(self, bound, account, subcap=None):
        with self.locked():
            records = self.read_unlocked()
            if any(row["breach"] for row in records.values()):
                raise Problem("bound_breached", "Reported usage breached a reserved limit.",
                              "Reconcile the recorded usage before admitting new model calls.", status=503)
            spent = sum(row["amount"] for row in records.values())
            allocated = sum(row["amount"] for row in records.values() if row["account"] == account)
            if spent + bound > self.cap or (subcap is not None and allocated + bound > subcap):
                raise Problem(
                    "cap_reached", f"Committed ${spent:.4f} of ${self.cap}; next reservation is ${bound:.4f}.",
                    "Review the durable ledger and the run allocation before starting another live run.",
                    status=409, context={"account": account, "allocation": str(subcap) if subcap else None},
                )
            entry_id = new_id("res")
            append_jsonl(self.path, {"id": entry_id, "type": "reserve", "format": 1, "time": utcnow(),
                                    "amount": str(bound), "account": account})
        return entry_id

    def settle(self, entry_id, outcome, amount=None, *, invalid_count=False):
        with self.locked():
            records = self.read_unlocked()
            record = records.get(entry_id)
            if not record or record["outcome"] != "outstanding":
                raise Problem("ledger_corrupt", "Reservation missing or already settled.", status=503)
            if outcome == "unknown":
                amount = record["bound"]
            if amount is None or not amount.is_finite() or amount < 0:
                raise ValueError("Settlement requires a finite nonnegative amount")
            breach = invalid_count or amount > record["bound"]
            append_jsonl(self.path, {"id": entry_id, "type": "settle", "format": 1, "time": utcnow(),
                                    "amount": str(amount), "outcome": outcome, "breach": breach})
        if breach:
            raise Problem("bound_breached", "Provider usage exceeded the authorized reservation bound.",
                          "Inspect the provider receipt and the durable ledger before further calls.", status=503)
        return amount

    def audit(self):
        with self.locked():
            self.path.touch(exist_ok=True)
            records = self.read_unlocked()
        return records

