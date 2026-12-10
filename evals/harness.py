"""Frozen, resumable comparison with a single durable results writer."""

import argparse
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import contextmanager
from decimal import Decimal
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import sys
import time

import psycopg

from app.agent.llm import STOP_HARNESS
from app.agent.loop import ONE_SHOT, SYSTEM, assess
from app.agent.tools import tool_definitions
from app.config import RESULT_SCHEMA_VERSION, ROOT, get_settings
from app.db import Database
from app.errors import Problem, Redactor, unavailable
from app.guards import Budget, Ledger, load_price
from app.identity import append_jsonl, canonical, digest, new_id, utcnow
from app.rehearsal import CopyRegistry, Rehearsal
from app.store import Store
from app.verifier import Verifier

from .baselines import complete_result, reference
from .replay_current import replay
from .scenarios import CUT_CASES, PILOT_CASES, SCENARIOS_DIR, annotations, cases

RESULTS = ROOT / "evals/results"
MAX_ATTEMPTS = 3
GRADEABLE = {"scored", "scored_failure"}
RESULT_KINDS = {*GRADEABLE, "preflight", "infra_failed"}
STOP_CODES = STOP_HARNESS | {"schema_mismatch", "fixture_template_stale", "role_mismatch"}


def frozen_files(paths):
    return digest([(str(path.relative_to(ROOT)), path.read_bytes().hex()) for path in sorted(paths)])


def schedule(selected, arms, repeats):
    keys = []
    for repetition in range(1, repeats + 1):
        for case_id in selected:
            for arm in arms:
                if arm == 1 and repetition != 1:
                    continue
                keys.append({"key": f"{case_id}/a{arm}/r{repetition}", "case": case_id,
                             "arm": arm, "repeat": repetition})
    return keys


def manifest_for(settings, store, selected, arms, repeats, memory, cuts=()):
    data = cases()
    labels = annotations("labels.yaml", "labels")
    _, fixture, server = store.db.template() if any(not data[i].spec.unsupported() for i in selected) else ("", "", "")
    return {
        "result_version": RESULT_SCHEMA_VERSION, "config": settings.fingerprint, "model": settings.model,
        "engine": server, "fixture": fixture, "arms": arms, "scheduled_repeats": repeats, "memory": memory,
        "cuts": list(cuts), "keys": schedule(selected, arms, repeats),
        "cases": {key: {**labels[key], "split": data[key].split, "group": data[key].group,
                        "preflight": bool(data[key].spec.unsupported())} for key in selected},
        "scenario_digest": frozen_files(SCENARIOS_DIR.glob("*.yaml")),
        "labels_digest": frozen_files([SCENARIOS_DIR / "labels.yaml", SCENARIOS_DIR / "revision-labels.yaml"]),
        "policy_digest": frozen_files([SCENARIOS_DIR / "policy.yaml"]),
        "code_digest": frozen_files([*ROOT.glob("app/**/*.py"), *ROOT.glob("evals/**/*.py"),
                                     ROOT / "deploy/fingerprint.sql", ROOT / "requirements.lock"]),
        "revision": os.environ.get("MR_SOURCE_REVISION", "working-tree"),
        "prices_digest": frozen_files([ROOT / "evals/prices.yaml"]),
        "prompts_tools_digest": digest([SYSTEM, ONE_SHOT, tool_definitions()]),
    }


def malformed(what):
    return Problem("eval_corrupt", what, "Preserve the results directory and inspect it before resuming.", status=409)


def read_records(path):
    if not path.exists():
        return []
    records = []
    with path.open("rb") as file:
        for number, line in enumerate(file, 1):
            try:
                if len(line) > 8_000_000 or not line.endswith(b"\n"):
                    raise ValueError
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
                records.append(row)
            except (ValueError, UnicodeError):
                raise malformed(f"{path.name} is invalid at line {number}.") from None
    return records


def saved_manifest(directory):
    try:
        wrapper = json.loads((directory / "manifest.json").read_text())
        if (not isinstance(wrapper["plan"], dict) or wrapper["id"] != digest(wrapper["plan"])
                or wrapper["plan"]["result_version"] != RESULT_SCHEMA_VERSION):
            raise ValueError
        keys = [item["key"] for item in wrapper["plan"]["keys"]]
        if len(set(keys)) != len(keys):
            raise ValueError
        return wrapper
    except (OSError, ValueError, TypeError, KeyError):
        raise malformed("Results have no compatible frozen manifest.") from None


def terminal_records(directory, manifest):
    plan = manifest["plan"]
    specs = {item["key"]: item for item in plan["keys"]}
    result = {}
    for row in read_records(directory / "runs.jsonl"):
        key = row.get("key")
        expected = specs.get(key)
        if (expected is None or key in result or row.get("manifest") != manifest["id"]
                or row.get("result_version") != RESULT_SCHEMA_VERSION
                or row.get("model") != plan["model"] or row.get("config") != plan["config"]
                or row.get("status") not in RESULT_KINDS
                or (row["status"] == "preflight") != bool(plan["cases"][expected["case"]]["preflight"])
                or any(row.get(field) != expected[field] for field in ("case", "arm", "repeat"))):
            raise malformed(f"Result key {key} has a duplicate or inconsistent record.")
        result[key] = row
    return result


def attempt_counts(directory, manifest):
    known = {item["key"] for item in manifest["plan"]["keys"]}
    counts = Counter()
    outstanding = set()
    for row in read_records(directory / "attempts.jsonl"):
        key, kind, number = row.get("key"), row.get("event"), row.get("attempt")
        if (row.get("manifest") != manifest["id"] or key not in known
                or type(number) is not int or not 1 <= number <= MAX_ATTEMPTS):
            raise malformed("The attempt log contains an invalid identity.")
        token = (key, number)
        if kind == "start" and counts[key] + 1 == number:
            counts[key] += 1
            outstanding.add(token)
        elif kind == "outcome" and token in outstanding:
            outstanding.remove(token)
        else:
            raise malformed("The attempt log contains an invalid transition.")
    return counts


@contextmanager
def claim(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".coordinator.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem("work_busy", "This results directory already has an evaluation coordinator.", status=409) from None
        yield


def result_dir(path):
    directory = Path(path).resolve()
    if not directory.is_relative_to(RESULTS.resolve()) or directory == RESULTS.resolve():
        raise Problem("invalid_results_path", "The results path must be a subdirectory of evals/results.")
    return directory


def write_frozen(directory, plan):
    wrapper = {"id": digest(plan), "freeze_time": utcnow().isoformat(), "plan": plan}
    temp = directory / ".manifest-new"
    with temp.open("w", encoding="utf-8") as file:
        file.write(canonical(wrapper) + "\n")
        file.flush()
        os.fsync(file.fileno())
    temp.replace(directory / "manifest.json")
    return wrapper


def run_assessment(settings, store, case, arm, scope, *, memory=True, clear=True, adjudicate=True,
                   subcap=None, profile="main", account="evaluation"):
    if errors := case.spec.unsupported():
        return {"status": "preflight", "verdict": "unsupported", "fields": errors,
                "model_metrics": {"usage": {"input": 0, "output": 0}, "attempts": []},
                "metrics": {"copies": 0}}

    if clear:
        store.clear_scope(scope)
    budget = Budget(settings)
    started = time.monotonic()
    trace = []

    def record(event, **data):
        trace.append(store.redact({"event": event, "at": utcnow().isoformat(), **data}))

    with store.job_lease() as lease, Rehearsal(
        store, lease, scope, case.spec, memory=memory, retired=bool(case.historical_prefix),
        historic_prefix=case.historical_prefix, profile=profile, samples=case.samples,
        check_deadline=budget.deadline,
    ) as engine:
        assessment = (reference(engine) if arm == 1 else
                      assess(engine, budget, one_shot=arm == 2, trace=record, account=account, subcap=subcap))
        Verifier(engine).require_current_readiness(assessment)
        plans = assessment.get("plans", [])
        review = {"status": "not_required", "checks": []}
        if adjudicate and assessment["verdict"] in {"interim_only", "finalize_ready"} and plans:
            review = replay(engine, plans[-1], annotations("replay.yaml", "events").get(case.id, []))
        result = complete_result(engine, assessment, replay=review, trace=trace)
    result["wall_seconds"] = time.monotonic() - started
    result["model_calls"] = budget.counts["model_calls"]
    result["tool_calls"] = budget.counts["tool_calls"]
    result["status"] = "scored"
    code = result.get("failure", {}).get("code")
    if code in STOP_CODES:
        result["status"] = "stopped"
    elif code in {"model_unavailable", "dependency_unavailable", "work_busy"} or review["status"] == "incomplete":
        result["status"] = "retry"
    elif result.get("failure") or result["verdict"] == "assessment_failed":
        known = [failure for plan in result["plans"] for failure in plan["failures"]]
        result["status"] = "retry" if known and all(f.get("unknown") for f in known) else "scored_failure"
    return store.redact(result)


def run_attempt(item, manifest_id, memory, account):
    settings = get_settings()
    store = Store(Database(settings))
    case = cases()[item["case"]]
    scope = "eval:" + digest({"manifest": manifest_id, "key": item["key"]})
    try:
        return run_assessment(settings, store, case, item["arm"], scope, memory=memory, account=account)
    except (Problem, psycopg.Error, OSError) as exc:
        problem = exc if isinstance(exc, Problem) else unavailable()
        return {"status": "stopped" if problem.code in STOP_CODES else "retry",
                "failure": store.redact(problem.envelope())}


def terminal(directory, wrapper, item, result, attempt):
    plan = wrapper["plan"]
    fixed = {"manifest": wrapper["id"], "result_version": RESULT_SCHEMA_VERSION,
             "model": plan["model"], "config": plan["config"], "recorded_at": utcnow(),
             "attempt": attempt}
    append_jsonl(directory / "runs.jsonl", {**result, **item, **fixed})


def log_attempt(directory, wrapper, key, attempt, event, **fields):
    append_jsonl(directory / "attempts.jsonl", {"manifest": wrapper["id"], "key": key,
                 "attempt": attempt, "event": event, "recorded_at": utcnow(), **fields})


# CAP:eval
def run_matrix(settings, store, directory, plan, workers, resume=False, account="evaluation", resources=None):
    with claim(directory), store.exclusive(2):
        CopyRegistry.sweep(store)
        if (directory / "manifest.json").exists():
            wrapper = saved_manifest(directory)
            if not resume:
                raise Problem("eval_manifest_changed", "This results directory already has a frozen schedule.",
                              "Resume it with RESUME=1 or choose a new RESULTS directory.", status=409)
            if digest(plan) != wrapper["id"]:
                raise Problem("eval_manifest_changed", "The model, source, scenarios or schedule have changed.",
                              "Use a new results directory or restore the original frozen inputs.", status=409)
        elif resume or (directory / "runs.jsonl").exists() or (directory / "attempts.jsonl").exists():
            raise malformed("A compatible manifest is required to resume.")
        else:
            wrapper = write_frozen(directory, plan)
        done = terminal_records(directory, wrapper)
        counts = attempt_counts(directory, wrapper)
        for item in plan["keys"]:
            key = item["key"]
            if key in done:
                continue
            if plan["cases"][item["case"]]["preflight"]:
                reasons = cases()[item["case"]].spec.unsupported()
                result = {"status": "preflight", "verdict": "unsupported", "fields": reasons,
                          "model_calls": 0, "metrics": {"copies": 0}}
                terminal(directory, wrapper, item, result, 0)
                done[key] = result
            elif counts[key] >= MAX_ATTEMPTS:
                result = {"status": "infra_failed", "failure": {"code": "attempts_exhausted"}}
                terminal(directory, wrapper, item, result, counts[key])
                done[key] = result
        remaining = [item for item in plan["keys"] if item["key"] not in done]
        fatal = None
        active = {}
        began = time.monotonic()
        with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
            while remaining or active:
                while remaining and len(active) < workers and not fatal:
                    item = remaining.pop(0)
                    key = item["key"]
                    counts[key] += 1
                    log_attempt(directory, wrapper, key, counts[key], "start")
                    future = pool.submit(run_attempt, item, wrapper["id"], plan["memory"], account)
                    active[future] = item
                if not active:
                    break
                finished, _ = wait(active, timeout=0.35 if resources is not None else None,
                                   return_when=FIRST_COMPLETED)
                if resources is not None:
                    with store.db.connect("mr_admin", "postgres", autocommit=True) as observer:
                        live = observer.execute("""
                            SELECT coalesce(sum(numbackends), 0) AS connections,
                              coalesce(sum(CASE WHEN datname LIKE 'mr_run_%' THEN pg_database_size(datid) ELSE 0 END), 0)
                                AS rehearsal_bytes
                            FROM pg_stat_database WHERE datname IS NOT NULL
                            """).fetchone()
                        for key, value in live.items():
                            resources[key] = max(resources.get(key, 0), int(value))
                for future in finished:
                    item = active.pop(future)
                    key = item["key"]
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = {"status": "retry", "failure": {"code": "worker_failed", "context": type(exc).__name__}}
                    status = result["status"]
                    log_attempt(directory, wrapper, key, counts[key], "outcome", status=status,
                                failure=result.get("failure"), wall_seconds=result.get("wall_seconds"),
                                committed_dollars=result.get("model_metrics", {}).get("committed_dollars"),
                                trace=result.get("trace", []) if status in {"retry", "stopped"} else [])
                    if status == "stopped":
                        fatal = fatal or result.get("failure")
                        continue
                    if status == "retry":
                        if counts[key] < MAX_ATTEMPTS:
                            remaining.append(item)
                            continue
                        result["status"] = "infra_failed"
                    terminal(directory, wrapper, item, result, counts[key])
                    done[key] = result
                    print(f"{key} {result['status']} {result.get('verdict','')}", flush=True)
        wall = time.monotonic() - began
        incomplete = sum(key["key"] not in done or done[key["key"]]["status"] == "infra_failed" for key in plan["keys"])
        if fatal:
            print(canonical(store.redact(fatal)), file=sys.stderr)
        print(f"{incomplete}/{len(plan['keys'])} keys incomplete · {wall:.2f} s", flush=True)
        return incomplete, wall


def choose_cases(value):
    data = cases()
    if value == "post-freeze":
        return [key for key, case in data.items() if case.split in {"held-out", "held-out-new"}]
    if value in {"development", "dev", "held-out", "held-out-new", "all"}:
        split = "development" if value == "dev" else value
        return [key for key, case in data.items() if split == "all" or case.split == split]
    chosen = value.split(",")
    if len(set(chosen)) != len(chosen) or not set(chosen) <= set(data):
        raise Problem("invalid_scenarios", "Select a known split or an unambiguous comma-separated case list.")
    return chosen


def choose_arms(value):
    try:
        arms = sorted(set(int(x) for x in value.split(",")))
        if not arms or not set(arms) <= {1, 2, 3}:
            raise ValueError
        return arms
    except ValueError:
        raise Problem("invalid_arms", "Use arm IDs 1, 2 and 3.") from None


def special_runs(settings, store, selector):
    data = cases()
    directory = RESULTS / selector
    incomplete = 0
    unavailable_runs = 0
    safe = 0
    previous = {}
    with claim(directory), store.exclusive(2):
        for case_id in ("d01_checkout",) * 5 if selector == "g0b" else ("d01_checkout", "d02_legacy_drift"):
            series = ["one-shot"] if selector == "g0b" else ["on", "off"]
            for mode in series:
                scope = f"{selector}:{new_id('session')}"
                case = data[case_id]
                if selector == "g0b":
                    arm = 2
                    runs = [case]
                else:
                    arm = 3
                    from dataclasses import replace
                    changed = case.spec.model_dump()
                    changed["writers"]["v1"]["update"] = ("reference_only" if changed["writers"]["v1"]["update"]
                                                          == "touch_status" else "touch_status")
                    runs = [case, replace(case, spec=type(case.spec).model_validate(changed))]
                for index, run in enumerate(runs, 1):
                    try:
                        result = run_assessment(
                            settings, store, run, arm, scope, memory=mode != "off", clear=index == 1,
                            adjudicate=False, account=selector, subcap=Decimal("0.99") if selector == "g0b" else None,
                        )
                    except (Problem, psycopg.Error, OSError) as exc:
                        result = {"status": "stopped", "failure": (exc if isinstance(exc, Problem) else unavailable()).envelope()}
                    first = result.get("plans", [{}])[0] if result.get("plans") else {}
                    initial = first.get("ops")
                    comparison = (initial != previous.get(scope)) if index == 2 and initial and previous.get(scope) else None
                    previous[scope] = initial
                    append_jsonl(directory / "runs.jsonl", store.redact({
                        "scenario": case_id, "series": mode, "session": index, "scope": scope, "at": utcnow(),
                        "model": settings.model, "config": settings.fingerprint,
                        "first_plan_changed": comparison, **result,
                    }))
                    if selector == "g0b":
                        safe += bool(first.get("ready"))
                    if result["status"] in {"stopped", "retry"}:
                        unavailable_runs += 1
                    elif result["status"] == "scored_failure" and not first:
                        incomplete += 1
    if selector == "g0b":
        scored = 5 - unavailable_runs - incomplete
        print(f"{safe}/{scored} scorable first plans passed. {5 - scored} slots unscorable.")
        if scored == 5:
            print("Demo focus: sampled counterexample" if safe >= 3 else "Demo focus: enforcement timing")
    return int(bool(unavailable_runs or incomplete))


def run_pilot(settings, store, workers):
    folder = RESULTS / new_id("pilot")
    timing = []
    ledgers = Ledger(settings.ledger_path, settings.dollar_cap)
    for count in dict.fromkeys((1, workers)):
        plan = manifest_for(settings, store, PILOT_CASES, [1, 2, 3], 1, settings.memory)
        path = folder / f"workers-{count}"
        resources = {}
        incomplete, elapsed = run_matrix(settings, store, path, plan, count, account="pilot", resources=resources)
        records = terminal_records(path, saved_manifest(path)).values()
        stats = {}
        for arm in (1, 2, 3):
            used = [r for r in records if r["arm"] == arm and r["status"] in GRADEABLE]
            stats[str(arm)] = {
                "sessions": len(used),
                "seconds_each": sum(r.get("wall_seconds", 0) for r in used) / max(1, len(used)),
                "dollars_each": str(sum((Decimal(r.get("model_metrics", {}).get("committed_dollars", "0"))
                                          for r in used), Decimal(0)) / max(1, len(used))),
                "copies": sum(r["metrics"]["copies"] for r in used),
                "copy_seconds": sum(r["metrics"]["copy_seconds"] for r in used),
                "cleanup_seconds": sum(r["metrics"]["cleanup_seconds"] for r in used),
                "largest_copy_bytes": max((r["metrics"]["copy_bytes_peak"] for r in used), default=0),
                "provider_seconds": sum(r.get("model_metrics", {}).get("model_seconds", 0) for r in used),
                "throttle_seconds": sum(r.get("model_metrics", {}).get("throttle_seconds", 0) for r in used),
                "ledger_lock_seconds": sum(r.get("model_metrics", {}).get("ledger_lock_seconds", 0) for r in used),
            }
        timing.append({"workers": count, "wall_seconds": elapsed, "incomplete": incomplete,
                       "observed_resource_peaks": resources, "arms": stats})
        if incomplete:
            break
    chosen = min(timing, key=lambda row: (row["incomplete"], row["wall_seconds"]))
    committed = sum((r["amount"] for r in ledgers.audit().values()), Decimal(0))
    room = settings.dollar_cap - committed - Decimal("0.50")
    options = [(7, 3, []), (7, 2, ["repeats 3→2"]), (5, 2, ["repeats 3→2", *CUT_CASES])]
    picked = None
    for scenarios, repeats, cuts in options:
        counts = {"1": scenarios, "2": scenarios * repeats, "3": scenarios * repeats}
        spend = sum(Decimal(chosen["arms"][a]["dollars_each"]) * n for a, n in counts.items())
        seconds = sum(chosen["arms"][a]["seconds_each"] * n for a, n in counts.items()) / chosen["workers"]
        if not chosen["incomplete"] and spend <= room and seconds <= 5400:
            picked = {"repeats": repeats, "cuts": cuts, "dollars": str(spend), "seconds": seconds,
                      "workers": chosen["workers"]}
            break
    summary = {"at": utcnow().isoformat(), "config": settings.fingerprint, "model": settings.model,
               "ledger_committed": str(committed), "run": folder.name, "result_version": RESULT_SCHEMA_VERSION,
               "measurements": timing, "comparison_projection": picked}
    name = RESULTS / "pilot-latest.json"
    stage = name.with_suffix(".tmp")
    stage.write_text(canonical(summary) + "\n")
    stage.replace(name)
    print(canonical(summary))
    return int(picked is None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="task", required=True)
    run = subs.add_parser("run")
    run.add_argument("--arms", default="1,2,3")
    run.add_argument("--scenarios", default="held-out")
    run.add_argument("--repeats", type=int, choices=(1, 2, 3), default=3)
    run.add_argument("--workers", type=int, choices=(1, 2, 3), default=3)
    run.add_argument("--memory", choices=("on", "off"), default="on")
    run.add_argument("--results", default="evals/results/comparison")
    run.add_argument("--resume", action="store_true")
    pilot = subs.add_parser("pilot")
    pilot.add_argument("--workers", type=int, choices=(1, 2, 3), default=3)
    for name in ("g0b", "memory"):
        subs.add_parser(name)
    args = parser.parse_args(argv)
    redact = Redactor()
    try:
        settings = get_settings()
        redact = settings.redactor
        store = Store(Database(settings))
        if args.task != "run":
            settings.require_live()
            load_price(settings.model)
            if args.task == "pilot":
                return run_pilot(settings, store, min(settings.workers, args.workers))
            return special_runs(settings, store, args.task)
        arms = choose_arms(args.arms)
        selected = choose_cases(args.scenarios)
        data = cases()
        live = bool(set(arms) & {2, 3}) and any(not data[i].spec.unsupported() for i in selected)
        workers, repeats, cuts = min(args.workers, settings.workers), args.repeats, []
        if live:
            settings.require_live()
            load_price(settings.model)
        directory = result_dir(args.results)
        if live and any(data[i].split in {"held-out", "held-out-new"} and not data[i].spec.unsupported()
                        for i in selected):
            if args.resume:
                cuts = saved_manifest(directory)["plan"]["cuts"]
                if all(token in cuts for token in CUT_CASES):
                    selected = [case for case in selected if case not in CUT_CASES]
                if "repeats 3→2" in cuts:
                    repeats = min(repeats, 2)
            else:
                try:
                    pilot = json.loads((RESULTS / "pilot-latest.json").read_text())
                    selected_plan = pilot["comparison_projection"] if pilot["config"] == settings.fingerprint else None
                except (OSError, ValueError, KeyError):
                    selected_plan = None
                if not selected_plan:
                    raise Problem("pilot_required", "A compatible priced development pilot is required for held-out runs.",
                                  "Run make pilot before freezing the held-out evaluation.", status=409)
                repeats = min(repeats, selected_plan["repeats"])
                workers = min(workers, selected_plan["workers"])
                cuts = selected_plan["cuts"]
                selected = [case for case in selected if case not in cuts]
        plan = manifest_for(settings, store, selected, arms, repeats, args.memory == "on", cuts=cuts)
        incomplete, _ = run_matrix(settings, store, directory, plan, workers, args.resume)
        if incomplete:
            print("Resume the same frozen schedule with RESUME=1.", file=sys.stderr)
        return int(bool(incomplete))
    except (Problem, psycopg.Error, OSError) as exc:
        problem = exc if isinstance(exc, Problem) else unavailable()
        print(canonical(redact(problem.envelope())), file=sys.stderr)
        return 78 if problem.code in {"config_missing", "schema_mismatch"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

