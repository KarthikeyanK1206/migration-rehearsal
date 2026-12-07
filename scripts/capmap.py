"""Refresh the README's capability anchors."""

from pathlib import Path
import re
import sys

MAP = [
    ("Advanced feature 1", "Durable memory", [
        ("memory", "app/store.py", "Store.evidence"),
        ("rehearsal", "app/rehearsal.py", "Rehearsal"),
    ], "Reuse depends on scope and exact probe inputs."),
    ("Advanced feature 2", "Planning with self-correction", [
        ("adaptive", "app/agent/loop.py", "assess"),
        ("verification", "app/verifier.py", "Verifier.verify"),
    ], "Typed proposals, verified feedback and cited revisions."),
    ("Advanced feature 3", "Human approval", [
        ("approval", "app/approvals.py", "Approvals.respond"),
        ("attestation", "app/controller.py", "Controller.attest"),
        ("executor", "app/executor.py", "Executor"),
    ], "A distinct retirement form and single-use authorization."),
    ("Guardrails", "Tool, role and spend boundaries", [
        ("typed_gateway", "app/agent/tools.py", "Gateway"),
        ("db_roles", "app/db.py", "ROLE_DATABASES"),
        ("budgets", "app/guards.py", "Budget"),
        ("spend", "app/guards.py", "Ledger"),
    ], "Restricted roles, no arbitrary tool access and durable accounting."),
    ("Defensive evaluation", "Four guard regressions", [
        ("defensive_checks", "evals/defense/__main__.py", "check_defenses"),
    ], "Benign scoped canaries and observed application denials."),
    ("Evaluation harness", "Frozen comparison and committed replay", [
        ("eval", "evals/harness.py", "run_matrix"),
        ("independent_replay", "evals/replay.py", "replay"),
    ], "Counts from terminal records and independent SQL assertions."),
    ("Deployment and persistence", "Local Compose and control state", [
        ("deploy", "compose.yaml", "state volume"),
        ("workflow", "app/controller.py", "Controller.transition"),
    ], "Named volume survives a service restart."),
]


def generate(root):
    rows = [
        "| Category | Feature or check | Source and line | Key function | Scope |",
        "|---|---|---|---|---|",
    ]
    for category, name, markers, scope in MAP:
        links = []
        for marker, path, _ in markers:
            pattern = re.compile(r"# CAP:" + re.escape(marker) + r"$")
            lines = (root / path).read_text().splitlines()
            matching = [n for n, line in enumerate(lines, 1) if pattern.search(line)]
            if len(matching) != 1:
                raise ValueError(f"Expected one CAP:{marker} marker in {path}")
            line = matching[0]
            links.append(f"[{path}:{line}]({path}#L{line})")
        names = ", ".join(chr(96) + name + chr(96) for _, _, name in markers)
        rows.append(f"| {category} | {name} | {'<br>'.join(links)} | {names} | {scope} |")
    readme = root / "README.md"
    before, rest = readme.read_text().split("<!-- capmap:start -->\n", 1)
    _, after = rest.split("<!-- capmap:end -->", 1)
    readme.write_text(before + "<!-- capmap:start -->\n" + "\n".join(rows) + "\n<!-- capmap:end -->" + after)


if __name__ == "__main__":
    generate(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1])

