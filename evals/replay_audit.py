"""Secondary coverage gate; original replay assertions and scorer stay unchanged."""
from collections import Counter
from .replay import replay


def coverage(plan, events, result):
    if not plan or not plan.get('ready'):
        return {'status': 'not_required', 'applicable': 0, 'executed': [], 'skipped': [], 'unknown': []}
    # All frozen events are required for a ready decision. The candidate cannot
    # make a required event inapplicable merely by omitting its phase.
    # Immediate assertions are emitted at the event's phase. Original replay
    # emits delayed repair assertions after the loop, at the final plan phase.
    # A same-named check from some other phase is not execution evidence.
    checks = Counter((c.get('phase'), c.get('assertion')) for c in result.get('checks', [])
                     if isinstance(c.get('passed'), bool)
                     and c.get('assertion') not in {'expected_row_membership', 'writer_or_constraint', 'single_write'})
    executed, skipped, unknown = [], [], []
    for i, event in enumerate(events):
        check_phase = (plan['ops'][-1] if plan['ops'] else 'P0') if event['assert'] in {
            'repair', 'completed', 'repaired_equals'} else event['phase']
        receipt_key = (check_phase, event['assert'])
        if event['phase'] not in ['P0', *plan['ops']]:
            skipped.append(i)
        elif checks[receipt_key]:
            checks[receipt_key] -= 1
            executed.append(i)
        else:
            unknown.append(i)
    # Legacy checks lack event IDs. Ambiguous duplicate assertions cannot prove
    # which write ran; fail closed rather than invent event-level provenance.
    if len({e['assert'] for e in events}) != len(events):
        unknown.extend(executed)
        executed = []
    complete = bool(events) and not skipped and not unknown
    status = result['status']
    if status != 'failed' and (status != 'passed' or not complete):
        status = 'incomplete'
    return {'status': status, 'applicable': len(events), 'executed': executed,
            'skipped': skipped, 'unknown': sorted(unknown), 'complete': complete,
            'execution_basis': 'assertion receipt implies committed single write; unknown includes aborted writes'}


def strict_replay(engine, plan, events):
    original = replay(engine, plan, events)
    return {'original': original, 'secondary': coverage(plan, events, original)}
