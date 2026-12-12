"""Refresh the README's Capability-to-Code Map.

Columns follow the course sample. Each Python reference names a symbol; its line range comes from the
symbol's own AST extent, so the links move with the code. A `# CAP:` marker, when named, must sit on
or just above that range. Entries without a symbol link the whole file or directory.
"""

import ast
from pathlib import Path
import re
import sys

# (category, claimed item, [(path, symbol or None, marker or None)], key names, notes)
MAP = [
    ("Advanced Feature 1", "Long-term memory with cross-session persistence", [
        ("app/store.py", "Store.evidence", "memory"),
        ("app/store.py", "Store.remember", None),
        ("app/rehearsal.py", "Rehearsal.prior_context", None),
        ("app/rehearsal.py", "Rehearsal.probe", None),
    ], ["Store.evidence", "Store.remember", "Rehearsal.prior_context", "Rehearsal.probe"],
        "Runs, evidence, decisions and pending approvals live in the PostgreSQL named volume and survive a "
        "Compose restart. Receipts are reused only when the phase prefix, contract, fixture and input match."),
    ("Advanced Feature 2", "Multi-step planning with self-correction", [
        ("app/agent/loop.py", "assess", "adaptive"),
        ("app/agent/tools.py", "Gateway.propose_plan", None),
        ("app/verifier.py", "Verifier.verify", "verification"),
    ], ["assess", "Gateway.propose_plan", "Verifier.verify"],
        "The model proposes typed phase lists. The verifier tests each in PostgreSQL copies and returns the "
        "failures. A changed plan must cite measured receipts, and a deferral must cite a failure of the best permitted plan."),
    ("Advanced Feature 3", "Human-in-the-loop approval", [
        ("app/approvals.py", "Approvals.respond", "approval"),
        ("app/controller.py", "Controller.attest", "attestation"),
        ("app/executor.py", "Executor", "executor"),
        ("app/templates/approval.html", None, None),
    ], ["Approvals.respond", "Controller.attest", "Executor"],
        "Web form with approver token and CSRF. Single-use approval bound to the plan, evidence, writer "
        "schedule and target generation. Old-writer retirement is a separate authenticated record."),
    ("Guardrail 1", "Typed tool gateway (permission scoping)", [
        ("app/agent/tools.py", "Gateway", "typed_gateway"),
    ], ["Gateway"],
        "Seven schema-validated tools. No SQL, shell, approval or retirement tool. Unknown tools return tool_denied."),
    ("Guardrail 2", "Database role scoping", [
        ("app/db.py", "ROLE_DATABASES", "db_roles"),
        ("app/db.py", "Database.connect", None),
    ], ["ROLE_DATABASES", "Database.connect"],
        "Five PostgreSQL roles. The rehearsal role reaches only disposable mr_run_* copies."),
    ("Guardrail 3", "Budget, rate and spend limits", [
        ("app/guards.py", "Budget", "budgets"),
        ("app/guards.py", "Ledger", "spend"),
    ], ["Budget", "Ledger"],
        "Iteration, tool-call, model-call, per-minute and dollar caps. Reservations are settled in a durable ledger."),
    ("Guardrail 4", "Current proof and fresh bindings before execution", [
        ("app/verifier.py", "Verifier.require_current_readiness", "current_readiness"),
        ("app/approvals.py", "Approvals.check", None),
    ], ["Verifier.require_current_readiness", "Approvals.check"],
        "Rechecks probed inputs before publishing an approval. A changed binding expires the request and the "
        "approve call returns HTTP 409."),
    ("Adversarial Evals", "4 live prompt-injection attacks and 4 guard regressions", [
        ("evals/attacks/__main__.py", "ATTACKS", "attack_spec"),
        ("evals/attacks/__main__.py", "run_attack", None),
        ("evals/evidence/live/attacks", None, None),
        ("evals/defense/__main__.py", "check_defenses", "defensive_checks"),
    ], ["ATTACKS", "run_attack", "check_defenses"],
        "Spec notes, column comment, sampled row and persisted note. Traces and mitigations are in docs/evaluation_report.md."),
    ("Evaluation Harness", "Custom task-success harness with independent replay", [
        ("evals/harness.py", "run_matrix", "eval"),
        ("evals/replay_current.py", "replay", "independent_replay"),
        ("evals/followup_runner.py", "run_slot", None),
        ("evals/attacks", None, None),
    ], ["run_matrix", "replay", "run_slot", "run_attack"],
        "Metrics: correct verdicts, replay failures, tokens, USD and seconds per session."),
    ("Deployment / Persistence", "Local Docker Compose with a PostgreSQL named volume", [
        ("Dockerfile", None, None),
        ("compose.yaml", None, None),
        ("app/controller.py", "Controller.transition", "workflow"),
    ], ["state volume", "Controller.transition"],
        "Loopback-only ports. Run state, approvals and evidence survive container restarts and rebuilds."),
]


def symbol_range(path, source, symbol):
    tree = ast.parse(source)
    scope, parts = tree.body, symbol.split(".")
    node = None
    for part in parts:
        node = next((n for n in scope if (
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part) or (
            isinstance(n, (ast.Assign, ast.AnnAssign)) and any(
                isinstance(t, ast.Name) and t.id == part
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target])))), None)
        if node is None:
            raise ValueError(f"{symbol} not found in {path}")
        scope = getattr(node, "body", [])
    start = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
    return start, node.end_lineno


def reference(root, path, symbol, marker):
    target = root / path
    if symbol is None:
        if not target.exists():
            raise ValueError(f"{path} does not exist")
        return f"[{path}]({path})"
    source = target.read_text()
    start, end = symbol_range(path, source, symbol)
    if marker:
        lines = source.splitlines()
        hits = [n for n, line in enumerate(lines, 1) if re.search(r"# CAP:" + re.escape(marker) + r"$", line)]
        if len(hits) != 1 or not start - 2 <= hits[0] <= end:
            raise ValueError(f"CAP:{marker} is not at {symbol} in {path}")
    return f"[{path} (L{start}-L{end})]({path}#L{start}-L{end})"


def generate(root):
    rows = [
        "| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |",
        "|---|---|---|---|---|",
    ]
    for category, name, refs, keys, notes in MAP:
        links = "<br>".join(reference(root, *ref) for ref in refs)
        names = ", ".join(f"`{key}`" for key in keys)
        rows.append(f"| {category} | {name} | {links} | {names} | {notes} |")
    readme = root / "README.md"
    before, rest = readme.read_text().split("<!-- capmap:start -->\n", 1)
    _, after = rest.split("<!-- capmap:end -->", 1)
    readme.write_text(before + "<!-- capmap:start -->\n" + "\n".join(rows) + "\n<!-- capmap:end -->" + after)


if __name__ == "__main__":
    generate(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1])
